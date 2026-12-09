"""Best Fit: tightest source, then the tightest quarter-turn placement inside it.

Diferenciación 2026-12 (docs/optimization/diferenciacion-motores.md): BF ya no
toma solo la primera orientación factible. Dentro del nivel permitido compara,
por fuente, cada giro de 0/90/180/270 en su posición canónica y elige:

1. la fuente donde la pieza deja menos celdas libres (criterio BF histórico,
   ahora tomando la mejor orientación de esa fuente);
2. dentro de ella, la colocación con más contacto con bordes y piezas
   (criterio de perímetro de contacto: el hueco que mejor abraza la pieza);
3. la que deja menos celdas libres después de colocar;
4. el orden determinista FF (fuente, orientación, fila, columna).
"""
from collections.abc import Iterable
from typing import Callable, Literal

from .packing import FeasibleCandidate, FirstFitEvent, pack
from .placement_scores import contact_cells
from .problem import OptimizationProblem, OptimizationResult


class BestFitSelector:
    orientation_mode = "quarter_turns"

    @staticmethod
    def placement_key(candidate: FeasibleCandidate):
        return (
            -contact_cells(candidate.layout, candidate.orientation.mask, candidate.row, candidate.column),
            candidate.remaining_free_cells_after_placement,
            candidate.stock_rank, candidate.orientation_rank, candidate.row, candidate.column,
        )

    def select(self, candidates: Iterable[FeasibleCandidate]) -> FeasibleCandidate | None:
        # One lazy pass. Per source retain its tightest capacity and its best
        # placement; keep only the winning source so far.
        best, best_key = None, None
        current_stock, current_best, current_key, current_capacity = None, None, None, None

        def close():
            nonlocal best, best_key
            if current_best is None:
                return
            key = (current_capacity, *current_key)
            if best_key is None or key < best_key:
                best, best_key = current_best, key

        for candidate in candidates:
            if candidate.stock is not current_stock:
                close()
                current_stock, current_best, current_key, current_capacity = candidate.stock, None, None, None
            capacity = candidate.remaining_free_cells_after_placement
            current_capacity = capacity if current_capacity is None else min(current_capacity, capacity)
            key = self.placement_key(candidate)
            if current_key is None or key < current_key:
                current_best, current_key = candidate, key
        close()
        return best


class BestFitResult(OptimizationResult):
    @property
    def method(self) -> Literal["BF"]:
        return "BF"


class BestFitOptimizer:
    def optimize(self, problem: OptimizationProblem,
                 on_event: Callable[[FirstFitEvent], None] | None = None, *, checkpoint=None, on_visual=None) -> OptimizationResult:
        selector = BestFitSelector()
        result = pack(problem, on_event, select=selector.select, checkpoint=checkpoint, on_visual=on_visual,
                      orientation_mode=selector.orientation_mode)
        return BestFitResult(problem=result.problem, placements=result.placements)
