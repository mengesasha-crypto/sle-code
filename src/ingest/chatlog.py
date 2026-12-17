"""Нормализация переписки Telegram (JSON) + Instagram (JSON) в одну хронологию.

Только stdlib. Вход и выход — в приватной папке, не в git (см. docs/DATA_FORMAT.md).

Запуск:
    python -I src/ingest/chatlog.py \
        --config private/ingest.local.json \
        --telegram private/raw/tg/result.json \
        --instagram private/raw/ig/inbox/<thread_dir> \
        --out private/out

Выход:
    messages.jsonl   — одна строка на сообщение, схема в docs/DATA_FORMAT.md
    reactions.jsonl  — реакции на сообщения
    report.txt       — агрегаты (без текстов): месяцы × отправитель × платформа, сессии
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

SCHEMA_VERSION = "msg-v1"

# --- обезличивание -----------------------------------------------------------

RE_URL = re.compile(r"(https?://\S+|www\.\S+|\b[\w-]+\.(?:com|ru|org|net|me|io|ly|gg|tv)(?:/\S*)?)", re.I)
RE_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
RE_PHONE = re.compile(r"(?<!\w)\+?\d[\d\s\-()]{8,}\d(?!\w)")
RE_MENTION = re.compile(r"(?<!\w)@[\w.]{3,}")
RE_CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")


def build_name_masker(mask_names: dict[str, str]):
    """Имена маскируются по основе: «Маш» ловит Маша/Машу/Машей. Длинные основы первыми."""
    if not mask_names:
        return lambda s: s
    stems = sorted(mask_names, key=len, reverse=True)
    pattern = re.compile(r"(?<!\w)(" + "|".join(re.escape(s) for s in stems) + r")\w*", re.I)
    lower = {k.lower(): v for k, v in mask_names.items()}

    def mask(s: str) -> str:
        return pattern.sub(lambda m: lower[m.group(1).lower()], s)

    return mask


def redact(text: str, name_masker) -> str:
    if not text:
        return text
    text = RE_EMAIL.sub("[EMAIL]", text)
    text = RE_URL.sub("[URL]", text)
    text = RE_CARD.sub("[NUM]", text)
    text = RE_PHONE.sub("[PHONE]", text)
    text = RE_MENTION.sub("[USER]", text)
    return name_masker(text)


# --- общие утилиты -------------------------------------------------------------

def iso_utc(epoch_s: float) -> str:
    return datetime.fromtimestamp(epoch_s, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def iso_local(epoch_s: float, tz: ZoneInfo) -> str:
    return datetime.fromtimestamp(epoch_s, tz=tz).isoformat()


def short_hash(*parts) -> str:
    h = hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()
    return h[:12]


def sender_lookup(cfg: dict) -> tuple[dict, dict]:
    tg, ig = {}, {}
    for label, ids in cfg["participants"].items():
        for t in ids.get("telegram_ids", []):
            tg[str(t)] = label
        for n in ids.get("instagram_names", []):
            ig[n] = label
    return tg, ig


def base_record(platform, src_id, epoch_s, sender, mtype, text, tz, name_masker, **extra):
    clean = redact(text or "", name_masker)
    rec = {
        "schema": SCHEMA_VERSION,
        "msg_id": f"{platform}:{src_id}",
        "platform": platform,
        "ts_utc": iso_utc(epoch_s),
        "ts_local": iso_local(epoch_s, tz),
        "epoch": epoch_s,
        "sender": sender,
        "type": mtype,
        "text": clean or None,
        "n_chars": len(text or ""),
        "n_words": len((text or "").split()),
        "reply_to": None,
        "edited": False,
        "forwarded": False,
        "duration_s": None,
        "sticker_emoji": None,
        "has_url": bool(RE_URL.search(text or "")),
    }
    rec.update(extra)
    return rec


# --- Telegram ----------------------------------------------------------------

TG_MEDIA = {
    "voice_message": "voice",
    "video_message": "video_note",
    "sticker": "sticker",
    "animation": "gif",
    "video_file": "video",
    "audio_file": "audio",
}

TG_ENTITY_MASK = {
    "mention": "[USER]",
    "mention_name": "[USER]",
    "phone": "[PHONE]",
    "email": "[EMAIL]",
    "link": "[URL]",
    "text_link": None,  # видимый текст оставляем, href выбрасываем
    "bank_card": "[NUM]",
}


def tg_text(msg: dict) -> str:
    """Текст из text_entities: маскируем сущности по типу ещё до regex-обезличивания."""
    ents = msg.get("text_entities")
    if ents is None:
        t = msg.get("text", "")
        if isinstance(t, list):
            ents = [x if isinstance(x, dict) else {"type": "plain", "text": x} for x in t]
        else:
            return t or ""
    out = []
    for e in ents:
        repl = TG_ENTITY_MASK.get(e.get("type"), None)
        out.append(repl if repl else e.get("text", ""))
    return "".join(out)


def load_tg_chat(path: Path, chat_id: str | None) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if "messages" in data:
        return data
    chats = data.get("chats", {}).get("list", [])
    if chat_id is None:
        raise SystemExit("Полный экспорт Telegram: укажите --tg-chat-id (id из chats.list)")
    for c in chats:
        if str(c.get("id")) == str(chat_id):
            return c
    raise SystemExit(f"Чат {chat_id} не найден в экспорте")


def parse_telegram(path: Path, cfg: dict, tz: ZoneInfo, name_masker, chat_id=None):
    chat = load_tg_chat(path, chat_id)
    tg_map, _ = sender_lookup(cfg)
    msgs, reactions = [], []
    for m in chat.get("messages", []):
        epoch = int(m["date_unixtime"]) if "date_unixtime" in m else None
        if epoch is None:  # старые экспорты: date без зоны, считаем локальным временем конфига
            epoch = datetime.fromisoformat(m["date"]).replace(tzinfo=tz).timestamp()
        if m.get("type") == "service":
            sender = tg_map.get(str(m.get("actor_id")), "other")
            action = m.get("action", "service")
            mtype = "call" if action in ("phone_call", "group_call") else "service"
            msgs.append(base_record(
                "tg", m["id"], epoch, sender, mtype, "", tz, name_masker,
                duration_s=m.get("duration_seconds"),
                service_action=action,
                call_status=m.get("discard_reason"),
            ))
            continue
        sender = tg_map.get(str(m.get("from_id")), "other")
        text = tg_text(m)
        if m.get("media_type") in TG_MEDIA:
            mtype = TG_MEDIA[m["media_type"]]
        elif "photo" in m:
            mtype = "photo"
        elif "file" in m:
            mtype = "file"
        elif m.get("poll"):
            mtype = "poll"
        elif m.get("location_information"):
            mtype = "location"
        else:
            mtype = "text"
        rec = base_record(
            "tg", m["id"], epoch, sender, mtype, text, tz, name_masker,
            reply_to=f"tg:{m['reply_to_message_id']}" if m.get("reply_to_message_id") else None,
            edited=bool(m.get("edited")),
            forwarded=bool(m.get("forwarded_from")),
            duration_s=m.get("duration_seconds"),
            sticker_emoji=m.get("sticker_emoji"),
        )
        msgs.append(rec)
        for r in m.get("reactions", []) or []:
            emoji = r.get("emoji") or r.get("document_id") or r.get("type")
            recent = r.get("recent") or []
            if recent:
                for actor in recent:
                    reactions.append({
                        "target_msg_id": rec["msg_id"],
                        "platform": "tg",
                        "actor": tg_map.get(str(actor.get("from_id")), "other"),
                        "emoji": emoji,
                        "ts_local_raw": actor.get("date"),
                    })
            else:
                for _ in range(int(r.get("count", 1))):
                    reactions.append({"target_msg_id": rec["msg_id"], "platform": "tg",
                                      "actor": "unknown", "emoji": emoji, "ts_local_raw": None})
    return msgs, reactions


# --- Instagram ---------------------------------------------------------------

def fix_mojibake(obj):
    """Экспорт Meta пишет UTF-8 байты как latin-1 escape (\u00d0\u009f…). Чиним рекурсивно."""
    if isinstance(obj, str):
        try:
            return obj.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            return obj
    if isinstance(obj, list):
        return [fix_mojibake(x) for x in obj]
    if isinstance(obj, dict):
        return {k: fix_mojibake(v) for k, v in obj.items()}
    return obj


# Служебные тексты IG, которые экспорт кладёт в content. Ловим и на английском, и на русском.
IG_PLACEHOLDERS = [
    (re.compile(r"^(liked a message|понравилось сообщение)", re.I), "like"),
    (re.compile(r"^reacted .{1,8} to your message$|^отреагировал\S* .{1,8} на ваше сообщение$", re.I), "reaction_note"),
    (re.compile(r"sent an attachment\.?$|отправил\S* вложение\.?$", re.I), "attachment"),
    (re.compile(r"unsent a message\.?$|отменил\S* отправку сообщения\.?$", re.I), "unsent"),
]


def ig_type(m: dict) -> str:
    if m.get("audio_files"):
        return "voice"
    if m.get("photos"):
        return "photo"
    if m.get("videos"):
        return "video"
    if m.get("gifs"):
        return "gif"
    if m.get("sticker"):
        return "sticker"
    if m.get("share"):
        return "link_share"
    if "call_duration" in m:
        return "call"
    content = m.get("content") or ""
    for rx, t in IG_PLACEHOLDERS:
        if rx.search(content):
            return t
    return "text" if content else "empty"


def parse_instagram(thread_dir: Path, cfg: dict, tz: ZoneInfo, name_masker):
    _, ig_map = sender_lookup(cfg)
    files = sorted(thread_dir.glob("message_*.json"))
    if not files:
        raise SystemExit(f"В {thread_dir} нет message_*.json (нужен экспорт Instagram в формате JSON)")
    seen, msgs, reactions = set(), [], []
    for f in files:
        data = fix_mojibake(json.loads(f.read_text(encoding="utf-8")))
        for m in data.get("messages", []):
            epoch = m["timestamp_ms"] / 1000
            sender = ig_map.get(m.get("sender_name"), "other")
            content = m.get("content") or ""
            src_id = short_hash(m.get("sender_name"), m["timestamp_ms"], content)
            if src_id in seen:  # пересечение файлов message_N
                continue
            seen.add(src_id)
            mtype = ig_type(m)
            text = content if mtype in ("text", "link_share") else ""
            if mtype == "link_share":
                text = (m.get("share") or {}).get("share_text") or content
            rec = base_record(
                "ig", src_id, epoch, sender, mtype, text, tz, name_masker,
                duration_s=m.get("call_duration"),
            )
            msgs.append(rec)
            for r in m.get("reactions", []) or []:
                reactions.append({
                    "target_msg_id": rec["msg_id"],
                    "platform": "ig",
                    "actor": ig_map.get(r.get("actor"), "other"),
                    "emoji": r.get("reaction"),
                    "ts_utc": iso_utc(r["timestamp"]) if r.get("timestamp") else None,
                })
    return msgs, reactions


# --- слияние, сессии, отчёт ------------------------------------------------------

def norm_for_dup(text: str | None) -> str:
    return re.sub(r"\W+", "", (text or "").lower())


def merge(msgs: list[dict], cfg: dict) -> tuple[list[dict], int]:
    """Сортировка по времени + пометка кросс-платформенных дублей (тот же отправитель,
    тот же текст, ≤ N секунд на другой платформе). Дубль остаётся с dup_of, анализ его пропускает."""
    win = cfg.get("cross_platform_dup_seconds", 120)
    msgs = sorted(msgs, key=lambda r: (r["epoch"], r["platform"], r["msg_id"]))
    recent: dict[tuple, dict] = {}
    n_dup = 0
    for r in msgs:
        r["dup_of"] = None
        key_text = norm_for_dup(r["text"])
        if r["type"] != "text" or len(key_text) < 4:
            continue
        key = (r["sender"], key_text)
        prev = recent.get(key)
        if prev and prev["platform"] != r["platform"] and r["epoch"] - prev["epoch"] <= win:
            r["dup_of"] = prev["msg_id"]
            n_dup += 1
        else:
            recent[key] = r
    return msgs, n_dup


ANALYSIS_EXCLUDE = {"service", "reaction_note", "like", "unsent", "empty"}


def sessionize(msgs: list[dict], cfg: dict) -> int:
    """Сессия = подряд идущие сообщения (обе платформы вместе) с паузой < gap."""
    gap = cfg.get("session_gap_hours", 2) * 3600
    sid, last = 0, None
    for r in msgs:
        if r["dup_of"] or r["type"] in ANALYSIS_EXCLUDE:
            r["session_id"] = None
            continue
        if last is not None and r["epoch"] - last >= gap:
            sid += 1
        r["session_id"] = sid
        last = r["epoch"]
    return sid + 1 if last is not None else 0


def report(msgs: list[dict], reactions: list[dict], n_dup: int, n_sessions: int) -> str:
    lines = [f"schema: {SCHEMA_VERSION}", f"сообщений: {len(msgs)}", f"кросс-платформенных дублей: {n_dup}",
             f"реакций: {len(reactions)}", f"сессий: {n_sessions}"]
    if n_sessions and n_sessions < 100:
        lines.append("ВНИМАНИЕ: сессий < 100 — HMM будет неустойчив")
    if msgs:
        lines.append(f"период: {msgs[0]['ts_local'][:10]} — {msgs[-1]['ts_local'][:10]}")
    lines.append("\nсообщения по месяцам (месяц, отправитель, платформа: число):")
    c = Counter((r["ts_local"][:7], r["sender"], r["platform"]) for r in msgs if not r["dup_of"])
    for k in sorted(c):
        lines.append(f"  {k[0]}  {k[1]:<7} {k[2]}: {c[k]}")
    lines.append("\nтипы сообщений:")
    for t, n in Counter(r["type"] for r in msgs).most_common():
        lines.append(f"  {t}: {n}")
    other = sum(1 for r in msgs if r["sender"] == "other")
    if other:
        lines.append(f"\nВНИМАНИЕ: {other} сообщений с sender=other — проверьте participants в конфиге")
    sizes = Counter(r["session_id"] for r in msgs if r.get("session_id") is not None)
    if sizes:
        s = sorted(sizes.values())
        lines.append(f"\nдлина сессии (сообщений): медиана {s[len(s)//2]}, макс {s[-1]}, сессий из 1 сообщения: {s.count(1)}")
    return "\n".join(lines) + "\n"


def write_jsonl(path: Path, rows):
    with path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def ingest_tg_html(paths, cfg, tz, key_out, out_dir):
    """HTML-экспорт Telegram: парсинг → обезличивание → ключ псевдонимов отдельно от базы."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import tg_html
    from pseudonymize import Pseudonymizer

    files = []
    for p in paths:
        files += sorted(p.glob("messages*.html")) if p.is_dir() else [p]
    if key_out is None:
        raise SystemExit("--telegram-html требует --key-out (ключ псевдонимов хранится отдельно от базы)")
    if out_dir.resolve() in key_out.resolve().parents:
        raise SystemExit("--key-out не должен лежать внутри --out")
    names = {}
    for label, p in cfg["participants"].items():
        for dn in p.get("display_names", []):
            names[dn] = label
    raw, unknown = tg_html.parse_pages(files, cfg.get("exporter", "A"), names, tz)
    pseudo = Pseudonymizer(cfg)
    pseudo.prime(r.get("text") for r in raw)
    msgs, reacts, meta = tg_html.normalize(raw, cfg, tz, pseudo)

    def apply_all(fn):
        for r in msgs:
            r["text"] = fn(r["text"])
            for blk, keys in (("media", ("file_name", "label", "title", "audio_title")),
                              ("webpage", ("title", "description", "site"))):
                if r.get(blk):
                    for k in keys:
                        if r[blk].get(k):
                            r[blk][k] = fn(r[blk][k])

    pseudo.finalize(apply_all)
    key_out.parent.mkdir(parents=True, exist_ok=True)
    key_out.write_text(json.dumps({"names": pseudo.key(), "forward_sources": meta["forward_sources"]},
                                  ensure_ascii=False, indent=1), encoding="utf-8")
    st = pseudo.stats
    rep = ["\nHTML-экспорт Telegram:", f"  страниц: {len(files)}; неизвестных блоков: {sorted(unknown) or 'нет'}",
           f"  часовой пояс экспорта (допущение): {cfg.get('timezone')}",
           "  обезличено: " + ", ".join(f"{k} {v}" for k, v in sorted(st.items())),
           f"  псевдонимов третьих лиц: {len(pseudo.placeholder)}; источников пересылок под псевдонимом: "
           f"{len(meta['forward_sources'])}; мест (геоточки → L1…): {meta['locations']}",
           f"  ответов на отсутствующие сообщения: {sum(1 for r in msgs if r.get('reply_to_missing'))}",
           f"  время оценено по соседям (звонки, закрепления): {sum(1 for r in msgs if r.get('ts_estimated'))}"]
    by = Counter((r["type"], r["sender"]) for r in msgs)
    rep.append("  типы по отправителям: " + "; ".join(f"{t}/{s}: {n}" for (t, s), n in sorted(by.items())))
    vd = Counter()
    for r in msgs:
        if r["type"] == "voice" and r.get("duration_s"):
            vd[r["sender"]] += r["duration_s"]
    rep.append("  голосовые, минут: " + ", ".join(f"{s} {round(v / 60)}" for s, v in sorted(vd.items())))
    ra = Counter((x["actor"], x["actor_guess"]) for x in reacts)
    rep.append("  реакции (кто / вероятно кто): " + "; ".join(f"{a}/{g}: {n}" for (a, g), n in ra.most_common()))
    rep.append("  в HTML нет: автора одиночной реакции (дана догадка «второй участник»), времени правки, "
               "длительности кружков, точного времени звонков и закреплений.\n")
    return msgs, reacts, rep


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True, type=Path)
    ap.add_argument("--telegram", type=Path, help="result.json из Telegram Desktop (JSON)")
    ap.add_argument("--tg-chat-id", help="id чата, если экспорт полный, а не одного чата")
    ap.add_argument("--instagram", type=Path, action="append", default=[],
                    help="папка треда IG с message_*.json; можно несколько раз")
    ap.add_argument("--telegram-html", type=Path, nargs="+", default=[],
                    help="страницы HTML-экспорта Telegram (messages.html, messages2.html…) или папка с ними")
    ap.add_argument("--key-out", type=Path,
                    help="куда сохранить ключ псевдонимов (для --telegram-html); держать отдельно от базы")
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)

    cfg = json.loads(a.config.read_text(encoding="utf-8"))
    tz = ZoneInfo(cfg.get("timezone", "UTC"))
    masker = build_name_masker(cfg.get("mask_names", {}))
    msgs, reacts = [], []
    if a.telegram:
        m, r = parse_telegram(a.telegram, cfg, tz, masker, a.tg_chat_id)
        msgs += m; reacts += r
    for d in a.instagram:
        m, r = parse_instagram(d, cfg, tz, masker)
        msgs += m; reacts += r
    extra_report = []
    if a.telegram_html:
        m, r, extra_report = ingest_tg_html(a.telegram_html, cfg, tz, a.key_out, a.out)
        msgs += m; reacts += r
    if not msgs:
        raise SystemExit("Нет входных данных: укажите --telegram и/или --instagram")
    msgs, n_dup = merge(msgs, cfg)
    n_sessions = sessionize(msgs, cfg)
    a.out.mkdir(parents=True, exist_ok=True)
    write_jsonl(a.out / "messages.jsonl", msgs)
    write_jsonl(a.out / "reactions.jsonl", reacts)
    rep = report(msgs, reacts, n_dup, n_sessions) + "\n".join(extra_report)
    (a.out / "report.txt").write_text(rep, encoding="utf-8")
    sys.stdout.write(rep)


if __name__ == "__main__":
    main()
