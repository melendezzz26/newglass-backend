"""Worst Fit by exact post-placement free raster capacity, remnants first.

Only the canonical placement of each physical source is compared. No rotation,
geometry, inventory, metrics, HTTP or persistence policy is implemented here.

SPEC-TA-019 v2 (observación del profesor, revisión del 04/11/2026): within the
permitted level, WF compares only sources ALREADY IN USE (with at least one
placed piece). A new source is opened only when the piece fits in none of them,
and then it is the unused source with the lowest upstream rank, as in FF.

Diferenciación 2026-12 (docs/optimization/diferenciacion-motores.md): WF also
compares the quarter turns (0/90/180/270) of each source. Within the winning
source it takes the LOOSEST placement, the one with the least contact with
borders and placed pieces: the exact counterpart of BF's tightest placement.
Before this, with a single sheet in use WF reproduced FF move by move.
"""
from collections.abc import Iterable
from typing import Callable, Literal

from .packing import FeasibleCandidate, FirstFitEvent, pack
from .placement_scores import contact_cells
from .problem import OptimizationProblem, OptimizationResult


def _in_use(candidate: FeasibleCandidate) -> bool:
    # A source enters the calculation's layouts only after its first placement,
    # so any occupied raster cell means "already used in this calculation".
    return any(candidate.layout.occupied)


def _tie_key(candidate: FeasibleCandidate) -> tuple[int, int, int, int]:
    return candidate.stock_rank, candidate.orientation_rank, candidate.row, candidate.column


class WorstFitSelector:
    orientation_mode = "quarter_turns"

    def select(self, candidates: Iterable[FeasibleCandidate]) -> FeasibleCandidate | None:
        # One lazy pass. A source in use is scored by its largest capacity
        # after placing (WF v2); inside it, the loosest quarter turn wins.
        # Opening a source keeps the lowest upstream rank; its orientation
        # is also the loosest one.
        best_in_use, best_key, first_unused, unused_key = None, None, None, None
        for candidate in candidates:
            contact = contact_cells(candidate.layout, candidate.orientation.mask, candidate.row, candidate.column)
            if _in_use(candidate):
                key = (-candidate.remaining_free_cells_after_placement, contact, *_tie_key(candidate))
                if best_key is None or key < best_key:
                    best_in_use, best_key = candidate, key
            elif best_in_use is None:
                key = (candidate.stock_rank, contact, *_tie_key(candidate))
                if unused_key is None or key < unused_key:
                    first_unused, unused_key = candidate, key
        return best_in_use if best_in_use is not None else first_unused


class WorstFitResult(OptimizationResult):
    """Domain result identity only; the current durable/HTTP contracts remain FF."""
    @property
    def method(self) -> Literal["WF"]:
        return "WF"


class WorstFitOptimizer:
    def optimize(self, problem: OptimizationProblem,
                 on_event: Callable[[FirstFitEvent], None] | None = None, *, checkpoint=None, on_visual=None) -> OptimizationResult:
        selector = WorstFitSelector()
        result = pack(problem, on_event, select=selector.select, checkpoint=checkpoint, on_visual=on_visual,
                      orientation_mode=selector.orientation_mode)
        return WorstFitResult(problem=result.problem, placements=result.placements)
