"""R4 metrics and conservative residual rectangles; never creates inventory.

Policy v2: one largest free raster rectangle meeting the minimum dimensions per used
physical unit. Policy v3 (2026-12, current): up to MAX_RESIDUALS_PER_UNIT rectangles per
unit, each the largest admissible one left after reserving the previous ones plus the
cutting separation around them, so several usable remnants of one sheet are kept.
Tie order: area DESC, top row ASC, left column ASC, width DESC, height DESC.
"""
from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_HALF_UP
from enum import Enum
from itertools import groupby

from .packing import _distance_cells, _empty_layout
from .problem import MaterialSource, OptimizationMetrics, decimal_value
from .raster_mask import RasterMask
from .rotation import RasterCache, raster_number


class ResidualPolicyVersion(str, Enum):
    LEGACY = "largest-then-filter-v1"
    CORRECTED = "largest-admissible-v2"
    MULTI = "several-admissible-v3"


CURRENT_RESIDUAL_POLICY = ResidualPolicyVersion.MULTI
MAX_RESIDUALS_PER_UNIT = 3


def _reserve(free, row, column, columns, rows, margin):
    """Mark a residual (plus the cutting separation around it) as not free."""
    top, bottom = max(0, row - margin), min(len(free), row + rows + margin)
    left = max(0, column - margin)
    width = column + columns + margin - left
    mask = ((1 << width) - 1) << left
    return tuple(bits & ~mask if top <= index < bottom else bits for index, bits in enumerate(free))


@dataclass(frozen=True, kw_only=True)
class ResidualPolicy:
    version: ResidualPolicyVersion
    minimum_width_mm: Decimal
    minimum_height_mm: Decimal

    def __post_init__(self):
        if not isinstance(self.version, ResidualPolicyVersion):
            raise ValueError("Unknown residual calculation policy")
        for name in ("minimum_width_mm", "minimum_height_mm"):
            object.__setattr__(self, name, decimal_value(getattr(self, name), name))


@dataclass(frozen=True, kw_only=True)
class ResidualRectangle:
    material_source: str
    material_id: int
    stock_unit_index: int
    x_mm: Decimal
    y_mm: Decimal
    width_mm: Decimal
    height_mm: Decimal
    area_mm2: Decimal


def _column_segments(rows, columns):
    """Columns where SOME row differs from its left neighbour (column 0 always).

    Between two consecutive starts every row has the same bit in every column,
    so those columns always share one histogram height.
    """
    if columns <= 0:
        return [], 0
    full = (1 << columns) - 1
    changes = 1
    for bits in rows:
        bits &= full
        changes |= (bits ^ (bits << 1)) & full
    text = format(changes, "b")[::-1]  # text[c] is bit c
    starts, position = [], text.find("1")
    while position != -1:
        starts.append(position)
        position = text.find("1", position + 1)
    return starts, full


def largest_rectangle(free_rows, columns, *, min_width_cells=1, min_height_cells=1, checkpoint=None):
    """Return (top, left, width, height) in cells, subject to both minima."""
    rows = free_rows if isinstance(free_rows, (tuple, list)) else tuple(free_rows)
    # S2-M6 (F4b): the original scan visited every column of every run. Inside
    # a segment of equal columns its stack neither pops (the top already has
    # that height) nor pushes (equal heights are not pushed), so only segment
    # starts and the final sentinel can act. Visiting just those positions
    # yields the very same popped rectangles, in the same order, hence the same
    # result and tie order; widths still come from real column positions.
    starts, full = _column_segments(rows, columns)
    positions = starts + [columns]
    indexes = {column: index for index, column in enumerate(positions)}
    heights = [0] * len(starts)
    last_seen = [-1] * len(starts)
    best, best_key = None, None
    row = -1
    for bits, repeated in groupby(rows):
        if checkpoint is not None:
            checkpoint()
        count = sum(1 for _ in repeated)
        previous_row = row
        row += count
        # Within identical consecutive bit rows every possible rectangle only
        # grows vertically. Its maximum occurs at the last row of the run.
        # This preserves the exact area/top/left/width/height tie order.
        bits &= full
        while bits:
            leftmost = (bits & -bits).bit_length() - 1
            shifted = bits >> leftmost
            width = (shifted ^ (shifted + 1)).bit_length() - 1
            rightmost = leftmost + width
            stop = indexes[rightmost]
            stack = []
            # Every blocked span resets its columns' heights and flushes the
            # stack. The timestamp performs that reset on the next free row.
            for index in range(indexes[leftmost], stop + 1):
                column = start = positions[index]
                height = 0
                if index < stop:
                    height = count + (heights[index] if last_seen[index] == previous_row else 0)
                    heights[index] = height
                    last_seen[index] = row
                while stack and stack[-1][1] > height:
                    left, h = stack.pop()
                    width = column - left
                    # Extending a feasible rectangle preserves both lower bounds,
                    # so the histogram's maximal candidates still suffice.
                    if width >= min_width_cells and h >= min_height_cells:
                        top = row - h + 1
                        key = (-width * h, top, left, -width, -h)
                        if best_key is None or key < best_key:
                            best_key, best = key, (top, left, width, h)
                    start = left
                if height and (not stack or stack[-1][1] < height):
                    stack.append((start, height))
            bits &= ~((1 << rightmost) - 1)
    return best


def calculate_metrics(result, minimum_width_mm, minimum_height_mm, *, policy=ResidualPolicyVersion.CORRECTED):
    """Return calculated result and exact residual proposals; no stock mutation.

    Zero placed units means no valid R4 denominator, hence metrics=None.
    Geometry remains the existing numeric contract; all area arithmetic Decimal.
    """
    if not isinstance(policy, ResidualPolicyVersion):
        raise ValueError("Unknown residual calculation policy")
    if not result.placements:
        return result, ()
    config, cache, residuals = result.problem.config, RasterCache(), []
    legacy = policy is ResidualPolicyVersion.LEGACY
    min_width_cells = 1 if legacy else _distance_cells(Decimal(str(minimum_width_mm)), config.resolution_mm)
    min_height_cells = 1 if legacy else _distance_cells(Decimal(str(minimum_height_mm)), config.resolution_mm)
    for stock in result.materials_used:
        layout = _empty_layout(cache.material(stock, config.resolution_mm), config)
        for placement in result.placements:
            if placement.stock.identity != stock.identity:
                continue
            # Contour is already oriented: rasterize at 0; NEVER rotate it again.
            piece = replace(placement.piece, geometry=placement.geometry)
            mask = cache.orientations(piece, config.resolution_mm, Decimal(360))[0].orientation.mask
            row, column = placement.y_mm / config.resolution_mm, placement.x_mm / config.resolution_mm
            if row != row.to_integral_value() or column != column.to_integral_value():
                raise ValueError("Placement is not aligned to the effective raster grid.")
            layout = layout.place(mask, int(row), int(column))
        free = tuple(usable & ~blocked for usable, blocked in zip(layout.usable, layout.blocked))
        wanted = MAX_RESIDUALS_PER_UNIT if policy is ResidualPolicyVersion.MULTI else 1
        separation = _distance_cells(config.separation_mm, config.resolution_mm)
        for _ in range(wanted):
            rectangle = largest_rectangle(free, layout.material.columns,
                                          min_width_cells=min_width_cells, min_height_cells=min_height_cells)
            if rectangle is None:
                break
            row, column, columns, rows = rectangle
            width, height = columns * config.resolution_mm, rows * config.resolution_mm
            if legacy and (width < minimum_width_mm or height < minimum_height_mm):
                break
            mask = RasterMask(raster_number(config.resolution_mm), columns, ((1 << columns) - 1,) * rows)
            if not layout.check(mask, row, column).is_valid:
                raise ValueError("Residual region is not contained in the actual free material.")
            residuals.append(ResidualRectangle(material_source=stock.source.value, material_id=stock.material_id,
                stock_unit_index=stock.physical_unit_index, x_mm=column * config.resolution_mm,
                y_mm=row * config.resolution_mm, width_mm=width, height_mm=height, area_mm2=width * height))
            free = _reserve(free, row, column, columns, rows, separation)
    material = sum((s.area_mm2 for s in result.materials_used), Decimal(0))
    pieces = sum((p.piece.area_mm2 for p in result.placements), Decimal(0))
    recovered = sum((r.area_mm2 for r in residuals), Decimal(0))
    waste = material - pieces - recovered
    if waste < 0 or pieces > material:
        raise ValueError("Inconsistent persisted areas; metrics cannot be calculated safely.")
    metrics = OptimizationMetrics(utilization_pct=(pieces / material * 100).quantize(Decimal('0.001'), rounding=ROUND_HALF_UP),
        waste_mm2=waste, new_sheets_used=sum(s.source is MaterialSource.SHEET for s in result.materials_used),
        recoverable_remnant_mm2=recovered, material_area_mm2=material, placed_piece_area_mm2=pieces)
    return replace(result, metrics=metrics), tuple(residuals)
