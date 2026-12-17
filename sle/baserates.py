"""Базовые частоты P(реакция | класс) с бейзлайнами (PROTOCOL.md §§7, 9).

Для каждого класса E1–E8:
  * таблица возможностей × исходов (сработало / нет / цензурировано) с разбивкой по source;
  * бета-биномиальный постериор и 95% интервал;
  * нормативное отклонение состояний (state − fact.normative) и доля
    непропорциональных реакций вверх и вниз;
  * наклон состояния по слепой силе триггера (личный бейзлайн, как у Berenson 2011).

Для карточки гипотезы — решающее правило: P(p_k > p_base + δ) и P(p_k > p_контроль),
обе половины окна, чувствительность к приору, placebo-перестановки.
"""
from __future__ import annotations

import random
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Iterable

from .io import STATES, TRIGGER_CLASSES, parse_ts
from .rules import deviations, disproportion, evaluate

DRAWS = 20000


# ---------------------------------------------------------------- отбор данных

@dataclass
class Selection:
    included: list[dict[str, Any]] = field(default_factory=list)
    excluded: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))


def select_events(
    records: Iterable[dict[str, Any]],
    person: str | None = None,
    registered_at: str | None = None,
    run_in_days: int = 14,
    taxonomy_version: str | None = None,
) -> Selection:
    """Разложить события на вошедшие в анализ и исключённые по причинам.

    Исключаются: класс none, recall (sweep), цензурированные (считаются отдельно),
    первые run_in_days от первой записи человека, всё до registered_at,
    другая taxonomy_version.
    """
    records = [r for r in records if person is None or r.get("person") == person]
    stamps = [parse_ts(r.get("ts_local") or r.get("prompted_at")) for r in records
              if r.get("type") in ("event", "signal") and (r.get("ts_local") or r.get("prompted_at"))]
    run_in_end = (min(stamps) + timedelta(days=run_in_days)) if stamps else None
    reg = parse_ts(registered_at) if registered_at else None

    sel = Selection()
    for r in records:
        if r.get("type") != "event" or r["fact"]["class"] == "none":
            continue
        ts = parse_ts(r["ts_local"])
        if taxonomy_version and r.get("taxonomy_version") != taxonomy_version:
            sel.excluded["taxonomy_version"].append(r)
        elif r.get("recall"):
            sel.excluded["recall"].append(r)
        elif run_in_end and ts < run_in_end:
            sel.excluded["run_in"].append(r)
        elif reg and ts < reg:
            sel.excluded["pre_registration"].append(r)
        elif r.get("censored"):
            sel.excluded["censored"].append(r)
        else:
            sel.included.append(r)
    sel.included.sort(key=lambda r: r["ts_local"])
    return sel


# ---------------------------------------------------------------- статистика

def beta_draws(k: int, n: int, a: float, b: float, rng: random.Random, draws: int) -> list[float]:
    return [rng.betavariate(k + a, n - k + b) for _ in range(draws)]


def quantile(xs: list[float], q: float) -> float:
    s = sorted(xs)
    return s[min(len(s) - 1, max(0, int(q * (len(s) - 1))))]


def ols_slope(x: list[float], y: list[float]) -> float | None:
    if len(x) < 3:
        return None
    mx, my = sum(x) / len(x), sum(y) / len(y)
    sxx = sum((a - mx) ** 2 for a in x)
    if sxx == 0:
        return None
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / sxx


def class_table(events: list[dict[str, Any]], rule: dict[str, Any] | None,
                censored: list[dict[str, Any]] = (), seed: int = 0) -> dict[str, Any]:
    """Сводка по каждому классу. rule=None — только состояния и отклонения."""
    rng = random.Random(seed)
    by_class: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in events:
        by_class[e["fact"]["class"]].append(e)
    cens = defaultdict(int)
    for e in censored:
        cens[e["fact"]["class"]] += 1

    out: dict[str, Any] = {}
    for cls in TRIGGER_CLASSES:
        evs = by_class.get(cls, [])
        row: dict[str, Any] = {"n": len(evs), "censored": cens.get(cls, 0)}
        if rule is not None:
            ys = [bool(evaluate(rule, e)) for e in evs]
            k = sum(ys)
            row["k"] = k
            row["rate"] = k / len(evs) if evs else None
            draws = beta_draws(k, len(evs), 1, 1, rng, 4000)
            row["post_mean"] = (k + 1) / (len(evs) + 2)
            row["cri95"] = (quantile(draws, 0.025), quantile(draws, 0.975))
            src: dict[str, dict[str, int]] = defaultdict(lambda: {"n": 0, "k": 0})
            for e, y in zip(evs, ys):
                src[e["source"]]["n"] += 1
                src[e["source"]]["k"] += int(y)
            row["by_source"] = dict(src)
        if evs:
            devs = [deviations(e) for e in evs]
            row["normative_dev"] = {s: sum(d[s] for d in devs) / len(devs) for s in STATES}
            flags = [disproportion(e) for e in evs]
            row["up_rate"] = sum(bool(f["up"]) for f in flags) / len(evs)
            row["down_rate"] = sum(bool(f["down"]) for f in flags) / len(evs)
            sev = [e["fact"]["severity"] for e in evs]
            row["slope_on_severity"] = {s: ols_slope(sev, [e["state"][s] for e in evs]) for s in STATES}
            durs = [e["duration_min"] for e in evs if e.get("duration_min") is not None]
            row["duration_median"] = sorted(durs)[len(durs) // 2] if durs else None
            row["acted_rate"] = sum(any(v for k_, v in e["behavior"].items() if k_ != "stated_need") for e in evs) / len(evs)
        out[cls] = row
    return out


# ---------------------------------------------------------------- решающее правило

def _split(events: list[dict[str, Any]], card: dict[str, Any]) -> tuple[list[bool], list[bool], list[bool]]:
    cls = card["trigger_class"]
    ctrl = card["decision"].get("control_class", "E8")
    test = [e for e in events if e["fact"]["class"] == cls]
    base = [e for e in events if e["fact"]["class"] not in (cls, ctrl)]
    if card["decision"].get("match_severity"):
        sev = {e["fact"]["severity"] for e in test}
        base = [e for e in base if e["fact"]["severity"] in sev]
    control = [e for e in events if e["fact"]["class"] == ctrl]
    rule = card["reaction"]
    return ([bool(evaluate(rule, e)) for e in test],
            [bool(evaluate(rule, e)) for e in base],
            [bool(evaluate(rule, e)) for e in control])


def decide(test: list[bool], base: list[bool], control: list[bool], prior: tuple[float, float],
           delta: float, rng: random.Random, draws: int = DRAWS) -> dict[str, float]:
    a, b = prior
    pk = beta_draws(sum(test), len(test), a, b, rng, draws)
    pb = beta_draws(sum(base), len(base), 1, 1, rng, draws)
    pc = beta_draws(sum(control), len(control), 1, 1, rng, draws)
    return {
        "p_gt_base_delta": sum(x > y + delta for x, y in zip(pk, pb)) / draws,
        "p_gt_control": sum(x > y for x, y in zip(pk, pc)) / draws,
        "mean_diff_base": sum(x - y for x, y in zip(pk, pb)) / draws,
    }


def sensitivity_priors(alpha: float, beta: float) -> list[tuple[str, tuple[float, float]]]:
    strength = alpha + beta
    mean = alpha / strength
    out = [("карточка", (alpha, beta)), ("плоский Beta(1,1)", (1.0, 1.0)), ("Джеффрис Beta(.5,.5)", (0.5, 0.5))]
    for shift in (-0.15, 0.15):
        m = min(0.98, max(0.02, mean + shift))
        out.append((f"среднее {shift:+.2f}", (m * strength, (1 - m) * strength)))
    return out


def evaluate_card(records: Iterable[dict[str, Any]], card: dict[str, Any], person: str | None = None,
                  seed: int = 0, placebo: int = 100, confirmation: bool = True) -> dict[str, Any]:
    """Применить решающее правило карточки к данным.

    confirmation=True — только данные после registered_at (полоса confirmation/);
    False — разведка (discovery/), выводов не делается.
    """
    dec = card["decision"]
    sel = select_events(records, person=person,
                        registered_at=card["registered_at"] if confirmation else None,
                        run_in_days=dec.get("run_in_days", 14),
                        taxonomy_version=card.get("taxonomy_version"))
    events = sel.included
    rng = random.Random(seed)
    test, base, control = _split(events, card)
    delta, thr = dec["delta"], dec["threshold"]
    prior = (card["prior"]["alpha"], card["prior"]["beta"])

    main = decide(test, base, control, prior, delta, rng)
    passes = main["p_gt_base_delta"] > thr and main["p_gt_control"] > thr

    halves: list[dict[str, Any]] = []
    if dec.get("require_both_halves", True) and events:
        mid = len(events) // 2
        for part in (events[:mid], events[mid:]):
            t, b_, c = _split(part, card)
            r = decide(t, b_, c, prior, delta, rng, draws=4000)
            halves.append({"n_test": len(t), "mean_diff_base": r["mean_diff_base"], "ok": len(t) > 0 and r["mean_diff_base"] > 0})
    halves_ok = all(h["ok"] for h in halves) if halves else not dec.get("require_both_halves", True)

    sens = []
    for name, pr in sensitivity_priors(*prior):
        r = decide(test, base, control, pr, delta, rng, draws=8000)
        sens.append({"prior": name, "alpha": round(pr[0], 3), "beta": round(pr[1], 3), **r,
                     "pass": r["p_gt_base_delta"] > thr and r["p_gt_control"] > thr})
    prior_dependent = len({s["pass"] for s in sens}) > 1

    placebo_rate = None
    if placebo and test:
        labels = [e["fact"]["class"] for e in events]
        prng = random.Random(seed + 1)
        hits = 0
        for _ in range(placebo):
            prng.shuffle(labels)
            shuffled = [{**e, "fact": {**e["fact"], "class": lab}} for e, lab in zip(events, labels)]
            r = decide(*_split(shuffled, card), prior, delta, prng, draws=2000)
            hits += r["p_gt_base_delta"] > thr and r["p_gt_control"] > thr
        placebo_rate = hits / placebo

    n = len(test)
    kill = card["kill"]
    if n >= kill["after_n"] and main["p_gt_base_delta"] < kill["p_below"]:
        verdict = "kill"
    elif n < card["min_opportunities"]:
        verdict = "insufficient_data"
    elif passes and halves_ok and not prior_dependent:
        verdict = "confirmed_candidate"
    elif passes and prior_dependent:
        verdict = "prior_dependent"
    else:
        verdict = "inconclusive"

    return {
        "hypothesis": card["id"],
        "mode": "confirmation" if confirmation else "discovery",
        "trigger_class": card["trigger_class"],
        "n_test": n, "k_test": sum(test),
        "n_base": len(base), "k_base": sum(base),
        "n_control": len(control), "k_control": sum(control),
        "excluded": {k: len(v) for k, v in sel.excluded.items()},
        **main,
        "passes_threshold": passes,
        "halves": halves, "halves_ok": halves_ok,
        "sensitivity": sens, "prior_dependent": prior_dependent,
        "placebo_pass_rate": placebo_rate,
        "verdict": verdict if confirmation else f"discovery:{verdict}",
        "classes": class_table(events, card["reaction"], sel.excluded.get("censored", []), seed),
    }


# ---------------------------------------------------------------- текстовый отчёт

def format_report(rep: dict[str, Any]) -> str:
    L = [f"Гипотеза {rep['hypothesis']} ({rep['mode']}), класс {rep['trigger_class']}",
         f"  тест {rep['k_test']}/{rep['n_test']}, база {rep['k_base']}/{rep['n_base']}, контроль {rep['k_control']}/{rep['n_control']}",
         f"  исключено: {rep['excluded'] or 'ничего'}",
         f"  P(p_k > p_base + δ) = {rep['p_gt_base_delta']:.3f}; P(p_k > p_контроль) = {rep['p_gt_control']:.3f}",
         f"  половины окна: {'ok' if rep['halves_ok'] else 'нет'} {[round(h['mean_diff_base'], 3) for h in rep['halves']]}",
         f"  зависит от приора: {'да' if rep['prior_dependent'] else 'нет'}",
         f"  placebo: доля перестановок, прошедших правило = {rep['placebo_pass_rate']}",
         f"  ВЕРДИКТ: {rep['verdict']}", "", "  Чувствительность к приору:"]
    for s in rep["sensitivity"]:
        L.append(f"    {s['prior']:<22} Beta({s['alpha']},{s['beta']})  base+δ {s['p_gt_base_delta']:.3f}  контроль {s['p_gt_control']:.3f}  {'pass' if s['pass'] else '-'}")
    L += ["", format_classes(rep["classes"])]
    return "\n".join(L)


def format_classes(classes: dict[str, Any]) -> str:
    L = ["  класс   n  ценз   k   доля   95% ДИ         вверх  вниз  действие  откл.враждебн  наклон враждебн/сила"]
    for cls, r in classes.items():
        if not r["n"] and not r["censored"]:
            continue
        ci = f"[{r['cri95'][0]:.2f}; {r['cri95'][1]:.2f}]" if "cri95" in r else ""
        rate = f"{r['rate']:.2f}" if r.get("rate") is not None else "  - "
        nd = r.get("normative_dev", {}).get("hostility")
        sl = (r.get("slope_on_severity") or {}).get("hostility")
        L.append(f"  {cls:<5} {r['n']:>3} {r['censored']:>4} {r.get('k', '-'):>3}  {rate:>5}  {ci:<14} "
                 f"{r.get('up_rate', 0):>5.2f} {r.get('down_rate', 0):>5.2f} {r.get('acted_rate', 0):>8.2f}  "
                 f"{'' if nd is None else f'{nd:+.2f}':>13}  {'' if sl is None else f'{sl:+.2f}':>8}")
    return "\n".join(L)
