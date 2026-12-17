"""Парсер HTML-экспорта Telegram Desktop (messages.html, messages2.html, …).

JSON-экспорт удобнее (src/ingest/chatlog.py), но если есть только HTML, этот модуль
достаёт из него всё, что там есть: текст, форматирование, ответы, пересылки, правки,
голосовые с длительностью, кружки, фото, видео, GIF, стикеры с эмодзи, файлы, аудио,
геопозиции, превью ссылок, реакции, звонки, закрепления и прочие служебные события.

Чего в HTML нет (и что даёт только JSON): кто поставил реакцию (только эмодзи и число),
время правки, длительность кружков, точное время звонков и закреплений, часовой пояс.

Модуль возвращает сырые записи с исходным текстом; обезличивание делает Pseudonymizer
(src/ingest/pseudonymize.py) до записи на диск.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup, NavigableString, Tag

from pseudonymize import RE_URL, domain_of

MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], start=1)}

RE_TITLE_EN = re.compile(r"^(\d{1,2}) ([A-Za-z]+) (\d{4}), (\d{1,2}):(\d{2}):(\d{2})$")
RE_TITLE_NUM = re.compile(r"^(\d{2})\.(\d{2})\.(\d{4}) (\d{2}):(\d{2}):(\d{2})(?: UTC([+-]\d{2}):?(\d{2}))?$")
RE_DATE_SEP = re.compile(r"^\d{1,2} [A-Za-z]+ \d{4}$")
RE_CALL = re.compile(r"^(Outgoing|Incoming|Missed|Canceled|Cancelled|Declined|Busy)?\s*(Video )?Call(?: \((\d+) (sec|min|h)\))?$", re.I)
RE_PIN = re.compile(r'^(.+?) pinned "(.*)"$', re.S)
RE_GOTO = re.compile(r"GoToMessage\((\d+)\)")
RE_SIZE = re.compile(r"^([\d.]+) (B|KB|MB|GB)$")
RE_DUR = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2})$")
RE_COORD = re.compile(r"^(-?\d+\.\d+),\s*(-?\d+\.\d+)$")

SIZE_MULT = {"B": 1, "KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3}
FMT_TAGS = {"strong": "bold", "b": "bold", "em": "italic", "i": "italic", "u": "underline",
            "s": "strike", "code": "code", "pre": "pre", "blockquote": "quote"}


def page_number(path: Path) -> int:
    m = re.search(r"messages(\d*)\.html$", path.name)
    if not m:
        raise ValueError(f"не похоже на страницу экспорта Telegram: {path.name}")
    return int(m.group(1) or 1)


def parse_title(title: str):
    """→ (naive datetime, utc_offset_minutes | None)."""
    title = title.strip()
    m = RE_TITLE_EN.match(title)
    if m:
        d, mon, y, H, M, S = m.groups()
        return datetime(int(y), MONTHS[mon.lower()], int(d), int(H), int(M), int(S)), None
    m = RE_TITLE_NUM.match(title)
    if m:
        d, mo, y, H, M, S, oh, om = m.groups()
        off = None
        if oh is not None:
            sign = -1 if oh.startswith("-") else 1
            off = sign * (abs(int(oh)) * 60 + int(om))
        return datetime(int(y), int(mo), int(d), int(H), int(M), int(S)), off
    raise ValueError(f"неизвестный формат даты: {title!r}")


def parse_size(s: str | None):
    if not s:
        return None
    m = RE_SIZE.match(s.strip())
    return int(float(m.group(1)) * SIZE_MULT[m.group(2)]) if m else None


def parse_duration(s: str | None):
    if not s:
        return None
    m = RE_DUR.match(s.strip())
    if not m:
        return None
    h, mi, se = m.groups()
    return int(h or 0) * 3600 + int(mi) * 60 + int(se)


def text_of(div: Tag) -> tuple[str, list[str], list[str]]:
    """Текст сообщения: <br> → перевод строки, ссылки → видимый текст.
    Возвращает (текст, форматирование, href ссылок)."""
    fmt, hrefs, out = set(), [], []

    def walk(node):
        for ch in node.children:
            if isinstance(ch, NavigableString):
                out.append(str(ch))
            elif isinstance(ch, Tag):
                if ch.name == "br":
                    out.append("\n")
                    continue
                if ch.name in FMT_TAGS:
                    fmt.add(FMT_TAGS[ch.name])
                if ch.name == "span" and "spoiler" in (ch.get("class") or []):
                    fmt.add("spoiler")
                if ch.name == "a" and ch.get("href"):
                    hrefs.append(ch["href"])
                walk(ch)

    walk(div)
    text = "".join(out).strip("\n").strip()
    return text, sorted(fmt), hrefs


def own(body: Tag, cls: str):
    """Прямой потомок body с классом cls (не из вложенных блоков)."""
    for ch in body.find_all(recursive=False):
        if cls in (ch.get("class") or []):
            return ch
    return None


def parse_media(wrap: Tag) -> dict:
    """Один media_wrap → описание вложения. Содержимое файлов в экспорте нет, но факт, вид,
    длительность, размер и название есть."""
    out = {}
    preview = wrap.find("a", class_="webpage_preview")
    if preview is not None:
        def t(c):
            el = preview.find(class_=c)
            return el.get_text(" ", strip=True) if el else None
        out["webpage"] = {"href": preview.get("href"), "site": t("webpage_site"),
                          "title": t("webpage_title"), "description": t("webpage_description")}
    media = wrap.find(class_="media")
    if media is None:
        # формат с включёнными файлами: photo_wrap / sticker_wrap / video_file_wrap
        for a in wrap.find_all(["a", "div"]):
            cls = " ".join(a.get("class") or [])
            for key, kind in (("photo_wrap", "photo"), ("sticker_wrap", "sticker"),
                              ("video_file_wrap", "video"), ("animated_wrap", "gif")):
                if key in cls:
                    out["media"] = {"kind": kind, "included": True}
                    return out
        return out
    classes = media.get("class") or []
    mclass = next((c for c in classes if c.startswith("media_")), "media_unknown")
    title_el = media.find(class_="title")
    status_el = media.find(class_="status")
    title = title_el.get_text(" ", strip=True) if title_el else ""
    status = status_el.get_text(" ", strip=True) if status_el else ""
    not_included = status.startswith("Not included")
    info = {"html_class": mclass, "included": not not_included}

    if mclass == "media_voice_message":
        info.update(kind="voice", duration_s=parse_duration(status))
    elif mclass == "media_video":
        kind = {"video message": "video_note", "gif": "gif"}.get(title.lower(), "video")
        info.update(kind=kind, duration_s=parse_duration(status) if not not_included else None)
    elif mclass == "media_photo":
        if title.startswith("Sticker"):
            emoji = title[len("Sticker"):].strip() or None
            info.update(kind="sticker", emoji=emoji)
        else:
            info.update(kind="photo")
    elif mclass == "media_file":
        info.update(kind="file", file_name=title, size_bytes=parse_size(status))
    elif mclass == "media_audio_file":
        info.update(kind="audio", audio_title=title, size_bytes=parse_size(status))
    elif mclass == "media_location":
        m = RE_COORD.match(status)
        info.update(kind="location", label=title,
                    coords=(float(m.group(1)), float(m.group(2))) if m else None)
    elif mclass == "media_contact":
        info.update(kind="contact")
    elif mclass == "media_poll":
        info.update(kind="poll", question=title)
    else:
        info.update(kind=mclass.replace("media_", "") or "unknown", title=title, status=status)
    out["media"] = info
    return out


def parse_service(text: str, names: dict[str, str]):
    """Служебная строка → (action, actor, extra). names: отображаемое имя → A/B; 'You' = экспортёр."""
    text = " ".join(text.split()) if "pinned" not in text else text.strip()
    m = RE_CALL.match(text)
    if m:
        kind = (m.group(1) or "").lower()
        video = bool(m.group(2))
        n, unit = m.group(3), m.group(4)
        dur = None
        if n:
            dur = int(n) * {"sec": 1, "min": 60, "h": 3600}[unit.lower()]
        direction = "out" if kind in ("outgoing", "canceled", "cancelled", "busy") else "in"
        status = {"outgoing": "answered", "incoming": "answered", "missed": "missed",
                  "canceled": "canceled", "cancelled": "canceled", "declined": "declined",
                  "busy": "busy"}.get(kind, "unknown")
        return "call", direction, {"call_status": status, "duration_s": dur, "video": video,
                                   "duration_precision": unit.lower() if unit else None}
    m = RE_PIN.match(text)
    if m:
        return "pin", m.group(1), {"pinned_preview": m.group(2)}
    m = re.match(r"^(.+?) set a new wallpaper", text)
    if m:
        return "wallpaper", m.group(1), {}
    m = re.match(r"^(.+?) (changed|set|removed|joined|left|created|took a screenshot|started|scored)\b", text)
    if m:
        return "other", m.group(1), {"service_text": text}
    return "other", None, {"service_text": text}


def parse_pages(files: list[Path], exporter: str, names: dict[str, str], tz: ZoneInfo):
    """files — страницы одного чата. exporter — 'A' или 'B' (кто делал экспорт: 'You' в служебных).
    names — отображаемое имя в чате → 'A'/'B'.

    Возвращает (records, unknown_classes). Тексты в records ещё НЕ обезличены."""
    files = sorted(files, key=page_number)
    other = {"A": "B", "B": "A"}
    records, unknown = [], set()
    last_sender, last_epoch, last_naive = None, None, None
    current_date_sep = None
    for f in files:
        soup = BeautifulSoup(f.read_text(encoding="utf-8"), "lxml")
        history = soup.find("div", class_="history")
        if history is None:
            continue
        for div in history.find_all("div", class_="message", recursive=False):
            classes = div.get("class") or []
            raw_id = (div.get("id") or "").replace("message", "")
            if "service" in classes:
                body = div.find(class_="body")
                stext = body.get_text("\n", strip=True) if body else ""
                if RE_DATE_SEP.match(stext):
                    current_date_sep = stext
                    continue
                action, actor_raw, extra = parse_service(stext, names)
                if action == "call":
                    sender = exporter if actor_raw == "out" else other[exporter]
                else:
                    sender = exporter if actor_raw == "You" else names.get(actor_raw, "other")
                rec = {
                    "src_id": int(raw_id) if raw_id.lstrip("-").isdigit() else None,
                    "page": f.name, "service": True, "service_action": action,
                    "sender": sender, "epoch": last_epoch, "naive": last_naive,
                    "ts_estimated": True, "date_separator": current_date_sep,
                    "text": extra.pop("pinned_preview", None) or extra.pop("service_text", None) or "",
                    "fmt": [], "hrefs": [], "extra": extra,
                }
                records.append(rec)
                continue

            body = own(div, "body")
            if body is None:
                continue
            date_el = own(body, "date")
            naive, off = parse_title(date_el["title"])
            edited = "edited" in date_el.get_text(" ", strip=True).lower()
            if off is not None:
                epoch = (naive - timedelta(minutes=off)).replace(tzinfo=timezone.utc).timestamp()
            else:
                epoch = naive.replace(tzinfo=tz, fold=0).timestamp()
                # переход на зимнее время: повторяющийся час → берём второй экземпляр, если иначе время пошло бы назад
                if last_epoch is not None and epoch < last_epoch:
                    alt = naive.replace(tzinfo=tz, fold=1).timestamp()
                    if alt >= last_epoch:
                        epoch = alt
            if "joined" in classes:
                sender = last_sender
            else:
                fn = own(body, "from_name")
                sender = names.get(fn.get_text(" ", strip=True) if fn else "", "other")
            rec = {
                "src_id": int(raw_id), "page": f.name, "service": False, "sender": sender,
                "epoch": epoch, "naive": naive.isoformat(), "ts_estimated": False,
                "utc_offset_min": off, "edited": edited,
                "reply_to": None, "forwarded_from": None, "text": "", "fmt": [], "hrefs": [],
                "media": None, "webpage": None, "reactions": [],
            }
            for ch in body.find_all(recursive=False):
                c = ch.get("class") or []
                if "date" in c or "from_name" in c:
                    continue
                if "reply_to" in c:
                    a = ch.find("a")
                    m = RE_GOTO.search(a.get("onclick", "") if a else "") or \
                        re.search(r"go_to_message(\d+)", a.get("href", "") if a else "")
                    rec["reply_to"] = int(m.group(1)) if m else -1
                elif "forwarded_from" in c:
                    fw = ch.get_text(" ", strip=True)
                    rec["forwarded_from"] = re.sub(r"^Forwarded from\s*", "", fw)
                elif "text" in c:
                    rec["text"], rec["fmt"], rec["hrefs"] = text_of(ch)
                elif "media_wrap" in c:
                    got = parse_media(ch)
                    if "media" in got:
                        rec["media"] = got["media"]
                    if "webpage" in got:
                        rec["webpage"] = got["webpage"]
                elif "reactions" in c:
                    for r in ch.find_all(class_="reaction"):
                        em = r.find(class_="emoji")
                        cnt = r.find(class_="count")
                        pics = [img.get("title") for img in r.find_all("img") if img.get("title")]
                        rec["reactions"].append({
                            "emoji": em.get_text(strip=True) if em else None,
                            "count": int(cnt.get_text(strip=True)) if cnt and cnt.get_text(strip=True).isdigit() else 1,
                            "from_names": pics,
                        })
                else:
                    unknown.add(" ".join(c))
            records.append(rec)
            last_sender, last_epoch, last_naive = sender, epoch, naive.isoformat()

    # служебные без времени, стоящие до первого сообщения: берём время следующего
    nxt = None
    for r in reversed(records):
        if r["epoch"] is None:
            r["epoch"], r["naive"] = (nxt or (None, None))
        else:
            nxt = (r["epoch"], r["naive"])
    return records, unknown


# --- сырые записи → схема msg-v1.1 ------------------------------------------------

def _iso(epoch, tz):
    if epoch is None:
        return None, None
    utc = datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat().replace("+00:00", "Z")
    return utc, datetime.fromtimestamp(epoch, tz=tz).isoformat()


def _ext(name: str | None):
    if not name or "." not in name:
        return None
    return name.rsplit(".", 1)[1].lower()[:8]


def normalize(raw: list[dict], cfg: dict, tz: ZoneInfo, pseudo, schema: str = "msg-v1.1"):
    """Сырые записи → (messages, reactions). Все строки проходят через pseudo.mask
    до того, как попадут в результат. Временные псевдонимы [P?…] заменяются в finalize."""
    other = {"A": "B", "B": "A"}
    ids = {r["src_id"] for r in raw if not r["service"]}
    public_sources = set(cfg.get("public_sources", []))
    kin = {w.lower() for w in cfg.get("kinship_sources", ["мама", "папа", "мать", "отец", "бабушка",
                                                          "дедушка", "брат", "сестра", "сын", "дочь"])}
    display = {}
    for label, p in cfg.get("participants", {}).items():
        for dn in p.get("display_names", []):
            display[dn] = label
    src_counts = Counter(r["forwarded_from"] for r in raw if r.get("forwarded_from"))
    src_alias, n_src = {}, 0
    for name, _ in src_counts.most_common():
        if name in display:
            src_alias[name] = display[name]
        elif name in public_sources or name.lower() in kin:
            src_alias[name] = name
        else:
            n_src += 1
            src_alias[name] = f"[SRC{n_src}]"
    loc_alias = {}

    msgs, reactions = [], []
    for r in raw:
        ts_utc, ts_local = _iso(r["epoch"], tz)
        text = r.get("text") or ""
        masked = pseudo.mask(text) or None
        rec = {
            "schema": schema,
            "msg_id": f"tg:{r['src_id']}",
            "platform": "tg",
            "source_format": "html",
            "page": r["page"],
            "ts_utc": ts_utc,
            "ts_local": ts_local,
            "epoch": r["epoch"],
            "ts_export_raw": r["naive"],
            "ts_estimated": r["ts_estimated"],
            "sender": r["sender"],
            "type": None,
            "text": masked,
            "n_chars": len(text),
            "n_words": len(text.split()),
            "n_lines": text.count("\n") + 1 if text else 0,
            "reply_to": None, "reply_to_missing": False,
            "edited": bool(r.get("edited")),
            "forwarded": bool(r.get("forwarded_from")),
            "forwarded_from": src_alias.get(r.get("forwarded_from")) if r.get("forwarded_from") else None,
            "duration_s": None,
            "sticker_emoji": None,
            "has_url": bool(r.get("hrefs")) or "[URL:" in (masked or ""),
            "link_domains": sorted({d for d in [domain_of_href(h) for h in r.get("hrefs", [])]
                                    + [domain_of(u) for u in RE_URL.findall(text)] if d}),
            "fmt": r.get("fmt", []),
            "media": None,
            "webpage": None,
            "reactions": [],
            "n_reactions": 0,
        }
        if r["service"]:
            act = r["service_action"]
            rec["type"] = "call" if act == "call" else "service"
            rec["service_action"] = act
            ex = r.get("extra", {})
            if act == "call":
                rec["call_status"] = ex.get("call_status")
                rec["call_video"] = ex.get("video", False)
                rec["call_direction"] = "A→B" if r["sender"] == "A" else "B→A"
                rec["duration_s"] = ex.get("duration_s")
                rec["duration_precision"] = ex.get("duration_precision")
                rec["text"] = None
            rec["date_separator"] = r.get("date_separator")
            rec["msg_id"] = f"tg:{r['src_id']}" if r["src_id"] is not None else f"tg:svc{len(msgs)}"
        else:
            if r.get("reply_to") is not None:
                rec["reply_to"] = f"tg:{r['reply_to']}"
                rec["reply_to_missing"] = r["reply_to"] not in ids
            med = r.get("media")
            if med:
                kind = med["kind"]
                m = {"kind": kind, "included": med.get("included", False)}
                if med.get("duration_s") is not None:
                    m["duration_s"] = med["duration_s"]
                    rec["duration_s"] = med["duration_s"]
                if med.get("size_bytes") is not None:
                    m["size_bytes"] = med["size_bytes"]
                if kind == "sticker":
                    m["emoji"] = med.get("emoji")
                    rec["sticker_emoji"] = med.get("emoji")
                if kind == "file":
                    m["file_ext"] = _ext(med.get("file_name"))
                    m["file_name"] = pseudo.mask(med.get("file_name"))
                if kind == "audio":
                    # название трека публичное, маскируем только участников и контакты
                    m["audio_title"] = pseudo.mask(med.get("audio_title"), participants_only=True)
                if kind == "location":
                    c = med.get("coords")
                    if c:
                        cell = (round(c[0], 2), round(c[1], 2))  # ~1 км; сами координаты не сохраняются
                        loc_alias.setdefault(cell, f"L{len(loc_alias) + 1}")
                        m["place"] = loc_alias[cell]
                    m["label"] = pseudo.mask(med.get("label"))
                if kind not in ("voice", "video_note", "photo", "video", "gif", "sticker", "file",
                                "audio", "location"):
                    m["title"] = pseudo.mask(med.get("title"))
                rec["media"] = m
                rec["type"] = kind
            else:
                rec["type"] = "text" if text else "empty"
            wp = r.get("webpage")
            if wp:
                rec["webpage"] = {
                    "domain": domain_of_href(wp.get("href")),
                    "site": pseudo.mask(wp.get("site"), participants_only=True),
                    "title": pseudo.mask(wp.get("title")),
                    "description": pseudo.mask(wp.get("description")),
                }
            for rx in r.get("reactions", []):
                rec["reactions"].append({"emoji": rx["emoji"], "count": rx["count"]})
                rec["n_reactions"] += rx["count"]
                if rx.get("from_names"):
                    actors = [(display.get(n, "other"), False) for n in rx["from_names"]]
                elif rx["count"] >= 2:
                    actors = [("A", False), ("B", False)][: rx["count"]]
                else:
                    actors = [("unknown", True)]
                for actor, guessed in actors:
                    reactions.append({
                        "target_msg_id": rec["msg_id"],
                        "target_sender": r["sender"],
                        "platform": "tg",
                        "actor": actor,
                        "actor_guess": other.get(r["sender"]) if guessed else actor,
                        "emoji": rx["emoji"],
                        "ts_utc": None,
                    })
        msgs.append(rec)
    return msgs, reactions, {"forward_sources": {v: k for k, v in src_alias.items() if v.startswith("[SRC")},
                             "locations": len(loc_alias)}


def domain_of_href(href: str | None):
    if not href or href.startswith("#") or href.startswith("messages"):
        return None
    return domain_of(href) or None
