"""Мини-язык правил реакции из карточки гипотезы (PROTOCOL.md §8).

Условие — словарь с одним из ключей:
  behavior: <флаг>                          флаг поведения истинен
  state: <состояние>, gte/lte: x            состояние 0–10
  normative_deviation: <состояние>, gte/lte  state − fact.normative
  duration_min: true, gte/lte: x            длительность в минутах
  any: [условия] / all: [условия]
"""
from __future__ import annotations

from typing import Any

from .io import STATES

# Пороги непропорциональности по умолчанию (заготовки, PROTOCOL.md §7).
UP_K = 3      # наблюдаемое выше нормы на ≥ 3 по шкале 0–10
DOWN_K = 3    # ниже нормы на ≥ 3 там, где норма ≥ DOWN_MIN_NORM
DOWN_MIN_NORM = 5


def _cmp(value: float | None, cond: dict[str, Any]) -> bool:
    if value is None:
        return False
    if "gte" in cond and not value >= cond["gte"]:
        return False
    if "lte" in cond and not value <= cond["lte"]:
        return False
    return "gte" in cond or "lte" in cond


def evaluate(cond: dict[str, Any], event: dict[str, Any]) -> bool | None:
    """True/False для наблюдаемого события, None для цензурированного."""
    if event.get("censored"):
        return None
    if "any" in cond:
        return any(evaluate(c, event) for c in cond["any"])
    if "all" in cond:
        return all(evaluate(c, event) for c in cond["all"])
    if "behavior" in cond:
        return bool(event["behavior"][cond["behavior"]])
    if "state" in cond:
        return _cmp(event["state"][cond["state"]], cond)
    if "normative_deviation" in cond:
        s = cond["normative_deviation"]
        return _cmp(event["state"][s] - event["fact"]["normative"][s], cond)
    if "duration_min" in cond:
        return _cmp(event.get("duration_min"), cond)
    raise ValueError(f"неизвестное условие: {cond}")


def deviations(event: dict[str, Any]) -> dict[str, int]:
    """Нормативное отклонение по каждому состоянию: state − normative."""
    return {s: event["state"][s] - event["fact"]["normative"][s] for s in STATES}


def disproportion(event: dict[str, Any]) -> dict[str, list[str]]:
    """Непропорциональность в обе стороны.

    up   — состояние выше нормы на ≥ UP_K (для онемения тоже: это отстранение);
    down — враждебность, стыд/грусть или тревога ниже нормы на ≥ DOWN_K там,
           где типичный взрослый почувствовал бы ≥ DOWN_MIN_NORM («всё равно»,
           где больно); плюс онемение выше нормы на ≥ UP_K.
    """
    if event.get("censored"):
        return {"up": [], "down": []}
    dev = deviations(event)
    norm = event["fact"]["normative"]
    up = [s for s in STATES if s != "numbness" and dev[s] >= UP_K]
    down = [s for s in STATES if s != "numbness" and norm[s] >= DOWN_MIN_NORM and dev[s] <= -DOWN_K]
    if dev["numbness"] >= UP_K:
        down.append("numbness")
    return {"up": up, "down": down}
