"""Командная строка: python -m sle <команда>.

  validate    FILE.jsonl ... [--cards hypotheses/]   проверить записи и карточки
  baserates   --data FILE.jsonl ... [--card H.md] [--discovery] [--json]
  agreement   FIRST.jsonl SECOND.jsonl --field fact.class
  unexplained --data FILE.jsonl ... --cards hypotheses/ [--out U.jsonl]
  synth       --out FILE.jsonl [--seed N] [--effect E2:argued=0.6]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .agreement import compare, format_agreement
from .baserates import class_table, evaluate_card, format_classes, format_report, select_events
from .io import load_card, load_records, write_jsonl
from .synth import generate
from .unexplained import find_candidates
from .validate import validate_card, validate_files


def _cards(paths: list[str]) -> list[Path]:
    out: list[Path] = []
    for p in map(Path, paths):
        out.extend(sorted(p.glob("H-*.md")) if p.is_dir() else [p])
    return out


def cmd_validate(a: argparse.Namespace) -> int:
    issues = validate_files(a.files)
    for c in _cards(a.cards or []):
        issues += validate_card(c)
    for i in issues:
        print(i)
    errors = [i for i in issues if i.level == "error"]
    print(f"{'ОШИБКИ' if errors else 'OK'}: {len(errors)} ошибок, {len(issues) - len(errors)} предупреждений")
    return 1 if errors else 0


def cmd_baserates(a: argparse.Namespace) -> int:
    recs = load_records(a.data)
    if a.card:
        rep = evaluate_card(recs, load_card(a.card), person=a.person, seed=a.seed,
                            placebo=a.placebo, confirmation=not a.discovery)
        print(json.dumps(rep, ensure_ascii=False, indent=2, default=str) if a.json else format_report(rep))
        return 0
    rule = json.loads(a.rule) if a.rule else None
    sel = select_events(recs, person=a.person, run_in_days=a.run_in_days)
    table = class_table(sel.included, rule, sel.excluded.get("censored", []), a.seed)
    if a.json:
        print(json.dumps({"excluded": {k: len(v) for k, v in sel.excluded.items()}, "classes": table},
                         ensure_ascii=False, indent=2, default=str))
    else:
        print(f"Разведка (discovery): исключено {dict((k, len(v)) for k, v in sel.excluded.items())}")
        print(format_classes(table))
    return 0


def cmd_agreement(a: argparse.Namespace) -> int:
    rep = compare(load_records([a.first]), load_records([a.second]), a.field, a.threshold)
    print(json.dumps(rep, ensure_ascii=False, indent=2) if a.json else format_agreement(rep))
    return 1 if rep["flagged"] else 0


def cmd_unexplained(a: argparse.Namespace) -> int:
    cards = [load_card(c) for c in _cards(a.cards or [])]
    found = find_candidates(load_records(a.data), cards)
    if a.out:
        write_jsonl(a.out, found)
    for u in found:
        print(f"{u['id']}  {u['reason']:<27} {u['description']}")
    print(f"Кандидатов: {len(found)}")
    return 0


def cmd_synth(a: argparse.Namespace) -> int:
    effects = {}
    for spec in a.effect or []:
        key, val = spec.split("=")
        cls, flag = key.split(":")
        effects[(cls, flag)] = float(val)
    write_jsonl(a.out, generate(seed=a.seed, days=a.days, behavior_effects=effects))
    print(f"записано в {a.out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="sle", description="Schema Learning Engine — каркас v0.3")
    sub = p.add_subparsers(dest="cmd", required=True)

    v = sub.add_parser("validate", help="проверить JSONL и карточки")
    v.add_argument("files", nargs="*")
    v.add_argument("--cards", nargs="*", help="файлы или папки карточек")
    v.set_defaults(fn=cmd_validate)

    b = sub.add_parser("baserates", help="P(реакция | класс) с бейзлайнами")
    b.add_argument("--data", nargs="+", required=True)
    b.add_argument("--card", help="карточка гипотезы; без неё — описательная таблица")
    b.add_argument("--rule", help='правило реакции JSON, напр. \'{"behavior":"argued"}\'')
    b.add_argument("--person")
    b.add_argument("--discovery", action="store_true", help="без фильтра registered_at; выводов не делается")
    b.add_argument("--run-in-days", type=int, default=14)
    b.add_argument("--placebo", type=int, default=100)
    b.add_argument("--seed", type=int, default=0)
    b.add_argument("--json", action="store_true")
    b.set_defaults(fn=cmd_baserates)

    g = sub.add_parser("agreement", help="κ и AC1 между двумя проходами")
    g.add_argument("first")
    g.add_argument("second")
    g.add_argument("--field", default="fact.class")
    g.add_argument("--threshold", type=float, default=0.6)
    g.add_argument("--json", action="store_true")
    g.set_defaults(fn=cmd_agreement)

    u = sub.add_parser("unexplained", help="кандидаты в необъяснённые паттерны")
    u.add_argument("--data", nargs="+", required=True)
    u.add_argument("--cards", nargs="*")
    u.add_argument("--out")
    u.set_defaults(fn=cmd_unexplained)

    s = sub.add_parser("synth", help="синтетические данные")
    s.add_argument("--out", required=True)
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--days", type=int, default=84)
    s.add_argument("--effect", action="append", help="КЛАСС:флаг=вероятность, напр. E2:argued=0.6")
    s.set_defaults(fn=cmd_synth)

    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
