"""Conversions from the output of finished ORCA jobs to rows."""

import re

import numpy as np
from autogeom import Geometry
from opi.input.structures import Structure
from opi.output.core import Output
from opi.output.grepper.recipes import has_geometry_optimization
from opi.output.models.json.property.properties.geometries import Geometries
from sqlalchemy.orm import object_session
from sqlmodel import Session

from ..models import (
    CalculationGeometryLink,
    CalculationRow,
    GeometryRow,
    ModelRow,
    PropertyValueRow,
)
from ..types import Role
from ._geometry import get_or_create, to_row

__all__ = ["calculation"]


def calculation(
    session: Session,
    out: Output,
    *,
    model: ModelRow,
    geometry: GeometryRow,
    calc_type: str,
) -> CalculationRow:
    """Add a finished ORCA job to the session, as a calculation with its results.

    Supports jobs with one input geometry and at most one output geometry: single
    points, gradients, Hessians, and optimizations (to minima or saddle points).
    An optimization's final geometry is linked as the output, unless it exactly equals
    the input; the steps in between are not stored. Each geometry gets the energy,
    gradient and Hessian that ORCA reports for it.

    Nothing is flushed or committed, and an error leaves the session unchanged.
    Converting a job twice gives two calculations, which share their geometries.

    Args:
        session: Session to find equal geometries in, and to add the rows to.
        out: Parsed output of the job (call `out.parse()` first).
        model: Model that the job used. Its method and basis are not checked.
        geometry: Geometry that the job started from. If an equal one is pending or
            stored, the calculation is linked to that row instead.
        calc_type: Any label for the kind of calculation, e.g. ``"optimization"``.

    Raises:
        ValueError: If the job failed, didn't converge, isn't a supported kind, or
            wasn't started from `geometry`, if it has ghost atoms, or if `model` is for
            another program or ORCA version, or belongs to another session.
    """
    input_text = out.get_file(".inp").read_text()
    results = _finished_results(out, input_text)
    version = _checked_version(out, model)
    if object_session(model) not in {None, session}:
        msg = "The model belongs to another session."
        raise ValueError(msg)
    _check_start(out, geometry)
    final = to_row(_structure(out, -1)) if len(results) > 1 else None

    input_row = get_or_create(session, geometry)
    input_values = _property_values(results[0])
    links = [CalculationGeometryLink(geometry=input_row, role=Role.INPUT)]
    values = [(input_row, input_values)]
    if final is not None:
        output_row = get_or_create(session, final)
        output_values = _property_values(results[-1])
        if output_row is input_row:
            # A calculation links a geometry only once, so it stays the input
            input_values.update(output_values)
        else:
            links.append(CalculationGeometryLink(geometry=output_row, role=Role.OUTPUT))
            values.append((output_row, output_values))

    calc = CalculationRow(
        model=model,
        calc_type=calc_type,
        input_provenance={"input": input_text},
        output_provenance={"program_version": version},
        geometry_links=links,
        properties=[
            PropertyValueRow(property_kind_name=kind, geometry=row, value=value)
            for row, by_kind in values
            for kind, value in by_kind.items()
        ],
    )
    session.add(calc)
    return calc


_START_TOLERANCE = 1e-6
"""Largest difference in a coordinate between a geometry and ORCA's copy (Å)."""

_COMMENT = re.compile(r"#[^#\n]*#?")
_QUOTED = re.compile(r'"[^"\n]*"')
_KEYWORD_LINE = re.compile(r"^\s*!(.*)$", re.MULTILINE)
# Matches e.g. `neb-ts`, `tightirc`, `goat-explore` and `scants`, but not `r2scan`
_PATH_KEYWORD = re.compile(r"neb(-|$)|irc$|^goat|^scants$")
_PATH_BLOCK = re.compile(r"%\s*(neb|irc|goat)\b")
# Stops at the next block, keyword line or coordinates (`*` at the start of a line)
_SCAN_BLOCK = re.compile(r"%\s*geom\b(?:(?!^\s*[!*])[^%])*?\bscan\b", re.MULTILINE)


def _finished_results(out: Output, input_text: str) -> list[Geometries]:
    """Return ORCA's results for each geometry of a finished, supported job.

    Raises:
        ValueError: If the job failed, didn't converge, isn't a supported kind, or
            has ghost atoms.
    """
    if not out.terminated_normally():
        msg = f"The ORCA job failed: see {out.get_outfile()}."
        raise ValueError(msg)
    if _has_many_geometries(input_text):
        msg = "Scans and NEB, IRC and GOAT jobs are not supported."
        raise ValueError(msg)
    parsed = out.results_properties
    if parsed is None or not parsed.geometries:
        msg = "The output has no results: call `out.parse()` first."
        raise ValueError(msg)
    results = parsed.geometries
    is_optimization = has_geometry_optimization(out.get_outfile())
    if len(results) > 1 and not is_optimization:
        msg = "A job with several geometries must be an optimization."
        raise ValueError(msg)
    if is_optimization and not out.geometry_optimization_converged():
        msg = f"The optimization didn't converge: see {out.get_outfile()}."
        raise ValueError(msg)
    for result in (results[0], results[-1]):
        # OPI's structures don't mark ghost atoms
        if result.geometry and result.geometry.nghostatoms:
            msg = "A geometry can't represent ghost atoms."
            raise ValueError(msg)
        if result.single_point_data and result.single_point_data.converged is False:
            msg = f"The energy didn't converge: see {out.get_outfile()}."
            raise ValueError(msg)
    return results


def _has_many_geometries(input_text: str) -> bool:
    """Check whether an ORCA input asks for a scan or a NEB, IRC or GOAT job."""
    text = _QUOTED.sub("", _COMMENT.sub("", input_text)).lower()
    keywords = " ".join(_KEYWORD_LINE.findall(text)).split()
    return (
        any(_PATH_KEYWORD.search(keyword) for keyword in keywords)
        or _PATH_BLOCK.search(text) is not None
        or _SCAN_BLOCK.search(text) is not None
    )


def _checked_version(out: Output, model: ModelRow) -> str | None:
    """Return the job's ORCA version, after comparing the model's program and version.

    Raises:
        ValueError: If the model is for another program or ORCA version.
    """
    if model.program.strip().lower() != "orca":
        msg = f"Expected a model for ORCA but got {model.program!r}."
        raise ValueError(msg)
    parsed = out.results_properties
    status = None if parsed is None else parsed.calculation_status
    version = None if status is None else status.version
    if model.program_version is not None and model.program_version != version:
        msg = f"The model is for ORCA {model.program_version}, but {version} was run."
        raise ValueError(msg)
    return version


def _check_start(out: Output, geometry: Geometry) -> None:
    """Check that the job started from a geometry.

    Raises:
        ValueError: If the atoms, charge, spin or coordinates differ.
    """
    start = to_row(_structure(out, 0))
    if (
        start.symbols != geometry.symbols
        or (start.charge, start.spin) != (geometry.charge, geometry.spin)
        or np.abs(start.coordinates - geometry.coordinates).max() > _START_TOLERANCE
    ):
        msg = "The job didn't start from the given geometry."
        raise ValueError(msg)


def _structure(out: Output, index: int) -> Structure:
    """Return the structure at an index of the parsed results.

    Raises:
        ValueError: If ORCA reports no coordinates for it.
    """
    structure = out.get_structure(index=index, fallback=False)
    if structure is None:
        msg = f"The output has no coordinates for geometry {index}."
        raise ValueError(msg)
    return structure


def _property_values(result: Geometries) -> dict[str, object]:
    """Return the energy, gradient and Hessian in ORCA's results, where present.

    ORCA reports them in the native units of the property kinds (Hartree and Bohr).
    """
    values: dict[str, object] = {}
    point = result.single_point_data
    if point is not None and point.finalenergy is not None:
        values["energy"] = point.finalenergy
    if result.nuclear_gradient and result.nuclear_gradient[0].grad is not None:
        # One row per coordinate
        values["gradient"] = np.ravel(result.nuclear_gradient[0].grad)
    if result.hessian is not None and result.hessian.hessian is not None:
        values["hessian"] = result.hessian.hessian
    return values
