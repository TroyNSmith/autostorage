"""Conversions between geometries and OPI structures."""

from autogeom import Geometry
from opi.input.structures import Atom, GhostAtom, Structure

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


def geometry(structure: Structure) -> GeometryRow:
    """Convert an OPI structure to a new, unsaved geometry row.

    Raises:
        ValueError: If the structure has ghost atoms, point charges, or embedding
            potentials, which a geometry can't represent, or if its charge or
            multiplicity is unknown (`None`).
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
