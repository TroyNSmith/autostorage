"""Run the Python cells of every `examples/*.qmd`."""

import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).parents[1] / "examples"
NAMES = sorted(p.name for p in EXAMPLES.glob("*.qmd"))

_PYTHON_CELL = re.compile(r"^```\{python\}\n(.*?)^```", re.MULTILINE | re.DOTALL)
_OPI_IMPORT = re.compile(r"^\s*(from|import) (autostorage\.)?opi\b", re.MULTILINE)


@pytest.mark.parametrize("name", NAMES)
def test_example_runs_without_error(name: str, tmp_path: Path) -> None:
    """The example runs without an error, in a copy of the directory."""
    cwd = tmp_path / "examples"
    shutil.copytree(EXAMPLES, cwd, ignore=shutil.ignore_patterns("*.db"))
    code = "\n".join(_PYTHON_CELL.findall((cwd / name).read_text()))
    assert code, "no Python cells found"
    script = (cwd / name).with_suffix(".py")
    script.write_text(code)
    if _OPI_IMPORT.search(code):
        if importlib.util.find_spec("opi") is None:
            pytest.skip("needs the `opi` extra")
        if shutil.which("orca") is None:
            pytest.skip("needs ORCA")

    result = subprocess.run(  # noqa: S603
        [sys.executable, script.name],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
