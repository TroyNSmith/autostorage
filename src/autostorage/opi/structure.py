"""Conversions between geometries and OPI structures."""

from autogeom import Geometry
from opi.input.structures import Atom, Structure
from sqlmodel import Session

from ..models import GeometryRow
from ._geometry import get_or_create, to_row

__all__ = ["from_geometry", "geometry"]


def from_geometry(geo: Geometry) -> Structure:
    """Convert a geometry to an OPI structure, e.g. for `Calculator.structure`.

    Examples:
        >>> geo = Geometry(
        ...     symbols=["O", "H"], coordinates=[[0, 0, 0], [0, 0, 1]], charge=0, spin=1
        ... )
        >>> from_geometry(geo).multiplicity
        2
    """
    return Structure(
        [
            Atom(symbol, coordinates=tuple(xyz))
            for symbol, xyz in zip(geo.symbols, geo.coordinates.tolist(), strict=True)
        ],
        charge=geo.charge,
        multiplicity=geo.spin + 1,
    )


def geometry(session: Session, structure: Structure) -> GeometryRow:
    """Return the geometry row of an OPI structure, adding it to the session if new.

    A pending or stored row is reused only if it is exactly equal (same hash). ORCA
    rounds coordinates, so a structure from its output rarely equals the geometry that
    the job started from. Nothing is flushed or committed.

    Raises:
        ValueError: If the structure has ghost atoms, point charges, or embedding
            potentials, which a geometry can't represent, or if its charge or
            multiplicity is unknown (`None`).
    """
    return get_or_create(session, to_row(structure))
