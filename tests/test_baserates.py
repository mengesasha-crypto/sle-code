import random

import pytest

from sle.baserates import class_table, evaluate_card, select_events, sensitivity_priors
from sle.synth import generate

CARD = {
    "id": "H-900", "status": "active", "registered_at": "2027-01-01", "taxonomy_version": "2027-01-w01",
    "mode": "angry_child", "trigger_class": "E2", "expected_coping": "overcompensation",
    "coping_behaviors": ["argued"], "reaction": {"any": [{"behavior": "argued"}, {"behavior": "retaliated"}]},
    "prior": {"alpha": 1, "beta": 1, "source": "test", "rationale": "test"},
    "decision": {"delta": 0.15, "threshold": 0.9, "control_class": "E8", "require_both_halves": True, "run_in_days": 14},
    "min_opportunities": 25, "kill": {"after_n": 25, "p_below": 0.5}, "expires": "2028-01-01", "alternatives": ["x"],
}


def people(effect):
    return generate(seed=11, days=300, events_per_day=3, behavior_effects=effect)


@pytest.fixture(scope="module")
def planted():
    return people({("E2", "argued"): 0.75})


@pytest.fixture(scope="module")
def null():
    return people({})


def test_planted_effect_is_confirmed(planted):
    rep = evaluate_card(planted, CARD, placebo=40)
    assert rep["verdict"] == "confirmed_candidate", rep
    assert rep["p_gt_base_delta"] > 0.9 and rep["p_gt_control"] > 0.9
    assert rep["halves_ok"] and not rep["prior_dependent"]
    assert rep["placebo_pass_rate"] <= 0.05


def test_null_person_is_not_confirmed(null):
    rep = evaluate_card(null, CARD, placebo=0)
    assert rep["verdict"] in ("kill", "inconclusive")
    assert rep["p_gt_base_delta"] < 0.5


def test_general_reactivity_fails_specificity():
    """Реакция на всё, включая похвалу E8: общая реактивность, а не режим."""
    recs = generate(seed=5, days=300, events_per_day=3, base_behavior_p=0.5, control_behavior_p=0.5,
                    behavior_effects={("E2", "argued"): 0.6})
    rep = evaluate_card(recs, CARD, placebo=0)
    assert rep["verdict"] != "confirmed_candidate"


def test_small_sample_is_insufficient(planted):
    short = [r for r in planted if r.get("ts_local", r.get("date", "")) < "2027-02-01"]
    rep = evaluate_card(short, CARD, placebo=0)
    assert rep["verdict"] == "insufficient_data"


def test_run_in_recall_and_preregistration_are_excluded(planted):
    sel = select_events(planted, registered_at="2027-06-01", run_in_days=14)
    assert sel.excluded["recall"] and sel.excluded["run_in"] and sel.excluded["pre_registration"]
    assert all(not e.get("recall") and not e["censored"] and e["ts_local"] >= "2027-06-01" for e in sel.included)
    assert all(e["ts_local"] >= "2027-01-15" for e in sel.included)


def test_discovery_mode_is_labelled(planted):
    rep = evaluate_card(planted, CARD, placebo=0, confirmation=False)
    assert rep["verdict"].startswith("discovery:")


def test_prior_dependence_is_flagged():
    """Мало данных, эффекта нет, но очень сильный приор: «подтверждение» держится только на приоре."""
    recs = generate(seed=2, days=45, events_per_day=3)
    card = {**CARD, "min_opportunities": 1, "prior": {**CARD["prior"], "alpha": 40, "beta": 2}}
    rep = evaluate_card(recs, card, placebo=0)
    assert rep["prior_dependent"]
    assert rep["verdict"] in ("prior_dependent", "kill", "inconclusive")
    assert rep["verdict"] != "confirmed_candidate"


def test_sensitivity_priors_keep_strength():
    for name, (a, b) in sensitivity_priors(3, 7):
        if name.startswith("среднее"):
            assert a + b == pytest.approx(10)


def test_downward_disproportion_and_slopes():
    """Отстранение: на E3 онемение выше нормы, стыд ниже — непропорциональность вниз."""
    recs = generate(seed=8, days=200, events_per_day=3,
                    state_shift={("E3", "numbness"): 5, ("E3", "shame_sadness"): -5})
    sel = select_events(recs)
    tab = class_table(sel.included, {"state": "numbness", "gte": 5})
    assert tab["E3"]["down_rate"] > 0.5
    assert tab["E3"]["normative_dev"]["numbness"] > 3
    assert all(tab[c]["down_rate"] < 0.2 for c in ("E1", "E2", "E8"))
    assert tab["E2"]["slope_on_severity"]["hostility"] > 0.5  # норма растёт с силой триггера


def test_by_source_split(planted):
    tab = class_table(select_events(planted).included, CARD["reaction"])
    src = tab["E2"]["by_source"]
    assert set(src) <= {"diary", "ping"}  # sweep с recall в первичный исход не идёт
    assert sum(v["n"] for v in src.values()) == tab["E2"]["n"]
