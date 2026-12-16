"""Conversions between rows and the ORCA Python interface (OPI).

Needs the `opi` extra (`pip install "autostorage[opi]"`), so it is not imported by
`autostorage` itself.
"""

try:
    import opi  # noqa: F401
except ModuleNotFoundError as err:
    if err.name != "opi":
        raise
    msg = (
        "autostorage.opi needs the ORCA Python interface: install `autostorage[opi]` "
        "(or the conda package `orca-pi`)."
    )
    raise ModuleNotFoundError(msg, name="opi") from err

from . import output, structure

__all__ = ["output", "structure"]
