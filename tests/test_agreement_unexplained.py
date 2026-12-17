import copy

import pytest

from sle.agreement import cohen_kappa, compare, gwet_ac1
from sle.rules import disproportion, evaluate
from sle.synth import generate
from sle.unexplained import find_candidates
from sle.validate import validate_records


def test_kappa_known_values():
    a = [1, 1, 0, 0, 1, 0, 1, 0, 1, 1]
    assert cohen_kappa(a, a) == 1
    b = [1, 0, 0, 0, 1, 0, 1, 1, 1, 1]
    # po=.8, pe=.6*.6+.4*.4=.52 → κ=(.8-.52)/.48
    assert cohen_kappa(a, b) == pytest.approx(0.28 / 0.48)


def test_ac1_known_value_and_rare_category():
    a = [1, 1, 0, 0, 1, 0, 1, 0, 1, 1]
    b = [1, 0, 0, 0, 1, 0, 1, 1, 1, 1]
    # π1=.6 → pe=2*.6*.4/1=.48 → AC1=(.8-.48)/.52
    assert gwet_ac1(a, b) == pytest.approx(0.32 / 0.52)
    # редкая категория: κ проседает, AC1 нет (Wongpakaran 2013)
    x = [0] * 18 + [1, 0]
    y = [0] * 18 + [0, 1]
    assert cohen_kappa(x, y) < 0 < 0.8 < gwet_ac1(x, y)


def test_compare_flags_disagreement():
    recs = [r for r in generate(seed=1, days=40) if r["type"] == "event"]
    second = copy.deepcopy(recs)
    assert compare(recs, second, "fact.class")["flagged"] == []
    for r in second[::2]:
        r["fact"]["class"] = "E8"
    rep = compare(recs, second, "fact.class")
    assert rep["flagged"]


def test_compare_behavior_field_by_class():
    recs = [r for r in generate(seed=1, days=40) if r["type"] == "event" and not r["censored"]]
    rep = compare(recs, copy.deepcopy(recs), "behavior.argued")
    assert rep["overall"]["n"] == len(recs) and not rep["flagged"]


def event(cls, state, normative, **beh):
    b = {k: False for k in ("argued", "withdrew", "gave_in", "checked", "retaliated", "numbed_out", "stated_need")}
    b.update(beh)
    return {"type": "event", "id": f"e-{cls}-{sum(state)}", "person": "p01", "ts_local": "2027-03-01T10:00:00",
            "source": "diary", "taxonomy_version": "2027-01-w01", "censored": False,
            "fact": {"class": cls, "severity": 3, "normative": dict(zip(("hostility", "shame_sadness", "anxiety", "numbness"), normative)),
                     "coder": {"model": "a", "prompt_version": "a1"}},
            "appraisal": {"rejected": 0, "criticized": 0, "controlled": 0, "coder": {"model": "b", "prompt_version": "b1"}},
            "behavior": b, "state": dict(zip(("hostility", "shame_sadness", "anxiety", "numbness"), state))}


def test_rules_and_disproportion():
    up = event("E2", (9, 2, 3, 0), (4, 2, 3, 0), argued=True)
    assert evaluate({"behavior": "argued"}, up)
    assert evaluate({"normative_deviation": "hostility", "gte": 3}, up)
    assert not evaluate({"all": [{"behavior": "argued"}, {"state": "numbness", "gte": 5}]}, up)
    assert disproportion(up) == {"up": ["hostility"], "down": []}
    down = event("E3", (0, 1, 1, 7), (3, 6, 4, 0))
    assert disproportion(down)["down"] == ["shame_sadness", "numbness"]
    assert evaluate({"behavior": "argued"}, {**up, "censored": True}) is None


def test_unexplained_candidates():
    covered = event("E2", (9, 2, 3, 0), (4, 2, 3, 0), argued=True)
    miss = event("E2", (9, 1, 3, 0), (4, 2, 3, 0))
    uncovered = event("E7", (0, 9, 1, 0), (1, 4, 1, 0))
    proportionate = event("E5", (2, 4, 3, 0), (2, 4, 3, 0))
    card = {"status": "candidate", "trigger_class": "E2", "reaction": {"behavior": "argued"}}
    found = find_candidates([covered, miss, uncovered, proportionate], [card], created="2027-03-02T00:00:00")
    assert {u["reason"] for u in found} == {"hypothesis_miss", "disproportionate_uncovered"}
    assert len(found) == 2
    assert [i for i in validate_records((u["id"], u) for u in found) if i.level == "error"] == []
