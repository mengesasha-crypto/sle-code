import copy
from pathlib import Path

import pytest

from sle.synth import generate
from sle.validate import forbidden_hits, validate_card, validate_records

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def records():
    return generate(seed=3, days=30)


def first(records, rtype, **cond):
    for r in records:
        if r["type"] == rtype and all(r.get(k) == v for k, v in cond.items()):
            return copy.deepcopy(r)
    raise LookupError


def run(*recs):
    return [i for i in validate_records((f"r{n}", r) for n, r in enumerate(recs)) if i.level == "error"]


def test_synthetic_data_is_valid(records):
    assert run(*records) == []


def test_example_file_is_valid():
    from sle.validate import validate_files
    assert [i for i in validate_files([ROOT / "examples" / "synthetic.jsonl"]) if i.level == "error"] == []


@pytest.mark.parametrize("card", sorted((ROOT / "hypotheses").glob("H-*.md")), ids=lambda p: p.stem)
def test_cards_are_valid(card):
    assert validate_card(card) == []


def test_mode_label_as_key_is_rejected(records):
    ev = first(records, "event", censored=False)
    ev["state"]["angry_child"] = 4
    errs = run(ev)
    assert any("ярлык" in e.message for e in errs)
    assert any("схема event" in e.message for e in errs)


@pytest.mark.parametrize("value", ["Сердитый ребёнок проснулся", "похоже на ПРЛ", "schema of abandonment", "режимы"])
def test_labels_in_values_are_rejected(records, value):
    ev = first(records, "event", censored=False)
    ev["text_ref"] = value
    assert any("ярлык" in e.message for e in run(ev))


def test_model_name_is_not_a_label():
    assert forbidden_hits({"coder": {"model": "claude-model-x", "prompt_version": "pass_a-v1"}}) == []


def test_censored_event_must_not_have_reaction(records):
    ev = first(records, "event", censored=False)
    ev["censored"] = True
    assert run(ev)


def test_observed_event_needs_all_layers(records):
    ev = first(records, "event", censored=False)
    del ev["behavior"]
    assert run(ev)


def test_recall_only_from_sweep(records):
    ev = first(records, "event", censored=False)
    ev["recall"], ev["source"] = True, "diary"
    assert run(ev)


def test_out_of_range_state(records):
    ev = first(records, "event", censored=False)
    ev["state"]["hostility"] = 11
    assert run(ev)


def test_no_coping_field(records):
    ev = first(records, "event", censored=False)
    ev["coping"] = "surrender"
    assert run(ev)


def test_duplicate_ids(records):
    ev = first(records, "event")
    assert any("повтор id" in e.message for e in run(ev, copy.deepcopy(ev)))


def test_signal_answer_before_prompt(records):
    s = first(records, "signal", status="answered")
    s["answered_at"] = "2000-01-01T00:00:00"
    assert any("answered_at" in e.message for e in run(s))


def test_skipped_signal_has_no_items(records):
    s = first(records, "signal", status="answered")
    s["status"] = "skipped"
    assert run(s)


def test_forecast_after_event_rejected(records):
    ev = first(records, "event", censored=False)
    fc = {"type": "forecast", "id": "f1", "person": "p01", "ts_made": ev["ts_local"], "event_class": ev["fact"]["class"],
          "event_id": ev["id"], "hypothesis": "H-001", "p": 0.4, "forecaster": {"model": "f", "prompt_version": "f1"}}
    assert any("задним числом" in e.message for e in run(ev, fc))
    fc["ts_made"] = "2000-01-01T00:00:00"
    fc["forecaster"] = ev["fact"]["coder"]
    assert any("прогнозист" in e.message for e in run(ev, fc))


def test_same_coder_for_both_passes_warns(records):
    ev = first(records, "event", censored=False)
    ev["appraisal"]["coder"] = ev["fact"]["coder"]
    issues = list(validate_records([("x", ev)]))
    assert any(i.level == "warning" for i in issues) and not [i for i in issues if i.level == "error"]


def test_unknown_type():
    assert run({"type": "diary_note", "id": "x"})


def test_card_without_coping_rejected(tmp_path):
    text = (ROOT / "hypotheses" / "H-001.md").read_text(encoding="utf-8")
    bad = tmp_path / "H-001.md"
    bad.write_text(text.replace("expected_coping: overcompensation\n", ""), encoding="utf-8")
    assert any("expected_coping" in i.message for i in validate_card(bad))


def test_card_prior_needs_source(tmp_path):
    text = (ROOT / "hypotheses" / "H-002.md").read_text(encoding="utf-8")
    bad = tmp_path / "H-002.md"
    start = text.index("  source:")
    end = text.index("\n", start)
    bad.write_text(text[:start] + '  source: "-"' + text[end:], encoding="utf-8")
    assert validate_card(bad)
