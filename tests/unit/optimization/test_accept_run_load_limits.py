from decimal import Decimal
"""TA-037 T02: AcceptRun rechaza antes de expandir y sin escribir (CA-02, CA-03, CA-06, CA-07)."""
from unittest.mock import MagicMock

import pytest

from app.modules.optimization.application import runs
from app.modules.optimization.application.errors import RunError
from app.modules.optimization.application.preparation import prepare_persisted_problem
from app.modules.optimization.application.runs import AcceptRun
from app.modules.optimization.domain.problem import OptimizationConfig
from tests.unit.optimization.test_load_budget import polygon, row

CONFIG = OptimizationConfig(resolution_mm=1, margin_mm=0, separation_mm=0)


class Counter:
    def __init__(self, units):
        self.units, self.calls = units, []

    def count_compatible(self, key):
        self.calls.append(key)
        return self.units


def unit_of_work(rows):
    uow = MagicMock()
    uow.__enter__.return_value = uow
    uow.configuration.return_value = (1, CONFIG)
    uow.orders.lock_pending.return_value = rows
    return uow


@pytest.fixture
def no_expansion(monkeypatch):
    """Falla si AcceptRun llega a expandir cantidades tras un rechazo."""
    def forbidden(*args, **kwargs):
        pytest.fail("prepare_persisted_problem no debe ejecutarse cuando se excede el presupuesto.")
    monkeypatch.setattr(runs, "prepare_persisted_problem", forbidden)


def assert_nothing_written(uow):
    uow.runs.create.assert_not_called()
    uow.orders.transition.assert_not_called()


def test_l01_is_rejected_before_opening_the_transaction():
    uow = unit_of_work([row()])
    with pytest.raises(RunError) as error:
        AcceptRun(lambda: uow).execute(list(range(1, 22)), 1)
    assert error.value.code == "LOAD_LIMIT_EXCEEDED"
    uow.__enter__.assert_not_called()
    uow.orders.lock_pending.assert_not_called()


@pytest.mark.parametrize("rows,name", [
    ([row(quantity=801)], "units_per_run"),
    ([row(quantity=2147483647)], "units_per_run"),
    ([row(geometry=polygon(129))], "vertices_per_piece"),
    ([row(identifier=i + 1, width=4000 - i, height=4000) for i in range(32)], "raster_memory"),
])
def test_p3_rejections_never_expand_or_write(no_expansion, rows, name):
    uow, counter = unit_of_work(rows), Counter(1)
    with pytest.raises(RunError) as error:
        AcceptRun(lambda: uow, counter).execute([1], 1)
    assert error.value.code == "LOAD_LIMIT_EXCEEDED"
    assert error.value.details["limit"]["name"] == name
    assert counter.calls == []  # P3 falla antes de consultar stock
    assert_nothing_written(uow)


def test_p4_more_stock_than_the_cap_is_not_a_rejection():
    """L-07: 51 unidades compatibles ya no rechazan; el tope se aplica al capturar el stock."""
    from app.modules.optimization.application.load_budget import check_stock
    counter = Counter(51)
    check_stock({(7, Decimal("6.00")): 1}, {(7, Decimal("6.00")): counter.count_compatible((7, Decimal("6.00")))})
    assert counter.calls == [(7, Decimal("6.00"))]


def test_exact_limits_are_accepted_with_the_same_problem_as_before(monkeypatch):
    """RN-03: dentro del presupuesto, el problema preparado es idéntico al de antes de TA-037."""
    rows = [row(identifier=1, quantity=500), row(identifier=2, quantity=300, geometry=polygon(128))]
    # This suite isolates the load limit; geometry feasibility has its own tests.
    monkeypatch.setattr(runs, 'validate_individual_feasibility', lambda *_args, **_kwargs: None)
    uow, counter = unit_of_work(rows), Counter(50)
    AcceptRun(lambda: uow, counter).execute([1], 1)
    accepted = uow.runs.create.call_args.args[0]
    assert accepted == prepare_persisted_problem((1,), rows, CONFIG)
    assert len(accepted.units) == 800  # ACADEMIC-800: L-03 exacto
    assert counter.calls == [(1, rows[0]["espesor_mm"])]
    uow.orders.transition.assert_called_once()


def test_three_large_distinct_shapes_are_accepted(monkeypatch):
    monkeypatch.setattr(runs, 'validate_individual_feasibility', lambda *_args, **_kwargs: None)
    rows = [row(identifier=i + 1, width=1300, height=1000 + i) for i in range(3)]
    uow = unit_of_work(rows)
    AcceptRun(lambda: uow, Counter(2)).execute([1], 1)
    uow.runs.create.assert_called_once()


def test_without_stock_counter_p4_is_skipped_for_direct_callers(monkeypatch):
    monkeypatch.setattr(runs, 'validate_individual_feasibility', lambda *_args, **_kwargs: None)
    uow = unit_of_work([row()])
    AcceptRun(lambda: uow).execute([1], 1)
    uow.runs.create.assert_called_once()


@pytest.mark.parametrize("bad", [
    dict(geometria=dict(type="RECTANGULO", width_mm=-2, height_mm=2)),
    dict(geometria=dict(type="RECTANGULO", width_mm=4001, height_mm=10)),
    dict(cantidad="2"),
])
def test_existing_invalid_input_response_is_unchanged(bad):
    uow = unit_of_work([{**row(), **bad}])
    with pytest.raises(RunError) as error:
        AcceptRun(lambda: uow, Counter(1)).execute([1], 1)
    assert error.value.code == "INVALID_INPUT"
    assert error.value.message == "Las piezas o parámetros exceden las condiciones válidas de cálculo."
    assert error.value.details is None
    assert_nothing_written(uow)
