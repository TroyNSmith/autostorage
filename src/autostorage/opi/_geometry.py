"""Geometry rows from OPI structures, shared by the public submodules."""

from opi.input.structures import Atom, GhostAtom, Structure
from sqlmodel import Session, col, select

from ..models import GeometryRow, geometry_hash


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


def get_or_create(session: Session, geo: GeometryRow) -> GeometryRow:
    """Return the pending or stored row with the hash of `geo`, or add `geo`."""
    row = find(session, geo)
    if row is None:
        session.add(geo)
        return geo
    return row


def find(session: Session, geo: GeometryRow) -> GeometryRow | None:
    """Return the pending or stored row with the hash of `geo`, if there is one."""
    if geo in session:
        return geo
    value = geometry_hash(geo)
    for obj in session.new:
        if isinstance(obj, GeometryRow) and geometry_hash(obj) == value:
            return obj
    with session.no_autoflush:
        stmt = select(GeometryRow).where(col(GeometryRow.hash) == value)
        stored = session.exec(stmt).first()
    return None if stored in session.deleted else stored
