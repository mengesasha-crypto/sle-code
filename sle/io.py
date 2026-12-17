"""Чтение JSONL, таксономии и карточек гипотез."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCHEMAS = ROOT / "schemas"
TAXONOMY = ROOT / "taxonomy"

STATES = ("hostility", "shame_sadness", "anxiety", "numbness")
BEHAVIORS = ("argued", "withdrew", "gave_in", "checked", "retaliated", "numbed_out", "stated_need")
TRIGGER_CLASSES = ("E1", "E2", "E3", "E4", "E5", "E6", "E7", "E8")


def read_jsonl(path: str | Path) -> list[tuple[int, dict[str, Any]]]:
    """Вернуть [(номер строки, запись)]. Пустые строки пропускаются."""
    out = []
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            out.append((n, json.loads(line)))
    return out


def load_records(paths: Iterable[str | Path]) -> list[dict[str, Any]]:
    recs: list[dict[str, Any]] = []
    for p in paths:
        recs.extend(r for _, r in read_jsonl(p))
    return recs


def write_jsonl(path: str | Path, records: Iterable[dict[str, Any]]) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


def load_schema(name: str) -> dict[str, Any]:
    return json.loads((SCHEMAS / f"{name}.schema.json").read_text(encoding="utf-8"))


def load_yaml(name: str) -> dict[str, Any]:
    return yaml.safe_load((TAXONOMY / name).read_text(encoding="utf-8"))


def load_card(path: str | Path) -> dict[str, Any]:
    """YAML-шапка карточки hypotheses/H-XXX.md."""
    text = Path(path).read_text(encoding="utf-8")
    if not text.startswith("---"):
        raise ValueError(f"{path}: карточка должна начинаться с YAML-шапки '---'")
    try:
        _, head, _ = text.split("---", 2)
    except ValueError as exc:
        raise ValueError(f"{path}: не закрыта YAML-шапка") from exc
    card = yaml.safe_load(head)
    if not isinstance(card, dict):
        raise ValueError(f"{path}: YAML-шапка не словарь")
    return card


def parse_ts(value: str) -> datetime:
    """ISO-8601. Берём настенное время записи (локальное время человека), пояс отбрасываем."""
    return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
