"""HTML-экспорт Telegram и обезличивание: синтетические данные, реальная переписка сюда не попадает."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "ingest"))

try:
    import bs4  # noqa: F401
    import pymorphy3  # noqa: F401
    HAVE_DEPS = True
except ImportError:
    HAVE_DEPS = False


def msg(mid, title, body, joined=False, name=None):
    head = "" if joined else (
        '<div class="pull_left userpic_wrap"><img class="userpic" src="x.jpg"/></div>')
    frm = "" if joined or name is None else f'<div class="from_name">\n{name}\n</div>\n'
    cls = "message default clearfix joined" if joined else "message default clearfix"
    return (f'<div class="{cls}" id="message{mid}">{head}<div class="body">'
            f'<div class="pull_right date details" title="{title}">00:00</div>\n{frm}{body}</div></div>\n')


def media(cls, title, status=None):
    st = f'<div class="status details">{status}</div>' if status else ""
    return (f'<div class="media_wrap clearfix"><div class="media clearfix pull_left {cls}">'
            f'<div class="fill pull_left"></div><div class="body"><div class="title bold">{title}</div>{st}'
            f'</div></div></div>')


def service(mid, text):
    return f'<div class="message service" id="message{mid}"><div class="body details">\n{text}\n</div></div>\n'


PAGE1 = "".join([
    service(-1, "6 October 2026"),
    msg(10, "6 October 2026, 22:25:13",
        media("media_photo", "Photo", "Not included, change data exporting settings to download.")
        + '<div class="reactions"><span class="reaction"><span class="emoji">❤</span>'
          '<span class="count">1</span></span></div>', name="Al Pha"),
    msg(11, "6 October 2026, 22:26:38", media("media_photo", "Sticker 😊"), name="bt"),
    msg(12, "6 October 2026, 22:26:54",
        '<div class="text">\nбетик, привет! Звони Остапу +7 912 345-67-89<br>ул. Садовая, 12, кв 4\n</div>',
        joined=True),
    msg(13, "6 October 2026, 22:27:01", media("media_voice_message", "Voice message", "1:05"), name="Al Pha"),
    service(14, "Outgoing Call (31 min)"),
])
PAGE2 = "".join([
    msg(15, "7 October 2026, 09:00:00",
        '<div class="reply_to details">In reply to <a href="#go_to_message12" '
        'onclick="return GoToMessage(12)">this message</a></div>'
        '<div class="text">\nну че, <strong>Альфик</strong> https://example.com/p/1 остапчик ждёт\n</div>'
        '<div class="reactions"><span class="reaction"><span class="emoji">😁</span>'
        '<span class="count">2</span></span></div>', name="bt"),
    msg(16, "7 October 2026, 09:01:00",
        '<div class="forwarded_from details">Forwarded from Ivan Petrov</div>'
        + media("media_video", "Video message"), name="Al Pha"),
    msg(17, "7 October 2026, 09:02:00",
        '<div class="media_wrap clearfix"><a class="media clearfix pull_left block_link media_location" '
        'href="https://maps.google.com/?q=55.57,36.70"><div class="fill pull_left"></div><div class="body">'
        '<div class="title bold">Location</div><div class="status details">55.577219, 36.704354</div></div>'
        '</a></div>', name="bt"),
    msg(18, "7 October 2026, 09:03:00",
        media("media_file", "Anketa_Alfeeva_Bettina.pdf", "120.5 KB"), name="bt"),
    service(19, "bt pinned \"бетик привет\""),
])

CFG = {
    "timezone": "Europe/Madrid",
    "exporter": "A",
    "participants": {
        "A": {"display_names": ["Al Pha"], "name_forms": ["альфик"], "name_patterns": ["альф[а-яё]*"]},
        "B": {"display_names": ["bt"], "name_forms": ["bettina", "бетик"], "name_patterns": ["бет+ин[а-яё]*"]},
    },
    "third_party_patterns": {"alfeev[a-z]*": "alfeev"},
    "name_stoplist": ["че"],
    "public_names": [],
    "public_sources": [],
}


def page(body):
    return ('<!DOCTYPE html><html><body><div class="page_wrap"><div class="page_body chat_page">'
            f'<div class="history">{body}</div></div></div></body></html>')


@unittest.skipUnless(HAVE_DEPS, "нужны beautifulsoup4, lxml, pymorphy3")
class TgHtmlTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import chatlog
        cls.tmp = Path(tempfile.mkdtemp())
        exp = cls.tmp / "export"
        exp.mkdir()
        (exp / "messages.html").write_text(page(PAGE1), encoding="utf-8")
        (exp / "messages2.html").write_text(page(PAGE2), encoding="utf-8")
        (cls.tmp / "cfg.json").write_text(json.dumps(CFG, ensure_ascii=False), encoding="utf-8")
        chatlog.main(["--config", str(cls.tmp / "cfg.json"), "--telegram-html", str(exp),
                      "--key-out", str(cls.tmp / "keys" / "key.json"), "--out", str(cls.tmp / "out")])
        cls.dump = (cls.tmp / "out" / "messages.jsonl").read_text(encoding="utf-8")
        cls.msgs = {m["msg_id"]: m for m in map(json.loads, cls.dump.splitlines())}
        cls.reacts = [json.loads(x) for x in (cls.tmp / "out" / "reactions.jsonl").read_text(encoding="utf-8").splitlines()]
        cls.key = json.loads((cls.tmp / "keys" / "key.json").read_text(encoding="utf-8"))

    def test_all_events_kept(self):
        types = {k: m["type"] for k, m in self.msgs.items()}
        self.assertEqual(types, {"tg:10": "photo", "tg:11": "sticker", "tg:12": "text", "tg:13": "voice",
                                 "tg:14": "call", "tg:15": "text", "tg:16": "video_note",
                                 "tg:17": "location", "tg:18": "file", "tg:19": "service"})

    def test_details(self):
        m = self.msgs
        self.assertEqual(m["tg:12"]["sender"], "B")  # joined → предыдущий отправитель
        self.assertEqual(m["tg:11"]["sticker_emoji"], "😊")
        self.assertEqual(m["tg:13"]["duration_s"], 65)
        self.assertEqual((m["tg:14"]["sender"], m["tg:14"]["duration_s"], m["tg:14"]["call_status"]), ("A", 1860, "answered"))
        self.assertTrue(m["tg:14"]["ts_estimated"])
        self.assertEqual(m["tg:15"]["reply_to"], "tg:12")
        self.assertEqual(m["tg:15"]["fmt"], ["bold"])
        self.assertEqual(m["tg:15"]["link_domains"], ["example.com"])
        self.assertEqual(m["tg:16"]["forwarded_from"], "[SRC1]")
        self.assertEqual(m["tg:17"]["media"]["place"], "L1")
        self.assertEqual(m["tg:18"]["media"]["file_ext"], "pdf")
        self.assertEqual(m["tg:18"]["media"]["size_bytes"], int(120.5 * 1024))
        self.assertEqual(m["tg:19"]["sender"], "B")
        self.assertTrue(m["tg:10"]["ts_local"].endswith("+02:00"))  # летнее время Мадрида

    def test_pseudonymization(self):
        t12 = self.msgs["tg:12"]["text"]
        self.assertTrue(t12.startswith("[B], привет! Звони [P1] [PHONE]"), t12)
        self.assertIn("[ADDR]", t12)
        t15 = self.msgs["tg:15"]["text"]
        self.assertIn("[A]", t15)
        self.assertIn("[URL:example.com]", t15)
        self.assertIn("[P1] ждёт", t15)  # уменьшительное того же человека → тот же псевдоним
        self.assertIn("че", t15)  # стоп-лист: не имя
        self.assertEqual(self.msgs["tg:18"]["media"]["file_name"], "Anketa_[P2]_[B].pdf")
        self.assertEqual(self.msgs["tg:19"]["text"], "[B] привет")
        for leak in ("Остап", "остапчик", "бетик", "Альфик", "912", "Садовая", "55.57", "Ivan", "Petrov",
                     "Alfeeva", "Bettina", "example.com/p"):
            self.assertNotIn(leak, self.dump)
        self.assertEqual(self.key["names"]["[P1]"]["lemma"], "остап")
        self.assertEqual(self.key["forward_sources"]["[SRC1]"], "Ivan Petrov")

    def test_reactions(self):
        single = [r for r in self.reacts if r["target_msg_id"] == "tg:10"]
        self.assertEqual(single, [{"target_msg_id": "tg:10", "target_sender": "A", "platform": "tg",
                                   "actor": "unknown", "actor_guess": "B", "emoji": "❤", "ts_utc": None}])
        both = sorted(r["actor"] for r in self.reacts if r["target_msg_id"] == "tg:15")
        self.assertEqual(both, ["A", "B"])


if __name__ == "__main__":
    unittest.main()
