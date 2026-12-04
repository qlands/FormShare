"""The server side of a run: the input from the repository, the writes into
it, the record of what happened (actions-api.md; formshare.md section 3.3).

``run_for_submission`` is the one entry point: called by ``store_json_file``
and ``push_revision`` right after JSONToMySQL returned 0, by the logs page
for a retry, and by the actions screen for a dry run. It assembles the
input from the repository (typed as the contract says), runs the module --
in RSTools' runactions when it is installed, in the interim engine
otherwise -- validates each write against the type of its target and turns
it into the value MySQL will hold, applies the writes that change something
in one transaction with the audit user set -- or, for a dry run, applies
nothing -- and records the run with a report of what is stored. A failure
after a successful load never reaches the submission: it is recorded and
shown beside the load errors, with a retry.

The input is built the way RSTools' MirrorInput builds it over the device's
SQLite (rstools.md 13.4), so that a module sees the same objects on both:
every stored column of a row but the control columns and the ``_rowid``
keys -- never what MySQL generates -- a continuation's columns folded into
the row it continues, a multi-select's codes in their order, repeat rows in
the order of their ``_rowid``, the lookups by code with the last row winning.
"""

import datetime
import decimal
import json
import logging
import os
import re
import uuid

from sqlalchemy import text

from formshare.models import ActionRun, DictField, DictTable, Odkform, map_from_schema
from formshare.processes.audit_triggers import audited_as
from formshare.processes.db.encryption import is_encrypted_refusal
from formshare.processes.actions.compiler import explain_failure
from formshare.processes.actions.host import (
    BINARY,
    ModuleError,
    js_json,
    js_string,
    lookups_named,
    run_module,
    writes_from_changes,
    _same,
)
from formshare.processes.db.actions import (
    CONTROL_COLUMNS,
    case_source_of,
    continuations_of,
    get_action_module,
    js_type_of,
)
from formshare.processes.db.case_management import (
    get_table_properties,
    validate_property_default,
)

__all__ = [
    "run_for_submission",
    "run_after_load",
    "retry_run",
    "build_input",
    "get_form_runs",
    "get_run",
    "main_rowuuid_of",
    "render",
    "store_value",
    "engine_path",
]

log = logging.getLogger("formshare")

_MSEL = re.compile(r"_msel_")
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# ASCII digits, the whole text: \d is any script's digit in Python 3, and $
# lets a final newline through (rstools.md 15.4 b). Used with fullmatch.
_DATE = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")
_DATETIME = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2}) ([0-9]{2}):([0-9]{2}):([0-9]{2})"
)
_INT_MIN, _INT_MAX = -2147483648, 2147483647

# A property's type as a column: what the module sees, the characters a text
# holds, the places a number keeps and the digits before its point
# (processes/db/case_management.py, PROPERTY_TYPES).
_PROPERTY_COLUMN = {
    "string": ("string", 255, 0, 0),
    "integer": ("integer", 0, 0, 0),
    "decimal": ("double", 0, 3, 7),
    "date": ("date", 0, 0, 0),
    "datetime": ("datetime", 0, 0, 0),
    "geopoint": ("geopoint", 80, 0, 0),
    "geotrace": ("geotrace", 0, 0, 0),
    "geoshape": ("geoshape", 0, 0, 0),
}


def _q(name):
    if not _IDENT.match(name or ""):
        raise ModuleError("Not an identifier: {}".format(name))
    return "`" + name + "`"


# ---------------------------------------------------------------------------
# Typing (actions-api.md section 6)
# ---------------------------------------------------------------------------


def typed(value, js_type):
    """A repository value as the module sees it."""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", "replace")
    if js_type == "integer":
        try:
            return int(value)
        except (TypeError, ValueError):
            try:
                number = float(value)
            except (TypeError, ValueError):
                return None
            return int(number) if number.is_integer() else None
    if js_type == "double":
        try:
            return float(value)
        except (TypeError, ValueError):
            return None
    if js_type == "date":
        if isinstance(value, (datetime.date, datetime.datetime)):
            return value.strftime("%Y-%m-%d")
        return str(value)[:10]
    if js_type == "datetime":
        if isinstance(value, datetime.datetime):
            return value.strftime("%Y-%m-%d %H:%M:%S")
        return str(value)
    if isinstance(value, datetime.datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, datetime.date):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, decimal.Decimal):
        return float(value)
    return str(value)


def render(value):
    """A value as JavaScript's String() spells it, for the change report;
    a date as its ISO text; NULL as None."""
    if isinstance(value, datetime.datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, datetime.date):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, decimal.Decimal):
        return js_string(float(value))
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace")
    return js_string(value)


# ---------------------------------------------------------------------------
# The dictionary and the stored columns
# ---------------------------------------------------------------------------


def _tables(request, project_id, form_id):
    res = (
        request.dbsession.query(DictTable)
        .filter(DictTable.project_id == project_id)
        .filter(DictTable.form_id == form_id)
        .order_by(DictTable.table_index)
        .all()
    )
    return map_from_schema(res)


def _fields(request, project_id, form_id, table_name):
    res = (
        request.dbsession.query(DictField)
        .filter(DictField.project_id == project_id)
        .filter(DictField.form_id == form_id)
        .filter(DictField.table_name == table_name)
        .all()
    )
    return map_from_schema(res)


class _Reader:
    """What one run reads, with what it learns about a table kept for the
    rest of the run: the columns MySQL stores (never the ones it generates:
    the geometry of a trace or of a GeoJSON lookup would come back as WKB,
    rstools.md 13.4) and the type a module sees each one as."""

    def __init__(self, request):
        self.request = request
        self._columns = {}
        self._types = {}

    def columns(self, schema, table):
        """[(column, data type)] a table stores, in order; [] when there is
        no such table."""
        key = (schema, table)
        if key not in self._columns:
            rows = self.request.dbsession.execute(
                text(
                    "SELECT COLUMN_NAME, DATA_TYPE, EXTRA FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA = :s AND TABLE_NAME = :t ORDER BY ORDINAL_POSITION"
                ),
                {"s": schema, "t": table},
            ).fetchall()
            self._columns[key] = [
                (r[0], r[1]) for r in rows if "GENERATED" not in (r[2] or "").upper()
            ]
        return self._columns[key]

    def types(self, project_id, form_id, schema, table):
        """{column: js type}, by the dictionary; a column the dictionary does
        not name is typed by what MySQL stores."""
        key = (project_id, form_id, schema, table)
        if key not in self._types:
            out = {}
            for column, data_type in self.columns(schema, table):
                out[column] = js_type_of(data_type)
            for a_field in _fields(self.request, project_id, form_id, table):
                name = a_field["field_name"]
                odk_type = (a_field.get("field_odktype") or "").lower()
                if odk_type == "select all that apply":
                    out[name] = "string"
                elif name in out:
                    out[name] = js_type_of(a_field.get("field_type"), odk_type)
            self._types[key] = out
        return self._types[key]

    def select(self, schema, table, where, params, order_by=None):
        """The stored columns of the rows of a table, as dicts."""
        columns = [c for c, _ in self.columns(schema, table)]
        if not columns:
            raise ModuleError("The repository has no table {}".format(table))
        sql = "SELECT {} FROM {}.{} WHERE {}".format(
            ",".join(_q(c) for c in columns), _q(schema), _q(table), where
        )
        if order_by:
            sql = sql + " ORDER BY " + _q(order_by)
        result = self.request.dbsession.execute(text(sql), params)
        return [dict(zip(columns, row)) for row in result.fetchall()]

    def has_column(self, schema, table, column):
        return any(c == column for c, _ in self.columns(schema, table))


def _row_values(row, types):
    """{column: typed} of a row, the control columns and the keys left out."""
    values = {}
    for column, value in row.items():
        if column in CONTROL_COLUMNS or column.endswith("_rowid"):
            continue
        values[column] = typed(value, types.get(column, "string"))
    return values


# ---------------------------------------------------------------------------
# The input
# ---------------------------------------------------------------------------


def main_rowuuid_of(uuid_file):
    """The main row's rowuuid from the file JSONToMySQL writes (-U): one
    ``table,rowuuid`` line per row, the main table's first."""
    try:
        with open(uuid_file) as a_file:
            for line in a_file:
                parts = line.strip().split(",")
                if len(parts) >= 2 and parts[0] == "maintable":
                    return parts[1]
    except OSError:
        return None
    return None


def _submission_input(reader, project_id, form_id, schema, main_rowuuid):
    request = reader.request
    tables = _tables(request, project_id, form_id)
    extended = continuations_of(request, project_id, form_id)
    main_rows = reader.select(schema, "maintable", "rowuuid = :r", {"r": main_rowuuid})
    if not main_rows:
        raise ModuleError(
            "The submission's row {} is not in the repository".format(main_rowuuid)
        )
    main = main_rows[0]

    # A continuation row is not one a module meets: what it holds belongs to
    # the row it continues, named by link_rowuuid.
    continued_by = {}
    extra = {}
    for ext_table in sorted(extended):
        types = reader.types(project_id, form_id, schema, ext_table)
        for row in reader.select(
            schema, ext_table, "root_rowuuid = :r", {"r": main_rowuuid}
        ):
            link = row.get("link_rowuuid")
            if not link:
                continue
            continued_by[row.get("rowuuid")] = link
            extra.setdefault(link, {}).update(_row_values(row, types))

    # A multi-select's codes, in their order, attributed to the row they hang
    # off -- through link_rowuuid when that row is a continuation's.
    selections = {}
    for a_table in tables:
        name = a_table["table_name"]
        if a_table.get("table_lkp") or not _MSEL.search(name):
            continue
        variable = name.split("_msel_", 1)[1]
        if not reader.has_column(schema, name, variable):
            continue
        order = "rowindex" if reader.has_column(schema, name, "rowindex") else None
        sql = "SELECT parent_rowuuid, {} FROM {}.{} WHERE root_rowuuid = :r".format(
            _q(variable), _q(schema), _q(name)
        )
        if order:
            sql = sql + " ORDER BY rowindex"
        for parent, code in request.dbsession.execute(
            text(sql), {"r": main_rowuuid}
        ).fetchall():
            if parent is None:
                continue
            owner = continued_by.get(parent, parent)
            selections.setdefault(owner, {}).setdefault(variable, []).append(
                "" if code is None else str(code)
            )

    repeats = [
        a_table
        for a_table in tables
        if a_table["table_name"] != "maintable"
        and not a_table.get("table_lkp")
        and not _MSEL.search(a_table["table_name"])
        and a_table["table_name"] not in extended
        and a_table.get("parent_table")
    ]

    def module_parent(a_table):
        """What a repeat hangs off in the module's eyes: a continuation
        stands for the table it continues."""
        parent = a_table.get("parent_table")
        while parent in extended:
            parent = extended[parent]
        return parent

    def node(row, types):
        uuid_ = row.get("rowuuid")
        values = _row_values(row, types)
        values.update(extra.get(uuid_, {}))
        return {
            "rowuuid": uuid_,
            "parent_rowuuid": row.get("parent_rowuuid"),
            "values": values,
            "repeats": {},
            "selections": selections.get(uuid_, {}),
        }

    children = {}
    for a_table in repeats:
        name = a_table["table_name"]
        types = reader.types(project_id, form_id, schema, name)
        order = (
            name + "_rowid"
            if reader.has_column(schema, name, name + "_rowid")
            else None
        )
        for row in reader.select(
            schema, name, "root_rowuuid = :r", {"r": main_rowuuid}, order
        ):
            parent = row.get("parent_rowuuid")
            children.setdefault((name, continued_by.get(parent, parent)), []).append(
                node(row, types)
            )

    def attach(a_node, table_name):
        for a_table in repeats:
            if module_parent(a_table) != table_name:
                continue
            rows = children.get((a_table["table_name"], a_node["rowuuid"]), [])
            for a_row in rows:
                attach(a_row, a_table["table_name"])
            a_node["repeats"][a_table["table_name"]] = rows

    submission = node(main, reader.types(project_id, form_id, schema, "maintable"))
    submission["parent_rowuuid"] = None
    attach(submission, "maintable")
    submission["submitted_by"] = main.get("_submitted_by")
    submission["submitted_date"] = render(main.get("_submitted_date"))
    return submission, main


def _case_row(reader, source, table_name, rowuuid):
    """A row of the source repository with its properties, as the module's
    case object, or None."""
    schema = source["schema"]
    rows = reader.select(schema, table_name, "rowuuid = :r", {"r": rowuuid})
    if not rows:
        return None
    row = rows[0]
    types = reader.types(source["project"], source["form"], schema, table_name)
    properties = {}
    defined = get_table_properties(
        reader.request, source["project"], source["form"], table_name
    )
    if defined:
        prop_rows = reader.select(
            schema, table_name + "_properties", "rowuuid = :r", {"r": rowuuid}
        )
        prop_row = prop_rows[0] if prop_rows else {}
        for a_property in defined:
            name = a_property["property_name"]
            properties[name] = typed(
                prop_row.get(name),
                {
                    "integer": "integer",
                    "decimal": "double",
                    "date": "date",
                    "datetime": "datetime",
                }.get(a_property["property_type"], "string"),
            )
    active = row.get("_active")
    return {
        "table": table_name,
        "rowuuid": rowuuid,
        "active": True if active is None else int(active) == 1,
        "values": _row_values(row, types),
        "properties": properties,
        "parent_rowuuid": row.get("parent_rowuuid"),
        "parent": None,
    }


def _case_input(reader, source, main):
    if source is None or not source.get("schema"):
        return None
    if source.get("selector_field"):
        selector = main.get(source["selector_field"])
        if selector is None or str(selector).strip() == "":
            return None
        rowuuid = str(selector).strip()
    else:
        # A form without a case link acts on its own rows.
        rowuuid = main.get("rowuuid")
    case = _case_row(reader, source, source["table"], rowuuid)
    if case is None:
        return None
    if source.get("parent_table") and case.get("parent_rowuuid"):
        case["parent"] = _case_row(
            reader, source, source["parent_table"], case["parent_rowuuid"]
        )
        if case["parent"] is not None:
            case["parent"].pop("parent_rowuuid", None)
    case.pop("parent_rowuuid", None)
    return case


def _lookup_tables(reader, module, places):
    """{list: {code: row}} for every list the module names, from the first
    place -- (schema, project, form) -- whose repository has it.

    A row is its data columns: the code, the label, the filter columns and
    whatever else the list carries -- not rowuuid, not the surrogate
    ``<list>_rowid`` a list with repeated codes is keyed by, and not what
    MySQL generates. Where a code repeats, the last row in the list's order
    is the one a code finds (actions-api.md 4.3)."""
    out = {}
    for name in lookups_named(module):
        if not _IDENT.match(name):
            continue
        table = "lkp" + name
        for schema, project_id, form_id in places:
            if not schema or not reader.columns(schema, table):
                continue
            code_column = name + "_cod"
            rowid = name + "_rowid"
            if reader.has_column(schema, table, rowid):
                order = rowid
            elif reader.has_column(schema, table, code_column):
                order = code_column
            else:
                order = None
            types = reader.types(project_id, form_id, schema, table)
            by_code = {}
            for row in reader.select(schema, table, "1 = 1", {}, order):
                code = row.get(code_column)
                if code is None:
                    continue
                by_code[str(code)] = {
                    column: typed(value, types.get(column, "string"))
                    for column, value in row.items()
                    if column != "rowuuid" and not column.endswith("_rowid")
                }
            out[name] = by_code
            break
    return out


def build_input(
    request, project_id, form_id, schema, main_rowuuid, module, user, now=None
):
    """The input of a run, assembled from the repository."""
    reader = _Reader(request)
    submission, main = _submission_input(
        reader, project_id, form_id, schema, main_rowuuid
    )
    source = case_source_of(request, project_id, form_id)
    if source is not None and source.get("own") and not source.get("schema"):
        source = dict(source, schema=schema)
    case = _case_input(reader, source, main)
    places = [(schema, project_id, form_id)]
    if source is not None and source.get("schema") and source["schema"] != schema:
        places.append((source["schema"], source["project"], source["form"]))
    lookups = _lookup_tables(reader, module, places)
    return {
        "submission": submission,
        "case": case,
        "lookups": lookups,
        "now": now or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "user": user,
        "_source": source,
    }


def _new_properties(request, project_id, form_id, table_name):
    """{property: its default, typed}: what the property row of a new row
    holds, the AFTER INSERT trigger giving it its columns' defaults."""
    properties = {}
    for a_property in get_table_properties(request, project_id, form_id, table_name):
        properties[a_property["property_name"]] = typed(
            a_property.get("property_default") or None,
            {
                "integer": "integer",
                "decimal": "double",
                "date": "date",
                "datetime": "datetime",
            }.get(a_property["property_type"], "string"),
        )
    return properties


def _stand_in_case(reader, source, table_name, rowuuid, active):
    """A row of the case's source as a new one stands, for a test with typed
    answers: every column null and every property at its default."""
    types = reader.types(
        source["project"], source["form"], source["schema"], table_name
    )
    return {
        "table": table_name,
        "rowuuid": rowuuid,
        "active": active,
        "values": _row_values(dict.fromkeys(types), types),
        "properties": _new_properties(
            reader.request, source["project"], source["form"], table_name
        ),
        "parent": None,
    }


def sample_input(request, project_id, form_id, schema, module, user, sample):
    """The input of a dry run over answers someone typed, so that an action
    can be tried before any submission has arrived: what build_input would
    build from a submission with those answers.

    ``sample`` is {"answers": {question: value}, "repeats": {repeat: [{column:
    value}]}}. Every stored column is there, typed as a run types it, and
    what was not answered is null, as in a real submission. A multi-select's
    answer is its list of codes. The case is a stand-in (_stand_in_case),
    served by the list, its parent one too, and the selector answers it. A
    form without a case link acts on its own row, which is then the typed
    answers with each property at its default.
    """
    reader = _Reader(request)
    answers = sample.get("answers") or {}
    typed_repeats = sample.get("repeats") or {}
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    extended = continuations_of(request, project_id, form_id)
    source = case_source_of(request, project_id, form_id)
    if source is not None and source.get("own") and not source.get("schema"):
        source = dict(source, schema=schema)

    def answered(table_name, given):
        types = dict(reader.types(project_id, form_id, schema, table_name))
        for ext_table, continued in extended.items():
            if continued == table_name:
                types.update(reader.types(project_id, form_id, schema, ext_table))
        values = {}
        selections = {}
        for column, js_type in types.items():
            if column in CONTROL_COLUMNS or column.endswith("_rowid"):
                continue
            value = given.get(column)
            if isinstance(value, list):
                codes = [str(code) for code in value if str(code).strip() != ""]
                selections[column] = codes
                value = " ".join(codes) if codes else None
            elif value is not None and str(value).strip() == "":
                value = None
            values[column] = None if value is None else typed(value, js_type)
        return values, selections

    def module_parent(a_table):
        parent = a_table.get("parent_table")
        while parent in extended:
            parent = extended[parent]
        return parent

    repeats = [
        a_table
        for a_table in _tables(request, project_id, form_id)
        if a_table["table_name"] != "maintable"
        and not a_table.get("table_lkp")
        and not _MSEL.search(a_table["table_name"])
        and a_table["table_name"] not in extended
        and a_table.get("parent_table")
    ]
    children = {}
    for a_table in repeats:
        children.setdefault(module_parent(a_table), []).append(a_table["table_name"])

    values, selections = answered("maintable", answers)
    submission = {
        "rowuuid": "sample",
        "parent_rowuuid": None,
        "values": values,
        "repeats": {},
        "selections": selections,
        "submitted_by": user,
        "submitted_date": now,
    }
    # Rows are typed for the repeats of the submission; one inside another
    # has none.
    for name in children.get("maintable", []):
        nodes = []
        for index, given in enumerate(typed_repeats.get(name) or [], 1):
            row_values, row_selections = answered(name, given or {})
            nodes.append(
                {
                    "rowuuid": "sample-{}-{}".format(name, index),
                    "parent_rowuuid": "sample",
                    "values": row_values,
                    "repeats": {inner: [] for inner in children.get(name, [])},
                    "selections": row_selections,
                }
            )
        submission["repeats"][name] = nodes

    case = None
    if source is not None and source.get("own"):
        case = {
            "table": "maintable",
            "rowuuid": "sample",
            "active": True,
            "values": dict(values),
            "properties": _new_properties(request, project_id, form_id, "maintable"),
            "parent": None,
        }
    elif source is not None and source.get("schema"):
        # A real submission always names a case its list serves: the
        # follow-up's membership trigger refuses any other, and none
        # (apply_link_attributes), so no action runs without one. The test
        # asks for no case and acts on a stand-in, served by the list.
        active = True
        if reader.has_column(source["schema"], source["table"], "_active"):
            active = int(source.get("list_active", 1)) == 1
        case = _stand_in_case(reader, source, source["table"], "sample-case", active)
        if source.get("parent_table"):
            case["parent"] = _stand_in_case(
                reader, source, source["parent_table"], "sample-parent", True
            )
        if source.get("selector_field"):
            values[source["selector_field"]] = case["rowuuid"]
    places = [(schema, project_id, form_id)]
    if source is not None and source.get("schema") and source["schema"] != schema:
        places.append((source["schema"], source["project"], source["form"]))
    return {
        "submission": submission,
        "case": case,
        "lookups": _lookup_tables(reader, module, places),
        "now": now,
        "user": user,
        "_source": source,
    }


def _dry_failure(request, module, message, log_lines):
    try:
        request.dbsession.rollback()
    except Exception:  # pragma: no cover
        pass
    message, failed_action, failed_line = explain_failure(module, message)
    return {
        "ok": False,
        "skipped": False,
        "changes": [],
        "log": log_lines,
        "error": message,
        "failed_action": failed_action,
        "failed_line": failed_line,
    }


def dry_run_sample(request, project_id, form_id, schema, user, sample, module=None):
    """A dry run over typed answers (sample_input): what the module would
    change on the case, with its log or its failure. Nothing is written and
    nothing recorded (actions-api.md 11)."""
    if module is None:
        module = get_action_module(request, project_id, form_id)
    if module is None or module.strip() == "":
        return {
            "ok": True,
            "skipped": True,
            "changes": [],
            "log": [],
            "error": None,
            "failed_action": None,
            "failed_line": None,
        }
    try:
        inputs = sample_input(
            request, project_id, form_id, schema, module, user, sample
        )
    except ModuleError as e:
        return _dry_failure(request, module, str(e), [])
    except Exception as e:
        log.error(
            "The sample input of the actions of form {} could not be built: "
            "{}".format(form_id, e)
        )
        return _dry_failure(
            request, module, "The input could not be built: {}".format(e), []
        )
    source = inputs.pop("_source")
    try:
        result = run_module(module, inputs, engine=engine_path(request))
    except Exception as e:
        return _dry_failure(request, module, "The engine failed: {}".format(e), [])
    if not result.ok:
        return _dry_failure(request, module, result.error, result.log)
    try:
        writes = result.writes
        if not writes and result.changes:
            writes = writes_from_changes(result.changes, inputs.get("case"))
        plan = _plan_writes(request, source, inputs.get("case"), writes)
        changes = _stored_report(plan)
    except ModuleError as e:
        return _dry_failure(request, module, str(e), result.log)
    except Exception as e:
        return _dry_failure(
            request,
            module,
            "The writes could not be planned: {}".format(e),
            result.log,
        )
    return {
        "ok": True,
        "skipped": False,
        "changes": changes,
        "log": result.log,
        "error": None,
        "failed_action": None,
        "failed_line": None,
    }


# ---------------------------------------------------------------------------
# The writes
# ---------------------------------------------------------------------------


def _real_date(year, month, day):
    try:
        datetime.date(int(year), int(month), int(day))
    except ValueError:
        return False
    return True


def _round_to(number, places):
    """The Kotlin host's rounding, to the letter (Writes.roundTo): half to
    even on the scaled value, so that both hosts store the same digits."""
    factor = 1.0
    for _ in range(places):
        factor *= 10.0
    return round(number * factor) / factor


def store_value(js_type, value, what, name, size=0, decimals=0, digits=0):
    """What MySQL will hold for a write, or a ModuleError in the words the
    owner reads (actions-api.md 5).

    The same outcome as the Kotlin host's Writes.validate for every value
    both hosts are given (formshare/tests/resources/actions/store_values.json):
    a boolean is 1 or 0 for a number and true or false for a text; an integer
    must be whole and fit a MySQL int; a decimal is rounded to its places and
    must fit its digits; a date is YYYY-MM-DD and a date and time YYYY-MM-DD
    HH:MM:SS, both real; a text is spelled as JavaScript spells it and must
    fit its characters; a geopoint, trace or shape property is checked as its
    default is; null clears.
    """
    if value is None:
        return None
    if isinstance(value, (list, dict)):
        # Neither JavaScript's String() of it (1,2 and [object Object]) nor
        # Python's is anything a module means (rstools.md 15.4 c). Named as
        # JSON.stringify writes it, as the device names it (17.1).
        raise ModuleError(
            "{} is not a value for {} {}".format(js_json(value), what, name)
        )
    if isinstance(value, bool):
        as_text = (
            ("1" if value else "0")
            if js_type in ("integer", "double")
            else ("true" if value else "false")
        )
    elif isinstance(value, str):
        as_text = value
    else:
        as_text = js_string(value)
    if js_type in ("integer", "double"):
        stripped = as_text.strip()
        number = None
        if "_" not in stripped:
            try:
                number = float(stripped)
            except ValueError:
                number = None
        if (
            number is None
            or number != number
            or number in (float("inf"), float("-inf"))
        ):
            raise ModuleError(
                "{} is not {} for {} {}".format(
                    as_text,
                    "a whole number" if js_type == "integer" else "a number",
                    what,
                    name,
                )
            )
        if js_type == "integer":
            if not number.is_integer():
                raise ModuleError(
                    "{} is not a whole number for {} {}".format(as_text, what, name)
                )
            if not _INT_MIN <= number <= _INT_MAX:
                raise ModuleError(
                    "{} does not fit the {} {}, a whole number between {} and {}".format(
                        as_text, what, name, _INT_MIN, _INT_MAX
                    )
                )
            return int(number)
        rounded = _round_to(number, decimals or 3)
        if digits and abs(rounded) >= 10**digits:
            raise ModuleError(
                "{} does not fit the {} {}, which holds {} digits before the point".format(
                    as_text, what, name, digits
                )
            )
        return rounded
    if js_type == "date":
        found = _DATE.fullmatch(as_text)
        if not found or not _real_date(*found.groups()):
            raise ModuleError(
                "{} is not a date: use YYYY-MM-DD for {} {}".format(as_text, what, name)
            )
        return as_text
    if js_type == "datetime":
        found = _DATETIME.fullmatch(as_text)
        if (
            not found
            or not _real_date(*found.groups()[:3])
            or int(found.group(4)) > 23
            or int(found.group(5)) > 59
            or int(found.group(6)) > 59
        ):
            raise ModuleError(
                "{} is not a date and time: use YYYY-MM-DD HH:MM:SS for {} {}".format(
                    as_text, what, name
                )
            )
        return as_text
    if js_type in ("geopoint", "geotrace", "geoshape"):
        ok, normalised, message = validate_property_default(js_type, as_text)
        if not ok:
            raise ModuleError("{} for {} {}".format(message, what, name))
        return normalised
    if size and len(as_text) > size:
        raise ModuleError(
            "{} is longer than the {} characters {} {} holds".format(
                as_text, size, what, name
            )
        )
    return as_text


def _plan_writes(request, source, case, writes):
    """Every write validated and turned into what MySQL will hold, with the
    last write to a name winning, as dicts (table, rowuuid, column, value,
    old). A write that leaves the stored value as it was is left out: it
    would change nothing, and its UPDATE would still move _lastupdate and
    the audit log, and with them the list. Raises ModuleError; nothing is
    applied."""
    last = {}
    for write in writes:
        scope = write.get("scope", "case")
        key = (scope, "_active" if write.get("kind") == "active" else write.get("name"))
        last[key] = write
    plan = []
    for (scope, name), write in last.items():
        target = case if scope == "case" else (case or {}).get("parent")
        if target is None:
            raise ModuleError(
                "The module wrote to the case's parent and it has none"
                if scope == "parent"
                else "The module wrote to a case the form does not have"
            )
        table = target["table"]
        if write.get("kind") == "active":
            value = write.get("value")
            if isinstance(value, bool):
                value = 1 if value else 0
            try:
                value = float(value)
            except (TypeError, ValueError):
                value = None
            if value not in (0.0, 1.0):
                raise ModuleError("_active takes 0 or 1")
            entry = {
                "table": table,
                "rowuuid": target["rowuuid"],
                "column": "_active",
                "value": int(value),
                "old": 1 if target.get("active", True) else 0,
                "numeric": True,
            }
        else:
            properties = {
                p["property_name"]: p["property_type"]
                for p in get_table_properties(
                    request, source["project"], source["form"], table
                )
            }
            if name in properties:
                js_type, size, decimals, digits = _PROPERTY_COLUMN.get(
                    properties[name], ("string", 255, 0, 0)
                )
                entry = {
                    "table": table + "_properties",
                    "rowuuid": target["rowuuid"],
                    "column": name,
                    "value": store_value(
                        js_type,
                        write.get("value"),
                        "property",
                        name,
                        size,
                        decimals,
                        digits,
                    ),
                    "old": (target.get("properties") or {}).get(name),
                    "numeric": js_type in ("integer", "double"),
                }
            else:
                fields = {
                    f["field_name"]: f
                    for f in _fields(request, source["project"], source["form"], table)
                }
                field = fields.get(name)
                if (
                    field is None
                    or field.get("field_generatedas")
                    or name in CONTROL_COLUMNS
                    or name.endswith("_rowid")
                ):
                    raise ModuleError(
                        "{} is neither a property nor a column of {}".format(
                            name, table
                        )
                    )
                decimals = int(field.get("field_decsize") or 0)
                size = int(field.get("field_size") or 0)
                field_type = (field.get("field_type") or "").lower()
                entry = {
                    "table": table,
                    "rowuuid": target["rowuuid"],
                    "column": name,
                    "value": store_value(
                        js_type_of(field_type),
                        write.get("value"),
                        "column",
                        name,
                        size if field_type.startswith("varchar") else 0,
                        decimals,
                        (size - decimals) if field_type == "decimal" and size else 0,
                    ),
                    "old": (target.get("values") or {}).get(name),
                    "numeric": js_type_of(field_type) in ("integer", "double"),
                }
        if not _same(entry["old"], entry["value"], entry.pop("numeric")):
            plan.append(entry)
    plan.sort(key=lambda e: (e["table"], e["column"]))
    return plan


def _stored_report(plan):
    """The change report of what the run stores (actions-api.md 9)."""
    return [
        {
            "scope": "source",
            "table": entry["table"],
            "rowuuid": entry["rowuuid"],
            "column": entry["column"],
            "old": render(entry["old"]),
            "new": render(entry["value"]),
        }
        for entry in plan
    ]


def _exact_olds(request, schema, plan):
    """What each planned column holds now, as MySQL spells it, to keep beside
    the change report rather than in it (rstools.md 24.1).

    The report's old is the input's value spelled as JavaScript spells it,
    and the input hands the module a decimal as a double: a decimal(17,3)
    with thirteen or fourteen digits before the point does not come back
    from one. 12345678901234.567 is reported as 12345678901234.566, and
    99999999999999.999 as 100000000000000, which the column cannot even
    hold. What is kept here is what a take-back writes back.
    """
    restore = []
    for entry in plan:
        held = request.dbsession.execute(
            text(
                "SELECT CAST({} AS CHAR) FROM {}.{} WHERE rowuuid = :r".format(
                    _q(entry["column"]), _q(schema), _q(entry["table"])
                )
            ),
            {"r": entry["rowuuid"]},
        ).fetchone()
        restore.append(
            {
                "table": entry["table"],
                "rowuuid": entry["rowuuid"],
                "column": entry["column"],
                "old": None if held is None else held[0],
            }
        )
    return restore


def _apply(request, schema, plan, user):
    """The writes, in one transaction, audited as the assistant, with no
    reason: set as such, so that one a deletion left on the connection is
    not recorded with them, and cleared before the commit (audited_as). A
    write to a column that holds envelopes fails with its name (field
    encryption): an action can copy an envelope there, but cannot seal an
    answer yet."""
    with audited_as(request.dbsession, user, None, "the writes of an action"):
        for entry in plan:
            try:
                request.dbsession.execute(
                    text(
                        "UPDATE {}.{} SET {} = :v WHERE rowuuid = :r".format(
                            _q(schema), _q(entry["table"]), _q(entry["column"])
                        )
                    ),
                    {"v": entry["value"], "r": entry["rowuuid"]},
                )
            except Exception as e:
                if is_encrypted_refusal(e):
                    raise ModuleError(
                        "{}.{} is encrypted: an action can only copy an envelope "
                        "into it, not write an answer in clear".format(
                            entry["table"], entry["column"]
                        )
                    )
                raise
    request.dbsession.commit()


# ---------------------------------------------------------------------------
# The record
# ---------------------------------------------------------------------------


def _record(
    request,
    project_id,
    form_id,
    submission_id,
    main_rowuuid,
    status,
    message,
    changes,
    log_lines,
    run_id=None,
    instance_id=None,
    restore=None,
):
    restore = json.dumps(restore) if restore else None
    try:
        if run_id is not None:
            request.dbsession.query(ActionRun).filter(
                ActionRun.run_id == run_id
            ).update(
                {
                    "run_dtime": datetime.datetime.now(),
                    "run_status": status,
                    "run_message": message,
                    "run_changes": json.dumps(changes),
                    "run_restore": restore,
                    "run_log": json.dumps(log_lines),
                }
            )
        else:
            run_id = str(uuid.uuid4())
            request.dbsession.add(
                ActionRun(
                    run_id=run_id,
                    project_id=project_id,
                    form_id=form_id,
                    submission_id=submission_id,
                    instance_id=instance_id,
                    main_rowuuid=main_rowuuid,
                    run_dtime=datetime.datetime.now(),
                    run_status=status,
                    run_message=message,
                    run_changes=json.dumps(changes),
                    run_restore=restore,
                    run_log=json.dumps(log_lines),
                )
            )
        request.dbsession.commit()
    except Exception as e:  # pragma: no cover
        request.dbsession.rollback()
        log.error(
            "The action run of {} could not be recorded: {}".format(main_rowuuid, e)
        )
    return run_id


def get_form_runs(request, project_id, form_id, status=None, limit=200):
    query = (
        request.dbsession.query(ActionRun)
        .filter(ActionRun.project_id == project_id)
        .filter(ActionRun.form_id == form_id)
    )
    if status is not None:
        query = query.filter(ActionRun.run_status == status)
    res = query.order_by(ActionRun.run_dtime.desc()).limit(limit).all()
    runs = map_from_schema(res)
    for a_run in runs:
        for key in ("run_changes", "run_log"):
            try:
                a_run[key] = json.loads(a_run.get(key) or "[]")
            except ValueError:
                a_run[key] = []
    return runs


def get_run(request, run_id):
    res = request.dbsession.query(ActionRun).filter(ActionRun.run_id == run_id).first()
    return map_from_schema(res) if res is not None else None


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------


def engine_path(request):
    """RSTools' runactions binary under odktools.path, or None while it is
    not installed, in which case the in-process engine runs."""
    tools = request.registry.settings.get("odktools.path", "")
    if not tools:
        return None
    path = os.path.join(tools, BINARY)
    return path if os.path.exists(path) else None


def run_for_submission(
    request,
    project_id,
    form_id,
    schema,
    main_rowuuid,
    submission_id,
    user,
    dry_run=False,
    module=None,
    run_id=None,
    instance_id=None,
):
    """Runs the form's module for one loaded submission.

    Returns {"ok", "skipped", "changes", "log", "error", "run_id"}. A real
    run applies the writes and records itself; a dry run applies nothing
    and records nothing. ``module`` overrides the form's stored module, for
    testing unsaved code. ``run_id`` names an earlier failed run to update.
    ``instance_id`` is the submission's meta/instanceID, kept with the run.
    Whatever goes wrong -- the module, the input, the database -- ends as a
    failure with its reason, never as an exception (actions-api.md 8).
    """
    if module is None:
        module = get_action_module(request, project_id, form_id)
    if module is None or module.strip() == "":
        return {
            "ok": True,
            "skipped": True,
            "changes": [],
            "log": [],
            "error": None,
            "run_id": None,
        }

    def fail(message, log_lines):
        try:
            request.dbsession.rollback()
        except Exception:  # pragma: no cover
            pass
        # A host names a line of the whole module; the owner wrote a line of
        # an action.
        message, failed_action, failed_line = explain_failure(module, message)
        outcome = _finish(
            request,
            project_id,
            form_id,
            submission_id,
            main_rowuuid,
            dry_run,
            run_id,
            message,
            [],
            log_lines,
            instance_id,
        )
        outcome["failed_action"] = failed_action
        outcome["failed_line"] = failed_line
        return outcome

    try:
        inputs = build_input(
            request, project_id, form_id, schema, main_rowuuid, module, user
        )
    except ModuleError as e:
        return fail(str(e), [])
    except Exception as e:
        log.error(
            "The input of the actions of form {} could not be built for {}: {}".format(
                form_id, main_rowuuid, e
            )
        )
        return fail("The input could not be built: {}".format(e), [])
    source = inputs.pop("_source")
    try:
        result = run_module(module, inputs, engine=engine_path(request))
    except Exception as e:
        return fail("The engine failed: {}".format(e), [])
    if not result.ok:
        return fail(result.error, result.log)
    try:
        writes = result.writes
        if not writes and result.changes:
            writes = writes_from_changes(result.changes, inputs.get("case"))
        plan = _plan_writes(request, source, inputs.get("case"), writes)
        changes = _stored_report(plan)
    except ModuleError as e:
        return fail(str(e), result.log)
    except Exception as e:
        return fail("The writes could not be planned: {}".format(e), result.log)
    restore = []
    if not dry_run and plan:
        try:
            restore = _exact_olds(request, source["schema"], plan)
            _apply(request, source["schema"], plan, user)
        except ModuleError as e:
            return fail(str(e), result.log)
        except Exception as e:
            return fail("The writes could not be applied: {}".format(e), result.log)
    return _finish(
        request,
        project_id,
        form_id,
        submission_id,
        main_rowuuid,
        dry_run,
        run_id,
        None,
        changes,
        result.log,
        instance_id,
        restore,
    )


def _finish(
    request,
    project_id,
    form_id,
    submission_id,
    main_rowuuid,
    dry_run,
    run_id,
    error,
    changes,
    log_lines,
    instance_id=None,
    restore=None,
):
    if not dry_run:
        run_id = _record(
            request,
            project_id,
            form_id,
            submission_id,
            main_rowuuid,
            1 if error else 0,
            error,
            changes,
            log_lines,
            run_id,
            instance_id,
            restore,
        )
    return {
        "ok": error is None,
        "skipped": False,
        "changes": changes,
        "log": log_lines,
        "error": error,
        "run_id": run_id,
    }


def run_after_load(
    request,
    project_id,
    form_id,
    schema,
    submission_id,
    uuid_file,
    user,
    instance_id=None,
):
    """What the loaders call after JSONToMySQL returned 0. Never raises:
    the submission is stored whatever the module does. ``instance_id`` is
    the submission's meta/instanceID (formshare.md 8.5)."""
    try:
        main_rowuuid = main_rowuuid_of(uuid_file)
        if main_rowuuid is None:
            return
        outcome = run_for_submission(
            request,
            project_id,
            form_id,
            schema,
            main_rowuuid,
            submission_id,
            user,
            instance_id=instance_id,
        )
        if outcome.get("error"):
            log.error(
                "The actions of form {} failed for submission {}: {}".format(
                    form_id, submission_id, outcome["error"]
                )
            )
    except Exception as e:  # pragma: no cover
        log.error(
            "The actions of form {} could not run for submission {}: {}".format(
                form_id, submission_id, e
            )
        )
        try:
            request.dbsession.rollback()
        except Exception:
            pass


def take_back_runs(request, project_id, main_rowuuid=None, schema=None):
    """Puts back what the applied runs of a submission wrote, when its rows
    are about to go (formshare.md 8.4). With ``main_rowuuid``, the runs of
    that submission; with ``schema`` instead, the runs of every submission
    in that repository, all of which are going.

    A deleted submission never happened, so neither did its module's effect
    on other rows: a follow-up that counted a visit on its teacher counts it
    no more. That is also what makes an edit resolved on the logs page count
    once -- delete the first submission, push the edit, and its module runs
    over the rows as they were before the first.

    The rule, newest run first: every change whose column still holds what
    the run stored goes back to what it held before. A value that another
    run or a person has changed since is left as it is, since putting it
    back would undo their write, not this run's. A row that is gone is
    skipped. The runs are marked taken back (2). What goes back is the
    column as MySQL spelled it when the run was planned (run_restore,
    rstools.md 24.1); a run recorded before that was kept goes back to the
    report's old. It is the rule RSTools'
    Mirror.remove is asked to follow on the device (rstools.md 20.3), so
    that the phone and the server agree.

    A run is found by its submission, not by its form: the versions of a
    form share one repository, and a run recorded under the version that
    received the submission is taken back from the page of the version that
    replaced it. Its changes are in the repository of the case link its own
    form had.

    Runs in the caller's transaction and commits nothing, so that a delete
    the database refuses takes its take-back with it. The caller calls it
    inside audited_as, whose user the audit records. Returns how many values
    were put back.
    """
    query = (
        request.dbsession.query(ActionRun)
        .filter(ActionRun.project_id == project_id)
        .filter(ActionRun.run_status == 0)
    )
    if main_rowuuid is not None:
        query = query.filter(ActionRun.main_rowuuid == main_rowuuid)
    elif schema:
        forms = [
            a_form[0]
            for a_form in request.dbsession.query(Odkform.form_id)
            .filter(Odkform.project_id == project_id)
            .filter(Odkform.form_schema == schema)
            .all()
        ]
        if not forms:
            return 0
        query = query.filter(ActionRun.form_id.in_(forms))
    else:
        return 0
    runs = query.order_by(ActionRun.run_dtime.desc()).all()
    put_back = 0
    sources = {}
    for a_run in runs:
        if a_run.form_id not in sources:
            source = case_source_of(request, project_id, a_run.form_id)
            sources[a_run.form_id] = source.get("schema") if source else None
        case_schema = sources[a_run.form_id]
        try:
            changes = json.loads(a_run.run_changes or "[]")
        except ValueError:
            changes = []
        try:
            exact = {
                (held["table"], held["rowuuid"], held["column"]): held["old"]
                for held in json.loads(a_run.run_restore or "[]")
            }
        except (ValueError, TypeError, KeyError):
            exact = {}
        if case_schema:
            for change in reversed(changes):
                try:
                    table = _q(change.get("table"))
                    column = _q(change.get("column"))
                    current = request.dbsession.execute(
                        text(
                            "SELECT {} FROM {}.{} WHERE rowuuid = :r".format(
                                column, _q(case_schema), table
                            )
                        ),
                        {"r": change.get("rowuuid")},
                    ).fetchone()
                    if current is None or render(current[0]) != change.get("new"):
                        continue
                    key = (
                        change.get("table"),
                        change.get("rowuuid"),
                        change.get("column"),
                    )
                    request.dbsession.execute(
                        text(
                            "UPDATE {}.{} SET {} = :v WHERE rowuuid = :r".format(
                                _q(case_schema), table, column
                            )
                        ),
                        {
                            "v": exact[key] if key in exact else change.get("old"),
                            "r": change.get("rowuuid"),
                        },
                    )
                    put_back = put_back + 1
                except Exception as e:
                    log.error(
                        "A change of run {} could not be taken back: {}".format(
                            a_run.run_id, e
                        )
                    )
        a_run.run_status = 2
    return put_back


def retry_run(request, run_id, schema, user):
    """Runs a recorded run again, in place."""
    a_run = get_run(request, run_id)
    if a_run is None:
        return {"ok": False, "error": "No such run", "changes": [], "log": []}
    return run_for_submission(
        request,
        a_run["project_id"],
        a_run["form_id"],
        schema,
        a_run["main_rowuuid"],
        a_run["submission_id"],
        user,
        run_id=run_id,
        instance_id=a_run.get("instance_id"),
    )
