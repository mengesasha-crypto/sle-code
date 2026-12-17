"""Согласие сенсора со слепым вторым проходом (PROTOCOL.md §11).

Cohen κ и Gwet AC1 вместе: при редких категориях κ занижает согласие
(Wongpakaran 2013). Порог 0.6 для обоих; ниже — флаг, метрики ниже по
конвейеру не интерпретируются.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Hashable, Sequence

THRESHOLD = 0.6


def cohen_kappa(a: Sequence[Hashable], b: Sequence[Hashable]) -> float | None:
    n = len(a)
    if n == 0 or n != len(b):
        return None
    po = sum(x == y for x, y in zip(a, b)) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    if pe == 1:
        return 1.0 if po == 1 else None
    return (po - pe) / (1 - pe)


def gwet_ac1(a: Sequence[Hashable], b: Sequence[Hashable], categories: Sequence[Hashable] | None = None) -> float | None:
    n = len(a)
    if n == 0 or n != len(b):
        return None
    cats = list(categories) if categories else sorted(set(a) | set(b), key=str)
    q = len(cats)
    po = sum(x == y for x, y in zip(a, b)) / n
    if q < 2:
        return 1.0 if po == 1 else None
    ca, cb = Counter(a), Counter(b)
    pi = {k: (ca[k] + cb[k]) / (2 * n) for k in cats}
    pe = sum(p * (1 - p) for p in pi.values()) / (q - 1)
    return (po - pe) / (1 - pe)


def get_path(rec: dict[str, Any], path: str) -> Any:
    cur: Any = rec
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def compare(first: list[dict[str, Any]], second: list[dict[str, Any]], field: str,
            threshold: float = THRESHOLD) -> dict[str, Any]:
    """Сравнить два прохода по полю field для событий с общими id.

    Для fact.class — по каждому классу «этот класс / не этот»; для остальных
    полей — разбивка по классу из первого прохода.
    """
    a = {r["id"]: r for r in first if r.get("type") == "event"}
    b = {r["id"]: r for r in second if r.get("type") == "event"}
    ids = sorted(i for i in a.keys() & b.keys()
                 if get_path(a[i], field) is not None and get_path(b[i], field) is not None)
    va = [get_path(a[i], field) for i in ids]
    vb = [get_path(b[i], field) for i in ids]
    overall = {"n": len(ids), "kappa": cohen_kappa(va, vb), "ac1": gwet_ac1(va, vb)}

    per_class: dict[str, dict[str, Any]] = {}
    if field == "fact.class":
        for cls in sorted(set(va) | set(vb)):
            xa = [v == cls for v in va]
            xb = [v == cls for v in vb]
            per_class[cls] = {"n": len(ids), "kappa": cohen_kappa(xa, xb), "ac1": gwet_ac1(xa, xb, [True, False])}
    else:
        groups: dict[str, list[int]] = {}
        for idx, i in enumerate(ids):
            groups.setdefault(a[i]["fact"]["class"], []).append(idx)
        for cls, idxs in sorted(groups.items()):
            xa = [va[j] for j in idxs]
            xb = [vb[j] for j in idxs]
            per_class[cls] = {"n": len(idxs), "kappa": cohen_kappa(xa, xb), "ac1": gwet_ac1(xa, xb)}

    def bad(m: dict[str, Any]) -> bool:
        return any(m[k] is not None and m[k] < threshold for k in ("kappa", "ac1"))

    flagged = [c for c, m in per_class.items() if bad(m)] + (["<всего>"] if bad(overall) else [])
    return {"field": field, "overall": overall, "per_class": per_class, "flagged": flagged, "threshold": threshold}


def format_agreement(rep: dict[str, Any]) -> str:
    def f(x: float | None) -> str:
        return "  -  " if x is None else f"{x:5.2f}"
    o = rep["overall"]
    L = [f"Поле {rep['field']}: n={o['n']}  κ={f(o['kappa'])}  AC1={f(o['ac1'])}  (порог {rep['threshold']})"]
    for cls, m in rep["per_class"].items():
        L.append(f"  {cls:<5} n={m['n']:>3}  κ={f(m['kappa'])}  AC1={f(m['ac1'])}")
    L.append("ФЛАГ: ниже порога — " + ", ".join(rep["flagged"]) if rep["flagged"] else "Все значения не ниже порога.")
    return "\n".join(L)
