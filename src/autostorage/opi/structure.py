"""Conversions between geometries and OPI structures."""

from autogeom import Geometry
from opi.input.structures import Atom, GhostAtom, Structure
from sqlmodel import Session

from ..models import GeometryRow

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
    return GeometryRow.get_or_create(session, to_row(structure))


def to_row(structure: Structure) -> GeometryRow:
    """Convert an OPI structure to a new geometry row, outside any session.

    Raises:
        ValueError: If a geometry can't represent the structure.
    """
    if structure.charge is None or structure.multiplicity is None:
        msg = "The structure's charge or multiplicity is unknown: set both first."
        raise ValueError(msg)
    symbols: list[str] = []
    coordinates: list[list[float]] = []
    for atom in structure.atoms:
        if not isinstance(atom, Atom) or isinstance(atom, GhostAtom):
            msg = f"A geometry can't represent a {type(atom).__name__}."
            raise ValueError(msg)  # noqa: TRY004
        symbols.append(atom.element.value)
        coordinates.append(atom.coordinates.to_list())
    return GeometryRow(
        symbols=symbols,
        coordinates=coordinates,
        charge=structure.charge,
        spin=structure.multiplicity - 1,
    )
