"""Валидатор записей JSONL и карточек гипотез (PROTOCOL.md §§1, 5, 8, 15).

Проверяет:
  1. JSON Schema по полю `type` (event / signal / day / forecast / unexplained);
  2. запрет ярлыков: названий схем, режимов и диагнозов нет ни в ключах, ни в значениях;
  3. логику: уникальные id, ответ сигнала не раньше вопроса, прогноз раньше события,
     кодер ≠ прогнозист, проходы А и Б — разные промпты.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from jsonschema import Draft202012Validator

from .io import load_card, load_schema, load_yaml, parse_ts, read_jsonl

RECORD_TYPES = ("event", "signal", "day", "forecast", "unexplained")


@dataclass
class Issue:
    where: str
    message: str
    level: str = "error"

    def __str__(self) -> str:
        return f"{self.level.upper()} {self.where}: {self.message}"


_validators: dict[str, Draft202012Validator] = {}


def _validator(name: str) -> Draft202012Validator:
    if name not in _validators:
        _validators[name] = Draft202012Validator(load_schema(name))
    return _validators[name]


def _forbidden_pattern() -> re.Pattern[str]:
    modes = load_yaml("modes.yaml")
    terms = list(modes.get("forbidden_terms", []))
    for key, val in modes.get("modes", {}).items():
        terms.append(key)
        terms.extend(val.get("ru", "").split("/"))
    parts = []
    for t in {t.strip() for t in terms if t and t.strip()}:
        esc = re.escape(t)
        # латиница — целым словом, кириллица — как основа в начале слова
        parts.append(rf"(?<!\w){esc}(?!\w)" if t.isascii() else rf"(?<!\w){esc}")
    return re.compile("|".join(parts), re.IGNORECASE)


_FORBIDDEN: re.Pattern[str] | None = None


def forbidden_hits(obj: Any, path: str = "") -> list[str]:
    """Пути, где в ключе или строковом значении встречается ярлык."""
    global _FORBIDDEN
    if _FORBIDDEN is None:
        _FORBIDDEN = _forbidden_pattern()
    hits: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f"{path}.{k}" if path else k
            if _FORBIDDEN.search(str(k)):
                hits.append(f"ключ {p}")
            hits.extend(forbidden_hits(v, p))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            hits.extend(forbidden_hits(v, f"{path}[{i}]"))
    elif isinstance(obj, str) and _FORBIDDEN.search(obj):
        hits.append(f"значение {path}={obj!r}")
    return hits


def validate_records(items: Iterable[tuple[str, dict[str, Any]]]) -> list[Issue]:
    """items — пары (место, запись). Возвращает список проблем."""
    issues: list[Issue] = []
    seen: dict[tuple[str, str], str] = {}
    events: dict[str, dict[str, Any]] = {}
    forecasts: list[tuple[str, dict[str, Any]]] = []

    for where, rec in items:
        rtype = rec.get("type") if isinstance(rec, dict) else None
        if rtype not in RECORD_TYPES:
            issues.append(Issue(where, f"неизвестный type={rtype!r}; ожидается один из {RECORD_TYPES}"))
            continue
        for err in sorted(_validator(rtype).iter_errors(rec), key=lambda e: list(e.path)):
            loc = "/".join(str(p) for p in err.path) or "<запись>"
            issues.append(Issue(where, f"схема {rtype}: {loc}: {err.message}"))
        for hit in forbidden_hits(rec):
            issues.append(Issue(where, f"ярлык в первичных данных запрещён (PROTOCOL §1.3): {hit}"))

        rid = rec.get("id")
        if rid is not None:
            key = (rtype, rid)
            if key in seen:
                issues.append(Issue(where, f"повтор id {rid!r} (первый раз: {seen[key]})"))
            else:
                seen[key] = where

        try:
            if rtype == "signal" and rec.get("answered_at") and rec.get("prompted_at"):
                if parse_ts(rec["answered_at"]) < parse_ts(rec["prompted_at"]):
                    issues.append(Issue(where, "answered_at раньше prompted_at"))
            if rtype == "event":
                events[rid] = rec
                a = rec.get("fact", {}).get("coder")
                b = rec.get("appraisal", {}).get("coder")
                if a and b and a == b:
                    issues.append(Issue(where, "проходы А и Б закодированы одним промптом — слепота прохода А не гарантирована", "warning"))
            if rtype == "forecast":
                forecasts.append((where, rec))
        except (ValueError, TypeError) as exc:
            issues.append(Issue(where, f"не разобрать время: {exc}"))

    for where, fc in forecasts:
        ev = events.get(fc.get("event_id", ""))
        if not ev:
            continue
        try:
            if parse_ts(fc["ts_made"]) >= parse_ts(ev["ts_local"]):
                issues.append(Issue(where, f"прогноз сделан не раньше события {ev['id']} — задним числом прогнозы не пишутся"))
        except (ValueError, TypeError, KeyError) as exc:
            issues.append(Issue(where, f"не разобрать время: {exc}"))
        coders = [ev.get("fact", {}).get("coder"), ev.get("appraisal", {}).get("coder")]
        if fc.get("forecaster") in coders:
            issues.append(Issue(where, "прогнозист совпадает с кодером (PROTOCOL v0.2, слепое кодирование)"))
    return issues


def validate_files(paths: Iterable[str | Path]) -> list[Issue]:
    items: list[tuple[str, dict[str, Any]]] = []
    issues: list[Issue] = []
    for p in paths:
        try:
            for n, rec in read_jsonl(p):
                items.append((f"{p}:{n}", rec))
        except ValueError as exc:
            issues.append(Issue(str(p), f"не JSONL: {exc}"))
    return issues + validate_records(items)


def validate_card(path: str | Path) -> list[Issue]:
    where = str(path)
    try:
        card = load_card(path)
    except (ValueError, OSError) as exc:
        return [Issue(where, str(exc))]
    issues = [
        Issue(where, f"схема карточки: {'/'.join(map(str, e.path)) or '<шапка>'}: {e.message}")
        for e in _validator("hypothesis").iter_errors(card)
    ]
    if issues:
        return issues
    control = card["decision"].get("control_class", "E8")
    if card["trigger_class"] == control:
        issues.append(Issue(where, "trigger_class совпадает с контрольным классом"))
    if Path(path).stem != card["id"]:
        issues.append(Issue(where, f"имя файла должно совпадать с id ({card['id']}.md)"))
    if card["prior"]["source"].strip().lower() in {"todo", "-", "нет"}:
        issues.append(Issue(where, "у приора нет источника (PROTOCOL §8)"))
    return issues
