"""A form locked on the phones, and a crowdsourcing project's form that
requires a login (owner, 2026-12-08; docs/form_lock/formshare_collect.md).

- The form's Edit page sets both. The lock is offered in every project. The
  login is offered only in a crowdsourcing project; another project keeps
  what was stored.
- The form list says so, entry by entry: <fs:lock>device</fs:lock>, and, in a
  crowdsourcing project, <fs:requires_login>assistant</fs:requires_login>.
  Nothing is added for any other form, so a list without them stays as it
  was.
- In a crowdsourcing project, a submission to a form that requires a login
  gets 401 with the Digest challenge, on each route that takes one, before
  anything of it is kept. The form's assistants who can submit send it, and
  it is recorded as theirs, in the repository too. One who cannot submit is
  refused. Any other form is still anyone's, recorded with no assistant.
- The form's page offers "Can submit" for such a form, as in a project
  without crowdsourcing, and says that it requires a login or is locked.
- A form switched back takes anyone's submissions again. Its errors are
  named row by row, "public" for those sent by anyone and the assistant's
  name for the others.
- A new version keeps both settings of the version it replaces.
"""

import glob
import json
import os
import re
import shutil
import time
import uuid

import openpyxl
from lxml import etree
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from .sql import get_form_details

CROWD = "formlock001"
SIGNED = "formlock002"
LOGIN_FORM = "lock_login"
OPEN_FORM = "lock_open"
NEW_VERSION = "lock_login_v2"
SIGNED_FORM = "lock_signed"
ASSISTANT = "lockassistant001"
# Assistant IDs are unique in an account
SIGNED_ASSISTANT = "lockassistant002"
FS = "https://formshare.org/xforms/extensions"
OPENROSA = "http://openrosa.org/xforms/xformsList"


def _workbook(path, form_id):
    wb = openpyxl.Workbook()
    survey = wb.active
    survey.title = "survey"
    survey.append(["type", "name", "label"])
    survey.append(["text", "visit_id", "Visit"])
    survey.append(["text", "note_text", "A note"])
    settings = wb.create_sheet("settings")
    settings.append(["form_id", "form_title", "version"])
    settings.append([form_id, form_id, "2026120901"])
    wb.save(path)
    return path


def _xml(path, form_id, visit_id, note):
    with open(path, "w", encoding="utf-8") as a_file:
        a_file.write(
            '<?xml version="1.0"?><data id="{0}" version="2026120901">'
            "<visit_id>{1}</visit_id><note_text>{2}</note_text>"
            "<meta><instanceID>uuid:{3}</instanceID></meta></data>".format(
                form_id, visit_id, note, uuid.uuid4()
            )
        )
    return path


def _json(path, form_id, visit_id, note):
    with open(path, "w", encoding="utf-8") as a_file:
        json.dump(
            {
                "_xform_id_string": form_id,
                "visit_id": visit_id,
                "note_text": note,
                "meta/instanceID": "uuid:{}".format(uuid.uuid4()),
            },
            a_file,
        )
    return path


def _query(config, sql, **params):
    engine = create_engine(config["sqlalchemy.url"], poolclass=NullPool)
    try:
        with engine.connect() as connection:
            return connection.execute(sql, params).fetchall()
    finally:
        engine.dispose()


def _project(test_object, code, crowdsourcing):
    form = {
        "project_id": str(uuid.uuid4()),
        "project_code": code,
        "project_name": "Forms locked on the phones",
        "project_abstract": "",
        "project_icon": "",
        "project_hexcolor": "",
    }
    if not crowdsourcing:
        form["project_formlist_auth"] = 1
    res = test_object.testapp.post(
        "/user/{}/projects/add".format(test_object.randonLogin), form, status=302
    )
    assert "FS_error" not in res.headers
    return form["project_id"]


def _upload(test_object, work, code, form_id):
    res = test_object.testapp.post(
        "/user/{}/project/{}/forms/add".format(test_object.randonLogin, code),
        {"form_pkey": "visit_id"},
        status=302,
        upload_files=[
            ("xlsx", _workbook(os.path.join(work, form_id + ".xlsx"), form_id))
        ],
    )
    assert "FS_error" not in res.headers


def _edit(test_object, code, form_id, **switches):
    """Posts the form's Edit page as a browser does: a switch that is on is
    sent, one that is off is not."""
    fields = {"form_target": "", "form_hexcolor": "#1ab394", "form_accsub": "on"}
    fields.update({name: "on" for name, on in switches.items() if on})
    res = test_object.testapp.post(
        "/user/{}/project/{}/form/{}/edit".format(
            test_object.randonLogin, code, form_id
        ),
        fields,
        status=302,
    )
    assert "FS_error" not in res.headers


def _settings(test_object, project_id, form_id):
    """(form_lock, form_requireslogin) as stored."""
    return tuple(
        _query(
            test_object.server_config,
            "SELECT form_lock, form_requireslogin FROM odkform "
            "WHERE project_id = %(p)s AND form_id = %(f)s",
            p=project_id,
            f=form_id,
        )[0]
    )


def _form_list(test_object, code, **environ):
    """{form id: {fs element: text}} of the project's form list."""
    res = test_object.testapp.get(
        "/user/{}/project/{}/formList".format(test_object.randonLogin, code),
        status=200,
        extra_environ=environ or None,
    )
    root = etree.fromstring(res.body)
    entries = {}
    for xform in root.iter("{%s}xform" % OPENROSA):
        form_id = xform.find("{%s}formID" % OPENROSA).text
        entries[form_id] = {
            etree.QName(element).localname: element.text
            for element in xform
            if etree.QName(element).namespace == FS
        }
    return entries, res.body


def _push(test_object, code, route, path, status, assistant=None):
    """A submission as a device sends it: anonymously, or signed in as the
    assistant (FS_for_testing, where Digest's answer is not checked)."""
    environ = None
    if assistant is not None:
        environ = dict(FS_for_testing="true", FS_user_for_testing=assistant)
    field = "xml_submission_file" if route == "submission" else "filetoupload"
    return test_object.testapp.post(
        "/user/{}/project/{}/{}".format(test_object.randonLogin, code, route),
        status=status,
        upload_files=[(field, path)],
        extra_environ=environ,
    )


def _senders(config, project_id, form_id):
    """Who sent each submission a form in testing keeps: the _submitted_by
    of its JSON, "public" for anyone. Such a form has no submission rows."""
    directory = _query(
        config,
        "SELECT form_directory FROM odkform WHERE project_id = %(p)s "
        "AND form_id = %(f)s",
        p=project_id,
        f=form_id,
    )[0][0]
    senders = []
    path = os.path.join(
        config["repository.path"], "odk", "forms", directory, "submissions", "*"
    )
    for a_file in glob.glob(path):
        if re.fullmatch(r"[0-9a-f-]{36}\.json", os.path.basename(a_file)):
            with open(a_file, encoding="utf-8") as data:
                senders.append(json.load(data)["_submitted_by"])
    return sorted(senders)


def _challenged(res):
    assert res.headers.get("WWW-Authenticate", "").startswith("Digest realm="), (
        res.status,
        dict(res.headers),
    )


def _held_nowhere(directories, marker):
    for a_directory in directories:
        for a_file in glob.glob(os.path.join(a_directory, "**", "*"), recursive=True):
            if os.path.isfile(a_file):
                with open(a_file, "rb") as data:
                    assert marker.encode() not in data.read(), a_file


def _built(test_object, project_id, form_id):
    for _ in range(100):
        schema = get_form_details(test_object.server_config, project_id, form_id)[
            "form_schema"
        ]
        if (
            schema
            and _query(
                test_object.server_config,
                "SELECT COUNT(*) FROM information_schema.TABLES WHERE "
                "TABLE_SCHEMA = %(schema)s AND TABLE_NAME = 'maintable'",
                schema=schema,
            )[0][0]
        ):
            return schema
        time.sleep(3)
    raise AssertionError("the repository of {} did not build".format(form_id))


def t_e_s_t_form_lock(test_object):
    work = os.path.join(test_object.working_dir, "form_lock")
    if os.path.exists(work):
        shutil.rmtree(work)
    os.makedirs(work)
    config = test_object.server_config
    login = test_object.randonLogin
    testapp = test_object.testapp
    staging = os.path.join(config["repository.path"], "odk", "submissions")

    # --- A crowdsourcing project: a form for anyone, one for its assistants ---
    project_id = _project(test_object, CROWD, crowdsourcing=True)
    for form_id in (LOGIN_FORM, OPEN_FORM):
        _upload(test_object, work, CROWD, form_id)
    assistant_uuid = str(uuid.uuid4())
    res = testapp.post(
        "/user/{}/project/{}/assistants/add".format(login, CROWD),
        {
            "coll_uuid": assistant_uuid,
            "coll_id": ASSISTANT,
            "coll_name": ASSISTANT,
            "coll_password": "123",
            "coll_password2": "123",
            "coll_prjshare": 0,
        },
        status=302,
    )
    assert "FS_error" not in res.headers

    # Before anything is set, nothing of FormShare's namespace is listed
    entries, body = _form_list(test_object, CROWD)
    assert entries == {LOGIN_FORM: {}, OPEN_FORM: {}}, entries
    assert FS.encode() not in body

    # The Edit page of a crowdsourcing project's form offers both switches
    edit_url = "/user/{}/project/{}/form/{}/edit".format(login, CROWD, LOGIN_FORM)
    res = testapp.get(edit_url, status=200)
    assert b'name="form_lock"' in res.body
    assert b'name="form_requireslogin"' in res.body
    _edit(test_object, CROWD, LOGIN_FORM, form_lock=True, form_requireslogin=True)
    assert _settings(test_object, project_id, LOGIN_FORM) == (1, 1)
    assert _settings(test_object, project_id, OPEN_FORM) == (0, 0)
    res = testapp.get(edit_url, status=200)
    for name in (b"form_lock", b"form_requireslogin"):
        assert re.search(b'name="' + name + b'"[^>]*checked', res.body), name

    entries, body = _form_list(test_object, CROWD)
    assert entries[LOGIN_FORM] == {"lock": "device", "requires_login": "assistant"}
    assert entries[OPEN_FORM] == {}

    # --- Anyone sends the open form, as before --------------------------------
    sent = _xml(os.path.join(work, "open1.xml"), OPEN_FORM, "O1", "Open one")
    _push(test_object, CROWD, "push", sent, 201)
    sent = _json(os.path.join(work, "open2.json"), OPEN_FORM, "O2", "Open two")
    _push(test_object, CROWD, "push_json", sent, 201)
    assert _senders(config, project_id, OPEN_FORM) == ["public", "public"]

    # --- The form that requires a login asks for one, keeping nothing --------
    started = time.time()
    marker = "Refused " + uuid.uuid4().hex
    refused = _xml(os.path.join(work, "refused.xml"), LOGIN_FORM, "R1", marker)
    for route in ("push", "submission"):
        _challenged(_push(test_object, CROWD, route, refused, 401))
    refused_json = _json(os.path.join(work, "refused.json"), LOGIN_FORM, "R2", marker)
    _challenged(_push(test_object, CROWD, "push_json", refused_json, 401))
    login_form_directory = get_form_details(config, project_id, LOGIN_FORM)[
        "form_directory"
    ]
    _held_nowhere(
        [
            a_directory
            for a_directory in glob.glob(os.path.join(staging, "*"))
            if os.path.getmtime(a_directory) >= started
        ]
        + [
            os.path.join(
                config["repository.path"], "odk", "forms", login_form_directory
            )
        ],
        marker,
    )
    assert _senders(config, project_id, LOGIN_FORM) == []

    # An assistant of the project who cannot submit it is refused
    sent = _xml(os.path.join(work, "early.xml"), LOGIN_FORM, "E1", "Too early")
    _push(test_object, CROWD, "push", sent, 404, assistant=ASSISTANT)
    assert _senders(config, project_id, LOGIN_FORM) == []

    # The form's page offers "Can submit", as in a project without
    # crowdsourcing, and says that it requires a login and is locked
    form_url = "/user/{}/project/{}/form/{}".format(login, CROWD, LOGIN_FORM)
    res = testapp.get(form_url, status=200)
    assert b'id="coll_can_submit"' in res.body
    assert b'id="role_submmit"' in res.body
    assert b"Requires login" in res.body
    assert b"Locked on the phones" in res.body
    assert b"Anybody can submit" not in res.body
    res = testapp.get(
        "/user/{}/project/{}/form/{}".format(login, CROWD, OPEN_FORM), status=200
    )
    assert b"Anybody can submit" in res.body
    assert b'id="coll_can_submit"' not in res.body
    assert b"Locked on the phones" not in res.body

    res = testapp.post(
        form_url + "/assistants/add",
        {
            "coll_id": "{}|{}|{}".format(project_id, ASSISTANT, assistant_uuid),
            "coll_can_submit": "1",
            "coll_can_clean": "1",
        },
        status=302,
    )
    assert "FS_error" not in res.headers

    # The assistant who can submit sends it, on each route, and it is theirs
    sent = _xml(os.path.join(work, "signed1.xml"), LOGIN_FORM, "S1", "Signed one")
    _push(test_object, CROWD, "push", sent, 201, assistant=ASSISTANT)
    sent = _xml(os.path.join(work, "signed2.xml"), LOGIN_FORM, "S2", "Signed two")
    _push(test_object, CROWD, "submission", sent, 201, assistant=ASSISTANT)
    sent = _json(os.path.join(work, "signed3.json"), LOGIN_FORM, "S3", "Signed three")
    _push(test_object, CROWD, "push_json", sent, 201, assistant=ASSISTANT)
    assert _senders(config, project_id, LOGIN_FORM) == [ASSISTANT] * 3

    # --- Its repository is built with its assistant, as without crowdsourcing --
    res = testapp.post(
        form_url + "/repository/create",
        {"form_pkey": "visit_id", "start_stage1": ""},
        status=302,
    )
    assert "FS_error" not in res.headers
    schema = _built(test_object, project_id, LOGIN_FORM)
    sent = _xml(os.path.join(work, "signed4.xml"), LOGIN_FORM, "S4", "Signed four")
    _push(test_object, CROWD, "push", sent, 201, assistant=ASSISTANT)
    submitted_by = dict(
        _query(
            config,
            "SELECT visit_id, _submitted_by FROM `{}`.maintable".format(schema),
        )
    )
    assert submitted_by["S4"] == ASSISTANT, submitted_by
    # Its testing submissions were imported as the assistant's too
    assert submitted_by["S1"] == ASSISTANT, submitted_by
    owners = _query(
        config,
        "SELECT DISTINCT coll_uuid FROM submission WHERE project_id = %(p)s "
        "AND form_id = %(f)s",
        p=project_id,
        f=LOGIN_FORM,
    )
    assert owners == [(assistant_uuid,)], owners
    _challenged(
        _push(
            test_object,
            CROWD,
            "push",
            _xml(os.path.join(work, "refused2.xml"), LOGIN_FORM, "R3", "Refused"),
            401,
        )
    )

    # An error of each kind: a visit sent again by the assistant, and, with
    # the form switched back to anyone, by a device nobody signed in on
    sent = _xml(os.path.join(work, "again1.xml"), LOGIN_FORM, "S4", "Again, signed")
    _push(test_object, CROWD, "push", sent, 201, assistant=ASSISTANT)
    _edit(test_object, CROWD, LOGIN_FORM, form_lock=True)
    assert _settings(test_object, project_id, LOGIN_FORM) == (1, 0)
    entries, _body = _form_list(test_object, CROWD)
    assert entries[LOGIN_FORM] == {"lock": "device"}
    sent = _xml(os.path.join(work, "again2.xml"), LOGIN_FORM, "S4", "Again, open")
    _push(test_object, CROWD, "push", sent, 201)
    errors = _query(
        config,
        "SELECT log_id, coll_uuid FROM jsonlog WHERE project_id = %(p)s "
        "AND form_id = %(f)s",
        p=project_id,
        f=LOGIN_FORM,
    )
    assert sorted(str(a_row[1]) for a_row in errors) == sorted(
        [assistant_uuid, "None"]
    ), errors

    # Requiring a login again, its error list names each sender, row by row,
    # as in a project without crowdsourcing
    _edit(test_object, CROWD, LOGIN_FORM, form_lock=True, form_requireslogin=True)
    res = testapp.post(
        "/user/{}/project/{}/assistantaccess/login".format(login, CROWD),
        {"login": ASSISTANT, "passwd": "123"},
        status=302,
    )
    assert "FS_error" not in res.headers
    res = testapp.get(
        "/user/{}/project/{}/assistantaccess/form/{}/errors?status=all".format(
            login, CROWD, LOGIN_FORM
        ),
        status=200,
    )
    assert ASSISTANT.encode() + b"<br/>" in res.body
    assert b"public<br/>" in res.body
    for log_id, coll_uuid in errors:
        res = testapp.get(
            "/user/{}/project/{}/assistantaccess/form/{}/{}/compare".format(
                login, CROWD, LOGIN_FORM, log_id
            ),
            status=200,
        )
        sender = ASSISTANT if coll_uuid else "public"
        assert "by {}.".format(sender).encode() in res.body, sender
    res = testapp.post(
        "/user/{}/project/{}/assistantaccess/logout".format(login, CROWD),
        status=302,
    )
    assert "FS_error" not in res.headers

    # --- A new version keeps both settings ------------------------------------
    res = testapp.post(
        form_url + "/merge",
        {"for_merging": "", "parent_project": project_id, "parent_form": LOGIN_FORM},
        status=302,
        upload_files=[("xlsx", _workbook(os.path.join(work, "v2.xlsx"), NEW_VERSION))],
    )
    assert "FS_error" not in res.headers
    assert _settings(test_object, project_id, NEW_VERSION) == (1, 1)
    entries, _body = _form_list(test_object, CROWD)
    assert entries[NEW_VERSION] == {"lock": "device", "requires_login": "assistant"}

    # Switched off, the list is as it was
    _edit(test_object, CROWD, LOGIN_FORM)
    _edit(test_object, CROWD, NEW_VERSION)
    entries, body = _form_list(test_object, CROWD)
    assert entries == {LOGIN_FORM: {}, NEW_VERSION: {}, OPEN_FORM: {}}, entries
    assert FS.encode() not in body

    # --- A project without crowdsourcing: the lock, never the login ----------
    signed_id = _project(test_object, SIGNED, crowdsourcing=False)
    _upload(test_object, work, SIGNED, SIGNED_FORM)
    signed_uuid = str(uuid.uuid4())
    res = testapp.post(
        "/user/{}/project/{}/assistants/add".format(login, SIGNED),
        {
            "coll_uuid": signed_uuid,
            "coll_id": SIGNED_ASSISTANT,
            "coll_name": SIGNED_ASSISTANT,
            "coll_password": "123",
            "coll_password2": "123",
            "coll_prjshare": 0,
        },
        status=302,
    )
    assert "FS_error" not in res.headers
    signed_url = "/user/{}/project/{}/form/{}".format(login, SIGNED, SIGNED_FORM)
    res = testapp.post(
        signed_url + "/assistants/add",
        {
            "coll_id": "{}|{}|{}".format(signed_id, SIGNED_ASSISTANT, signed_uuid),
            "coll_can_submit": "1",
        },
        status=302,
    )
    assert "FS_error" not in res.headers
    res = testapp.get(signed_url + "/edit", status=200)
    assert b'name="form_lock"' in res.body
    assert b'name="form_requireslogin"' not in res.body
    # A login posted there anyway is not stored: it means nothing here
    _edit(test_object, SIGNED, SIGNED_FORM, form_lock=True, form_requireslogin=True)
    assert _settings(test_object, signed_id, SIGNED_FORM) == (1, 0)
    entries, _body = _form_list(
        test_object, SIGNED, FS_for_testing="true", FS_user_for_testing=SIGNED_ASSISTANT
    )
    assert entries == {SIGNED_FORM: {"lock": "device"}}, entries
    res = testapp.get(signed_url, status=200)
    assert b"Locked on the phones" in res.body
    assert b"Requires login" not in res.body
