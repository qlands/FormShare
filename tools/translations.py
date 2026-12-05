"""FormShare's translations: catalogs from the source, DeepL for the gaps, and
a page for the Spanish review (2026-11-24).

The catalogs under formshare/locale are kept in this repository: POEditor
no longer exports them. Spanish comes from English through DeepL, and a
person reviews it in a page of its own. French and Portuguese come from the
reviewed Spanish, and Ukrainian from English, unreviewed. The terms the
catalogs already use are a DeepL glossary (tools/translation_terms.csv), so
the new messages say "asistente", "справа" or "référentiel" as the old ones
do.

Run it with the virtualenv's Python, from the repository:

    ../env_formshare3/bin/python3 tools/translations.py update
        the catalogs follow the source: new messages are added, empty,
        and messages gone from the source are removed
    ../env_formshare3/bin/python3 tools/translations.py status
    ../env_formshare3/bin/python3 tools/translations.py review [--limit N]
        DeepL's Spanish for every message without one, in a file to review
        (docs/translations/review-es.json) with the page that reviews it
        (docs/translations/review.html, from tools/translation_review.html):
        each message with the lines around it, the sentence the page
        makes of it, and the messages near it
    ../env_formshare3/bin/python3 tools/translations.py import [review file]
        the messages reviewed (Forward passed them) go into the Spanish
        catalog
    ../env_formshare3/bin/python3 tools/translations.py translate fr pt uk
        French and Portuguese from the reviewed Spanish, Ukrainian from
        English, into their catalogs
    ../env_formshare3/bin/python3 tools/translations.py check
    ../env_formshare3/bin/python3 tools/translations.py compile
    ../env_formshare3/bin/python3 tools/translations.py usage

The DeepL key is read from docs/deepl_key.txt, or from the file that
DEEPL_KEY_FILE names, and is never printed. DeepL's answers are cached, and
the review file written, in docs/translations, which git ignores with the
rest of docs/.
"""

import argparse
import csv
import datetime
import hashlib
import html
import io
import json
import os
import random
import re
import shutil
import string
import subprocess
import sys
import time

import requests
from babel.messages.pofile import read_po, write_po

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCALE = os.path.join(REPO, "formshare", "locale")
TEMPLATE = os.path.join(LOCALE, "formshare.pot")
DOMAIN = "formshare"
LANGUAGES = ["es", "fr", "pt", "uk"]
CATALOGS = LANGUAGES + ["en"]
WORK = os.path.join(REPO, "docs", "translations")
TERMS = os.path.join(REPO, "tools", "translation_terms.csv")
GLOSSARY_NAME = "FormShare interface"

# Where each language comes from, and how DeepL is to say it. The catalogs
# address the person formally in Spanish and French (usted, vous), and in
# Brazilian Portuguese with "você".
SOURCE = {"es": "en", "fr": "es", "pt": "es", "uk": "en"}
DEEPL_LANG = {"en": "EN", "es": "ES", "fr": "FR", "pt": "PT-BR", "uk": "UK"}
FORMALITY = {
    "es": "prefer_more",
    "fr": "prefer_more",
    "pt": "prefer_less",
    "uk": "prefer_more",
}

# What DeepL reads with every text, and does not translate nor bill
CONTEXT = (
    "Interface text of FormShare, a web platform where an organization's "
    "projects collect survey data with forms on phones (the app FormShare "
    "Collect), clean the data and follow cases (people, households, schools) "
    "over time. Assistants are the people who collect the data; a submission "
    "is a filled form; a form's repository is its database; a published list "
    "sends cases to the phones; a property is a value kept on a case; an "
    "action changes a case when a form arrives. Words in curly braces are "
    "placeholders and stay as they are."
)

PLACEHOLDER = re.compile(r"\{[^{}]*\}")
TAG = re.compile(r"</?([A-Za-z][A-Za-z0-9]*)")


# ------------------------------------------------------------------ messages


def key_of(msgid):
    """A message's key in the review file: its English, hashed."""
    if isinstance(msgid, (list, tuple)):
        msgid = "\x00".join(msgid)
    return hashlib.sha1(msgid.encode("utf-8")).hexdigest()[:12]


def _escape(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _unescape(text):
    return (
        text.replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
        .replace("&apos;", "'")
        .replace("&amp;", "&")
    )


def protect(text):
    """The text as DeepL is to read it, and its placeholders.

    It is XML: each placeholder goes in an <x> tag that DeepL leaves as it
    is (ignore_tags), numbered as it comes, and the rest is escaped."""
    parts, found, last = [], [], 0
    for match in PLACEHOLDER.finditer(text):
        parts.append(_escape(text[last : match.start()]))
        parts.append('<x id="%d">%s</x>' % (len(found), _escape(match.group(0))))
        found.append(match.group(0))
        last = match.end()
    parts.append(_escape(text[last:]))
    return "".join(parts), found


def _positional(placeholder):
    """Whether a placeholder takes the next positional argument: {}, {:,}."""
    return placeholder[1:2] in ("}", ":", "!")


def restore(translated, found):
    """DeepL's translation of a protected text, with its placeholders back.

    A translation may put positional placeholders in another order, as a
    sentence of another language needs: those are then numbered by their
    place in the English ({} becomes {0}, {1}), which format() reads as the
    English means them."""
    order = []

    def hold(match):
        order.append(int(match.group(1)))
        return "\x00%s\x00" % match.group(1)

    body = _unescape(re.sub(r'<x id="(\d+)">.*?</x>', hold, translated, flags=re.S))
    number, position = {}, 0
    for index, placeholder in enumerate(found):
        if _positional(placeholder):
            number[index] = position
            position += 1
    moved = [i for i in order if i in number]
    reordered = moved != sorted(moved)

    def put(match):
        index = int(match.group(1))
        if index >= len(found):
            # A tag DeepL made up: dropped, and check() names what is missing
            return ""
        placeholder = found[index]
        if reordered and index in number:
            return "{%d%s" % (number[index], placeholder[1:])
        return placeholder

    return re.sub(r"\x00(\d+)\x00", put, body)


def fields(text):
    """A format string's placeholders, as (name, spec, conversion), sorted;
    positional ones are numbered. None when the text is not a format string,
    "mixed" when it numbers some and not others."""
    try:
        parsed = list(string.Formatter().parse(text))
    except ValueError:
        return None
    found, auto, numbered, automatic = [], 0, False, False
    for _literal, name, spec, conversion in parsed:
        if name is None:
            continue
        if name == "":
            if numbered:
                return "mixed"
            automatic = True
            name = str(auto)
            auto += 1
        elif name.isdigit():
            if automatic:
                return "mixed"
            numbered = True
        found.append((name, spec or "", conversion or ""))
    return sorted(found)


def problem(msgid, msgstr):
    """What is wrong with a translation, or None: its placeholders must be
    the English's (they may move), and so must its HTML tags."""
    expected = fields(msgid)
    if expected is None or expected == "mixed":
        if sorted(PLACEHOLDER.findall(msgid)) != sorted(PLACEHOLDER.findall(msgstr)):
            return "the words in braces differ from the English"
    else:
        got = fields(msgstr)
        if got is None:
            return "a brace is not closed"
        if got == "mixed":
            return "{} and {0} cannot be mixed: number all of them, or none"
        if got != expected:
            wanted = sorted(PLACEHOLDER.findall(msgid))
            return "the placeholders must be {}, as in the English".format(
                " ".join(wanted) if wanted else "none"
            )
    if sorted(TAG.findall(msgid)) != sorted(TAG.findall(msgstr)):
        return "the HTML tags differ from the English"
    return None


def where(message):
    """Where a message is used, shortly: its first two files."""
    paths = []
    for path, _line in message.locations:
        path = path.replace("formshare/templates/", "").replace("formshare/", "")
        if path not in paths:
            paths.append(path)
    shown = ", ".join(paths[:2])
    return shown + (" and {} more".format(len(paths) - 2) if len(paths) > 2 else "")


# ------------------------------------------------------------------ catalogs


def catalog_path(language):
    return os.path.join(LOCALE, language, "LC_MESSAGES", DOMAIN + ".po")


def read_catalog(language, path=None):
    with open(path or catalog_path(language), "rb") as a_file:
        return read_po(a_file, locale=language, domain=DOMAIN)


def _serialized(catalog, when):
    catalog.header_comment = "# FormShare's interface, kept with tools/translations.py"
    catalog.fuzzy = False
    catalog.project = "FormShare"
    catalog.version = "3"
    catalog.msgid_bugs_address = "https://github.com/qlands/FormShare/issues"
    catalog.last_translator = "tools/translations.py"
    catalog.language_team = str(catalog.locale or "")
    catalog.creation_date = when
    catalog.revision_date = when
    buffer = io.BytesIO()
    write_po(buffer, catalog, width=None, include_lineno=False, ignore_obsolete=True)
    return buffer.getvalue()


def write_catalog(language, catalog, path=None):
    """One line per message, as the catalogs have always been, and no line
    numbers, so that a change elsewhere in a file moves nothing here. A
    catalog whose messages did not change is left as it is, its date too."""
    path = path or catalog_path(language)
    previous = None
    if os.path.exists(path):
        with open(path, "rb") as a_file:
            previous = a_file.read()
        stamp = read_po(
            io.BytesIO(previous), locale=language, domain=DOMAIN
        ).revision_date
        if (
            isinstance(stamp, datetime.datetime)
            and _serialized(catalog, stamp) == previous
        ):
            return False
    content = _serialized(
        catalog, datetime.datetime.now().astimezone().replace(microsecond=0)
    )
    with open(path, "wb") as a_file:
        a_file.write(content)
    return True


def extract(output=TEMPLATE):
    """The template, from the source, as babel.cfg says."""
    command = [
        sys.executable,
        "-m",
        "babel.messages.frontend",
        "extract",
        "-F",
        "babel.cfg",
        "-k",
        "__:1,2",
        "-k",
        "L_",
        "--no-wrap",
        "-o",
        output,
        "formshare",
    ]
    done = subprocess.run(command, cwd=REPO, capture_output=True, text=True)
    if done.returncode != 0:
        raise SystemExit("The extraction failed:\n" + done.stderr[-2000:])
    with open(output, "rb") as a_file:
        return read_po(a_file)


def update_catalog(catalog, template):
    """The catalog with the template's messages: new ones added, empty;
    those gone from the source removed. No fuzzy guesses: a new message is
    translated, never borrowed from a similar one."""
    catalog.update(
        template,
        no_fuzzy_matching=True,
        update_header_comment=False,
        update_creation_date=False,
    )
    return catalog


def untranslated(catalog):
    return [
        message
        for message in catalog
        if message.id
        and (
            not message.string
            if isinstance(message.id, str)
            else not all(message.string)
        )
    ]


def update(quiet=False):
    template = extract()
    for language in CATALOGS:
        write_catalog(language, update_catalog(read_catalog(language), template))
    if not quiet:
        print("{} messages in the source".format(sum(1 for m in template if m.id)))
    return template


# ------------------------------------------------------------------ DeepL


class DeepLError(Exception):
    pass


class QuotaReached(DeepLError):
    pass


def read_key():
    path = os.environ.get("DEEPL_KEY_FILE", os.path.join(REPO, "docs", "deepl_key.txt"))
    try:
        with open(path) as a_file:
            key = a_file.read().strip()
    except OSError:
        raise SystemExit(
            "No DeepL key: put it in {} or name its file in DEEPL_KEY_FILE".format(path)
        )
    if not key:
        raise SystemExit("The DeepL key file is empty: {}".format(path))
    return key


class DeepL:
    """The calls of DeepL's API the catalogs need. Its answers are cached:
    the same text is never paid for twice."""

    RETRY = (429, 500, 502, 503, 504, 529)
    BATCH_TEXTS = 50
    BATCH_BYTES = 64 * 1024

    def __init__(self, key, session=None, cache_path=None, sleep=time.sleep):
        # A key of the free plan ends in ":fx"
        self.base = (
            "https://api-free.deepl.com"
            if key.endswith(":fx")
            else "https://api.deepl.com"
        )
        self.session = session or requests.Session()
        self.headers = {"Authorization": "DeepL-Auth-Key " + key}
        self.cache_path = cache_path
        self.cache = {}
        if cache_path and os.path.exists(cache_path):
            with open(cache_path, encoding="utf-8") as a_file:
                self.cache = json.load(a_file)
        self.sleep = sleep
        self.billed = 0

    def save(self):
        if self.cache_path:
            os.makedirs(os.path.dirname(self.cache_path), exist_ok=True)
            with open(self.cache_path, "w", encoding="utf-8") as a_file:
                json.dump(self.cache, a_file, ensure_ascii=False, indent=0)

    def request(self, method, path, payload=None):
        response = None
        for attempt in range(6):
            response = self.session.request(
                method,
                self.base + path,
                json=payload,
                headers=self.headers,
                timeout=120,
            )
            if response.status_code in self.RETRY:
                wait = response.headers.get("Retry-After")
                try:
                    wait = float(wait)
                except (TypeError, ValueError):
                    wait = 2**attempt + random.random()
                self.sleep(wait)
                continue
            if response.status_code == 456:
                raise QuotaReached(
                    "DeepL's character quota is used up: see tools/translations.py usage"
                )
            if response.status_code >= 400:
                raise DeepLError(
                    "DeepL answered {}: {}".format(
                        response.status_code, _message(response)
                    )
                )
            if not response.content:
                return {}
            return response.json()
        raise DeepLError("DeepL kept answering {}".format(response.status_code))

    def usage(self):
        return self.request("GET", "/v2/usage")

    def translate(
        self, texts, source, target, glossary=None, formality=None, context=None
    ):
        """texts (protected) in the target language, in their order."""
        glossary_id, terms = glossary or (None, "")
        keys = [
            hashlib.sha256(
                json.dumps([source, target, formality, terms, context, text]).encode(
                    "utf-8"
                )
            ).hexdigest()
            for text in texts
        ]
        result = [self.cache.get(k) for k in keys]
        missing = [i for i, value in enumerate(result) if value is None]
        for batch in _batches(missing, texts, self.BATCH_TEXTS, self.BATCH_BYTES):
            payload = {
                "text": [texts[i] for i in batch],
                "source_lang": source,
                "target_lang": target,
                "tag_handling": "xml",
                "ignore_tags": ["x"],
                "preserve_formatting": True,
                "model_type": "prefer_quality_optimized",
            }
            if formality:
                payload["formality"] = formality
            if glossary_id:
                payload["glossary_id"] = glossary_id
            if context:
                payload["context"] = context
            answer = self.request("POST", "/v2/translate", payload)
            for i, item in zip(batch, answer["translations"]):
                result[i] = item["text"]
                self.cache[keys[i]] = item["text"]
                self.billed += len(texts[i])
            self.save()
        return result

    def glossary(self, name, dictionaries):
        """A multilingual glossary made anew: the old one of that name is
        deleted. dictionaries: [(source, target, [(term, translation)])]."""
        listing = self.request("GET", "/v3/glossaries")
        for old in listing.get("glossaries", []):
            if old.get("name") == name:
                self.request("DELETE", "/v3/glossaries/" + old["glossary_id"])
        payload = {
            "name": name,
            "dictionaries": [
                {
                    "source_lang": source,
                    "target_lang": target,
                    "entries": "\n".join("{}\t{}".format(a, b) for a, b in entries),
                    "entries_format": "tsv",
                }
                for source, target, entries in dictionaries
            ],
        }
        return self.request("POST", "/v3/glossaries", payload)["glossary_id"]


def _message(response):
    try:
        body = response.json()
    except ValueError:
        return response.text[:300]
    error = body.get("error")
    if isinstance(error, dict):
        error = error.get("message")
    return body.get("message") or error or ""


def _batches(indices, texts, most, size):
    batch, used = [], 0
    for i in indices:
        length = len(texts[i].encode("utf-8")) + 8
        if batch and (len(batch) >= most or used + length > size):
            yield batch
            batch, used = [], 0
        batch.append(i)
        used += length
    if batch:
        yield batch


def read_terms(path=TERMS):
    with open(path, encoding="utf-8", newline="") as a_file:
        return list(csv.DictReader(a_file))


def dictionaries(terms):
    """The glossary's dictionaries: English to Spanish and to Ukrainian, and
    Spanish to French and to Portuguese, as each language is made."""
    pairs = [("en", "es"), ("en", "uk"), ("es", "fr"), ("es", "pt")]
    made = []
    for source, target in pairs:
        entries, seen = [], set()
        for row in terms:
            a, b = (row.get(source) or "").strip(), (row.get(target) or "").strip()
            if a and b and a.lower() not in seen:
                seen.add(a.lower())
                entries.append((a, b))
        made.append((source, target, entries))
    return made


def glossary(deepl, force=False):
    """(glossary id, a hash of its terms): made again when the terms change."""
    terms = read_terms()
    digest = hashlib.sha256(
        json.dumps(terms, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]
    state_path = os.path.join(WORK, "state.json")
    state = {}
    if os.path.exists(state_path):
        with open(state_path, encoding="utf-8") as a_file:
            state = json.load(a_file)
    if not force and state.get("terms") == digest and state.get("glossary_id"):
        return state["glossary_id"], digest
    glossary_id = deepl.glossary(GLOSSARY_NAME, dictionaries(terms))
    os.makedirs(WORK, exist_ok=True)
    with open(state_path, "w", encoding="utf-8") as a_file:
        json.dump({"glossary_id": glossary_id, "terms": digest}, a_file)
    return glossary_id, digest


def connect():
    return DeepL(read_key(), cache_path=os.path.join(WORK, "deepl_cache.json"))


def translate_texts(deepl, texts, source, target, glossary_pair):
    """texts in the target language, their placeholders protected and put
    back. A text with nothing to translate comes back as it is."""
    protected = [protect(text) for text in texts]
    asked = [
        i
        for i, (xml, _found) in enumerate(protected)
        if re.search(r"[^\W\d_]", re.sub(r"<x[^>]*>.*?</x>", "", xml))
    ]
    answers = deepl.translate(
        [protected[i][0] for i in asked],
        DEEPL_LANG[source],
        DEEPL_LANG[target],
        glossary=glossary_pair,
        formality=FORMALITY.get(target),
        context=CONTEXT,
    )
    result = list(texts)
    for i, answer in zip(asked, answers):
        result[i] = straight_quotes(restore(answer, protected[i][1]))
    return result


# DeepL writes each language's own quotation marks, and adds some the
# English does not have; the catalogs have always kept straight ones.
QUOTED = re.compile(r"[«“„]\s*(.*?)\s*[»”“]", re.S)


def straight_quotes(text):
    return QUOTED.sub(lambda match: '"{}"'.format(match.group(1)), text)


# ------------------------------------------------------------------ review

REVIEW = os.path.join(WORK, "review-es.json")
APP = os.path.join(REPO, "tools", "translation_review.html")
WINDOW = 3  # source lines shown above and below a message
SHOWN_PLACES = 3  # places of a message with their context
NEARBY = 3  # messages of the same file shown before and after

JINJA = re.compile(r"\{\{(.*?)\}\}|\{%.*?%\}|\{#.*?#\}|<[^>]*>", re.S)
LITERAL = re.compile(r"""_\(\s*(['"])((?:\\.|(?!\1).)*)\1""", re.S)
BLOCK = re.compile(
    r"</?(p|div|br|li|h[1-6]|tr|td|th|ul|ol|table|label|button|option|select|hr)\b",
    re.I,
)


def _unquote(literal):
    return re.sub(
        r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), literal
    )


def short_path(path):
    return path.replace("formshare/templates/", "").replace("formshare/", "")


def reading(text):
    """A template's lines as the page reads them, in parts: {"t": text},
    {"m": key, "en": English} for a message, {"v": expression} for a value
    the page fills in, and {"br": 1} where a block of the page ends. Tags,
    statements and comments are left out."""
    parts = []

    def add(value):
        value = re.sub(r"\s+", " ", html.unescape(value))
        if not value:
            return
        if parts and "t" in parts[-1]:
            parts[-1]["t"] += value
        else:
            parts.append({"t": value})

    last = 0
    for match in JINJA.finditer(text):
        add(text[last : match.start()])
        token = match.group(0)
        if token.startswith("{{"):
            literal = LITERAL.search(match.group(1))
            if literal:
                english = _unquote(literal.group(2))
                parts.append({"m": key_of(english), "en": english})
            else:
                parts.append({"v": match.group(1).split("|")[0].strip()[:40]})
        elif (token.startswith("<") and BLOCK.match(token)) or re.match(
            r"\{%-?\s*(else|elif)\b", token
        ):
            # A block of the page ends, or another branch of an if begins
            if parts and "br" not in parts[-1]:
                parts.append({"br": 1})
        last = match.end()
    add(text[last:])
    while parts and ("br" in parts[0] or parts[0].get("t", "x").strip() == ""):
        parts.pop(0)
    while parts and ("br" in parts[-1] or parts[-1].get("t", "x").strip() == ""):
        parts.pop()
    return parts


def _lines(path, cache):
    if path not in cache:
        try:
            with open(os.path.join(REPO, path), encoding="utf-8") as a_file:
                cache[path] = a_file.read().split("\n")
        except OSError:
            cache[path] = []
    return cache[path]


def snippet(path, line, cache):
    """The lines around a place of a message, and, for a template, how the
    page reads them."""
    lines = _lines(path, cache)
    if not lines or not line:
        return None
    first, last = max(1, line - WINDOW), min(len(lines), line + WINDOW)
    window = [lines[number - 1].rstrip()[:400] for number in range(first, last + 1)]
    # Without the indentation they share, so that a line fits the page
    indent = min(
        (len(text) - len(text.lstrip()) for text in window if text.strip()), default=0
    )
    shown = {
        "file": short_path(path),
        "line": line,
        "code": [[first + i, text[indent:]] for i, text in enumerate(window)],
    }
    if path.endswith(".jinja2"):
        shown["reading"] = reading("\n".join(lines[first - 1 : last]))
    return shown


def nearby(template, cache):
    """{file: [(line, msgid)]}, every message of the source in the order
    the page reads them: by line, and inside a line by where it starts."""
    by_file = {}
    for message in template:
        if not message.id or not isinstance(message.id, str):
            continue
        for path, line in message.locations:
            by_file.setdefault(path, []).append((line or 0, message.id))
    for path, places in by_file.items():
        lines = _lines(path, cache)

        def place(item):
            number, msgid = item
            text = lines[number - 1] if 0 < number <= len(lines) else ""
            found = text.find(msgid[:40])
            return number, found if found >= 0 else len(text), msgid

        places.sort(key=place)
    return by_file


def review_entries(messages, spanish, template, catalog):
    """The review file's entries, and the Spanish already in the catalog of
    the messages their context names."""
    placed = {m.id: m for m in template if m.id}
    cache = {}
    files = nearby(template, cache)
    entries, named = [], set()
    for message, text in zip(messages, spanish):
        locations = (placed.get(message.id) or message).locations
        context = []
        for path, line in locations[:SHOWN_PLACES]:
            shown = snippet(path, line, cache)
            if shown:
                context.append(shown)
                named.update(
                    part["m"] for part in shown.get("reading", []) if "m" in part
                )
        around = []
        if locations:
            path, line = locations[0]
            places = files.get(path, [])
            here = (
                places.index((line or 0, message.id))
                if (line or 0, message.id) in places
                else 0
            )
            for number, msgid in places[max(0, here - NEARBY) : here + NEARBY + 1]:
                around.append({"m": key_of(msgid), "en": msgid, "line": number})
                named.add(key_of(msgid))
        entries.append(
            {
                "key": key_of(message.id),
                "english": message.id,
                "deepl": text,
                "spanish": text,
                "reviewed": False,
                "check": problem(message.id, text) or "",
                "where": [
                    "{}:{}".format(short_path(path), line) if line else short_path(path)
                    for path, line in locations
                ],
                "context": context,
                "nearby": around,
            }
        )
    keys = {entry["key"] for entry in entries}
    known = {}
    for message in catalog:
        if message.id and isinstance(message.id, str) and message.string:
            key = key_of(message.id)
            if key in named and key not in keys:
                known[key] = message.string
    return entries, known


def read_review(path=REVIEW):
    with open(path, encoding="utf-8") as a_file:
        return json.load(a_file)


def write_review(entries, known, path=REVIEW):
    """The review file, keeping what was already reviewed or edited in it:
    a message whose English is the same keeps its Spanish."""
    kept = {}
    if os.path.exists(path):
        for entry in read_review(path).get("entries", []):
            kept[entry["key"]] = entry
    for entry in entries:
        old = kept.get(entry["key"])
        if old and old.get("english") == entry["english"]:
            entry["spanish"] = old.get("spanish", entry["spanish"])
            entry["reviewed"] = bool(old.get("reviewed"))
    data = {
        "language": "es",
        "made": datetime.datetime.now().astimezone().replace(microsecond=0).isoformat(),
        "entries": entries,
        "known": known,
    }
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as a_file:
        json.dump(data, a_file, ensure_ascii=False, indent=1)
    return data


def apply_review(catalog, entries):
    """The entries reviewed, into the catalog. Returns (imported, waiting,
    gone, problems)."""
    by_key = {key_of(message.id): message for message in catalog if message.id}
    imported, waiting, gone, problems = 0, 0, 0, []
    for entry in entries:
        if not entry.get("reviewed"):
            waiting += 1
            continue
        message = by_key.get(entry["key"])
        if message is None or message.id != entry.get("english"):
            gone += 1
            continue
        text = entry.get("spanish") or ""
        # Stray spaces or line breaks at either end
        if text.strip() != text and message.id.strip() == message.id:
            text = text.strip()
        if not text:
            problems.append((message.id, "the Spanish is empty"))
            continue
        issue = problem(message.id, text)
        if issue:
            problems.append((message.id, issue))
            continue
        message.string = text
        imported += 1
    return imported, waiting, gone, problems


# ------------------------------------------------------------------ commands


def command_status(_args):
    for language in LANGUAGES:
        catalog = read_catalog(language)
        total = sum(1 for message in catalog if message.id)
        missing = untranslated(catalog)
        line = "{}: {} of {} untranslated".format(language, len(missing), total)
        if SOURCE[language] != "en":
            source = read_catalog(SOURCE[language])
            waiting = sum(
                1
                for message in missing
                if not (source.get(message.id) or message).string
            )
            line += " ({} wait for the reviewed {})".format(waiting, SOURCE[language])
        print(line)


def command_update(_args):
    update()
    command_status(_args)


def command_review(args):
    template = update(quiet=True)
    catalog = read_catalog("es")
    placed = {m.id: m for m in template if m.id}

    def place(message):
        locations = (placed.get(message.id) or message).locations
        return (locations[0][0], locations[0][1] or 0) if locations else ("", 0)

    messages = [m for m in untranslated(catalog) if isinstance(m.id, str)]
    messages.sort(key=lambda m: (place(m), m.id))
    if args.limit:
        messages = messages[: args.limit]
    if not messages:
        print("Every message has its Spanish")
        return
    deepl = connect()
    spanish = translate_texts(
        deepl, [m.id for m in messages], "en", "es", glossary(deepl)
    )
    entries, known = review_entries(messages, spanish, template, catalog)
    path = args.out or REVIEW
    data = write_review(entries, known, path)
    app = os.path.join(os.path.dirname(os.path.abspath(path)), "review.html")
    shutil.copyfile(APP, app)
    reviewed = sum(1 for entry in data["entries"] if entry["reviewed"])
    print(
        "{} messages to review ({} reviewed already) in {}\n"
        "Open {} in Chrome, and open the review file in it. "
        "({} characters sent to DeepL)".format(
            len(data["entries"]), reviewed, path, app, deepl.billed
        )
    )


def command_import(args):
    update(quiet=True)
    catalog = read_catalog("es")
    entries = read_review(args.review or REVIEW).get("entries", [])
    imported, waiting, gone, problems = apply_review(catalog, entries)
    write_catalog("es", catalog)
    print(
        "{} imported, {} not reviewed yet, {} no longer in the source".format(
            imported, waiting, gone
        )
    )
    for msgid, issue in problems:
        print("  not imported, {}: {}".format(issue, msgid[:90]))
    if imported:
        print("Next: tools/translations.py translate fr pt")


def command_translate(args):
    update(quiet=True)
    deepl = connect()
    glossary_pair = glossary(deepl)
    for language in args.languages:
        if language not in SOURCE:
            raise SystemExit("Languages: " + " ".join(LANGUAGES))
        source = SOURCE[language]
        catalog = read_catalog(language)
        source_catalog = read_catalog(source) if source != "en" else None
        todo = []
        for message in untranslated(catalog):
            if not isinstance(message.id, str):
                continue
            if source_catalog is None:
                todo.append((message, message.id))
                continue
            original = source_catalog.get(message.id)
            if original is not None and original.string:
                todo.append((message, original.string))
        texts = translate_texts(
            deepl, [text for _m, text in todo], source, language, glossary_pair
        )
        done, problems = 0, []
        for (message, _text), translated in zip(todo, texts):
            issue = problem(message.id, translated)
            if issue:
                problems.append((message.id, issue))
                continue
            message.string = translated
            done += 1
        write_catalog(language, catalog)
        left = len(untranslated(catalog))
        print(
            "{}: {} translated from {}, {} untranslated".format(
                language, done, source, left
            )
        )
        for msgid, issue in problems:
            print("  not taken, {}: {}".format(issue, msgid[:90]))
    print("{} characters sent to DeepL".format(deepl.billed))


def command_check(args):
    failed = False
    for language in LANGUAGES:
        catalog = read_catalog(language)
        for message in catalog:
            if message.id and isinstance(message.id, str) and message.string:
                issue = problem(message.id, message.string)
                if issue:
                    failed = True
                    print("{}: {}: {}".format(language, issue, message.id[:90]))
        missing = len(untranslated(catalog))
        if missing:
            print("{}: {} untranslated".format(language, missing))
            failed = failed or args.complete
    sys.exit(1 if failed else 0)


def command_compile(_args):
    command = [
        sys.executable,
        "-m",
        "babel.messages.frontend",
        "compile",
        "-d",
        LOCALE,
        "-D",
        DOMAIN,
        "--statistics",
    ]
    subprocess.run(command, cwd=REPO, check=True)


def command_usage(_args):
    used = connect().usage()
    print(
        "{:,} of {:,} characters used this period".format(
            used.get("character_count", 0), used.get("character_limit", 0)
        )
    )


def command_glossary(_args):
    glossary_id, _digest = glossary(connect(), force=True)
    print(
        "Glossary made from {} ({})".format(os.path.relpath(TERMS, REPO), glossary_id)
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("update", help="the catalogs follow the source")
    commands.add_parser("status", help="what is untranslated")
    review = commands.add_parser("review", help="DeepL's Spanish in a file to review")
    review.add_argument("--limit", type=int, default=0)
    review.add_argument("--out")
    imported = commands.add_parser(
        "import", help="the reviewed Spanish into its catalog"
    )
    imported.add_argument(
        "review", nargs="?", help="the review file (docs/translations/review-es.json)"
    )
    translate = commands.add_parser("translate", help="French, Portuguese, Ukrainian")
    translate.add_argument("languages", nargs="+")
    check = commands.add_parser("check", help="placeholders and gaps")
    check.add_argument("--complete", action="store_true", help="fail on any gap")
    commands.add_parser("compile", help="the .mo files")
    commands.add_parser("usage", help="DeepL's characters this period")
    commands.add_parser("glossary", help="make the DeepL glossary again")
    args = parser.parse_args(argv)
    {
        "update": command_update,
        "status": command_status,
        "review": command_review,
        "import": command_import,
        "translate": command_translate,
        "check": command_check,
        "compile": command_compile,
        "usage": command_usage,
        "glossary": command_glossary,
    }[args.command](args)


if __name__ == "__main__":
    main()
