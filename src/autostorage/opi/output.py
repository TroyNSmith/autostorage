"""Conversions from the output of finished ORCA jobs to rows."""

from collections.abc import Iterator

import numpy as np
from autogeom import Geometry
from opi.input.core import Input
from opi.input.structures import Structure
from opi.output.core import Output
from opi.output.grepper.recipes import has_geometry_optimization
from opi.output.models.json.property.properties.geometries import Geometries
from sqlmodel import Session, col, select

from ..models import (
    CalculationGeometryLink,
    CalculationRow,
    GeometryRow,
    ModelRow,
    PropertyValueRow,
)
from ..types import Role
from ._geometry import find, get_or_create, to_row
from ._input import OrcaInput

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
    points, gradients, Hessians, and optimizations (to minima or saddle points).
    An optimization's final geometry is linked as the output, unless it exactly equals
    the input; the steps in between are not stored. Each geometry gets the energy,
    gradient and Hessian that ORCA reports for it.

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
        ValueError: If the job failed, didn't converge, isn't a supported kind, has
            ghost atoms, or wasn't started from `geometry`, or if its input doesn't
            name one method and at most one basis set.
    """
    input_text = out.get_file(".inp").read_text()
    orca_input = OrcaInput.parse(input_text)
    results = _finished_results(out, orca_input)
    version = _version(out)
    model = ModelRow(
        program="orca", program_version=version, **orca_input.model_fields()
    )
    _check_start(out, geometry)
    for stored in _same_jobs(session, orca_input, geometry):
        if (stored.output_provenance or {}).get("program_version") == version:
            return stored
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
        model=_get_or_create_model(session, model),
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


def _same_jobs(
    session: Session, orca_input: OrcaInput, geometry: GeometryRow
) -> Iterator[CalculationRow]:
    """Yield the pending and stored calculations with the same start and settings."""
    with session.no_autoflush:
        row = find(session, geometry)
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


def _finished_results(out: Output, orca_input: OrcaInput) -> list[Geometries]:
    """Return ORCA's results for each geometry of a finished, supported job.

    Raises:
        ValueError: If the job failed, didn't converge, isn't a supported kind, or
            has ghost atoms.
    """
    if not out.terminated_normally():
        msg = f"The ORCA job failed: see {out.get_outfile()}."
        raise ValueError(msg)
    if orca_input.has_many_geometries():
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


def _version(out: Output) -> str | None:
    """Return the ORCA version that ran the job."""
    parsed = out.results_properties
    status = None if parsed is None else parsed.calculation_status
    return None if status is None else status.version


def _get_or_create_model(session: Session, model: ModelRow) -> ModelRow:
    """Return an equal pending or stored model, or add `model`."""
    with session.no_autoflush:
        stmt = select(ModelRow).where(
            col(ModelRow.program) == model.program,
            col(ModelRow.program_version) == model.program_version,
            col(ModelRow.method) == model.method,
            col(ModelRow.basis) == model.basis,
        )
        stored = [row for row in session.exec(stmt) if row not in session.deleted]
    pending = [row for row in session.new if isinstance(row, ModelRow)]
    for row in pending + stored:
        if _model_key(row) == _model_key(model):
            return row
    session.add(model)
    return model


def _model_key(model: ModelRow) -> tuple[object, ...]:
    """Return everything that makes two models equal."""
    return (
        model.program,
        model.program_version,
        model.method,
        model.basis,
        model.keywords or {},
    )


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
