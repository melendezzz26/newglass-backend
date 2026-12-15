"""Shared, lazy raster packing traversal; selectors only choose feasible sources."""
from collections.abc import Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from decimal import Decimal, localcontext
from functools import cached_property
from typing import Literal

from .beam_memory import row_bytes
from .placement import LayoutQueryMemo, SheetLayout
from .preparation import prepare_group_units
from .problem import MaterialSource, OptimizationProblem, OptimizationResult, PieceUnit, Placement, StockCandidate
from .rotation import Orientation, RasterPreparationError
from .run_geometry import prepare_run_geometry
from .visual_events import VisualEvent


@dataclass(frozen=True, kw_only=True)
class FirstFitEvent:
    """Existing in-process milestone contract, also usable by other selectors."""
    kind: Literal["group_started", "piece_started", "piece_placed", "group_completed"]
    group_key: tuple[int, Decimal]
    placed_units: int
    total_units: int
    unit: PieceUnit | None = None
    placement: Placement | None = None


def _distance_cells(distance: Decimal, resolution: Decimal) -> int:
    # Exact rational ceil, including distances smaller than legacy float epsilon.
    dn, dd = distance.as_integer_ratio()
    rn, rd = resolution.as_integer_ratio()
    numerator, denominator = dn * rd, dd * rn
    return (numerator + denominator - 1) // denominator


def _empty_layout(material, config):
    margin = _distance_cells(config.margin_mm, config.resolution_mm)
    separation = _distance_cells(config.separation_mm, config.resolution_mm)
    # Beyond this distance every cell is blocked; avoid unbounded dilation work.
    separation = min(separation, max(material.row_count, material.columns))
    if 2 * margin >= min(material.row_count, material.columns):
        empty = (0,) * material.row_count
        return SheetLayout(material, empty, empty, empty, separation)
    # Preserve exact counts without a millimetre float round trip.
    return SheetLayout._from_cells(material, margin, separation)


def _coordinate(index, resolution):
    with localcontext() as context:
        context.prec = max(28, len(resolution.as_tuple().digits) + len(str(index)) + 2)
        return index * resolution


@dataclass(frozen=True, kw_only=True)
class FeasibleCandidate:
    """Canonical placement for one physical source, without committing its layout.

    Scoring is lazy: FF never constructs or scores rejected trial layouts.
    SheetLayout.place returns a new immutable value; only the winner is retained
    in the calculation's layouts. Selectors need retain only their current best.
    """
    stock: StockCandidate
    stock_rank: int
    layout: SheetLayout
    orientation: Orientation
    orientation_rank: int
    row: int
    column: int
    orientations: object | None = field(default=None, repr=False, compare=False)

    @cached_property
    def free_cells_before(self) -> int:
        return sum((usable & ~blocked).bit_count()
                   for usable, blocked in zip(self.layout.usable, self.layout.blocked))

    @cached_property
    def layout_after(self) -> SheetLayout:
        return self.layout.place(self.orientation.mask, self.row, self.column)

    @cached_property
    def remaining_free_cells_after_placement(self) -> int:
        return sum((usable & ~blocked).bit_count()
                   for usable, blocked in zip(self.layout_after.usable, self.layout_after.blocked))


RETAINED_LAYOUT_BYTES = 128 * 1024 * 1024


def _retain_layout(retained_bytes, layout):
    """Charge one more USED layout to First Fit's retained-layout budget."""
    material = layout.material
    # RasterCache already charges material.rows. Without margin usable shares
    # it, and without separation the final blocked tuple aliases occupied.
    buffers = 1 + (layout.usable is not material.rows) + (layout.separation_cells > 0)
    estimate = material.row_count * row_bytes(material.columns) * buffers + 4096
    if retained_bytes + estimate > RETAINED_LAYOUT_BYTES:
        raise RasterPreparationError('Internal cutting layouts exceed their 128 MiB budget.')
    return retained_bytes + estimate


def _quarter_turn_candidates(stock, stock_rank, layout, empty, orientations, checkpoint, observe, positions):
    """Every feasible quarter-turn mask of one source, at its canonical position.

    Ranks follow the full angular enumeration, so ties keep the FF order.
    """
    found = False
    step_angles = getattr(orientations, "angles", None)
    for oriented in orientations.quarter_turns():
        checkpoint()
        orientation, mask = oriented.orientation, oriented.orientation.mask
        if observe is not None:
            observe(stock, orientation)
        if layout.material.row_count < mask.row_count or layout.material.columns < mask.columns:
            continue
        position = (layout.first_position(mask) if positions is None
                    else positions.find(layout, mask, empty=empty))
        checkpoint()
        if position is not None:
            found = True
            rank = step_angles.index(orientation.rotation_deg) if step_angles else 0
            yield FeasibleCandidate(stock=stock, stock_rank=stock_rank, layout=layout,
                                    orientation=orientation, orientation_rank=rank,
                                    row=position[0], column=position[1], orientations=orientations)
    if not found:
        # No quarter turn fits: keep FF's first feasible free angle.
        for orientation_rank, oriented in enumerate(orientations):
            checkpoint()
            orientation, mask = oriented.orientation, oriented.orientation.mask
            if orientation.rotation_deg % 90 == 0:
                continue
            if observe is not None:
                observe(stock, orientation)
            if layout.material.row_count < mask.row_count or layout.material.columns < mask.columns:
                continue
            position = (layout.first_position(mask) if positions is None
                        else positions.find(layout, mask, empty=empty))
            checkpoint()
            if position is not None:
                rank = step_angles.index(orientation.rotation_deg) if step_angles else orientation_rank
                yield FeasibleCandidate(stock=stock, stock_rank=stock_rank, layout=layout,
                                        orientation=orientation, orientation_rank=rank,
                                        row=position[0], column=position[1], orientations=orientations)
                return


def _feasible_candidates(group, source, orientations, prepared, layouts, config, checkpoint, observe=None,
                         *, positions=None, orientation_mode="first"):
    # Preserve upstream stock order. Source priority is eligibility, not a score.
    for stock_rank, stock in enumerate(group.stock_candidates):
        if stock.source is not source:
            continue
        checkpoint()
        layout = layouts.get(stock.identity)
        empty = layout is None
        if empty:
            layout = _empty_layout(prepared.material(stock), config)
        if orientation_mode == "quarter_turns" and hasattr(orientations, "quarter_turns"):
            yield from _quarter_turn_candidates(stock, stock_rank, layout, empty, orientations,
                                                checkpoint, observe, positions)
            continue
        for orientation_rank, oriented in enumerate(orientations):
            checkpoint()
            orientation, mask = oriented.orientation, oriented.orientation.mask
            if observe is not None:
                observe(stock, orientation)
            # Negative bbox prefilter only; acceptance uses real material bits.
            if layout.material.row_count < mask.row_count or layout.material.columns < mask.columns:
                continue
            position = (layout.first_position(mask) if positions is None
                        else positions.find(layout, mask, empty=empty))
            checkpoint()
            if position is not None:
                row, column = position
                yield FeasibleCandidate(stock=stock, stock_rank=stock_rank, layout=layout,
                                        orientation=orientation, orientation_rank=orientation_rank,
                                        row=row, column=column, orientations=orientations)
                # One canonical FF candidate per source; the orientation view is optional.
                break


class SoftStop:
    """Tiempo máximo "suave" de un método greedy: deja de tomar piezas nuevas y
    entrega lo que ya colocó, en vez de perder todo al llegar al límite duro.

    La primera pasada que llega a la hora fija cuántas unidades se procesaron; las
    pasadas siguientes del mismo método (HF compara y repite) se cortan en esa misma
    unidad, así el resultado repetido es idéntico.
    """

    def __init__(self, deadline: float, clock: Callable[[], float] | None = None):
        import time
        self.deadline, self.clock = deadline, clock or time.monotonic
        self.cap: int | None = None

    @property
    def reached(self) -> bool:
        return self.cap is not None

    def allows(self, processed: int) -> bool:
        if self.cap is None and self.clock() >= self.deadline:
            self.cap = processed
        return self.cap is None or processed < self.cap


SOFT_STOP: ContextVar[SoftStop | None] = ContextVar("pack_soft_stop", default=None)


def pack(problem: OptimizationProblem, on_event: Callable[[FirstFitEvent], None] | None = None,
         *, select: Callable[[Iterable[FeasibleCandidate]], FeasibleCandidate | None] | None = None,
         checkpoint: Callable[[], None] | None = None,
         on_visual: Callable[[VisualEvent], None] | None = None,
         orientation_mode: Literal["first", "quarter_turns"] = "first",
         ) -> OptimizationResult:
    """Existing FF traversal with one optional source-selection decision point.

    orientation_mode="first" keeps one canonical candidate per source (FF, WF).
    "quarter_turns" offers the selector every feasible 0/90/180/270 mask of each
    source, falling back to FF's first free angle only when none fits.
    """
    if orientation_mode not in ("first", "quarter_turns"):
        raise ValueError("Unknown orientation mode")
    if orientation_mode != "first" and select is None:
        raise ValueError("Comparing orientations requires a selector")
    groups = tuple(replace(group, units=prepare_group_units(group.units), stock_candidates=tuple(
        sorted(group.stock_candidates, key=lambda stock: stock.source is MaterialSource.SHEET)
    )) for group in sorted(problem.groups, key=lambda group: group.key))
    problem = replace(problem, order_ids=tuple(sorted(problem.order_ids)), groups=groups)
    checkpoint = checkpoint if checkpoint is not None else lambda: None
    prepared = prepare_run_geometry(problem, checkpoint=checkpoint, on_visual=on_visual)
    if on_visual is not None:
        # El orden ya se calculó arriba; este hecho permite presentarlo después
        # de las máscaras sin ejecutar otro ordenamiento ni alterar la búsqueda.
        on_visual(VisualEvent(kind='ordering_ready', ordered_units=problem.units, total_units=len(problem.units)))
    layouts, placements = {}, []
    positions = LayoutQueryMemo()
    layout_bytes = 0
    total = len(problem.units)
    processed = 0
    evaluation_index = 0

    def visual(kind, **kwargs):
        if on_visual is not None:
            on_visual(VisualEvent(kind=kind, processed_units=processed, placed_units=len(placements),
                total_units=total, **kwargs))

    def emit(kind, group, unit=None, placement=None):
        if on_event is not None:
            on_event(FirstFitEvent(kind=kind, group_key=group.key, unit=unit, placement=placement,
                                  placed_units=len(placements), total_units=total))

    soft_stop = SOFT_STOP.get()
    stopped = False
    for group in problem.groups:
        if stopped:
            break
        emit("group_started", group)
        for unit in group.units:
            checkpoint()
            if soft_stop is not None and not soft_stop.allows(processed):
                stopped = True
                break
            emit("piece_started", group, unit)
            orientations = prepared.orientations(unit)
            def observe(stock, orientation):
                nonlocal evaluation_index
                evaluation_index += 1
                visual('orientation_testing', unit=unit, stock=stock, orientation=orientation,
                       evaluation_index=evaluation_index)
            for source in (MaterialSource.REMNANT, MaterialSource.SHEET):
                candidates = _feasible_candidates(group, source, orientations, prepared, layouts, problem.config,
                    checkpoint, observe if on_visual is not None else None, positions=positions,
                    orientation_mode=orientation_mode)
                # next() preserves FF's early exit, without examining later stock.
                winner = next(candidates, None) if select is None else select(candidates)
                if winner is None:
                    continue
                stock, layout = winner.stock, winner.layout
                if stock.identity not in layouts:
                    # Only USED layouts are retained, with the existing FF budget.
                    layout_bytes = _retain_layout(layout_bytes, layout)
                layouts[stock.identity] = winner.layout_after
                accepted = Placement(
                    piece=unit, stock=stock, x_mm=_coordinate(winner.column, problem.config.resolution_mm),
                    y_mm=_coordinate(winner.row, problem.config.resolution_mm),
                    rotation_deg=winner.orientation.rotation_deg, geometry=winner.orientation.geometry,
                )
                placements.append(accepted)
                processed += 1
                if on_visual is not None:
                    visual('source_selected', unit=unit, stock=stock, orientation=winner.orientation,
                        material_mask=prepared.material(stock), placement=accepted,
                        score=winner.remaining_free_cells_after_placement if select is not None else None)
                emit("piece_placed", group, unit, accepted)
                break
            else:
                processed += 1
                visual('piece_unplaced', unit=unit)
            # Failure for one unit does not suppress attempts for subsequent units.
        if not stopped:
            emit("group_completed", group)
    return OptimizationResult(problem=problem, placements=tuple(placements))
