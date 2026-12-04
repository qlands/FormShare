"""Who made a change and why, as the audit triggers read them: two variables
of the connection, @odktools_current_user and @odktools_update_reason
(processes/audit_triggers.py, audited_as).

A request's session runs on a connection of the pool. Once its transaction
ends, the session hands the connection back, and its next statement may run
on another one (measured on MySQL, 2026-12-04: CONNECTION_ID() changed
across a commit, and a later session on the first connection found the
user still set). So the variables are cleared before the commit or the
rollback, never after: left on a pooled connection, they are recorded with
the next change made there, by whichever request takes it.
delete_submission cleared the reason after its commit, and "Delete all
submissions", the actions' writes, a refused reassignment and a failed
property backfill did not clear the user at all.

Each runs here against a session that runs no SQL and remembers every
statement, COMMIT and ROLLBACK included, so the order is what is checked.
test_20 does the same for delete_submission.
"""

import types

import pytest
from sqlalchemy.exc import OperationalError

from formshare.processes import audit_triggers
from formshare.processes.actions import server as actions_server
from formshare.processes.audit_triggers import CLEAR_AUDIT, SET_AUDIT, audited_as
from formshare.processes.db import case_management
from formshare.processes.submission import api

CLEAR = (CLEAR_AUDIT, None)
COMMIT = ("COMMIT", None)
ROLLBACK = ("ROLLBACK", None)


def audit(user, reason=None):
    return SET_AUDIT, {"user": user, "reason": reason}


class RecordingSession:
    """A session that runs no SQL: it remembers each statement with its
    parameters, and where the transaction ended, answers every query with
    rows, and raises refusals[start] for a statement that starts so."""

    def __init__(self, rows=None, refusals=None):
        self.rows = rows or []
        self.refusals = refusals or {}
        self.statements = []

    def execute(self, statement, params=None):
        sql = str(statement)
        self.statements.append((sql, params))
        for a_start, an_error in self.refusals.items():
            if sql.startswith(a_start):
                raise an_error
        rows = self.rows
        return types.SimpleNamespace(
            fetchone=lambda: rows[0] if rows else None, fetchall=lambda: rows
        )

    def commit(self):
        self.statements.append(COMMIT)

    def rollback(self):
        self.statements.append(ROLLBACK)

    def query(self, *entities):
        session = self

        class Query:
            def filter(self, *criteria):
                return self

            def delete(self):
                session.statements.append(
                    ("DELETE {}".format(entities[0].__tablename__), None)
                )

        return Query()

    def add(self, an_object):
        self.statements.append(("ADD {}".format(type(an_object).__name__), None))


def request_on(session, settings=None):
    return types.SimpleNamespace(
        dbsession=session,
        registry=types.SimpleNamespace(settings=settings or {}),
        translate=lambda text: text,
    )


@pytest.fixture
def errors(monkeypatch):
    """What the helper logs."""
    logged = []
    monkeypatch.setattr(
        audit_triggers, "log", types.SimpleNamespace(error=logged.append)
    )
    return logged


def lost_connection(sql):
    return OperationalError(sql, {}, Exception("Lost connection to MySQL"))


# ---------------------------------------------------------------------------
# The helper
# ---------------------------------------------------------------------------


def test_the_writes_of_the_block_are_audited_and_both_cleared_inside_it(errors):
    session = RecordingSession()
    with audited_as(session, "ana", "Registered twice", "deleting row-1"):
        session.execute("DELETE FROM `FS_f`.maintable")
    session.commit()
    assert session.statements == [
        audit("ana", "Registered twice"),
        ("DELETE FROM `FS_f`.maintable", None),
        CLEAR,
        COMMIT,
    ]
    assert errors == []


def test_no_reason_is_set_as_none_so_that_one_left_before_is_never_recorded():
    session = RecordingSession()
    with audited_as(session, "ana"):
        pass
    assert session.statements == [audit("ana", None), CLEAR]


def test_a_refused_write_is_cleared_before_it_is_rolled_back(errors):
    refused = OperationalError("UPDATE", {}, Exception("3819 fsenc_"))
    session = RecordingSession(refusals={"UPDATE": refused})
    with pytest.raises(OperationalError):
        with audited_as(session, "ana"):
            session.execute("UPDATE `FS_f`.maintable SET a = 1")
    session.rollback()
    assert session.statements[-3:] == [
        ("UPDATE `FS_f`.maintable SET a = 1", None),
        CLEAR,
        ROLLBACK,
    ]


def test_a_clearing_that_fails_is_logged_and_neither_hides_nor_raises(errors):
    session = RecordingSession(refusals={CLEAR_AUDIT: lost_connection(CLEAR_AUDIT)})
    with audited_as(session, "ana", None, "reassigning case row-1"):
        pass
    assert errors == [
        "Could not clear the audit's user and reason after reassigning case "
        "row-1: {}".format(lost_connection(CLEAR_AUDIT))
    ]
    # An error of the block itself is the one raised
    session = RecordingSession(
        refusals={
            CLEAR_AUDIT: lost_connection(CLEAR_AUDIT),
            "UPDATE": ValueError("the write"),
        }
    )
    with pytest.raises(ValueError, match="the write"):
        with audited_as(session, "ana"):
            session.execute("UPDATE `FS_f`.maintable SET a = 1")


# ---------------------------------------------------------------------------
# "Delete all submissions"
# ---------------------------------------------------------------------------


@pytest.fixture
def zap(monkeypatch, tmp_path):
    """delete_all_submission with nothing around it, as test_22's: the form's
    schema and directory are given, and the take-back of the actions' runs
    and the indexes are stand-ins."""
    (tmp_path / "forms" / "f" / "submissions").mkdir(parents=True)
    state = {"errors": [], "taken_back": []}
    monkeypatch.setattr(api, "get_form_schema", lambda request, project, form: "FS_f")
    monkeypatch.setattr(api, "get_form_directory", lambda request, project, form: "f")
    monkeypatch.setattr(api, "get_odk_path", lambda request: str(tmp_path))
    monkeypatch.setattr(
        api,
        "take_back_runs",
        lambda request, project, schema: state["taken_back"].append(schema),
    )
    monkeypatch.setattr(api, "delete_dataset_from_index", lambda *args: None)
    monkeypatch.setattr(api, "delete_form_records", lambda *args: None)
    monkeypatch.setattr(
        api,
        "log",
        types.SimpleNamespace(error=state["errors"].append, info=lambda message: None),
    )
    return state


def zap_all(session):
    # The project's owner, and the editor who deletes
    return api.delete_all_submission(
        request_on(session), "owner", "project-1", "form-1", "ana"
    )


def test_deleting_all_clears_the_audits_user_before_the_take_back_is_committed(
    zap,
):
    session = RecordingSession(rows=[("maintable",), ("lkpsex",)])
    assert zap_all(session) == (True, "")
    assert zap["taken_back"] == ["FS_f"]
    # Audited as the person deleting, as a single deletion is, not as the
    # project's owner
    assert audit("owner") not in session.statements
    taken_back = session.statements.index(audit("ana"))
    assert session.statements[taken_back : taken_back + 3] == [
        audit("ana"),
        CLEAR,
        COMMIT,
    ]


def test_deleting_all_turns_the_foreign_keys_on_again_when_a_truncate_fails(zap):
    """A session-scoped variable too: left off, every later write on that
    pooled connection would skip the foreign keys."""
    refused = OperationalError("TRUNCATE", {}, Exception("1205 Lock wait timeout"))
    session = RecordingSession(
        rows=[("maintable",), ("lkpsex",)], refusals={"TRUNCATE": refused}
    )
    deleted, message = zap_all(session)
    assert not deleted
    assert "Lock wait timeout" in message
    # On again right after the refused TRUNCATE, before the request's
    # rollback hands the connection back
    assert session.statements[-4:] == [
        ("SET FOREIGN_KEY_CHECKS = 0", None),
        ("SHOW TABLES FROM `FS_f`", None),
        ("TRUNCATE TABLE `FS_f`.`maintable`", None),
        ("SET FOREIGN_KEY_CHECKS = 1", None),
    ]


# ---------------------------------------------------------------------------
# The actions' writes
# ---------------------------------------------------------------------------

PLAN = [{"table": "maintable", "rowuuid": "case-1", "column": "visits", "value": 2}]
WRITE = (
    "UPDATE `FS_c`.`maintable` SET `visits` = :v WHERE rowuuid = :r",
    {"v": 2, "r": "case-1"},
)


def test_an_actions_writes_are_audited_with_no_reason_and_cleared_before_the_commit():
    session = RecordingSession()
    actions_server._apply(request_on(session), "FS_c", PLAN, "officer-1")
    assert session.statements == [audit("officer-1", None), WRITE, CLEAR, COMMIT]


def test_an_action_refused_on_an_encrypted_column_is_cleared_before_its_rollback(
    monkeypatch,
):
    refused = OperationalError("UPDATE", {}, Exception("3819 fsenc_visits"))
    monkeypatch.setattr(actions_server, "is_encrypted_refusal", lambda e: True)
    session = RecordingSession(refusals={"UPDATE": refused})
    with pytest.raises(actions_server.ModuleError, match="is encrypted"):
        actions_server._apply(request_on(session), "FS_c", PLAN, "officer-1")
    # The run's caller rolls back; the variables are off the connection first
    assert session.statements == [audit("officer-1", None), WRITE, CLEAR]


# ---------------------------------------------------------------------------
# The Case Explorer's reassignment and a property's backfill
# ---------------------------------------------------------------------------

REASSIGN = (
    "UPDATE `FS_c`.`maintable` SET `_assigned_to` = :assignee WHERE `rowuuid` = "
    ":rowuuid AND NOT (`_assigned_to` <=> :assignee)",
    {"assignee": "ben", "rowuuid": "case-1"},
)


def test_a_reassignment_is_cleared_before_its_commit_and_before_a_refusals_rollback(
    monkeypatch,
):
    session = RecordingSession()
    assert case_management.reassign_case(
        request_on(session), "FS_c", "case-1", "ben", "owner"
    )
    assert session.statements == [audit("owner"), REASSIGN, CLEAR, COMMIT]

    monkeypatch.setattr(
        case_management, "log", types.SimpleNamespace(error=lambda message: None)
    )
    refused = OperationalError("UPDATE", {}, Exception("1205 Lock wait timeout"))
    session = RecordingSession(refusals={"UPDATE": refused})
    assert not case_management.reassign_case(
        request_on(session), "FS_c", "case-1", "ben", "owner"
    )
    assert session.statements == [audit("owner"), REASSIGN, CLEAR, ROLLBACK]


@pytest.fixture
def property_backfill(monkeypatch):
    """add_table_property with nothing around it: a repository whose table
    has no property yet, the DDL and the triggers stand-ins."""
    monkeypatch.setattr(
        case_management, "_form_schema", lambda request, project, form: "FS_c"
    )
    monkeypatch.setattr(
        case_management, "get_table_properties", lambda request, p, f, t: []
    )
    monkeypatch.setattr(
        case_management,
        "get_table_columns",
        lambda request, p, f, t: [{"field_name": "rowuuid"}],
    )
    monkeypatch.setattr(
        case_management, "_properties_table_exists", lambda request, s, t: True
    )
    monkeypatch.setattr(case_management, "properties_ddl", lambda *args: "ALTER")
    monkeypatch.setattr(
        case_management,
        "regenerate_properties_audit",
        lambda request, s, t: (True, ""),
    )
    monkeypatch.setattr(case_management, "backfill_sql", lambda s, t: "BACKFILL")
    monkeypatch.setattr(
        case_management, "_install_creation_trigger", lambda *args: None
    )
    monkeypatch.setattr(
        case_management, "log", types.SimpleNamespace(error=lambda message: None)
    )


def add_property(session):
    return case_management.add_table_property(
        request_on(session),
        "project-1",
        "form-1",
        "maintable",
        "visits",
        "integer",
        "0",
        "Visits so far",
        "owner",
    )


def test_a_propertys_backfill_is_cleared_before_anything_ends_the_transaction(
    property_backfill,
):
    session = RecordingSession(rows=[("utf8mb4", "utf8mb4_unicode_ci")])
    assert add_property(session) == (True, "")
    backfill = session.statements.index(("BACKFILL", None))
    assert session.statements[backfill - 1 : backfill + 2] == [
        audit("owner"),
        ("BACKFILL", None),
        CLEAR,
    ]
    assert session.statements[-2:] == [("ADD TableProperty", None), COMMIT]

    refused = OperationalError("BACKFILL", {}, Exception("1366 Incorrect value"))
    session = RecordingSession(
        rows=[("utf8mb4", "utf8mb4_unicode_ci")], refusals={"BACKFILL": refused}
    )
    ok, message = add_property(session)
    assert not ok
    assert session.statements[-4:] == [
        audit("owner"),
        ("BACKFILL", None),
        CLEAR,
        ROLLBACK,
    ]
