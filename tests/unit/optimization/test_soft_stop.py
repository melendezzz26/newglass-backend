"""Auditoría 12/2026: un método greedy entrega lo que colocó antes de su tiempo máximo."""
from decimal import Decimal as D

from app.modules.optimization.application.engine_execution import EngineExecutionAdapter, ExecutionScope
from app.modules.optimization.domain.first_fit import FirstFitOptimizer
from app.modules.optimization.domain.packing import SOFT_STOP, SoftStop
from tests.unit.optimization.test_first_fit import config, problem, stock
from tests.unit.optimization.test_preparation import piece


def many_pieces():
    return problem([piece(1, 1, 6, width=2, height=2)], [stock(width=8, height=8)], config())


def test_soft_stop_keeps_the_first_units_and_repeats_the_same_cut():
    calls = iter([0, 0, 10, 10, 10, 10, 10])
    soft = SoftStop(deadline=5, clock=lambda: next(calls))
    token = SOFT_STOP.set(soft)
    try:
        first = FirstFitOptimizer().optimize(many_pieces())
        again = FirstFitOptimizer().optimize(many_pieces())
    finally:
        SOFT_STOP.reset(token)
    assert soft.reached and soft.cap == 2
    assert first.placed_units == again.placed_units == 2 and not first.complete
    assert first.placements == again.placements


def test_adapter_reports_time_limit_with_the_partial_layout():
    adapted = EngineExecutionAdapter("FF").execute(ExecutionScope(comparison_id=1, execution_id=1, method="FF"),
        many_pieces(), minimum_width_mm=D(1), minimum_height_mm=D(1), time_budget_seconds=0)
    assert adapted.error_type is None
    assert adapted.payload.diagnostic.termination_reason == "TIME_LIMIT"
    assert adapted.payload.result is not None and adapted.payload.result.placed_units == 0


def test_without_time_budget_the_engine_is_unchanged():
    adapted = EngineExecutionAdapter("FF").execute(ExecutionScope(comparison_id=1, execution_id=1, method="FF"),
        many_pieces(), minimum_width_mm=D(1), minimum_height_mm=D(1))
    assert adapted.payload.diagnostic.termination_reason == "COMPLETED"
