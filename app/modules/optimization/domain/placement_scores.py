"""Exact raster scores for comparing feasible placements of one piece.

Diferenciación de motores (2026-12): BF, HF y M5 comparan varias orientaciones
canónicas por fuente con criterios propios. Estas funciones solo leen el estado
inmutable de un `SheetLayout`; no colocan nada ni cambian reglas de validez.
"""
from .placement import SheetLayout
from .raster_mask import RasterMask


def _obstacle_row(layout: SheetLayout, row: int, padded_full: int) -> int:
    """Row of obstacles in a grid padded by one column on each side.

    An obstacle is any cell where a piece cannot be: outside the material,
    inside the margin, or inside another piece's separation band. Rows and
    columns outside the raster count as obstacles too.
    """
    if row < 0 or row >= layout.material.row_count:
        return padded_full
    columns = layout.material.columns
    full = (1 << columns) - 1
    blocked = (~layout.usable[row] | layout.blocked[row]) & full
    return (blocked << 1) | 1 | (1 << (columns + 1))


def contact_cells(layout: SheetLayout, mask: RasterMask, row: int, column: int) -> int:
    """Obstacle cells 4-adjacent to the piece placed at (row, column).

    This is the raster form of the "touching perimeter" criterion: the larger
    the value, the tighter the piece sits against borders and placed pieces.
    """
    padded_full = (1 << (layout.material.columns + 2)) - 1
    height = mask.row_count

    def piece(r):
        offset = r - row
        return (mask.rows[offset] << (column + 1)) if 0 <= offset < height else 0

    total = 0
    above, current = 0, piece(row - 1)
    for r in range(row - 1, row + height + 1):
        below = piece(r + 1)
        neighbours = (above | below | (current << 1) | (current >> 1)) & ~current & padded_full
        if neighbours:
            total += (neighbours & _obstacle_row(layout, r, padded_full)).bit_count()
        above, current = current, below
    return total


def occupied_envelope(layout: SheetLayout):
    """(top, left, bottom, right) half-open bounds of occupied cells, or None."""
    top = bottom = None
    left, right = None, 0
    for index, bits in enumerate(layout.occupied):
        if not bits:
            continue
        if top is None:
            top = index
        bottom = index + 1
        low = (bits & -bits).bit_length() - 1
        left = low if left is None else min(left, low)
        right = max(right, bits.bit_length())
    return None if top is None else (top, left, bottom, right)


def envelope_growth(layout: SheetLayout, mask: RasterMask, row: int, column: int, envelope=None) -> int:
    """Cells added to the occupied bounding box by this placement.

    Zero means the piece lands inside the area already in use: it fills a hole
    instead of extending the cut front. An empty source grows by the full piece
    bounding box.
    """
    envelope = occupied_envelope(layout) if envelope is None else envelope
    piece = (row, column, row + mask.row_count, column + mask.columns)
    if envelope is None:
        return mask.row_count * mask.columns
    top, left, bottom, right = envelope
    before = (bottom - top) * (right - left)
    after = ((max(bottom, piece[2]) - min(top, piece[0]))
             * (max(right, piece[3]) - min(left, piece[1])))
    return after - before
