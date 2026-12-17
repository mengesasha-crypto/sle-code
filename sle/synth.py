"""Синтетический человек для тестов и демонстрации. Никаких реальных данных.

Генерирует сигналы, события и ковариаты дня с заранее заданными эффектами,
чтобы проверить, что скрипты находят то, что в данные положили, и не
находят того, чего не клали.
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Any

from .io import BEHAVIORS, STATES, TRIGGER_CLASSES

TAXONOMY_VERSION = "2027-01-w01"
CODER_A = {"model": "synthetic-a", "prompt_version": "pass_a-v0"}
CODER_B = {"model": "synthetic-b", "prompt_version": "pass_b-v0"}

# Нормативные состояния типичного взрослого для силы 4 (линейно масштабируются).
NORM_AT_MAX = {
    "E1": {"hostility": 2, "shame_sadness": 3, "anxiety": 5, "numbness": 0},
    "E2": {"hostility": 5, "shame_sadness": 2, "anxiety": 3, "numbness": 0},
    "E3": {"hostility": 3, "shame_sadness": 6, "anxiety": 4, "numbness": 0},
    "E4": {"hostility": 3, "shame_sadness": 5, "anxiety": 2, "numbness": 0},
    "E5": {"hostility": 2, "shame_sadness": 6, "anxiety": 3, "numbness": 0},
    "E6": {"hostility": 5, "shame_sadness": 1, "anxiety": 3, "numbness": 0},
    "E7": {"hostility": 1, "shame_sadness": 5, "anxiety": 2, "numbness": 1},
    "E8": {"hostility": 0, "shame_sadness": 0, "anxiety": 1, "numbness": 0},
}


def _clip(x: float, lo: int = 0, hi: int = 10) -> int:
    return int(max(lo, min(hi, round(x))))


def generate(
    seed: int = 0,
    days: int = 84,
    start: str = "2027-01-01",
    person: str = "p01",
    events_per_day: float = 2.0,
    signals_per_day: int = 4,
    base_behavior_p: float = 0.15,
    control_behavior_p: float = 0.05,
    behavior_effects: dict[tuple[str, str], float] | None = None,
    state_shift: dict[tuple[str, str], float] | None = None,
    p_censored: float = 0.05,
    p_sweep: float = 0.08,
    p_skip_signal: float = 0.2,
) -> list[dict[str, Any]]:
    """behavior_effects[(класс, флаг)] = вероятность флага в этом классе;
    state_shift[(класс, состояние)] = сдвиг наблюдаемого состояния от нормы."""
    rng = random.Random(seed)
    behavior_effects = behavior_effects or {}
    state_shift = state_shift or {}
    t0 = datetime.fromisoformat(start)
    recs: list[dict[str, Any]] = []
    ev_n = sig_n = 0

    for d in range(days):
        day = t0 + timedelta(days=d)
        recs.append({"type": "day", "id": f"d{d:04d}", "person": person, "date": day.strftime("%Y-%m-%d"),
                     "sleep_h": round(rng.uniform(5, 9), 1), "stress": rng.randint(0, 10),
                     "alcohol": rng.random() < 0.1, "ill": rng.random() < 0.03})

        for _ in range(signals_per_day):
            sig_n += 1
            prompted = day + timedelta(hours=rng.uniform(9, 22))
            rec: dict[str, Any] = {"type": "signal", "id": f"s{sig_n:05d}", "person": person,
                                   "ts_local": prompted.isoformat(timespec="seconds"),
                                   "prompted_at": prompted.isoformat(timespec="seconds"),
                                   "taxonomy_version": TAXONOMY_VERSION, "modes_version": "2027-01-v1"}
            if rng.random() < p_skip_signal:
                rec["status"] = rng.choice(["skipped", "missed"])
            else:
                rec["status"] = "answered"
                rec["answered_at"] = (prompted + timedelta(minutes=rng.uniform(0, 15))).isoformat(timespec="seconds")
                rec["items"] = {f"s{i}": rng.randint(0, 3) for i in range(1, 6)} | {"s6": rng.randint(1, 5)}
                rec["events_since_last"] = rng.sample(list(TRIGGER_CLASSES), k=rng.choice([0, 0, 1, 1, 2])) or ["none"]
            recs.append(rec)

        n_events = sum(rng.random() < events_per_day / 4 for _ in range(4))
        for _ in range(n_events):
            ev_n += 1
            cls = rng.choice(TRIGGER_CLASSES)
            sev = rng.randint(0, 4)
            ts = day + timedelta(hours=rng.uniform(8, 23))
            normative = {s: _clip(NORM_AT_MAX[cls][s] * sev / 4) for s in STATES}
            sweep = rng.random() < p_sweep
            rec = {"type": "event", "id": f"e{ev_n:05d}", "person": person,
                   "ts_local": ts.isoformat(timespec="seconds"),
                   "source": "sweep" if sweep else rng.choice(["diary", "diary", "ping"]),
                   "taxonomy_version": TAXONOMY_VERSION,
                   "recall": sweep, "censored": rng.random() < p_censored,
                   "text_ref": f"local:{ev_n:05d}",
                   "fact": {"class": cls, "severity": sev, "normative": normative, "coder": CODER_A}}
            if not rec["censored"]:
                p_default = control_behavior_p if cls == "E8" else base_behavior_p
                rec["appraisal"] = {"rejected": rng.randint(0, 5), "criticized": rng.randint(0, 5),
                                    "controlled": rng.randint(0, 5), "coder": CODER_B}
                rec["behavior"] = {b: rng.random() < behavior_effects.get((cls, b), p_default) for b in BEHAVIORS}
                rec["state"] = {s: _clip(normative[s] + state_shift.get((cls, s), 0) + rng.gauss(0, 1)) for s in STATES}
                rec["duration_min"] = int(rng.expovariate(1 / 30))
                rec["window_h"] = 6
            recs.append(rec)
    return recs
