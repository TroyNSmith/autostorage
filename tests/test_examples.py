"""Run the Python cells of every `examples/*.qmd` and `user_guide/*.qmd`."""

import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
EXAMPLES = ROOT / "examples"
PAGES = sorted(
    path.relative_to(ROOT).as_posix()
    for folder in ("examples", "user_guide")
    for path in (ROOT / folder).glob("*.qmd")
)

_PYTHON_CELL = re.compile(r"^```\{python\}\n(.*?)^```", re.MULTILINE | re.DOTALL)
_NO_EVAL = re.compile(r"^#\| *eval: *false *$", re.MULTILINE)
_PERSONAL = re.compile(r"(?:Host name|Working dir\.): +[^<\s].*|/(?:home|Users)/\S+")
_OPI_IMPORT = re.compile(r"^\s*(from|import) (autostorage\.)?opi\b", re.MULTILINE)


@pytest.mark.parametrize("page", PAGES)
def test_page_runs_without_error(page: str, tmp_path: Path) -> None:
    """The page's cells run without an error, in a copy of its directory.

    Cells marked `#| eval: false` are skipped, as Quarto skips them.
    """
    folder, name = page.split("/")
    cwd = tmp_path / folder
    shutil.copytree(ROOT / folder, cwd, ignore=shutil.ignore_patterns("*.db"))
    cells = _PYTHON_CELL.findall((cwd / name).read_text())
    assert cells, "no Python cells found"
    code = "\n".join(cell for cell in cells if not _NO_EVAL.search(cell))
    if not code:
        pytest.skip("every cell is marked `#| eval: false`")
    script = (cwd / name).with_suffix(".py")
    script.write_text(code)
    if _OPI_IMPORT.search(code) and importlib.util.find_spec("opi") is None:
        pytest.skip("needs the `opi` extra")

    result = subprocess.run(  # noqa: S603
        [sys.executable, script.name],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_example_outputs_have_no_personal_details() -> None:
    """The ORCA files name no host or directory (`pixi run examples-clean`)."""
    paths = [
        p for ext in ("inp", "out", "json") for p in EXAMPLES.glob(f"*/**/*.{ext}")
    ]
    assert paths, "no ORCA files found"
    found = {
        match
        for path in paths
        for match in _PERSONAL.findall(path.read_text(errors="replace"))
    }
    assert not found
