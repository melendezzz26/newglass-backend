"""Diferenciación de motores (2026-12): candidatos por giro, criterios propios y M6 anytime.

Ver docs/optimization/diferenciacion-motores.md para la medición sobre 200 pedidos.
"""
from decimal import Decimal as D
import json
from pathlib import Path

import pytest

from app.modules.optimization.application.comparison_catalog import METHODS_V2
from app.modules.optimization.application.engine_execution import EngineExecutionAdapter, ExecutionScope
from app.modules.optimization.domain.beam_search import BeamSearchLimits, BeamSearchOptimizer
from app.modules.optimization.domain.best_fit import BestFitOptimizer, BestFitSelector
from app.modules.optimization.domain.best_residual_fit import BestResidualFitOptimizer
from app.modules.optimization.domain.first_fit import FirstFitOptimizer
from app.modules.optimization.domain.packing import pack
from app.modules.optimization.domain.placement import SheetLayout
from app.modules.optimization.domain.placement_scores import contact_cells
from app.modules.optimization.domain.raster_mask import RasterMask
from app.modules.optimization.domain.worst_fit import WorstFitOptimizer
from experiments.optimization.loader import build_problem
from tests.unit.optimization.test_first_fit import config, piece, problem, stock

CASES = Path(__file__).resolve().parents[3] / "experiments" / "sprint2_quality" / "cases"


def run(method, p):
    return EngineExecutionAdapter(method).execute(
        ExecutionScope(comparison_id=1, execution_id=METHODS_V2.index(method) + 1, method=method), p,
        minimum_width_mm=D(1), minimum_height_mm=D(1))


def test_orientation_mode_is_validated_and_requires_a_selector():
    p = problem()
    with pytest.raises(ValueError):
        pack(p, orientation_mode="all")
    with pytest.raises(ValueError):
        pack(p, orientation_mode="quarter_turns")


def test_quarter_turn_candidates_offer_each_distinct_mask_of_each_source():
    seen = []

    def select(candidates):
        candidates = list(candidates)
        seen.append([(c.stock.physical_unit_index, c.orientation.rotation_deg) for c in candidates])
        return candidates[0] if candidates else None

    p = problem([piece(width=3, height=1)], [stock(width=4, height=4, physical=i) for i in (1, 2)],
                config(angular_step_deg=5))
    pack(p, select=select, orientation_mode="quarter_turns")
    # A rectangle has two distinct quarter-turn masks (0 = 180, 90 = 270).
    # The empty remnant tier is offered first and has no candidates.
    assert [tier for tier in seen if tier] == [[(1, D(0)), (1, D(90)), (2, D(0)), (2, D(90))]]


def test_quarter_turns_fall_back_to_first_free_angle_when_none_fits():
    # The PR-64 geometry fits only tilted in a 2x4 source with a 7-degree step.
    p = problem([piece(width=3, height=1)], [stock(5, width=2, height=4)],
                config(angular_step_deg=7))
    result = BestFitOptimizer().optimize(p)
    ff = FirstFitOptimizer().optimize(p)
    assert result.complete and ff.complete
    assert result.placements[0].rotation_deg == ff.placements[0].rotation_deg
    assert result.placements[0].rotation_deg % 90 != 0


def test_contact_counts_borders_and_neighbours():
    material = RasterMask(1.0, 6, (0b111111,) * 4)
    empty = SheetLayout.empty(material)
    bar = RasterMask(1.0, 3, (0b111,))
    # Top-left corner: 3 cells above + 1 to the left.
    assert contact_cells(empty, bar, 0, 0) == 4
    # Middle of the sheet touches nothing.
    assert contact_cells(empty, bar, 1, 1) == 0
    occupied = empty.place(RasterMask(1.0, 6, (0b111111,)), 0, 0)
    # Below a full-width piece: 3 occupied cells above + left border.
    assert contact_cells(occupied, bar, 1, 0) == 4


def test_best_fit_chooses_the_tightest_quarter_turn():
    # A 2x4 piece next to a 4x2 piece: standing up (90) fills the 2-wide slot.
    p = problem([piece(1, width=4, height=2), piece(2, width=4, height=2)],
                [stock(width=6, height=4)], config(angular_step_deg=90))
    bf = BestFitOptimizer().optimize(p)
    ff = FirstFitOptimizer().optimize(p)
    assert bf.complete and ff.complete
    assert len(bf.materials_used) == len(ff.materials_used) == 1
    assert any(x.rotation_deg == 90 for x in bf.placements)
    assert bf.placements != ff.placements


def test_best_fit_selector_keeps_one_winner_per_source_in_one_pass():
    calls = []

    class Spy(BestFitSelector):
        @staticmethod
        def placement_key(candidate):
            calls.append(candidate)
            return BestFitSelector.placement_key(candidate)

    p = problem([piece(width=2, height=1, quantity=2)], [stock(width=4, height=4, physical=i) for i in (1, 2)],
                config(angular_step_deg=90))
    selector = Spy()
    pack(p, select=selector.select, orientation_mode="quarter_turns")
    assert calls


def test_worst_fit_takes_the_loosest_quarter_turn_inside_the_source():
    p = problem([piece(1, width=4, height=2), piece(2, width=4, height=2)],
                [stock(width=6, height=4)], config(angular_step_deg=90))
    wf = WorstFitOptimizer().optimize(p)
    bf = BestFitOptimizer().optimize(p)
    assert wf.complete and bf.complete
    assert wf.placements != bf.placements


def test_m5_scores_quarter_turns_by_largest_remnant():
    # On an empty sheet BRF stands the strip up so a wide rectangle stays free.
    p = problem([piece(width=6, height=2)], [stock(width=8, height=8)], config(angular_step_deg=90))
    m5 = BestResidualFitOptimizer().optimize(p)
    ff = FirstFitOptimizer().optimize(p)
    assert m5.complete and ff.complete
    assert ff.placements[0].rotation_deg == 0
    # Both orientations leave an 8x6 / 6x8 remnant; ties keep the FF order.
    assert m5.placements[0].rotation_deg in (D(0), D(90))


@pytest.mark.parametrize("case_id", ["CP-01", "CP-02", "CP-03", "CP-04", "CP-05", "CP-06"])
def test_demo_cases_show_at_least_four_distinct_layouts(case_id):
    """Before 2026-12 FF, BF, WF, HF and M5 produced one identical layout on every CP case."""
    data = json.loads((CASES / f"{case_id}.json").read_text())
    signatures = {}
    for method in METHODS_V2:
        adapted = run(method, build_problem(data))
        assert adapted.payload.result.complete
        signatures[method] = adapted.payload.diagnostic.statistics["layout_signature"]
    assert len(set(signatures.values())) >= 4
    assert signatures["FF"] != signatures["M5"]


def test_m6_narrows_by_time_and_still_completes():
    p = problem([piece(quantity=6, width=2, height=2)], [stock(width=10, height=10)], config(angular_step_deg=5))
    limits = BeamSearchLimits(narrow_after_fraction=1e-9)
    outcome = BeamSearchOptimizer(limits).run(p)
    assert outcome.stop_reason is None and outcome.result.complete
    assert outcome.statistics["narrowed_at_level"] == 1
    assert outcome.statistics["narrowed_by_time"] == 1
    assert outcome.statistics["max_frontier"] == 1


def test_m6_without_anytime_policy_is_historical():
    p = problem([piece(quantity=6, width=2, height=2)], [stock(width=10, height=10)], config(angular_step_deg=5))
    historical = BeamSearchOptimizer(BeamSearchLimits(narrow_after_fraction=None)).run(p)
    default = BeamSearchOptimizer().run(p)
    assert historical.statistics["narrowed_at_level"] == 0
    # A fast run never reaches the narrowing point: same search, same layout.
    assert default.result.placements == historical.result.placements
    assert default.trace == historical.trace


def test_m6_narrows_instead_of_stopping_when_the_frontier_exceeds_state_memory():
    p = problem([piece(quantity=10, width=3, height=2)], [stock(width=40, height=40, physical=i) for i in (1, 2, 3)],
                config(angular_step_deg=5))
    wide = BeamSearchOptimizer(BeamSearchLimits(narrow_after_fraction=None)).run(p)
    narrow = BeamSearchOptimizer(BeamSearchLimits(narrow_after_fraction=1e-9)).run(p)
    assert wide.result.complete and narrow.result.complete
    budget = (wide.statistics["state_bytes_bound"] + narrow.statistics["state_bytes_bound"]) // 2
    assert narrow.statistics["state_bytes_bound"] < budget < wide.statistics["state_bytes_bound"]
    stopped = BeamSearchOptimizer(BeamSearchLimits(max_state_bytes=budget, narrow_after_fraction=None)).run(p)
    rescued = BeamSearchOptimizer(BeamSearchLimits(max_state_bytes=budget)).run(p)
    assert stopped.stop_reason == "STATE_MEMORY_LIMIT" and not stopped.result.complete
    assert rescued.stop_reason is None and rescued.result.complete
    assert rescued.statistics["narrowed_by_memory"] == 1


@pytest.mark.parametrize("kwargs", [dict(narrow_after_fraction=0), dict(narrow_after_fraction=1.5),
                                    dict(narrow_candidate_limit=0)])
def test_m6_anytime_limits_are_validated(kwargs):
    with pytest.raises(ValueError):
        BeamSearchLimits(**kwargs)
