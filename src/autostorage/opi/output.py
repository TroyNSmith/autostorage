"""Conversions from the output of finished ORCA jobs to rows."""

from collections.abc import Iterator

import numpy as np
from autogeom import Geometry
from opi.input.core import Input
from opi.input.structures import Structure
from opi.output.core import Output
from opi.output.grepper.recipes import has_geometry_optimization
from opi.output.models.json.property.properties.geometries import Geometries
from sqlmodel import Session

from ..models import (
    CalculationGeometryLink,
    CalculationRow,
    CalculationTrajectoryLink,
    GeometryRow,
    GeometryTrajectoryLink,
    ModelRow,
    PropertyValueRow,
    TrajectoryAxisRow,
    TrajectoryRow,
)
from ..types import AxisKind, Role
from ._input import OrcaInput, RelaxedScan
from .structure import to_row

__all__ = ["calculation", "find_calculation"]


def calculation(
    session: Session,
    out: Output,
    *,
    geometry: GeometryRow,
    calc_type: str,
) -> CalculationRow:
    """Add a finished ORCA job to the session, as a calculation with its results.

    Supports jobs with one input geometry and at most one output geometry: single
    points, gradients, Hessians, and optimizations (to minima or saddle points). Also
    supports relaxed scans of one distance, angle or dihedral.
    An optimization's final geometry is linked as the output, unless it exactly equals
    the input; the steps in between are not stored. Each geometry gets the energy,
    gradient and Hessian that ORCA reports for it.

    A scan's optimized points are linked as an output trajectory instead, each with its
    energy. The trajectory's axis holds the requested values. The input geometry gets no
    energy, because ORCA sets the scanned coordinate before it computes anything.

    The model is read from the job's input file: the method and basis are the simple
    keywords that OPI lists as such, and any other setting that isn't known to describe
    only the job goes in the model's keywords. An equal model that is pending or stored
    is reused.

    If the same job is already pending or stored (see `find_calculation`) with the same
    ORCA version, its calculation is returned as it is, with its own `calc_type`, and
    nothing is added.

    Nothing is flushed or committed, and an error leaves the session unchanged.

    Args:
        session: Session to find equal geometries in, and to add the rows to.
        out: Parsed output of the job (call `out.parse()` first).
        geometry: Geometry that the job started from. If an equal one is pending or
            stored, the calculation is linked to that row instead.
        calc_type: Any label for the kind of calculation, e.g. ``"optimization"``.

    Raises:
        ValueError: If the job failed, didn't converge (at every point of a scan), isn't
            a supported kind, has ghost atoms, or wasn't started from `geometry`, or if
            its input doesn't name one method and at most one basis set. Also if a
            scan's input doesn't give its coordinates as `* xyz`, in Angstrom.
    """
    input_text = out.get_file(".inp").read_text()
    orca_input = OrcaInput.parse(input_text)
    scan = orca_input.scan()
    results = _finished_results(out, orca_input, is_scan=scan is not None)
    version = _version(out)
    model = ModelRow(
        program="orca", program_version=version, **orca_input.model_fields()
    )
    _check_start(out, geometry, orca_input.coordinates() if scan else None)
    for stored in _same_jobs(session, orca_input, geometry):
        if (stored.output_provenance or {}).get("program_version") == version:
            return stored
    points = _scan_points(out, scan, results) if scan else []
    has_final = len(results) > 1 and not scan
    final = to_row(_structure(out, -1)) if has_final else None

    input_row = GeometryRow.get_or_create(session, geometry)
    input_values = {} if scan else _property_values(results[0])
    geometry_links = [CalculationGeometryLink(geometry=input_row, role=Role.INPUT)]
    trajectory_links = []
    values = [(input_row, input_values)]
    if scan:
        rows = [GeometryRow.get_or_create(session, point) for point, _ in points]
        values += [
            (row, by_kind) for row, (_, by_kind) in zip(rows, points, strict=True)
        ]
        trajectory = _scan_trajectory(scan, rows)
        trajectory_links.append(
            CalculationTrajectoryLink(trajectory=trajectory, role=Role.OUTPUT)
        )
    if final is not None:
        output_row = GeometryRow.get_or_create(session, final)
        output_values = _property_values(results[-1])
        if output_row is input_row:
            # A calculation links a geometry only once, so it stays the input
            input_values.update(output_values)
        else:
            geometry_links.append(
                CalculationGeometryLink(geometry=output_row, role=Role.OUTPUT)
            )
            values.append((output_row, output_values))

    calc = CalculationRow(
        model=ModelRow.get_or_create(session, model),
        calc_type=calc_type,
        input_provenance={"input": input_text},
        output_provenance={"program_version": version},
        geometry_links=geometry_links,
        trajectory_links=trajectory_links,
        properties=[
            PropertyValueRow(property_kind_name=kind, geometry=row, value=value)
            for row, by_kind in values
            for kind, value in by_kind.items()
        ],
    )
    session.add(calc)
    return calc


def find_calculation(
    session: Session, orca_input: Input, *, geometry: GeometryRow
) -> CalculationRow | None:
    """Find the calculation of a job that is already pending or stored.

    Use it before running a job, to skip one that was run before. A calculation matches
    if it started from an equal geometry (same hash), and its input has the same simple
    keywords and blocks. Printing, cores and memory are ignored, and so are the ORCA
    version and the contents of any files that the input names. Only calculations that
    `calculation` added can match, since they hold their input.

    Args:
        session: Session to search. Nothing is added, flushed or committed.
        orca_input: Input of the job, e.g. `Calculator.input`.
        geometry: Geometry that the job would start from.

    Returns:
        The calculation, or `None` if the job isn't stored.
    """
    text = f"{orca_input.format_before_coords()}\n{orca_input.format_after_coords()}"
    return next(_same_jobs(session, OrcaInput.parse(text), geometry), None)


_START_TOLERANCE = 1e-6
"""Largest difference in a coordinate between a geometry and ORCA's copy (Å)."""

_CONVERGED = "HURRAY"
"""Printed in ORCA's output file each time an optimization converges."""

_SCAN_TOLERANCES = {
    AxisKind.DISTANCE: 1e-3,
    AxisKind.ANGLE: 0.1,
    AxisKind.DIHEDRAL: 0.1,
}
"""Largest difference between a scan point's requested and actual value (Å, degrees)."""


def _same_jobs(
    session: Session, orca_input: OrcaInput, geometry: GeometryRow
) -> Iterator[CalculationRow]:
    """Yield the pending and stored calculations with the same start and settings."""
    with session.no_autoflush:
        row = GeometryRow.find(session, geometry)
        links = [] if row is None else list(row.calculation_links)
        calcs = [link.calculation for link in links if link.role == Role.INPUT]
    settings = orca_input.job_settings()
    for calc in calcs:
        text = (calc.input_provenance or {}).get("input")
        if (
            isinstance(text, str)
            and calc not in session.deleted
            and OrcaInput.parse(text).job_settings() == settings
        ):
            yield calc


def _finished_results(
    out: Output, orca_input: OrcaInput, *, is_scan: bool
) -> list[Geometries]:
    """Return ORCA's results for each geometry of a finished, supported job.

    Whether a scan's points converged is left to `_scan_points`.

    Raises:
        ValueError: If the job failed, didn't converge, isn't a supported kind, or
            has ghost atoms.
    """
    if not out.terminated_normally():
        msg = f"The ORCA job failed: see {out.get_outfile()}."
        raise ValueError(msg)
    if orca_input.has_path_job():
        msg = "ScanTS, NEB, IRC and GOAT jobs are not supported."
        raise ValueError(msg)
    parsed = out.results_properties
    if parsed is None or not parsed.geometries:
        msg = "The output has no results: call `out.parse()` first."
        raise ValueError(msg)
    results = parsed.geometries
    is_optimization = has_geometry_optimization(out.get_outfile())
    if len(results) > 1 and not (is_optimization or is_scan):
        msg = "A job with several geometries must be an optimization."
        raise ValueError(msg)
    if is_optimization and not is_scan and not out.geometry_optimization_converged():
        msg = f"The optimization didn't converge: see {out.get_outfile()}."
        raise ValueError(msg)
    for result in results if is_scan else (results[0], results[-1]):
        # OPI's structures don't mark ghost atoms
        if result.geometry and result.geometry.nghostatoms:
            msg = "A geometry can't represent ghost atoms."
            raise ValueError(msg)
        if result.single_point_data and result.single_point_data.converged is False:
            msg = f"The energy didn't converge: see {out.get_outfile()}."
            raise ValueError(msg)
    return results


def _version(out: Output) -> str | None:
    """Return the ORCA version that ran the job."""
    parsed = out.results_properties
    status = None if parsed is None else parsed.calculation_status
    return None if status is None else status.version


def _scan_points(
    out: Output, scan: RelaxedScan, results: list[Geometries]
) -> list[tuple[GeometryRow, dict[str, object]]]:
    """Return the optimized geometry of each scan point, with its energy.

    ORCA reports every optimization step, with a gradient, and then computes the energy
    of each optimized point again, without one.

    Raises:
        ValueError: If a point is missing, didn't converge, or isn't at its value.
    """
    converged = out.get_outfile().read_text(errors="replace").count(_CONVERGED)
    found = [
        (to_row(_structure(out, index)), _property_values(result))
        for index, result in enumerate(results)
        if not result.nuclear_gradient
    ]
    if not len(found) == converged == len(scan.values):
        msg = (
            f"Expected {len(scan.values)} optimized scan points but found "
            f"{len(found)}, of which {converged} converged: see {out.get_outfile()}."
        )
        raise ValueError(msg)
    axis = _scan_axis(scan)
    for (geo, by_kind), value in zip(found, scan.values, strict=True):
        actual = axis.measure(geo)
        difference = np.nan if actual is None else abs(actual - value)
        if scan.kind is AxisKind.DIHEDRAL:
            # -180 and 180 degrees are the same dihedral
            difference = abs((difference + 180) % 360 - 180)
        # Written so that a value that can't be measured (NaN) is rejected
        if "energy" not in by_kind or not difference <= _SCAN_TOLERANCES[scan.kind]:
            msg = f"The output has no optimized point with an energy at {value}."
            raise ValueError(msg)
    return found


def _scan_axis(scan: RelaxedScan) -> TrajectoryAxisRow:
    """Return a new axis for the scanned coordinate."""
    return TrajectoryAxisRow(axis=0, kind=scan.kind, keys=list(scan.keys))


def _scan_trajectory(scan: RelaxedScan, rows: list[GeometryRow]) -> TrajectoryRow:
    """Return a new trajectory of the scan's points, at their requested values."""
    return TrajectoryRow(
        axes=[_scan_axis(scan)],
        geometry_links=[
            GeometryTrajectoryLink(geometry=row, index=[i], values=[value])
            for i, (row, value) in enumerate(zip(rows, scan.values, strict=True))
        ],
    )


def _check_start(
    out: Output, geometry: Geometry, coordinates: list[list[float]] | None = None
) -> None:
    """Check that the job started from a geometry.

    `coordinates` replaces the first ones that ORCA reports, where those differ from
    the input's.

    Raises:
        ValueError: If the atoms, charge, spin or coordinates differ.
    """
    start = to_row(_structure(out, 0))
    start_coordinates = np.array(
        start.coordinates if coordinates is None else coordinates
    )
    if (
        start.symbols != geometry.symbols
        or (start.charge, start.spin) != (geometry.charge, geometry.spin)
        or start_coordinates.shape != geometry.coordinates.shape
        or np.abs(start_coordinates - geometry.coordinates).max() > _START_TOLERANCE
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
