"""The answer to a time question, as the apps write it since 2026.12.06.

They write 10:30:00 where they wrote 10:30:00.000-06:00 (JavaRosa 7). The
column is a datetime, so jsontomysql puts a date in front of a time. Until
RSTools a31df7b it did so only when the time had a point in it, and what
happened to the others depended on the time. There is a test for each:

- 10:30:00, like any time picked on a phone, was refused by MySQL, and the
  whole submission went to the logs with it. The phone counted it as sent;
- 10:12:30 was a date to MySQL. It stored 30 December 2010, and nobody was
  told.

Both go the way a phone sends them. The repository must hold the time with
the date in front, and the form's error log nothing.

The repository is built in this process, as the worker does it (in_process),
so no Celery worker's code matters here.
"""

import os
import shutil
import uuid

from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from .encryption_forms import (
    _assistant,
    _give,
    _new_project,
    _project_id,
    _query,
    _upload,
    _workbook,
)
from .form_lock import _push
from .in_process import build_in_process, form_row

CODE = "time_answers"
FORM = "time_form"
QUESTIONS = [
    ["text", "pid", "ID", "", ""],
    ["time", "visit_time", "Time of the visit", "", ""],
]


def _loader_has_the_rule(config):
    """Whether the installed jsontomysql dates a time without a point. It
    tells by the pattern of the rule, which is in the program, and not by
    what the program does with a time: that is what is tested here."""
    program = os.path.join(config["odktools.path"], "JSONToMySQL", "jsontomysql")
    with open(program, "rb") as a_file:
        return b"d{1,2}:" in a_file.read()


def _logged(engine, project_id):
    """What the form's error log says: the text of every log there is."""
    logs = []
    for (log_file,) in _query(
        engine,
        "SELECT log_file FROM jsonlog WHERE project_id = %(p)s AND form_id = %(f)s",
        p=project_id,
        f=FORM,
    ):
        with open(log_file, encoding="utf-8") as a_file:
            logs.append(a_file.read())
    return logs


def _stored(test_object, engine, work, project_id, assistant, answer):
    """Sends a submission with this answer as a phone does, and returns what
    the repository has for it: None when it has no such submission."""
    pid = uuid.uuid4().hex[:12]
    path = os.path.join(work, pid + ".xml")
    with open(path, "w") as a_file:
        a_file.write(
            '<?xml version="1.0" ?><data id="{}" version="1"><pid>{}</pid>'
            "<visit_time>{}</visit_time><meta><instanceID>uuid:{}</instanceID>"
            "</meta></data>".format(FORM, pid, answer, uuid.uuid4())
        )
    # 201 too for a submission that goes to the logs: the phone is told that
    # it arrived, and never sends it again
    _push(test_object, CODE, "submission", path, 201, assistant[0])
    schema = form_row(test_object.server_config, project_id, FORM)["form_schema"]
    rows = _query(
        engine,
        "SELECT CAST(visit_time AS CHAR) FROM `{}`.maintable "
        "WHERE pid = %(pid)s".format(schema),
        pid=pid,
    )
    return rows[0][0] if rows else None


def _a_time_picked_on_a_phone(*sending):
    test_object, engine, work, project_id, assistant = sending
    stored = _stored(test_object, engine, work, project_id, assistant, "10:30:00")
    assert _logged(engine, project_id) == []
    assert stored == "2019-01-01 10:30:00"


def _a_time_mysql_takes_for_a_date(*sending):
    test_object, engine, work, project_id, assistant = sending
    stored = _stored(test_object, engine, work, project_id, assistant, "10:12:30")
    assert _logged(engine, project_id) == []
    assert stored == "2019-01-01 10:12:30"


def t_e_s_t_time_answers(test_object):
    login = test_object.randonLogin
    testapp = test_object.testapp
    config = test_object.server_config
    if os.environ.get("CIRCLECI") and not _loader_has_the_rule(config):
        # Only CI may lack it: its image holds the RSTools of the day it was
        # built. Anywhere else a loader without the rule loses submissions.
        print("\tNot tested: CI's jsontomysql predates RSTools a31df7b")
        return
    work = os.path.join(test_object.working_dir, "time_answers")
    if os.path.exists(work):
        shutil.rmtree(work)
    os.makedirs(work)
    engine = create_engine(config["sqlalchemy.url"], poolclass=NullPool)
    try:
        _new_project(testapp, login, CODE)
        project_id = _project_id(engine, login, CODE)
        assistant = _assistant(testapp, login, CODE)
        res = _upload(
            testapp,
            login,
            CODE,
            _workbook(os.path.join(work, FORM + ".xlsx"), FORM, QUESTIONS),
        )
        assert "FS_error" not in res.headers
        _give(testapp, login, CODE, FORM, project_id, assistant)
        build_in_process(test_object, project_id, CODE, FORM, "pid", [])

        sending = (test_object, engine, work, project_id, assistant)
        _a_time_picked_on_a_phone(*sending)
        _a_time_mysql_takes_for_a_date(*sending)
    finally:
        engine.dispose()
