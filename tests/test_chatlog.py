"""Тесты на синтетических данных. Реальная переписка в репозиторий не попадает."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "ingest"))
import chatlog  # noqa: E402

CFG = {
    "timezone": "Europe/Moscow",
    "participants": {
        "A": {"telegram_ids": ["user1"], "instagram_names": ["alpha"]},
        "B": {"telegram_ids": ["user2"], "instagram_names": ["beta"]},
    },
    "mask_names": {"Маш": "[B]", "Петр": "[P1]", "Пет": "[P1]"},
    "session_gap_hours": 2,
    "cross_platform_dup_seconds": 120,
}

T0 = 1_760_000_000  # секунды UTC

TG = {
    "name": "beta", "type": "personal_chat", "id": 42,
    "messages": [
        {"id": 1, "type": "message", "date": "x", "date_unixtime": str(T0), "from": "alpha", "from_id": "user1",
         "text": "Машенька, привет! звони +7 912 345-67-89", "text_entities": [
             {"type": "plain", "text": "Машенька, привет! звони "}, {"type": "phone", "text": "+7 912 345-67-89"}]},
        {"id": 2, "type": "message", "date": "x", "date_unixtime": str(T0 + 60), "from": "beta", "from_id": "user2",
         "text": "", "media_type": "voice_message", "duration_seconds": 14, "reply_to_message_id": 1,
         "reactions": [{"type": "emoji", "count": 1, "emoji": "❤", "recent": [{"from": "alpha", "from_id": "user1", "date": "x"}]}]},
        {"id": 3, "type": "service", "date": "x", "date_unixtime": str(T0 + 120), "actor": "alpha", "actor_id": "user1",
         "action": "phone_call", "duration_seconds": 300, "discard_reason": "hangup"},
        {"id": 4, "type": "message", "date": "x", "date_unixtime": str(T0 + 4 * 3600), "from": "alpha", "from_id": "user1",
         "text": ["смотри ", {"type": "link", "text": "https://example.com/x"}], "edited": "x"},
        {"id": 5, "type": "message", "date": "x", "date_unixtime": str(T0 + 4 * 3600 + 30), "from": "alpha", "from_id": "user1",
         "text": "ты где сейчас?", "text_entities": [{"type": "plain", "text": "ты где сейчас?"}]},
    ],
}


def mojibake(s: str) -> str:
    return s.encode("utf-8").decode("latin-1")


IG = {
    "participants": [{"name": "alpha"}, {"name": "beta"}],
    "messages": [  # IG хранит в обратном порядке
        {"sender_name": "alpha", "timestamp_ms": (T0 + 4 * 3600 + 60) * 1000, "content": mojibake("ты где сейчас?")},
        {"sender_name": "beta", "timestamp_ms": (T0 + 30) * 1000, "content": mojibake("Петя придёт"),
         "reactions": [{"reaction": mojibake("😂"), "actor": "alpha"}]},
        {"sender_name": "beta", "timestamp_ms": (T0 + 90) * 1000, "content": "beta sent an attachment.",
         "photos": [{"uri": "x"}]},
        {"sender_name": "alpha", "timestamp_ms": (T0 + 100) * 1000, "content": "Liked a message"},
    ],
}


class ChatlogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "tg.json").write_text(json.dumps(TG, ensure_ascii=False), encoding="utf-8")
        thread = self.tmp / "ig" / "beta_123"
        thread.mkdir(parents=True)
        (thread / "message_1.json").write_text(json.dumps(IG), encoding="utf-8")
        (thread / "message_2.json").write_text(json.dumps(IG), encoding="utf-8")  # пересечение файлов
        (self.tmp / "cfg.json").write_text(json.dumps(CFG, ensure_ascii=False), encoding="utf-8")
        chatlog.main(["--config", str(self.tmp / "cfg.json"), "--telegram", str(self.tmp / "tg.json"),
                      "--instagram", str(thread), "--out", str(self.tmp / "out")])
        lines = (self.tmp / "out" / "messages.jsonl").read_text(encoding="utf-8").splitlines()
        self.msgs = [json.loads(x) for x in lines]
        self.by_id = {m["msg_id"]: m for m in self.msgs}
        self.reacts = [json.loads(x) for x in (self.tmp / "out" / "reactions.jsonl").read_text(encoding="utf-8").splitlines()]

    def test_sorted_and_ig_dedup_between_files(self):
        self.assertEqual(len(self.msgs), 5 + 4)
        epochs = [m["epoch"] for m in self.msgs]
        self.assertEqual(epochs, sorted(epochs))

    def test_redaction(self):
        t = self.by_id["tg:1"]["text"]
        self.assertEqual(t, "[B], привет! звони [PHONE]")
        self.assertEqual(self.by_id["tg:4"]["text"], "смотри [URL]")
        ig = [m for m in self.msgs if m["platform"] == "ig" and m["sender"] == "B" and m["type"] == "text"][0]
        self.assertEqual(ig["text"], "[P1] придёт")  # mojibake починен и имя замаскировано
        dump = (self.tmp / "out" / "messages.jsonl").read_text(encoding="utf-8")
        for leak in ("Маш", "912", "example.com", "Пет"):
            self.assertNotIn(leak, dump)

    def test_types_and_fields(self):
        v = self.by_id["tg:2"]
        self.assertEqual((v["type"], v["sender"], v["duration_s"], v["reply_to"]), ("voice", "B", 14, "tg:1"))
        self.assertEqual(self.by_id["tg:3"]["type"], "call")
        self.assertTrue(self.by_id["tg:4"]["edited"])
        types = {m["type"] for m in self.msgs if m["platform"] == "ig"}
        self.assertTrue({"photo", "like", "text"} <= types, types)
        self.assertTrue(self.by_id["tg:1"]["ts_local"].endswith("+03:00"))

    def test_cross_platform_dup(self):
        dups = [m for m in self.msgs if m["dup_of"]]
        self.assertEqual(len(dups), 1)
        self.assertEqual(dups[0]["platform"], "ig")
        self.assertEqual(dups[0]["dup_of"], "tg:5")

    def test_sessions_span_platforms(self):
        s = {m["msg_id"]: m["session_id"] for m in self.msgs}
        self.assertEqual(s["tg:1"], 0)
        ig_photo = [m for m in self.msgs if m["type"] == "photo"][0]
        self.assertEqual(ig_photo["session_id"], 0)  # IG-фото внутри TG-сессии
        self.assertEqual(s["tg:4"], 1)
        like = [m for m in self.msgs if m["type"] == "like"][0]
        self.assertIsNone(like["session_id"])

    def test_reactions(self):
        self.assertEqual(len(self.reacts), 2 * 1)  # tg ❤ + ig 😂 (дубль файла отброшен)
        ig = [r for r in self.reacts if r["platform"] == "ig"][0]
        self.assertEqual((ig["emoji"], ig["actor"]), ("😂", "A"))


if __name__ == "__main__":
    unittest.main()
