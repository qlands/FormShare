"""tools/translations.py, the translations without POEditor (2026-11-24):
placeholders kept through DeepL, the checks of a translation, the review
workbook, the catalogs written as they always were, and the DeepL client's
batches, cache and retries. No network: DeepL is a stand-in session.
"""

import importlib.util
import io
import json
import os
import re

import pytest
from babel.messages.catalog import Catalog

HERE = os.path.dirname(os.path.abspath(__file__))
SPEC = importlib.util.spec_from_file_location(
    "translations_tool",
    os.path.join(os.path.dirname(os.path.dirname(HERE)), "tools", "translations.py"),
)
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)


def test_a_placeholder_is_kept_from_deepl_and_markup_escaped():
    xml, found = tool.protect('The filter "{}" & <its> list "{name}"')
    assert xml == (
        'The filter "<x id="0">{}</x>" &amp; &lt;its&gt; list "<x id="1">{name}</x>"'
    )
    assert found == ["{}", "{name}"]
    back = tool.restore(
        'El filtro "<x id="0">{}</x>" &amp; &lt;su&gt; lista "<x id="1">{name}</x>"',
        found,
    )
    assert back == 'El filtro "{}" & <su> lista "{name}"'


def test_positional_placeholders_that_move_are_numbered():
    english = 'The filter "{}" of the list "{}"'
    _xml, found = tool.protect(english)
    moved = tool.restore(
        'La lista "<x id="1">{}</x>" del filtro "<x id="0">{}</x>"', found
    )
    assert moved == 'La lista "{1}" del filtro "{0}"'
    assert tool.problem(english, moved) is None
    assert moved.format("F", "L") == 'La lista "L" del filtro "F"'
    # In order, they stay as they are
    kept = tool.restore('El filtro "<x id="0">{}</x>" de "<x id="1">{}</x>"', found)
    assert kept == 'El filtro "{}" de "{}"'


def test_named_placeholders_move_as_they_are():
    _xml, found = tool.protect("{count} cases for {name}")
    assert tool.restore('<x id="1">{name}</x>: <x id="0">{count}</x>', found) == (
        "{name}: {count}"
    )


def test_a_tag_deepl_made_up_is_dropped_and_the_check_names_the_loss():
    english = "Action {} of {}"
    _xml, found = tool.protect(english)
    back = tool.restore('Acción <x id="0">{}</x> de <x id="7">{}</x>', found)
    assert back == "Acción {} de "
    assert "placeholders" in tool.problem(english, back)


@pytest.mark.parametrize(
    "english, translation, wrong",
    [
        ("{count} cases", "{count} casos", False),
        ("{count} cases", "{cuenta} casos", True),
        ("{count} cases", "casos", True),
        ("{} of {}", "{1} de {0}", False),
        ("{} of {}", "{1} de {}", True),
        ("{} of {}", "{} de {} y {}", True),
        ("{:,} rows", "{:,} filas", False),
        ("{:,} rows", "{} filas", True),
        ("Save", "Guardar {", True),
        ("A <b>bold</b> word", "Una palabra <b>negrita</b>", False),
        ("A <b>bold</b> word", "Una palabra negrita", True),
        ("No placeholders", "Sin marcadores", False),
    ],
)
def test_a_translation_keeps_the_english_placeholders(english, translation, wrong):
    assert (tool.problem(english, translation) is not None) is wrong


def test_quotes_become_straight_and_apostrophes_stay():
    assert tool.straight_quotes("Le filtre « {} » de l’action") == (
        'Le filtre "{}" de l’action'
    )
    assert tool.straight_quotes("El filtro «{}» y “{}”") == 'El filtro "{}" y "{}"'
    assert tool.straight_quotes("Sem aspas") == "Sem aspas"


class _Deepl:
    """translate() as DeepL would, each text in capitals."""

    def __init__(self):
        self.asked = []

    def translate(
        self, texts, source, target, glossary=None, formality=None, context=None
    ):
        self.asked.append((list(texts), source, target, formality))
        # The words in capitals; the tags untouched, as DeepL leaves them
        return [
            "".join(
                part if part.startswith("<x") else part.upper()
                for part in re.split(r"(<x[^>]*>.*?</x>)", text)
            )
            for text in texts
        ]


def test_texts_are_protected_and_only_words_are_sent():
    deepl = _Deepl()
    out = tool.translate_texts(
        deepl, ["{} ({})", 'See "{name}"', "{count}"], "en", "es", ("G", "t")
    )
    assert out[0] == "{} ({})" and out[2] == "{count}"
    assert out[1] == 'SEE "{name}"'
    ((texts, source, target, formality),) = deepl.asked
    assert texts == ['See "<x id="0">{name}</x>"']
    assert (source, target, formality) == ("EN", "ES", "prefer_more")


LINE = (
    "{{ _('The case is the row of') }} <b>{{ source.table }}</b> "
    "{{ _('that the answer to') }} <code>{{ source.selector_field|e }}</code> "
    "{{ _('names.') }}"
)


def test_a_template_reads_as_the_page_says_it():
    parts = tool.reading(
        '<p class="text-muted">\n  {% if source %}\n    '
        + LINE
        + "\n  {% endif %}\n</p>"
    )
    assert parts == [
        {"m": tool.key_of("The case is the row of"), "en": "The case is the row of"},
        {"t": " "},
        {"v": "source.table"},
        {"t": " "},
        {"m": tool.key_of("that the answer to"), "en": "that the answer to"},
        {"t": " "},
        {"v": "source.selector_field"},
        {"t": " "},
        {"m": tool.key_of("names."), "en": "names."},
    ]
    branches = tool.reading(
        "{% if a %}{{ _('Yes') }}{% else %}{{ _('No') }}{% endif %}"
    )
    assert branches == [
        {"m": tool.key_of("Yes"), "en": "Yes"},
        {"br": 1},
        {"m": tool.key_of("No"), "en": "No"},
    ]
    escaped = tool.reading(
        "<h2>{{ _('The project\\'s logo') }}</h2><p>{{ _(\"Next\") }}</p>"
    )
    assert escaped == [
        {"m": tool.key_of("The project's logo"), "en": "The project's logo"},
        {"br": 1},
        {"m": tool.key_of("Next"), "en": "Next"},
    ]


def _template_and_file(tmp_path, monkeypatch):
    folder = tmp_path / "formshare" / "templates"
    folder.mkdir(parents=True)
    lines = ["<div>", "  <p>", "    " + LINE, "  </p>", "  {{ _('Save') }}", "</div>"]
    (folder / "rule.jinja2").write_text("\n".join(lines), encoding="utf-8")
    monkeypatch.setattr(tool, "REPO", str(tmp_path))
    path = "formshare/templates/rule.jinja2"
    template = Catalog(domain="formshare")
    for english, line in (
        ("The case is the row of", 3),
        ("that the answer to", 3),
        ("names.", 3),
        ("Save", 5),
    ):
        template.add(english, locations=[(path, line)])
    return template


def test_a_message_comes_with_its_lines_its_sentence_and_its_neighbours(
    tmp_path, monkeypatch
):
    template = _template_and_file(tmp_path, monkeypatch)
    catalog = Catalog(locale="es", domain="formshare")
    catalog.add("The case is the row of", "El caso es la fila de")
    catalog.add("names.", "nombra.")
    catalog.add("that the answer to")
    catalog.add("Save", "Guardar")
    message = catalog.get("that the answer to")
    entries, known = tool.review_entries(
        [message], ["que la respuesta a"], template, catalog
    )
    (entry,) = entries
    assert entry["english"] == "that the answer to"
    assert entry["spanish"] == entry["deepl"] == "que la respuesta a"
    assert entry["reviewed"] is False and entry["check"] == ""
    assert entry["where"] == ["rule.jinja2:3"]
    (place,) = entry["context"]
    assert place["line"] == 3 and place["code"][0] == [1, "<div>"]
    assert place["code"][2] == [3, "    " + LINE]
    assert [part.get("en") for part in place["reading"] if "m" in part] == [
        "The case is the row of",
        "that the answer to",
        "names.",
        "Save",
    ]
    # As the page reads them, not alphabetically
    assert [item["en"] for item in entry["nearby"]] == [
        "The case is the row of",
        "that the answer to",
        "names.",
        "Save",
    ]
    # The Spanish the page can show around it, the message itself left out
    assert known == {
        tool.key_of("The case is the row of"): "El caso es la fila de",
        tool.key_of("names."): "nombra.",
        tool.key_of("Save"): "Guardar",
    }


def test_a_new_review_file_keeps_what_was_reviewed(tmp_path):
    path = str(tmp_path / "review-es.json")

    def entry(english, deepl):
        return {
            "key": tool.key_of(english),
            "english": english,
            "deepl": deepl,
            "spanish": deepl,
            "reviewed": False,
        }

    tool.write_review([entry("Close", "Cerrar"), entry("Open", "Abrir")], {}, path)
    data = tool.read_review(path)
    data["entries"][0]["spanish"] = "Cerrar ventana"
    data["entries"][0]["reviewed"] = True
    with open(path, "w", encoding="utf-8") as a_file:
        json.dump(data, a_file)
    again = tool.write_review(
        [entry("Close", "Cerrar"), entry("Open", "Abrir"), entry("New", "Nuevo")],
        {"k": "v"},
        path,
    )
    by_english = {item["english"]: item for item in again["entries"]}
    assert by_english["Close"]["spanish"] == "Cerrar ventana"
    assert by_english["Close"]["reviewed"] is True
    assert by_english["Open"]["reviewed"] is False
    assert by_english["New"]["spanish"] == "Nuevo"
    assert again["known"] == {"k": "v"}


def test_only_reviewed_messages_go_into_the_catalog():
    catalog = Catalog(locale="es")
    for english in ("Close", "{count} cases", "Later", "Spaced"):
        catalog.add(english)

    def entry(english, spanish, reviewed):
        return {
            "key": tool.key_of(english),
            "english": english,
            "spanish": spanish,
            "reviewed": reviewed,
        }

    imported, waiting, gone, problems = tool.apply_review(
        catalog,
        [
            entry("Close", "Cerrar", True),
            entry("{count} cases", "{cuenta} casos", True),
            entry("Later", "Luego", False),
            entry("Spaced", " Espaciado \n", True),
            entry("Gone", "Ido", True),
        ],
    )
    assert (imported, waiting, gone) == (2, 1, 1)
    assert catalog.get("Close").string == "Cerrar"
    assert catalog.get("Spaced").string == "Espaciado"
    assert not catalog.get("Later").string
    assert problems == [
        ("{count} cases", "the placeholders must be {count}, as in the English")
    ]


def test_a_catalog_is_written_one_line_a_message_and_left_alone_when_unchanged(
    tmp_path,
):
    path = str(tmp_path / "formshare.po")
    catalog = Catalog(locale="es", domain="formshare")
    long = "A message long enough to be wrapped at seventy six characters by default, surely"
    catalog.add(long, "Un mensaje", locations=[("formshare/views/a.py", 12)])
    assert tool.write_catalog("es", catalog, path=path)
    text = open(path, encoding="utf-8").read()
    assert 'msgid "{}"'.format(long) in text
    assert "#: formshare/views/a.py\n" in text and "a.py:12" not in text
    assert "EMAIL@ADDRESS" not in text and "FULL NAME" not in text
    again = tool.read_catalog("es", path=path)
    assert not tool.write_catalog("es", again, path=path)
    assert open(path, encoding="utf-8").read() == text


def test_the_catalog_follows_the_template():
    template = Catalog(domain="formshare")
    template.add("Kept")
    template.add("New")
    catalog = Catalog(locale="es", domain="formshare")
    catalog.add("Kept", "Guardado")
    catalog.add("Gone", "Ido")
    tool.update_catalog(catalog, template)
    assert catalog.get("Kept").string == "Guardado"
    assert catalog.get("New") is not None and not catalog.get("New").string
    assert catalog.get("Gone") is None
    assert [m.id for m in tool.untranslated(catalog)] == ["New"]


def test_the_glossary_dictionaries_follow_how_each_language_is_made():
    terms = [
        {"en": "case", "es": "caso", "fr": "cas", "pt": "caso", "uk": "справа"},
        {"en": "Case", "es": "Caso", "fr": "Cas", "pt": "Caso", "uk": "Справа"},
        {"en": "cases", "es": "casos", "fr": "cas", "pt": "casos", "uk": ""},
    ]
    made = {(s, t): entries for s, t, entries in tool.dictionaries(terms)}
    assert set(made) == {("en", "es"), ("en", "uk"), ("es", "fr"), ("es", "pt")}
    assert made[("en", "es")] == [("case", "caso"), ("cases", "casos")]
    assert made[("en", "uk")] == [("case", "справа")]
    assert made[("es", "fr")] == [("caso", "cas"), ("casos", "cas")]


class _Response:
    def __init__(self, status, body=None, headers=None):
        self.status_code = status
        self.headers = headers or {}
        self._body = body
        self.content = b"" if body is None else json.dumps(body).encode()
        self.text = self.content.decode()

    def json(self):
        return self._body


class _Session:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    def request(self, method, url, json=None, headers=None, timeout=None):
        self.calls.append((method, url, json, headers))
        answer = self.answers.pop(0)
        if callable(answer):
            return answer(json)
        return answer


def _echo(payload):
    return _Response(
        200, {"translations": [{"text": text.upper()} for text in payload["text"]]}
    )


def test_deepl_batches_caches_and_retries(tmp_path):
    waits = []
    cache = str(tmp_path / "cache.json")
    session = _Session(
        [_Response(429, {"message": "slow"}, {"Retry-After": "1"}), _echo, _echo, _echo]
    )
    deepl = tool.DeepL("key:fx", session=session, cache_path=cache, sleep=waits.append)
    texts = ["text %d" % i for i in range(120)]
    out = deepl.translate(
        texts,
        "EN",
        "ES",
        glossary=("G1", "terms"),
        formality="prefer_more",
        context="c",
    )
    assert out == [text.upper() for text in texts]
    assert waits == [1.0]
    method, url, payload, headers = session.calls[1]
    assert url == "https://api-free.deepl.com/v2/translate"
    assert headers["Authorization"] == "DeepL-Auth-Key key:fx"
    assert payload["glossary_id"] == "G1" and payload["ignore_tags"] == ["x"]
    assert payload["tag_handling"] == "xml" and payload["context"] == "c"
    assert [len(call[2]["text"]) for call in session.calls[1:]] == [50, 50, 20]
    # The same texts again: from the cache, nothing asked
    again = tool.DeepL("key:fx", session=_Session([]), cache_path=cache)
    assert (
        again.translate(
            texts,
            "EN",
            "ES",
            glossary=("G1", "terms"),
            formality="prefer_more",
            context="c",
        )
        == out
    )
    # Other terms are another translation
    with pytest.raises(IndexError):
        again.translate(
            texts[:1],
            "EN",
            "ES",
            glossary=("G2", "other"),
            formality="prefer_more",
            context="c",
        )


def test_deepl_stops_when_the_quota_is_used_and_names_no_key():
    deepl = tool.DeepL(
        "secret-key", session=_Session([_Response(456, {"message": "Quota"})])
    )
    assert deepl.base == "https://api.deepl.com"
    with pytest.raises(tool.QuotaReached) as raised:
        deepl.translate(["a"], "EN", "ES")
    assert "secret-key" not in str(raised.value)
    deepl = tool.DeepL(
        "secret-key", session=_Session([_Response(400, {"message": "Bad glossary"})])
    )
    with pytest.raises(tool.DeepLError) as raised:
        deepl.translate(["a"], "EN", "ES")
    assert "Bad glossary" in str(raised.value) and "secret-key" not in str(raised.value)
