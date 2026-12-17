"""Обезличивание текстов переписки.

Порядок: почта → ссылки (остаётся только домен) → телефоны → длинные числа → @ники →
адреса → имена. Имена ищутся тремя способами:

1. Словарь участников из конфига: все формы имён A и B (включая уменьшительные,
   латиницу, фамилию) → [A] и [B].
2. Морфология (pymorphy3, словарь OpenCorpora): слово, у которого первый разбор —
   имя, фамилия или отчество, либо слово с заглавной буквы не в начале предложения,
   у которого такой разбор вообще есть (и которое не топоним). Латиница
   транслитерируется и проверяется так же.
3. Стоп-лист и список публичных имён из конфига: частые слова, которые словарь
   ошибочно считает именами («че», «ии», «изи»), и известные люди и персонажи,
   которые не являются личными данными («Ницше», «Печорин»).

Каждое найденное имя третьего лица получает устойчивый псевдоним [P1], [P2]… по
нормальной форме; разные уменьшительные одного человека могут получить разные номера.
Ключ «псевдоним → формы» сохраняется отдельно и не должен лежать рядом с базой.

Без pymorphy3 работает только словарь участников и регулярные выражения.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from urllib.parse import urlparse

try:
    import pymorphy3
except ImportError:  # pragma: no cover
    pymorphy3 = None

NAMEY = {"Name", "Surn", "Patr"}

RE_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
RE_URL = re.compile(
    r"(?:https?://|www\.)[^\s<>\"]+|"
    r"\b(?:[a-z0-9-]+\.)+(?:com|ru|org|net|me|io|ly|gg|tv|be|su|by|ua|es|de|info|app|link|xyz|co|us|uk)"
    r"(?:/[^\s<>\"]*)?", re.I)
RE_PHONE = re.compile(r"(?<![\w+])\+?\d[\d\s\-()]{8,}\d(?!\w)")
RE_LONGNUM = re.compile(r"(?<!\w)\d{9,}(?!\w)")
RE_MENTION = re.compile(r"(?<![\w@])@[A-Za-z0-9_.]{3,}")
RE_AT_TOKEN = re.compile(r"\S*\w@\w\S*")  # логины, пароли и почта без домена вида x@y
RE_DATE_LIKE = re.compile(r"\d{4}-\d{2}-\d{2}|\d{2}-\d{2}-\d{4}|\d{4}\s*-\s*\d{4}")
STREET_WORD = (r"(?i:ул\.|улиц[аеуы]|пр-т\.?|просп\.|проспект[аеу]?|пер\.|переул(?:ок|ка|ке)|ш\.|шоссе"
               r"|бульвар[аеу]?|б-р|наб\.|набережн(?:ая|ой|ую)|пл\.|площад[ьи])(?!\w)")
HOUSE = r"(?:,?\s*(?:д\.|дом)?\s*\d+[а-яa-z]?(?:\s*(?:к|корп|стр)\.?\s*\d+)?)"
FLAT = r"(?:,?\s*(?i:кв\.?|квартира)\s*\d+)"
# улица + название с заглавной (+ дом, квартира) или улица + 1–2 слова + номер дома;
# «на улице туристы» и «проспективно» не трогаются
RE_STREET = re.compile(
    rf"(?<!\w){STREET_WORD}[ \t]*(?:[А-ЯЁA-Z][\w-]*(?:[ \t]+[А-ЯЁA-Z][\w-]*)?{HOUSE}?{FLAT}?"
    rf"|(?:[а-яё][\w-]*[ \t]+){{1,2}}(?:д\.?[ \t]*|дом[ \t]*)?\d+[а-яa-z]?{FLAT}?)")
RE_HOUSE = re.compile(r"(?<!\w)(?:д\.|дом)[ \t]*№?[ \t]*\d+[а-я]?(?:[ \t]*(?:к|корп|стр)\.?[ \t]*\d+)?", re.I)
RE_POSTCODE = re.compile(r"(?<![\d\w])\d{6}(?=,)")
RE_FLAT = re.compile(r"(?<!\w)(?:кв\.?|квартир[аеуы])\s*№?\s*\d+", re.I)
RE_WORD = re.compile(r"[A-Za-zА-Яа-яЁё]+")
SENT_END_CHARS = set(".!?…\n)(")


def is_sentence_initial(text: str, start: int) -> bool:
    """Слово стоит в начале предложения: перед ним (через пробелы) начало текста, конец
    предложения, скобка-смайлик или эмодзи."""
    i = start - 1
    while i >= 0 and text[i] in " \t":
        i -= 1
    return i < 0 or text[i] in SENT_END_CHARS or ord(text[i]) >= 0x2600

TRANSLIT = [("shch", "щ"), ("sch", "щ"), ("yo", "ё"), ("zh", "ж"), ("kh", "х"), ("ts", "ц"), ("ch", "ч"),
            ("sh", "ш"), ("yu", "ю"), ("ya", "я"), ("ye", "е"), ("a", "а"), ("b", "б"), ("v", "в"),
            ("w", "в"), ("g", "г"), ("d", "д"), ("e", "е"), ("z", "з"), ("i", "и"), ("y", "й"),
            ("k", "к"), ("l", "л"), ("m", "м"), ("n", "н"), ("o", "о"), ("p", "п"), ("r", "р"),
            ("s", "с"), ("t", "т"), ("u", "у"), ("f", "ф"), ("h", "х"), ("c", "к"), ("x", "кс"),
            ("q", "к"), ("j", "дж")]


ENGLISH_COMMON = set("""a an the and or but if so as at by for from in into of on onto to with without about
above below after before over under up down out off again then once here there when where why how all any both
each few more most other some such no nor not only own same than too very can will just should now is are was
were be been being have has had do does did i you he she it we they me him her us them my your his its our their
this that these those what which who whom yes yeah ok okay well good bad nice cool love like time day night king
queen pie gay man men girl boy baby honey sweet dear god jesus lord amor amore mon ma mi mio mia tu te de la le
les el los las un una uno des du et est sur pour avec dans see say said go get got make made take know think
want need feel look come came give gave tell told work call try ask use find leave put mean keep let begin seem
help talk turn start show hear play run move live believe hold bring happen write provide sit stand lose pay
meet include continue set learn change lead understand watch follow stop create speak read allow add spend grow
open walk win offer remember consider appear buy wait serve die send expect build stay fall cut reach kill remain
max mark rose grace hope faith joy dick bill will rich frank sunny bunny happy merry chase victor angel star
summer winter spring autumn may june july august april march monday sunday friday saturday new old big small
long little great high right left last first next best sorry please thanks thank hello hi hey bye wow omg lol
mood vibe vibes energy music song baby""".split())


RE_LAUGH = re.compile(r"(?:ха|ах|хп|пх){2,}|^[пз]?х[ахы]+$")
RE_STRETCH = re.compile(r"([а-яё])\1\1")
RE_SURNAME_END = re.compile(r"(?:ов|ова|овой|ову|овым|овых|овы|ев|ева|евой|евы|евых|ин|ина|иной|ину|ины|иных|ский|ская|ской|цкий|цкая|ко|ян|яна|ук|юк|ич|швили|дзе)$")
RE_DIM_SUFFIX = re.compile(
    r"(?:[аяоёеу]?(?:с|ш|ч|к|н|л|т|сь|нь|ль)?(?:ик|ок|ёк|ек|ос|ас|ус|юс|ичк|очк|ечк|оньк|еньк|ул|ус|уш|юш|ун|ён|онок|ёнок|ичек|очек|к|н|ш|ч|с)"
    r"[аяоуеиыйюё]{0,2}(?:м|х|ми|й|ю|ей|ой)?)")


def translit(word: str) -> str:
    w, out, i = word.lower(), [], 0
    while i < len(w):
        for lat, cyr in TRANSLIT:
            if w.startswith(lat, i):
                out.append(cyr)
                i += len(lat)
                break
        else:
            out.append(w[i])
            i += 1
    return "".join(out)


def domain_of(url: str) -> str:
    u = url if re.match(r"^[a-z]+://", url, re.I) else "http://" + url
    host = (urlparse(u).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


class Pseudonymizer:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.part = {}
        for label, p in cfg.get("participants", {}).items():
            for form in p.get("name_forms", []):
                self.part[form.lower().replace("ё", "е")] = label
            # отображаемые имена целиком, а не по словам: иначе обычное слово из ника («Котик Ёжик»)
            # маскировалось бы везде; отдельные формы имени задаются в name_forms / name_patterns
            for dn in p.get("display_names", []):
                self.part_display = getattr(self, "part_display", {})
                self.part_display[dn.lower()] = label
        # регулярки на все формы имени участника (уменьшительные, растянутые «машааа», латиница)
        self.part_rx = [(re.compile(rx, re.I), label)
                        for label, p in cfg.get("participants", {}).items()
                        for rx in p.get("name_patterns", [])]
        # третьи лица, которых словарь не знает (редкие фамилии и т.п.): регулярка → ключ псевдонима
        self.third_rx = [(re.compile(rx, re.I), key) for rx, key in cfg.get("third_party_patterns", {}).items()]
        self.stop = {w.lower().replace("ё", "е") for w in cfg.get("name_stoplist", [])}
        self.public = {w.lower().replace("ё", "е") for w in cfg.get("public_names", [])}
        self.min_name_score = cfg.get("min_name_score", 0.15)
        self.morph = pymorphy3.MorphAnalyzer() if pymorphy3 and cfg.get("use_morphology", True) else None
        self._cache: dict[tuple[str, bool], str | None] = {}
        self.lemma_forms: dict[str, Counter] = defaultdict(Counter)
        self.placeholder: dict[str, str] = {}
        self.seen_names: set[str] = set()
        self.lower_seen: set[str] = set()
        self.stats = Counter()

    # --- имена ---------------------------------------------------------------
    def _lemma_if_name(self, token: str, initial: bool) -> str | None:
        """Нормальная форма, если токен — имя/фамилия/отчество третьего лица; иначе None."""
        if self.morph is None or len(token) < 2:
            return None
        cap = token[0].isupper()
        key = (token.lower(), cap, initial)
        if key in self._cache:
            return self._cache[key]
        lw = token.lower()
        latin = bool(re.fullmatch(r"[a-z]+", lw))
        if latin:
            # латиница: только слово с заглавной, не из частых английских, длиной от 3,
            # и только если транслит однозначно имя по словарю
            if not cap or len(lw) < 3 or lw in ENGLISH_COMMON or (token.isupper() and len(token) <= 3):
                self._cache[key] = None
                return None
            lw = translit(lw)
        res = None
        if lw.replace("ё", "е") not in self.stop:
            res = self._decide(lw, cap, initial, latin)
        if res is not None and (res.replace("ё", "е") in self.public or res.replace("ё", "е") in self.stop):
            res = None
        self._cache[key] = res
        return res

    def _decide(self, lw: str, cap: bool, initial: bool, latin: bool) -> str | None:
        parses = self.morph.parse(lw)
        top = parses[0]
        namey = [p for p in parses if NAMEY & p.tag.grammemes]
        known = [p for p in namey if p.is_known]
        best = max((p.score for p in known), default=0.0)
        best_p = max(known, key=lambda p: p.score) if known else None
        geo = max((p.score for p in parses if "Geox" in p.tag.grammemes), default=0.0)
        if latin:
            # транслит латиницы: имя, если словарь знает такое имя (Sasha → саша)
            return best_p.normal_form if best_p is not None and best >= 0.05 else None
        if top.is_known and NAMEY & top.tag.grammemes:
            return None if (geo >= best and not cap) else top.normal_form
        if cap and best >= 0.5 and best >= geo:
            return best_p.normal_form  # имя и топоним равновероятны, заглавная буква решает
        if cap and not initial and best >= self.min_name_score and best > geo:
            return best_p.normal_form
        if not top.is_known and not RE_LAUGH.search(lw) and not RE_STRETCH.search(lw):
            if cap and not initial:
                # незнакомое слово с заглавной: фамилия с типичным окончанием или уверенное имя
                surn = [p for p in namey if "Surn" in p.tag.grammemes and p.score >= 0.12
                        and RE_SURNAME_END.search(lw)]
                names = [p for p in namey if "Name" in p.tag.grammemes and p.score >= 0.5]
                guess = surn or names
                # слово, которое в этой переписке пишут и со строчной («жиза», «рилзы»), — не имя
                if guess and lw not in self.lower_seen:
                    return max(guess, key=lambda p: p.score).normal_form
            dim = self._diminutive(lw)
            if dim:
                return dim
        return None

    def _diminutive(self, lw: str) -> str | None:
        """Уменьшительное от известного имени: остапчик → остап, вовчик → вова."""
        for k in range(len(lw) - 1, 3, -1):
            pref = lw[:k]
            if pref in self.stop:
                continue
            ps = self.morph.parse(pref)
            p = ps[0]
            if p.is_known and NAMEY & p.tag.grammemes and "Name" in p.tag.grammemes and p.score >= 0.5:
                rest = lw[k:]
                lemma = p.normal_form
                stem_ok = pref in (lemma, lemma[:-1])
                # только от имён, которые в этой переписке уже встречались как имена
                if stem_ok and lemma in self.seen_names and RE_DIM_SUFFIX.fullmatch(rest):
                    return lemma
                return None
        return None

    def prime(self, texts) -> None:
        """Первый проход: собрать имена, которые реально встречаются в переписке.
        Нужен, чтобы уменьшительные («остапчик») узнавались и до первого полного имени."""
        saved = (dict(self._cache), Counter(self.stats))
        for t in texts:
            if t:
                self.mask(t)
                for m in RE_WORD.finditer(t):
                    w = m.group(0)
                    if w[0].islower():
                        self.lower_seen.add(w)
        self.seen_names = set(self.lemma_forms)
        self.lemma_forms = defaultdict(Counter)
        self._cache, self.stats = {}, Counter()

    def _name_sub(self, text: str, participants_only: bool) -> str:
        out, pos = [], 0
        for m in RE_WORD.finditer(text):
            tok = m.group(0)
            low = tok.lower().replace("ё", "е")
            label = self.part.get(low) or next((lb for rx, lb in self.part_rx if rx.fullmatch(low)), None)
            repl = None
            if not label and not participants_only:
                tkey = next((k for rx, k in self.third_rx if rx.fullmatch(low)), None)
                if tkey:
                    self.lemma_forms[tkey][low] += 1
                    out.append(text[pos:m.start()])
                    out.append(self.placeholder.get(tkey) or f"[P?{tkey}]")
                    pos = m.end()
                    self.stats["name_other"] += 1
                    continue
            if label:
                repl = f"[{label}]"
                self.stats[f"name_{label}"] += 1
            elif not participants_only:
                initial = is_sentence_initial(text, m.start())
                lemma = self._lemma_if_name(tok, initial)
                if lemma:
                    self.lemma_forms[lemma][low] += 1
                    repl = self.placeholder.get(lemma) or f"[P?{lemma}]"
                    self.stats["name_other"] += 1
            if repl:
                out.append(text[pos:m.start()])
                out.append(repl)
                pos = m.end()
        out.append(text[pos:])
        return "".join(out)

    # --- всё вместе ------------------------------------------------------------
    def mask(self, text: str | None, participants_only: bool = False) -> str | None:
        if not text:
            return text
        t = text
        for dn, label in sorted(getattr(self, "part_display", {}).items(), key=lambda x: -len(x[0])):
            if len(dn) > 2:
                t = re.sub(r"(?<!\w)" + re.escape(dn) + r"(?!\w)", f"[{label}]", t, flags=re.I)
        t = RE_EMAIL.sub(lambda m: self._count("email", "[EMAIL]"), t)
        t = RE_URL.sub(lambda m: self._count("url", f"[URL:{domain_of(m.group(0))}]"), t)
        t = RE_PHONE.sub(lambda m: m.group(0) if RE_DATE_LIKE.fullmatch(m.group(0).strip())
                         else self._count("phone", "[PHONE]"), t)
        t = RE_LONGNUM.sub(lambda m: self._count("number", "[NUM]"), t)
        t = RE_MENTION.sub(lambda m: self._count("mention", "[USER]"), t)
        t = RE_AT_TOKEN.sub(lambda m: self._count("mention", "[USER]"), t)
        t = RE_STREET.sub(lambda m: self._count("address", "[ADDR]"), t)
        t = RE_FLAT.sub(lambda m: self._count("address", "[ADDR]"), t)
        t = RE_HOUSE.sub(lambda m: self._count("address", "[ADDR]"), t)
        t = RE_POSTCODE.sub(lambda m: self._count("address", "[ADDR]"), t)
        # плейсхолдеры [URL:домен] и т.п. не трогаем при поиске имён
        parts = re.split(r"(\[[A-Z]+(?::[^\]]*)?\])", t)
        return "".join(p if i % 2 else self._name_sub(p, participants_only) for i, p in enumerate(parts))

    def _count(self, kind: str, repl: str) -> str:
        self.stats[kind] += 1
        return repl

    def finalize(self, texts_holder) -> None:
        """Второй проход: временные [P?лемма] → [P1], [P2]… по убыванию частоты.
        texts_holder — функция, которая применяет замену ко всем сохранённым строкам."""
        order = sorted(self.lemma_forms, key=lambda l: (-sum(self.lemma_forms[l].values()), l))
        self.placeholder = {l: f"[P{i}]" for i, l in enumerate(order, start=1)}
        rx = re.compile(r"\[P\?([^\]]+)\]")
        texts_holder(lambda s: rx.sub(lambda m: self.placeholder[m.group(1)], s) if s else s)

    def key(self) -> dict:
        """Ключ для повторной идентификации. Хранить отдельно от базы."""
        return {ph: {"lemma": l, "forms": dict(self.lemma_forms[l].most_common())}
                for l, ph in self.placeholder.items()}
