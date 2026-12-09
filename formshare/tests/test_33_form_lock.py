"""A form locked on the phones, and a crowdsourcing project's form that
requires a login (owner, 2026-12-08; docs/form_lock/formshare_collect.md).

- phone_settings: the fs: elements of a form's formList entry, fs:lock in
  any project, fs:requires_login only in a crowdsourcing project, nothing
  for any other form;
- submitted_form_id: the form a submission names, read from the part the
  store takes, before anything of it is kept, and left for the store to read;
- the three views that take submissions: in a crowdsourcing project a form
  that requires a login asks a device that sent no credentials for them, and
  takes the submission as its assistant's once they come; any other form is
  anyone's, as before; a project without crowdsourcing is as it was, and the
  submission is not read for it.

No database: the views run on stand-ins, with the functions they call
replaced, as in test_30.
"""

import io
import json
from types import SimpleNamespace

import pytest
from lxml import etree

import formshare.views.odk as odk
from formshare.processes.odk.api import (
    FS_XFORMS_NS,
    generate_form_list,
    phone_settings,
    submitted_form_id,
)

LOCKED = "locked_form"
OPEN = "open_form"


# --- The form list ---------------------------------------------------------------


def test_a_form_with_neither_setting_adds_nothing():
    for crowdsourcing in (True, False):
        assert (
            phone_settings({"form_lock": 0, "form_requireslogin": 0}, crowdsourcing)
            == {}
        )
        # A row from before the migration reads None
        assert (
            phone_settings(
                {"form_lock": None, "form_requireslogin": None}, crowdsourcing
            )
            == {}
        )
        assert phone_settings({}, crowdsourcing) == {}


def test_a_locked_form_says_device_in_any_project():
    for crowdsourcing in (True, False):
        assert phone_settings({"form_lock": 1}, crowdsourcing) == {"fs:lock": "device"}


def test_a_login_is_said_only_in_a_crowdsourcing_project():
    assert phone_settings({"form_requireslogin": 1}, True) == {
        "fs:requires_login": "assistant"
    }
    # Elsewhere the list itself is signed in, and the stored choice waits
    assert phone_settings({"form_requireslogin": 1}, False) == {}
    assert phone_settings({"form_lock": 1, "form_requireslogin": 1}, True) == {
        "fs:lock": "device",
        "fs:requires_login": "assistant",
    }


def _entries(xml):
    root = etree.fromstring(xml)
    listed = {}
    for xform in root:
        form_id = xform.find("{http://openrosa.org/xforms/xformsList}formID").text
        listed[form_id] = {
            etree.QName(element).localname: element.text
            for element in xform
            if etree.QName(element).namespace == FS_XFORMS_NS
        }
    return listed


def test_the_form_list_writes_them_in_formshares_namespace():
    locked = dict(
        {"formID": LOCKED, "name": "Locked"},
        **phone_settings({"form_lock": 1, "form_requireslogin": 1}, True)
    )
    xml = generate_form_list([locked, {"formID": OPEN, "name": "Open"}])
    assert _entries(xml) == {
        LOCKED: {"lock": "device", "requires_login": "assistant"},
        OPEN: {},
    }
    assert b"<fs:lock>device</fs:lock>" in xml
    assert b"<fs:requires_login>assistant</fs:requires_login>" in xml


def test_a_list_without_them_stays_as_it_was():
    plain = [{"formID": OPEN, "name": "Open"}]
    with_nothing = [dict(plain[0], **phone_settings({"form_lock": 0}, True))]
    assert generate_form_list(with_nothing) == generate_form_list(plain)
    assert FS_XFORMS_NS.encode() not in generate_form_list(with_nothing)


# --- The form a submission names ---------------------------------------------------


class _Part:
    def __init__(self, filename, data):
        self.filename = filename
        self.file = io.BytesIO(data)


def _xml(form_id):
    return (
        '<?xml version="1.0"?><data id="{}" version="1"><visit_id>V1</visit_id>'
        "<meta><instanceID>uuid:1</instanceID></meta></data>".format(form_id)
    ).encode()


def _posted(**parts):
    return SimpleNamespace(POST=dict(parts))


def test_the_xml_part_names_the_form():
    request = _posted(
        image=_Part("photo.jpg", b"\xff\xd8 not an xml"),
        xml_submission_file=_Part("Visit_2026-12-09.xml", _xml(LOCKED)),
    )
    assert submitted_form_id(request) == LOCKED


def test_a_part_called_xml_submission_file_is_the_xml():
    request = _posted(xml_submission_file=_Part("xml_submission_file", _xml(LOCKED)))
    assert submitted_form_id(request) == LOCKED


def test_a_path_in_the_file_name_is_read_as_the_store_reads_it():
    request = _posted(
        a=_Part("C:\\phone\\instances\\visit.xml", _xml(LOCKED)),
    )
    assert submitted_form_id(request) == LOCKED
    request = _posted(a=_Part("/sdcard/odk/instances/visit.xml", _xml(LOCKED)))
    assert submitted_form_id(request) == LOCKED


def test_the_part_is_left_at_its_start_for_the_store():
    part = _Part("visit.xml", _xml(LOCKED))
    part.file.seek(5)
    assert submitted_form_id(_posted(a=part)) == LOCKED
    assert part.file.tell() == 0
    assert part.file.read() == _xml(LOCKED)


def test_fields_and_incomplete_markers_are_not_parts():
    request = _posted(
        **{
            "*isIncomplete*": "yes",
            "deviceID": "plain text",
            "visit": _Part("visit.xml", _xml(LOCKED)),
        }
    )
    assert submitted_form_id(request) == LOCKED


def test_the_last_xml_part_is_the_one_the_store_takes():
    request = _posted(
        first=_Part("first.xml", _xml(OPEN)), second=_Part("second.xml", _xml(LOCKED))
    )
    assert submitted_form_id(request) == LOCKED


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not xml at all",
        b'<?xml version="1.0"?><data version="1"><visit_id>V1</visit_id></data>',
        b'<?xml version="1.0"?><data id="" version="1"></data>',
    ],
)
def test_a_submission_naming_no_form_names_none(data):
    assert submitted_form_id(_posted(a=_Part("visit.xml", data))) is None


def test_no_part_names_none():
    assert submitted_form_id(_posted()) is None
    assert submitted_form_id(_posted(photo=_Part("photo.jpg", b"jpg"))) is None


def test_an_external_entity_is_never_read(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOPSECRET42")
    data = (
        '<?xml version="1.0"?><!DOCTYPE data [<!ENTITY secret SYSTEM "{}">]>'
        '<data id="x&secret;"><a>&secret;</a></data>'.format(secret.as_uri())
    ).encode()
    form_id = submitted_form_id(_posted(a=_Part("visit.xml", data)))
    assert "TOPSECRET42" not in (form_id or "")


def test_the_json_part_names_the_form():
    data = json.dumps({"_xform_id_string": LOCKED, "visit_id": "V1"}).encode()
    request = _posted(
        xml=_Part("visit.xml", _xml(OPEN)), filetoupload=_Part("visit.json", data)
    )
    assert submitted_form_id(request, json_part=True) == LOCKED
    # The XML part of the same post is not the JSON's
    assert submitted_form_id(request) == OPEN


@pytest.mark.parametrize(
    "data",
    [b"{not json", b'["a list"]', b'{"_xform_id_string": 7}', b'{"visit_id": "V1"}'],
)
def test_a_json_naming_no_form_names_none(data):
    request = _posted(filetoupload=_Part("visit.json", data))
    assert submitted_form_id(request, json_part=True) is None


# --- The views that take submissions -------------------------------------------------


class _Request:
    def __init__(self, post, method="POST", testing="false"):
        self.headers = {}
        self.method = method
        self.matchdict = {"userid": "owner", "projcode": "survey"}
        self.registry = SimpleNamespace(
            settings={"auth.opaque": "OPAQUE", "auth.realm": "formshare"}
        )
        self.translate = lambda text: text
        self.matched_route = None
        self._testing = testing
        self._post = post

    @property
    def POST(self):
        if self._post is None:
            raise AssertionError("the submission was read")
        return self._post

    def encget(self, name, default=None):
        if name == "FS_for_testing":
            return self._testing
        return default

    def route_url(self, *args, **kwargs):
        return "http://example.org/push"


def _challenged(result):
    return getattr(result, "status_code", None) == 401 and result.headers.get(
        "WWW-Authenticate", ""
    ).startswith("Digest realm=")


@pytest.fixture
def views(monkeypatch):
    stored = []
    crowdsourcing = {"value": True}
    monkeypatch.setattr(odk, "get_project_id_from_name", lambda *a: "P1")
    monkeypatch.setattr(
        odk, "project_has_crowdsourcing", lambda *a: crowdsourcing["value"]
    )
    monkeypatch.setattr(
        odk, "form_requires_login", lambda request, project, form: form == LOCKED
    )
    monkeypatch.setattr(
        odk,
        "get_odk_assistant_uuid",
        lambda request, user, project, login: "A1" if login == "ana" else None,
    )
    monkeypatch.setattr(odk, "is_assistant_active", lambda request, uuid: uuid == "A1")
    monkeypatch.setattr(odk, "get_assistant_password", lambda *a: b"secret")

    def store(kind):
        def a_store(request, user, project, assistant):
            stored.append((kind, assistant))
            return True, 201, ""

        return a_store

    monkeypatch.setattr(odk, "store_submission", store("xml"))
    monkeypatch.setattr(odk, "store_json_submission", store("json"))

    def make(view_class, form_id, user="", api=False, read=True):
        json_part = view_class is odk.ODKPushJSONData
        if json_part:
            data = json.dumps({"_xform_id_string": form_id}).encode()
            post = {"filetoupload": _Part("visit.json", data)}
        else:
            post = {"xml_submission_file": _Part("visit.xml", _xml(form_id))}
        # A signed-in sender is tested with FS_for_testing, where authorize
        # says yes, as in the suite
        request = _Request(
            post if read else None, testing="true" if user and not api else "false"
        )
        view = view_class(request)
        view.user = user
        view.api = api
        return view

    make.stored = stored
    make.crowdsourcing = crowdsourcing
    return make


SENDING = [odk.ODKPushData, odk.ODKPushJSONData, odk.ODKSubmission]


@pytest.mark.parametrize("view_class", SENDING)
def test_a_form_that_requires_a_login_asks_for_one(views, view_class):
    result = views(view_class, LOCKED).process_view()
    assert _challenged(result)
    assert views.stored == []


@pytest.mark.parametrize("view_class", SENDING)
def test_its_assistant_sends_it_as_theirs(views, view_class):
    result = views(view_class, LOCKED, user="ana").process_view()
    assert result.status_code == 201
    kind = "json" if view_class is odk.ODKPushJSONData else "xml"
    assert views.stored == [(kind, "A1")]


@pytest.mark.parametrize("view_class", SENDING)
def test_someone_who_is_not_an_assistant_is_not_taken(views, view_class):
    result = views(view_class, LOCKED, user="nobody").process_view()
    assert result.status_code == 401
    assert views.stored == []


@pytest.mark.parametrize("view_class", SENDING)
def test_a_token_sends_nothing_there_either(views, view_class):
    result = views(view_class, LOCKED, user="api_user", api=True).process_view()
    assert _challenged(result)
    assert views.stored == []


@pytest.mark.parametrize("view_class", SENDING)
def test_any_other_form_is_anyones(views, view_class):
    kind = "json" if view_class is odk.ODKPushJSONData else "xml"
    assert views(view_class, OPEN).process_view().status_code == 201
    # Credentials sent anyway change nothing, as before
    assert views(view_class, OPEN, user="ana").process_view().status_code == 201
    assert views.stored == [(kind, "public"), (kind, "public")]


@pytest.mark.parametrize("view_class", SENDING)
def test_a_project_without_crowdsourcing_is_as_it_was(views, view_class):
    views.crowdsourcing["value"] = False
    # Its submission is not read before the store: every form is signed in
    result = views(view_class, OPEN, user="ana", read=False).process_view()
    assert result.status_code == 201
    kind = "json" if view_class is odk.ODKPushJSONData else "xml"
    assert views.stored == [(kind, "A1")]
    assert _challenged(views(view_class, OPEN, read=False).process_view())
