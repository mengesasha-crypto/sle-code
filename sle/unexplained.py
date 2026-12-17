"""Слой «необъяснённые паттерны» (PROTOCOL.md §12).

Кандидат — событие с непропорциональной реакцией (вверх или вниз), которое
не объясняет ни одна карточка: либо класс не покрыт ни одной карточкой
(disproportionate_uncovered), либо карточка на этот класс есть, но её правило
реакции не сработало (hypothesis_miss).
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable

from .rules import deviations, disproportion, evaluate

LIVE_STATUSES = ("candidate", "active")


def find_candidates(events: Iterable[dict[str, Any]], cards: Iterable[dict[str, Any]],
                    created: str | None = None) -> list[dict[str, Any]]:
    live = [c for c in cards if c.get("status") in LIVE_STATUSES]
    created = created or datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    out = []
    for e in events:
        if e.get("type") != "event" or e.get("censored") or e.get("recall") or e["fact"]["class"] == "none":
            continue
        flags = disproportion(e)
        if not (flags["up"] or flags["down"]):
            continue
        covering = [c for c in live if c["trigger_class"] == e["fact"]["class"]]
        if any(evaluate(c["reaction"], e) for c in covering):
            continue
        dev = deviations(e)
        parts = [f"{s} {dev[s]:+d}" for s in flags["up"]] + [f"{s} {dev[s]:+d} (вниз)" for s in flags["down"]]
        out.append({
            "type": "unexplained",
            "id": f"U-{e['id']}",
            "person": e["person"],
            "created": created,
            "event_ids": [e["id"]],
            "reason": "hypothesis_miss" if covering else "disproportionate_uncovered",
            "description": f"{e['fact']['class']}, сила {e['fact']['severity']}: отклонение от нормы " + ", ".join(parts),
            "status": "open",
        })
    return out
