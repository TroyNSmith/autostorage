"""Reading the text of an ORCA input file."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Self

from opi.input.simple_keywords import (
    BasisSet,
    CasDft,
    Dft,
    Method,
    Opt,
    OutputControl,
    SimpleKeywordBox,
    Sqm,
    Wft,
)


@dataclass(frozen=True)
class OrcaInput:
    """The parts of an ORCA input.

    Attributes:
        keywords: Simple keywords (`!` lines), lower-cased.
        blocks: Name and contents of each `%` block, lower-cased except in quotes.
        rest: Everything else, which is mainly the coordinates.
    """

    keywords: tuple[str, ...]
    blocks: tuple[tuple[str, str], ...]
    rest: str

    @classmethod
    def parse(cls, text: str) -> Self:
        """Split the text of an input file into its parts."""
        text = _COMMENT.sub("", text)
        blocks = tuple(
            (name.lower(), _normalize(body)) for name, body in _BLOCK.findall(text)
        )
        text = _BLOCK.sub("\n", text)
        keywords = " ".join(_KEYWORD_LINE.findall(text)).lower().split()
        return cls(tuple(keywords), blocks, _KEYWORD_LINE.sub("", text).lower())

    def has_many_geometries(self) -> bool:
        """Check whether the input asks for a scan or a NEB, IRC or GOAT job."""
        return any(_PATH_KEYWORD.search(keyword) for keyword in self.keywords) or any(
            name in _PATH_BLOCKS
            or (name == "geom" and re.search(r"\bscan\b", _QUOTED.sub("", body)))
            for name, body in self.blocks
        )

    def job_settings(self) -> tuple[frozenset[str], dict[str, str]]:
        """Return the keywords and blocks that can change a job's results.

        Leaves out printing, file names, cores and memory, and the coordinates.
        """
        keywords = frozenset(
            keyword
            for keyword in self.keywords
            if keyword not in _PRINT_KEYWORDS and not _CORES_KEYWORD.search(keyword)
        )
        return keywords, self._merged_blocks(without=_RESOURCE_BLOCKS)

    def model_fields(self) -> dict[str, Any]:
        """Return the `method`, `basis` and `keywords` of the model.

        Whatever isn't known to describe only the job, such as the task, the optimizer
        or the number of cores, goes in `keywords`, so that different models stay
        different.

        Raises:
            ValueError: If the input doesn't have exactly one method and at most one
                basis set, or sets a basis set for single atoms in the coordinates.
        """
        if "$new_job" in self.rest:
            msg = "Inputs with several jobs are not supported."
            raise ValueError(msg)
        coordinates = [body for name, body in self.blocks if name == "coords"]
        if any(_ATOM_BASIS.search(part) for part in (self.rest, *coordinates)):
            msg = "Basis sets given with the coordinates are not supported."
            raise ValueError(msg)

        method = self._method()
        bases = sorted(set(self.keywords) & _BASES)
        if len(bases) > 1:
            msg = f"Expected one basis set but got {', '.join(bases)}."
            raise ValueError(msg)
        simple = {
            keyword
            for keyword in self.keywords
            if keyword not in {method, *bases}
            and keyword not in _JOB_KEYWORDS
            and not _CORES_KEYWORD.search(keyword)
        }
        keywords = {
            "simple": sorted(simple),
            "blocks": self._merged_blocks(without=_JOB_BLOCKS),
        }
        return {
            "method": method,
            "basis": bases[0] if bases else None,
            "keywords": {key: value for key, value in keywords.items() if value},
        }

    def _merged_blocks(self, *, without: frozenset[str]) -> dict[str, str]:
        """Return the contents of the blocks by name, joining repeated ones."""
        merged: dict[str, str] = {}
        for name, body in self.blocks:
            if name not in without:
                merged[name] = f"{merged[name]} {body}" if name in merged else body
        return merged

    def _method(self) -> str:
        """Return the only method among the keywords.

        Raises:
            ValueError: If there is none, or more than one.
        """
        methods = set(self.keywords) & _METHODS
        if len(methods) > 1:
            # `! HF MP2` is an MP2 job; the reference stays in the model's keywords
            methods -= {"hf"}
        if not methods and "method" not in dict(self.blocks):
            # `! UHF def2-SVP` is a Hartree-Fock job
            methods = {
                method
                for reference, method in _REFERENCE_METHODS.items()
                if reference in self.keywords
            }
        if len(methods) != 1:
            found = ", ".join(sorted(methods)) or "none"
            msg = f"Expected one method among the simple keywords but got {found}."
            raise ValueError(msg)
        return methods.pop()


def _names(boxes: Iterable[type[SimpleKeywordBox]]) -> frozenset[str]:
    """Return the lower-cased keywords in OPI's groups."""
    return frozenset(str(keyword) for box in boxes for keyword in box)


_METHODS = _names([Method, Dft, Wft, Sqm, CasDft])
_BASES = _names([BasisSet])
_REFERENCE_METHODS = {"rhf": "hf", "uhf": "hf", "rohf": "hf", "casscf": "casscf"}

# Keywords and blocks that don't change the energy of a geometry. OPI's `Task` group is
# not used, since some of its keywords do (e.g. `cim`)
_PRINT_KEYWORDS = _names([OutputControl])
_JOB_KEYWORDS = (
    _names([Opt])
    | _PRINT_KEYWORDS
    | {
        "energy",
        "engrad",
        "freq",
        "numfreq",
        "numgrad",
        "printthermochem",
        "sp",
    }
)
_RESOURCE_BLOCKS = frozenset({"base", "coords", "maxcore", "output", "pal"})
_JOB_BLOCKS = _RESOURCE_BLOCKS | {"freq", "geom", "moinp"}
_CORES_KEYWORD = re.compile(r"^pal\d+$")

# Matches e.g. `neb-ts`, `tightirc`, `goat-explore` and `scants`, but not `r2scan`
_PATH_KEYWORD = re.compile(r"neb(-|$)|irc$|^goat|^scants$")
_PATH_BLOCKS = {"goat", "irc", "neb"}

_ATOM_BASIS = re.compile(r"\b(new|add)\w*(gto|ecp)\b")
_COMMENT = re.compile(r"#[^#\n]*#?")
_QUOTED = re.compile(r'"[^"\n]*"')
_KEYWORD_LINE = re.compile(r"^\s*!(.*)$", re.MULTILINE)
# Up to the next block, keyword line, coordinates (`*`) or job (`$`)
_BLOCK = re.compile(r'%\s*(\w+)((?:"[^"\n]*"|(?!^\s*[!*$])[^%"])*)', re.MULTILINE)


def _normalize(text: str) -> str:
    """Collapse whitespace, and lower-case everything outside quotes."""
    parts = re.split(r'("[^"\n]*")', text)
    lowered = (part if part.startswith('"') else part.lower() for part in parts)
    return " ".join("".join(lowered).split())
