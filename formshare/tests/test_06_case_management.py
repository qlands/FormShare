"""The shape of a published list, asserted without a database.

The registry (docs/formshare_case_management/) generates real-time files from
repository tables. What matters about a list is decided in pure functions --
the SELECT it runs, the order of its columns, when it is stale, what its file
name may be -- so those are asserted here directly, the way
test_02_lookup_files.py asserts the shape of a lookup merge.
"""

import csv
import datetime
import io
import uuid

import pytest

from formshare.processes.db import case_management as cm

# ---------------------------------------------------------------------------
# The file name is the entire coupling to the form designer
# ---------------------------------------------------------------------------


def test_list_filenames_are_boring_on_purpose():
    assert cm.valid_list_filename("cases.csv")
    assert cm.valid_list_filename("hh_members.geojson")
    assert cm.valid_list_filename("a2.csv")


def test_list_filenames_refuse_what_devices_would_choke_on():
    # Case matters: the manifest name and the form's reference must agree
    # byte for byte, so only one spelling is representable.
    assert not cm.valid_list_filename("Cases.csv")
    assert not cm.valid_list_filename("cases.CSV")
    assert not cm.valid_list_filename("2cases.csv")  # starts with a digit
    assert not cm.valid_list_filename("cases.txt")
    assert not cm.valid_list_filename("cases")
    assert not cm.valid_list_filename("my cases.csv")
    assert not cm.valid_list_filename("")
    assert not cm.valid_list_filename(None)


# ---------------------------------------------------------------------------
# The SELECT
# ---------------------------------------------------------------------------


def test_name_is_rowuuid_and_always_first():
    """The identity principle: the key of every list is rowuuid, served as
    name, not configurable."""
    sql, headers = cm.build_list_select("FS_abc", "maintable", "hh_name", [])
    assert sql.startswith("SELECT rowuuid AS name,")
    assert headers[0] == "name"
    assert headers[1] == "label"


def test_columns_keep_their_order_and_aliases():
    sql, headers = cm.build_list_select(
        "FS_abc",
        "maintable",
        "hh_name",
        [("hh_id", None), ("status", "condition")],
    )
    assert headers == ["name", "label", "hh_id", "condition"]
    assert "`hh_id` AS `hh_id`" in sql
    assert "`status` AS `condition`" in sql


def test_membership_filter_lands_in_the_where():
    # active is on by default, so a filter is ANDed after it.
    sql, _ = cm.build_list_select(
        "FS_abc", "maintable", "hh_name", [], "status = 'open'"
    )
    assert " WHERE _active = 1 AND status = 'open' " in sql


def test_rows_are_ordered_by_rowuuid():
    """Stable order makes two generations of an unchanged table
    byte-identical, which is what lets the manifest hash say nothing
    changed -- and a repeat table has no _submitted_date to order by."""
    sql, _ = cm.build_list_select("FS_abc", "rpt_members", "member_name", [])
    assert sql.endswith(" ORDER BY rowuuid")


def test_a_repeat_table_is_as_good_a_source_as_maintable():
    sql, _ = cm.build_list_select("FS_abc", "rpt_members", "member_name", [])
    assert "FROM `FS_abc`.`rpt_members`" in sql


def test_a_duplicated_alias_is_refused_not_shifted():
    """The CSV would shift a column silently; the builder refuses instead."""
    with pytest.raises(ValueError):
        cm.build_list_select("FS_abc", "maintable", "hh_name", [("label", None)])
    with pytest.raises(ValueError):
        cm.build_list_select(
            "FS_abc",
            "maintable",
            "hh_name",
            [("status", "cond"), ("old_status", "cond")],
        )


def test_an_identifier_that_is_not_one_is_refused():
    """The UI only offers dictionary columns; this is the backstop."""
    for bad in ["a b", "a;drop", "a`b", "", None]:
        with pytest.raises(ValueError):
            cm.build_list_select("FS_abc", "maintable", bad, [])


# ---------------------------------------------------------------------------
# Freshness
# ---------------------------------------------------------------------------


def test_a_list_never_generated_is_stale():
    assert cm.list_is_stale(None)
    assert cm.list_is_stale(None, None)


def test_a_change_after_generation_makes_it_stale():
    generated = datetime.datetime(2026, 9, 1, 12, 0, 0)
    before = datetime.datetime(2026, 9, 1, 11, 0, 0)
    after = datetime.datetime(2026, 9, 1, 13, 0, 0)
    assert not cm.list_is_stale(generated, before)
    assert cm.list_is_stale(generated, after)
    # any one changed source is enough
    assert cm.list_is_stale(generated, before, after)
    # the same second counts: the stamps are second-grained, and a change
    # in the generation's second must reach the next pull
    assert cm.list_is_stale(generated, generated)


def test_an_unknown_change_date_is_ignored():
    """A source without submissions reports None; that is not a change."""
    generated = datetime.datetime(2026, 9, 1, 12, 0, 0)
    assert not cm.list_is_stale(generated, None, None)


# ---------------------------------------------------------------------------
# The CSV
# ---------------------------------------------------------------------------


def test_the_csv_is_what_the_select_produced(tmp_path):
    out = str(tmp_path / "cases.csv")
    cm.write_list_csv(
        ["name", "label", "status"],
        [("uuid-1", "Maria", "registered"), ("uuid-2", "Juan", None)],
        out,
    )
    with io.open(out, encoding="utf-8") as f:
        rows = list(csv.reader(f))
    assert rows[0] == ["name", "label", "status"]
    assert rows[1] == ["uuid-1", "Maria", "registered"]
    # NULL goes out as empty, never as the string None
    assert rows[2] == ["uuid-2", "Juan", ""]


def test_every_field_is_double_quoted(tmp_path):
    """Data can carry commas, so nothing is left for a parser to guess:
    every field goes out quoted, headers included."""
    out = str(tmp_path / "cases.csv")
    cm.write_list_csv(
        ["name", "label"],
        [("uuid-1", "Perez, Maria"), ("uuid-2", None)],
        out,
    )
    with io.open(out, encoding="utf-8", newline="") as f:
        raw = f.read().splitlines()
    assert raw[0] == '"name","label"'
    assert raw[1] == '"uuid-1","Perez, Maria"'
    assert raw[2] == '"uuid-2",""'


def test_the_csv_survives_commas_and_quotes(tmp_path):
    out = str(tmp_path / "cases.csv")
    cm.write_list_csv(
        ["name", "label"],
        [("uuid-1", 'Maria "La China", de Lima')],
        out,
    )
    with io.open(out, encoding="utf-8") as f:
        rows = list(csv.reader(f))
    assert rows[1] == ["uuid-1", 'Maria "La China", de Lima']


def test_a_sample_is_limited_and_a_full_list_is_not():
    sql, _ = cm.build_list_select("FS_abc", "maintable", "hh_name", [], limit=10)
    assert sql.endswith(" ORDER BY rowuuid LIMIT 10")
    sql, _ = cm.build_list_select("FS_abc", "maintable", "hh_name", [])
    assert "LIMIT" not in sql


# ---------------------------------------------------------------------------
# Consumer detection (feature 5 / stage 4): which list a form links to
# ---------------------------------------------------------------------------

LISTS = [
    {
        "list_id": "centre_lists",
        "list_filename": "centre_lists.csv",
        "source_table": "maintable",
    },
    {
        "list_id": "roster",
        "list_filename": "roster.csv",
        "source_table": "roster",
    },
]


def _select_field(name, filename):
    return {"name": name, "selecttype": "3", "externalfilename": filename}


def test_a_form_consuming_two_lists_detects_both_with_selectors():
    """The schools/staff follow-up: centre_id picks a school, worker_id picks
    a staff member from the roster."""
    fields = [
        {"name": "note1", "selecttype": "0", "externalfilename": ""},
        _select_field("centre_id", "centre_lists.csv"),
        _select_field("worker_id", "roster.csv"),
    ]
    consumers = cm.detect_consumers(fields, LISTS)
    by_list = {c["list_id"]: c for c in consumers}
    assert by_list["centre_lists"]["selector_field"] == "centre_id"
    assert by_list["roster"]["selector_field"] == "worker_id"


def test_a_select_not_matching_any_list_is_not_a_consumer():
    fields = [_select_field("species", "species.csv")]
    assert cm.detect_consumers(fields, LISTS) == []


def test_an_ordinary_select_one_is_not_a_consumer():
    """selecttype 1 is a choices-sheet select; only 3 (from file) can match a
    published list."""
    fields = [{"name": "sex", "selecttype": "1", "externalfilename": ""}]
    assert cm.detect_consumers(fields, LISTS) == []


def test_a_select_from_a_geojson_list_is_a_consumer():
    """jxformtomysql marks a select from a GeoJSON file 6, not 3; a follow-up
    that picks its case on a map consumes the list all the same. An XML file
    (4) is never a list."""
    plots = {
        "list_id": "plots",
        "list_filename": "plots.geojson",
        "source_table": "maintable",
    }
    fields = [
        {"name": "farm", "selecttype": "6", "externalfilename": "plots.geojson"},
        {"name": "region", "selecttype": "4", "externalfilename": "plots.geojson"},
    ]
    assert cm.detect_consumers(fields, LISTS + [plots]) == [
        {
            "list_id": "plots",
            "list_filename": "plots.geojson",
            "selector_field": "farm",
        }
    ]


# ---------------------------------------------------------------------------
# Consumer persistence and the case-link choice, against a real (SQLite) DB
# ---------------------------------------------------------------------------


class _Req:
    """Minimal request: just a dbsession and translate, like the fast files use."""

    def __init__(self, session):
        self.dbsession = session

    @staticmethod
    def translate(message):
        return message


@pytest.fixture
def db_request():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.ext.compiler import compiles
    from sqlalchemy.dialects.mysql import MEDIUMTEXT, BIGINT
    from formshare.models.formshare import (
        Base,
        Odkform,
        PublishedList,
        PublishedListColumn,
        ListVariant,
        ListFilter,
        ListFilterAssignee,
        Collingroup,
        ListConsumer,
        MediaFile,
    )

    # The models use MySQL-specific column types; teach SQLite to build them so
    # the registry tables can be created for a pure-Python test.
    @compiles(MEDIUMTEXT, "sqlite")
    def _mediumtext(element, compiler, **kw):  # noqa
        return "TEXT"

    @compiles(BIGINT, "sqlite")
    def _bigint(element, compiler, **kw):  # noqa
        return "BIGINT"

    engine = create_engine("sqlite://")
    # Only the tables these tests touch -- create_all would pull in every model
    # and more MySQL-only types than are worth teaching SQLite.
    Base.metadata.create_all(
        engine,
        tables=[
            Odkform.__table__,
            PublishedList.__table__,
            PublishedListColumn.__table__,
            ListVariant.__table__,
            ListFilter.__table__,
            ListFilterAssignee.__table__,
            Collingroup.__table__,
            ListConsumer.__table__,
            MediaFile.__table__,
        ],
    )
    session = sessionmaker(bind=engine)()
    # A project with a source form (built) and a follow-up form.
    # FK enforcement is off by default in SQLite, so only the rows the queries
    # read are needed: the two forms and the two lists.
    session.add(
        Odkform(
            project_id="p",
            form_id="tool1",
            form_name="Tool1",
            form_schema="FS_src",
            form_directory="d1",
            form_pkey="school_id",
            form_pubby="u",
        )
    )
    session.add(
        Odkform(
            project_id="p",
            form_id="tool2",
            form_name="Tool2",
            form_directory="d2",
            form_pubby="u",
        )
    )
    session.add(
        PublishedList(
            project_id="p",
            list_id="centre_lists",
            list_filename="centre_lists.csv",
            list_format="csv",
            source_project="p",
            source_form="tool1",
            source_table="maintable",
            label_column="school",
        )
    )
    session.add(
        PublishedList(
            project_id="p",
            list_id="roster",
            list_filename="roster.csv",
            list_format="csv",
            source_project="p",
            source_form="tool1",
            source_table="roster",
            label_column="worker_name",
        )
    )
    session.commit()
    return _Req(session)


def _two_list_fields():
    return [
        _select_field("centre_id", "centre_lists.csv"),
        _select_field("worker_id", "roster.csv"),
    ]


def test_sync_stores_both_consumers_and_leaves_the_link_unset(db_request):
    ok, _ = cm.sync_form_consumers(db_request, "p", "tool2", _two_list_fields())
    assert ok
    consumers = {
        c["list_id"]: c for c in cm.get_form_consumers(db_request, "p", "tool2")
    }
    assert set(consumers) == {"centre_lists", "roster"}
    assert consumers["roster"]["selector_field"] == "worker_id"
    # Two consumers: the choice is the owner's, so none is auto-linked.
    assert cm.get_case_link_consumer(db_request, "p", "tool2") is None


def test_a_single_consumer_is_auto_linked(db_request):
    ok, _ = cm.sync_form_consumers(
        db_request, "p", "tool2", [_select_field("worker_id", "roster.csv")]
    )
    assert ok
    link = cm.get_case_link_consumer(db_request, "p", "tool2")
    assert link is not None and link["list_id"] == "roster"


def test_setting_the_case_link_is_exclusive(db_request):
    cm.sync_form_consumers(db_request, "p", "tool2", _two_list_fields())
    cm.set_case_link(db_request, "p", "tool2", "roster")
    assert cm.get_case_link_consumer(db_request, "p", "tool2")["list_id"] == "roster"
    # Choosing another clears the first.
    cm.set_case_link(db_request, "p", "tool2", "centre_lists")
    link = cm.get_case_link_consumer(db_request, "p", "tool2")
    assert link["list_id"] == "centre_lists"
    assert (
        sum(
            int(c["consumer_is_link"] or 0)
            for c in cm.get_form_consumers(db_request, "p", "tool2")
        )
        == 1
    )


def test_sync_drops_a_reference_the_form_no_longer_makes(db_request):
    cm.sync_form_consumers(db_request, "p", "tool2", _two_list_fields())
    # The form is edited to drop the school selector.
    cm.sync_form_consumers(
        db_request, "p", "tool2", [_select_field("worker_id", "roster.csv")]
    )
    consumers = cm.get_form_consumers(db_request, "p", "tool2")
    assert [c["list_id"] for c in consumers] == ["roster"]


def test_the_case_link_resolves_to_its_source_table(db_request):
    cm.sync_form_consumers(db_request, "p", "tool2", _two_list_fields())
    cm.set_case_link(db_request, "p", "tool2", "roster")
    schema, table = cm.get_case_link_source(db_request, "p", "tool2")
    assert schema == "FS_src"
    assert table == "roster"


def test_consumer_sources_lists_every_built_source(db_request):
    cm.sync_form_consumers(db_request, "p", "tool2", _two_list_fields())
    cm.set_case_link(db_request, "p", "tool2", "roster")
    sources = {
        s["selector_field"]: s
        for s in cm.get_consumer_sources(db_request, "p", "tool2")
    }
    assert sources["worker_id"]["source_table"] == "roster"
    assert sources["worker_id"]["is_link"] is True
    assert sources["centre_id"]["source_table"] == "maintable"
    assert sources["centre_id"]["is_link"] is False


def test_the_source_form_is_seen_as_having_consumers(db_request):
    cm.sync_form_consumers(db_request, "p", "tool2", _two_list_fields())
    assert cm.source_form_has_consumers(db_request, "p", "tool1") is True
    assert cm.source_form_has_consumers(db_request, "p", "tool2") is False


def _new_list(list_id, file_name):
    return {
        "list_id": list_id,
        "list_filename": file_name,
        "list_format": "csv",
        "source_project": "p",
        "source_form": "tool1",
        "source_table": "maintable",
        "label_column": "school",
    }


def test_a_list_code_or_file_name_in_use_is_refused_in_words(db_request):
    # The table's primary key and its unique file name refused them in
    # MySQL's own words, which the page showed as they came (2026-10-25).
    assert cm.add_published_list(
        db_request, "p", _new_list("roster", "roster2.csv")
    ) == (False, 'The list code "roster" already exists')
    assert cm.add_published_list(
        db_request, "p", _new_list("roster2", "roster.csv")
    ) == (False, 'The file name "roster.csv" is already used by another list')
    assert cm.add_published_list(
        db_request, "p", _new_list("roster2", "roster2.csv")
    ) == (True, "")
    # Another project's lists are its own
    assert cm.add_published_list(
        db_request, "q", _new_list("roster", "roster.csv")
    ) == (True, "")


def test_a_list_added_meanwhile_is_refused_in_words(db_request, monkeypatch):
    # Another request adds the same list between the check and the insert:
    # the database refuses it, and the page still gets the reason in words.
    real = cm.get_published_list
    calls = []

    def not_there_yet(request, project_id, list_id):
        calls.append(list_id)
        return None if len(calls) == 1 else real(request, project_id, list_id)

    monkeypatch.setattr(cm, "get_published_list", not_there_yet)
    assert cm.add_published_list(
        db_request, "p", _new_list("roster", "roster2.csv")
    ) == (False, 'The list code "roster" already exists')
    assert calls == ["roster", "roster"]


# ---------------------------------------------------------------------------
# Active / inactive rows (2026-09-13): a list serves one or the other
# ---------------------------------------------------------------------------


def test_a_list_serves_active_rows_by_default():
    sql, _ = cm.build_list_select("FS_abc", "maintable", "hh_name", [])
    assert " WHERE _active = 1 " in sql


def test_a_list_can_serve_inactive_rows():
    sql, _ = cm.build_list_select("FS_abc", "maintable", "hh_name", [], active=0)
    assert " WHERE _active = 0 " in sql


def test_active_and_a_filter_combine():
    sql, _ = cm.build_list_select(
        "FS_abc", "maintable", "hh_name", [], "status = 'open'", active=1
    )
    assert " WHERE _active = 1 AND status = 'open' " in sql


def test_active_none_serves_both():
    """The rare list that wants active and inactive together."""
    sql, _ = cm.build_list_select("FS_abc", "maintable", "hh_name", [], active=None)
    assert "_active" not in sql
    assert sql.endswith(" ORDER BY rowuuid")


# ---------------------------------------------------------------------------
# The create.xml link attributes: FK for all, membership trigger for the
# active case link only (2026-09-13)
# ---------------------------------------------------------------------------

_CREATE_XML = (
    "<XMLSchemaStructure><tables><table name='maintable'>"
    "<field name='centre_id' type='int'/>"
    "<field name='worker_id' type='int'/>"
    "</table></tables></XMLSchemaStructure>"
)


def _linked_root(sources):
    from lxml import etree

    root = etree.fromstring(_CREATE_XML)
    key_types = {
        "FS_src.maintable.rowuuid": ("varchar", "80"),
        "FS_src.roster.rowuuid": ("varchar", "80"),
    }
    ok, message = cm.apply_link_attributes(root, sources, key_types)
    assert ok, message
    return root


def test_every_selector_gets_a_foreign_key_and_the_rowuuid_type():
    root = _linked_root(
        [
            {
                "selector_field": "worker_id",
                "source_schema": "FS_src",
                "source_table": "roster",
                "is_link": True,
                "list_active": 1,
            },
            {
                "selector_field": "centre_id",
                "source_schema": "FS_src",
                "source_table": "maintable",
                "is_link": False,
                "list_active": 1,
            },
        ]
    )
    for name, ref in [
        ("worker_id", "FS_src.roster"),
        ("centre_id", "FS_src.maintable"),
    ]:
        field = root.find(".//field[@name='" + name + "']")
        assert field.get("type") == "varchar"
        assert field.get("size") == "80"
        assert field.get("rtable") == ref
        assert field.get("rfield") == "rowuuid"
        assert field.get("on_delete") == "RESTRICT"


def test_the_active_case_link_gets_the_membership_trigger():
    root = _linked_root(
        [
            {
                "selector_field": "worker_id",
                "source_schema": "FS_src",
                "source_table": "roster",
                "is_link": True,
                "list_active": 1,
            }
        ]
    )
    table = root.find(".//table[@name='maintable']")
    assert table.get("case_followup") == "true"
    assert table.get("creator_table") == "FS_src.roster"
    assert table.get("creator_field") == "rowuuid"
    assert table.get("selector_field") == "worker_id"
    assert table.get("block_trigger") is not None


def test_an_auxiliary_link_gets_no_membership_trigger():
    root = _linked_root(
        [
            {
                "selector_field": "centre_id",
                "source_schema": "FS_src",
                "source_table": "maintable",
                "is_link": False,
                "list_active": 1,
            }
        ]
    )
    table = root.find(".//table[@name='maintable']")
    assert table.get("case_followup") is None
    # but the foreign key is still there
    assert root.find(".//field[@name='centre_id']").get("rtable") == "FS_src.maintable"


def test_an_inactive_case_link_gets_a_trigger_that_checks_for_inactive_rows():
    """RSTools chooses the _active the membership trigger checks by
    case_action_type (rstools.md 6.5): a link over an inactive-serving list
    asks for "activate", so the trigger refuses an active or unknown case;
    case_action stays false, the trigger being a check and never a write."""
    root = _linked_root(
        [
            {
                "selector_field": "worker_id",
                "source_schema": "FS_src",
                "source_table": "roster",
                "is_link": True,
                "list_active": 0,
            }
        ]
    )
    table = root.find(".//table[@name='maintable']")
    assert table.get("case_followup") == "true"
    assert table.get("case_action_type") == "activate"
    assert table.get("case_action") == "false"
    assert root.find(".//field[@name='worker_id']").get("rtable") == "FS_src.roster"


def test_an_active_case_link_asks_the_trigger_to_follow():
    root = _linked_root(
        [
            {
                "selector_field": "worker_id",
                "source_schema": "FS_src",
                "source_table": "roster",
                "is_link": True,
                "list_active": 1,
            }
        ]
    )
    table = root.find(".//table[@name='maintable']")
    assert table.get("case_followup") == "true"
    assert table.get("case_action_type") == "follow"
    assert table.get("case_action") == "false"


# ---------------------------------------------------------------------------
# Predicate helpers: is a project/form/list part of a longitudinal workflow
# ---------------------------------------------------------------------------


def test_project_is_longitudinal_when_a_published_list_is_used(db_request):
    # Lists exist, but until a form references one the project is not yet
    # running a longitudinal workflow.
    assert cm.project_is_longitudinal(db_request, "p") is False
    cm.sync_form_consumers(db_request, "p", "tool2", _two_list_fields())
    assert cm.project_is_longitudinal(db_request, "p") is True
    assert cm.project_is_longitudinal(db_request, "no_such_project") is False


def test_form_creates_cases_when_its_list_is_used(db_request):
    # tool1 sources both lists, but only once a form uses one does it create
    # cases; tool2 sources none.
    assert cm.form_creates_cases(db_request, "p", "tool1") is False
    cm.sync_form_consumers(db_request, "p", "tool2", _two_list_fields())
    assert cm.form_creates_cases(db_request, "p", "tool1") is True
    assert cm.form_creates_cases(db_request, "p", "tool2") is False


def test_form_consumes_cases_when_it_references_a_list(db_request):
    assert cm.form_consumes_cases(db_request, "p", "tool2") is False
    cm.sync_form_consumers(db_request, "p", "tool2", _two_list_fields())
    assert cm.form_consumes_cases(db_request, "p", "tool2") is True
    # the source form is not a consumer
    assert cm.form_consumes_cases(db_request, "p", "tool1") is False


def test_list_has_active_consumers_only_once_the_consumer_is_built(db_request):
    from formshare.models.formshare import Odkform

    cm.sync_form_consumers(db_request, "p", "tool2", _two_list_fields())
    # tool2 consumes the roster list but has no repository yet
    assert cm.list_has_active_consumers(db_request, "p", "roster") is False
    # build tool2: now the consumer is wired into the schema
    db_request.dbsession.query(Odkform).filter(Odkform.form_id == "tool2").update(
        {"form_schema": "FS_tool2"}
    )
    db_request.dbsession.flush()
    assert cm.list_has_active_consumers(db_request, "p", "roster") is True
    # a list no form consumes at all
    assert cm.list_has_active_consumers(db_request, "p", "no_such_list") is False


def test_the_link_lands_on_the_maintable_not_a_same_named_lookup_column():
    """The tosin failure: the served roster.csv carried a column named
    worker_id, RSTools froze the CSV into lkpworker_id, and that lookup's
    same-named field came first in document order. The link must land on
    maintable.worker_id and leave the lookup column alone."""
    from lxml import etree

    root = etree.fromstring(
        "<XMLSchemaStructure><tables>"
        "<table name='lkpworker_id'>"
        "<field name='worker_id_cod' type='varchar'/>"
        "<field name='worker_id' type='varchar'/>"
        "</table>"
        "<table name='maintable'>"
        "<field name='worker_id' type='int'/>"
        "</table>"
        "</tables></XMLSchemaStructure>"
    )
    ok, message = cm.apply_link_attributes(
        root,
        [
            {
                "selector_field": "worker_id",
                "source_schema": "FS_src",
                "source_table": "roster",
                "is_link": True,
                "list_active": 1,
            }
        ],
        {"FS_src.roster.rowuuid": ("varchar", "80")},
    )
    assert ok, message
    main_field = root.find(".//table[@name='maintable']/field[@name='worker_id']")
    lookup_field = root.find(".//table[@name='lkpworker_id']/field[@name='worker_id']")
    assert main_field.get("rtable") == "FS_src.roster"
    assert main_field.get("type") == "varchar"
    assert lookup_field.get("rtable") is None


# ---------------------------------------------------------------------------
# Value lists (2026-09-16): a list keyed by a column -- districts from schools
# ---------------------------------------------------------------------------


def test_a_value_list_serves_each_distinct_value_once_as_name():
    sql, headers = cm.build_list_select(
        "FS_abc", "maintable", "centre_district", [], key_column="centre_district"
    )
    assert sql.startswith("SELECT DISTINCT `centre_district` AS name,")
    assert "rowuuid" not in sql
    assert sql.endswith(" ORDER BY name")
    assert headers == ["name", "label"]


def test_a_value_list_still_serves_only_active_rows():
    sql, _ = cm.build_list_select(
        "FS_abc", "maintable", "centre_district", [], key_column="centre_district"
    )
    assert " WHERE _active = 1 " in sql


def test_a_row_list_is_unchanged_by_the_value_list_feature():
    sql, _ = cm.build_list_select("FS_abc", "maintable", "hh_name", [])
    assert sql.startswith("SELECT rowuuid AS name,")
    assert "DISTINCT" not in sql
    assert sql.endswith(" ORDER BY rowuuid")


def test_a_value_list_consumer_is_retyped_but_never_linked():
    """The selector holds a district name, so it needs the key column's type
    (RSTools emits int for an external select) and nothing else: no foreign
    key -- the key is neither unique nor a rowuuid -- and no trigger."""
    from lxml import etree

    root = etree.fromstring(
        "<XMLSchemaStructure><tables><table name='maintable'>"
        "<field name='district_filter' type='int'/>"
        "</table></tables></XMLSchemaStructure>"
    )
    ok, message = cm.apply_link_attributes(
        root,
        [
            {
                "selector_field": "district_filter",
                "source_schema": "FS_src",
                "source_table": "maintable",
                "is_link": True,  # even if someone stored it, it cannot link
                "list_active": 1,
                "key_column": "centre_district",
            }
        ],
        {"FS_src.maintable.centre_district": ("text", "65535")},
    )
    assert ok, message
    field = root.find(".//field[@name='district_filter']")
    assert field.get("type") == "text"
    assert field.get("rtable") is None
    assert root.find(".//table[@name='maintable']").get("case_followup") is None


def _publish_districts(db_request):
    from formshare.models.formshare import PublishedList

    db_request.dbsession.add(
        PublishedList(
            project_id="p",
            list_id="districts",
            list_filename="districts.csv",
            list_format="csv",
            source_project="p",
            source_form="tool1",
            source_table="maintable",
            label_column="centre_district",
            list_key_column="centre_district",
        )
    )
    db_request.dbsession.flush()


def test_a_value_list_cannot_become_the_case_link(db_request):
    _publish_districts(db_request)
    fields = [_select_field("district_filter", "districts.csv")]
    cm.sync_form_consumers(db_request, "p", "tool2", fields)
    # A lone value-list consumer is not auto-linked...
    assert cm.get_case_link_consumer(db_request, "p", "tool2") is None
    # ...and cannot be linked on purpose either.
    ok, message = cm.set_case_link(db_request, "p", "tool2", "districts")
    assert ok is False and "value list" in message
    # The build sees the key column and no link.
    sources = cm.get_consumer_sources(db_request, "p", "tool2")
    assert sources[0]["key_column"] == "centre_district"
    assert sources[0]["is_link"] is False


def test_a_merge_child_inherits_its_parents_links(db_request):
    from formshare.models.formshare import Odkform

    db_request.dbsession.add(
        Odkform(
            project_id="p",
            form_id="tool2_v6",
            form_name="Tool2 v6",
            form_directory="d3",
            form_pubby="u",
            parent_form="tool2",
        )
    )
    db_request.dbsession.flush()
    cm.sync_form_consumers(db_request, "p", "tool2", _two_list_fields())
    cm.set_case_link(db_request, "p", "tool2", "roster")
    ok, _ = cm.inherit_consumers(db_request, "p", "tool2", "tool2_v6")
    assert ok
    child = {
        c["list_id"]: c for c in cm.get_form_consumers(db_request, "p", "tool2_v6")
    }
    assert set(child) == {"centre_lists", "roster"}
    assert child["roster"]["consumer_is_link"] == 1
    assert child["roster"]["selector_field"] == "worker_id"
    # Idempotent: a second inheritance adds nothing.
    cm.inherit_consumers(db_request, "p", "tool2", "tool2_v6")
    assert len(cm.get_form_consumers(db_request, "p", "tool2_v6")) == 2
    # A sync against the child's own fields keeps the inherited link.
    cm.sync_form_consumers(db_request, "p", "tool2_v6", _two_list_fields())
    assert cm.get_case_link_consumer(db_request, "p", "tool2_v6")["list_id"] == "roster"


def test_a_definition_change_invalidates_every_served_copy(db_request):
    """Adding a column (or any definition change) clears file_lastgen on
    every copy of the list in its project -- the stamp the manifest gate reads
    as "never generated" -- and on nothing else."""
    from formshare.models.formshare import MediaFile

    stamp = datetime.datetime(2026, 9, 1, 12, 0, 0)
    copies = [
        ("p", "tool2", "roster.csv"),
        ("p", "tool3", "roster.csv"),
        ("p", "tool2", "centre_lists.csv"),
        ("q", "tool9", "roster.csv"),
    ]
    for an_index, (project, form, name) in enumerate(copies):
        db_request.dbsession.add(
            MediaFile(
                file_id="f{}".format(an_index),
                project_id=project,
                form_id=form,
                file_name=name,
                file_udate=stamp,
                file_mimetype="text/csv",
                file_lastgen=stamp,
            )
        )
    db_request.dbsession.flush()

    done, message = cm.invalidate_list_copies(db_request, "p", "roster")
    assert done, message
    stamps = {
        (a_copy.project_id, a_copy.form_id, a_copy.file_name): a_copy.file_lastgen
        for a_copy in db_request.dbsession.query(MediaFile)
    }
    assert stamps[("p", "tool2", "roster.csv")] is None
    assert stamps[("p", "tool3", "roster.csv")] is None
    # Another list's copy and another project's file are untouched.
    assert stamps[("p", "tool2", "centre_lists.csv")] == stamp
    assert stamps[("q", "tool9", "roster.csv")] == stamp
    assert cm.invalidate_list_copies(db_request, "p", "no_such_list")[0] is False


def test_the_workflow_model_folds_versions_ranks_the_chain_and_reads_the_schema():
    """The diagram's model: a merged-away version and its consumers fold into
    the version that owns the schema, forms are ranked along the chain, only
    tables that take part are shown, and the edge labels come from the built
    schema (foreign key rule, membership trigger), not from the registry."""
    forms = [
        {
            "form_id": "tool1",
            "form_name": "Tool 1",
            "form_version": "8",
            "form_schema": "FS_11111111_a",
            "parent_form": None,
            "form_pkey": "form_key",
        },
        {
            "form_id": "tool2",
            "form_name": "Tool 2",
            "form_version": "5",
            "form_schema": "FS_22222222_b",
            "parent_form": None,
            "form_pkey": "form_key",
        },
        {
            "form_id": "tool2_v6",
            "form_name": "Tool 2",
            "form_version": "6",
            "form_schema": "FS_22222222_b",
            "parent_form": "tool2",
            "form_pkey": "form_key",
        },
        {
            "form_id": "tool3",
            "form_name": "Tool 3",
            "form_version": "4",
            "form_schema": None,
            "parent_form": None,
            "form_pkey": "form_key",
        },
    ]
    lists = [
        {
            "list_id": "centre_list",
            "list_filename": "centre_list.csv",
            "source_form": "tool1",
            "source_table": "maintable",
            "label_column": "centre_school",
            "list_key_column": None,
        },
        {
            "list_id": "roster",
            "list_filename": "roster.csv",
            "source_form": "tool1",
            "source_table": "roster",
            "label_column": "worker_name",
            "list_key_column": None,
        },
        {
            "list_id": "centre_list2",
            "list_filename": "centre_list2.csv",
            "source_form": "tool2",
            "source_table": "maintable",
            "label_column": "centre_school",
            "list_key_column": "centre_school",
        },
    ]
    list_columns = [
        {"list_id": "roster", "column_name": "worker_name", "column_as": "worker_id"},
        {"list_id": "roster", "column_name": "eligible", "column_as": None},
    ]
    consumers = [
        {
            "list_id": "centre_list",
            "consumer_form": "tool2",
            "consumer_role": "reads",
            "selector_field": "centre_id",
            "consumer_is_link": 0,
        },
        {
            "list_id": "roster",
            "consumer_form": "tool2",
            "consumer_role": "updates",
            "selector_field": "worker_id",
            "consumer_is_link": 1,
        },
        {
            "list_id": "centre_list",
            "consumer_form": "tool2_v6",
            "consumer_role": "reads",
            "selector_field": "centre_id",
            "consumer_is_link": 0,
        },
        {
            "list_id": "roster",
            "consumer_form": "tool2_v6",
            "consumer_role": "updates",
            "selector_field": "worker_id",
            "consumer_is_link": 1,
        },
        {
            "list_id": "centre_list2",
            "consumer_form": "tool3",
            "consumer_role": "reads",
            "selector_field": "centre_id",
            "consumer_is_link": 0,
        },
    ]
    tables = [
        {
            "form_id": "tool1",
            "table_name": "maintable",
            "parent_table": None,
            "table_desc": "Main",
        },
        {
            "form_id": "tool1",
            "table_name": "roster",
            "parent_table": "maintable",
            "table_desc": "Staff",
        },
        {
            "form_id": "tool1",
            "table_name": "ext_visits",
            "parent_table": "maintable",
            "table_desc": "Visits",
        },
        {
            "form_id": "tool2_v6",
            "table_name": "maintable",
            "parent_table": None,
            "table_desc": "Main",
        },
        {
            "form_id": "tool2_v6",
            "table_name": "cpd",
            "parent_table": "maintable",
            "table_desc": "CPD",
        },
    ]
    fks = [
        {
            "s": "FS_22222222_b",
            "t": "maintable",
            "c": "centre_id",
            "rs": "FS_11111111_a",
            "rt": "maintable",
            "rc": "rowuuid",
            "rule": "RESTRICT",
        },
        {
            "s": "FS_22222222_b",
            "t": "maintable",
            "c": "worker_id",
            "rs": "FS_11111111_a",
            "rt": "roster",
            "rc": "rowuuid",
            "rule": "RESTRICT",
        },
    ]
    triggers = [
        {
            "s": "FS_22222222_b",
            "t": "maintable",
            "body": "BEGIN SELECT COUNT(*) INTO rowcount FROM FS_11111111_a.roster WHERE _active = 1 AND rowuuid = new.worker_id; END",
        }
    ]
    model = cm.build_workflow_model(
        {"code": "dd", "name": "ECCE"},
        forms,
        lists,
        list_columns,
        consumers,
        tables,
        fks,
        triggers,
    )

    by_id = {f["id"]: f for f in model["forms"]}
    assert list(by_id) == ["tool1", "tool2_v6", "tool3"]  # v5 folded into v6
    assert [by_id[k]["rank"] for k in by_id] == [0, 1, 2]
    assert [t["name"] for t in by_id["tool1"]["tables"]] == [
        "maintable",
        "roster",
    ]  # ext_visits takes no part
    assert [x["name"] for x in by_id["tool1"]["tables"][1]["fields"]] == [
        "rowuuid",
        "parent_rowuuid",
    ]
    assert [x["name"] for x in by_id["tool2_v6"]["tables"][0]["fields"]] == [
        "rowuuid",
        "form_key",
        "centre_id",
        "worker_id",
    ]
    assert by_id["tool3"]["schema"] is None and [
        t["name"] for t in by_id["tool3"]["tables"]
    ] == ["maintable"]

    kinds = {}
    for e in model["edges"]:
        kinds.setdefault(e["kind"], []).append(e)
    assert len(kinds["publishes"]) == 3 and len(kinds["repeat"]) == 1
    assert kinds["repeat"][0]["from"] == {
        "form": "tool1",
        "table": "roster",
        "field": "parent_rowuuid",
    }
    (link,) = kinds["link"]
    assert link["to"] == {
        "form": "tool2_v6",
        "table": "maintable",
        "field": "worker_id",
    }
    assert (
        link["label"]
        == "case link\nFK ON DELETE RESTRICT\ntrigger: roster.rowuuid must be _active"
    )
    reads = {e["to"]["form"]: e["label"] for e in kinds["reads"]}
    assert reads["tool2_v6"] == "reads\nFK ON DELETE RESTRICT"
    assert reads["tool3"] == "reads"  # no repository yet: nothing to say about a key
    # centre_list2 is published by the version that owns the schema now
    assert kinds["publishes"][-1]["from"] == {
        "form": "tool2_v6",
        "table": "maintable",
        "field": "rowuuid",
    }

    lists_by_id = {l["id"]: l for l in model["lists"]}
    assert (
        lists_by_id["roster"]["rank"] == 0.5
        and lists_by_id["centre_list2"]["rank"] == 1.5
    )
    assert (
        lists_by_id["centre_list2"]["value_list"]
        and "DISTINCT centre_school" in lists_by_id["centre_list2"]["kind"]
    )
    assert lists_by_id["roster"]["columns"] == ["worker_name → worker_id", "eligible"]


def test_a_default_is_checked_against_its_type():
    """Empty is NULL; a number must be one; dates are real dates in the two
    formats; the geo types are ODK's textual forms."""
    ok = cm.validate_property_default
    assert ok("integer", "  ") == (True, None, "")
    assert ok("integer", "42") == (True, "42", "")
    assert ok("integer", "AAA")[0] is False
    assert ok("integer", "1.5")[0] is False
    assert ok("decimal", "12.345") == (True, "12.345", "")
    assert ok("decimal", "AAA")[0] is False
    assert ok("decimal", "1.2345")[0] is False  # decimal(10,3)
    assert ok("date", "2026-09-17") == (True, "2026-09-17", "")
    assert ok("date", "0")[0] is False
    assert ok("date", "AAA")[0] is False
    assert ok("date", "2026-02-30")[0] is False
    assert ok("datetime", "2026-09-17 08:30:00") == (True, "2026-09-17 08:30:00", "")
    assert ok("datetime", "0")[0] is False
    assert ok("datetime", "2026-09-17")[0] is False
    assert ok("string", "x" * 255)[0] is True
    assert ok("string", "x" * 256)[0] is False
    assert ok("geopoint", "0.31 32.58 1200 5") == (True, "0.31 32.58 1200 5", "")
    assert ok("geopoint", "95 32")[0] is False
    assert ok("geotrace", "0.31 32.58;0.32 32.59")[0] is True
    assert ok("geotrace", "0.31 32.58")[0] is False
    assert ok("geoshape", "0 0;0 1;1 1;0 0")[0] is True
    assert ok("geoshape", "0 0;0 1;1 1;1 0")[0] is False  # not closed
    assert ok("nonsense", "1")[0] is False


def test_properties_ddl_creates_the_table_once_and_adds_columns_after():
    """The first property creates <table>_properties, keyed and foreign-keyed
    on rowuuid with the source column's charset and collation; the next ones
    add a column of the type's MySQL shape, with the default every row
    starts at; a trace or shape carries RSTools' derived geometry beside it."""
    create = cm.properties_ddl(
        "FS_s",
        "roster",
        "risk_factor",
        "integer",
        "0",
        True,
        "utf8mb3",
        "utf8mb3_general_ci",
    )
    assert create == (
        "CREATE TABLE `FS_s`.`roster_properties` (rowuuid VARCHAR(80) CHARACTER SET "
        "utf8mb3 COLLATE utf8mb3_general_ci NOT NULL, `risk_factor` int DEFAULT 0, "
        "_lastupdate DATETIME NULL, PRIMARY KEY (rowuuid), "
        "CONSTRAINT `fk_roster_properties` FOREIGN KEY (rowuuid) "
        "REFERENCES `FS_s`.`roster` (rowuuid) ON DELETE CASCADE) ENGINE=InnoDB"
    )
    assert cm.properties_ddl(
        "FS_s", "roster", "next_visit", "date", None, False, "x", "y"
    ) == (
        "ALTER TABLE `FS_s`.`roster_properties` ADD COLUMN `next_visit` date DEFAULT NULL"
    )
    assert cm.properties_ddl(
        "FS_s", "roster", "status", "string", "it's new", False, "x", "y"
    ) == (
        "ALTER TABLE `FS_s`.`roster_properties` ADD COLUMN `status` varchar(255) DEFAULT 'it''s new'"
    )
    route = cm.properties_ddl(
        "FS_s", "roster", "route", "geotrace", None, False, "x", "y"
    )
    assert route.startswith(
        "ALTER TABLE `FS_s`.`roster_properties` ADD COLUMN `route` text DEFAULT NULL, "
        "ADD COLUMN `route_geom` geometry GENERATED ALWAYS AS (CASE WHEN "
    )
    assert route.endswith(") STORED SRID 4326")
    assert "LINESTRING(" in route and "POLYGON((" not in route
    assert "POLYGON((" in cm.geometry_expression("area", True)
    assert cm.drop_property_ddl("FS_s", "roster", "route", "geotrace") == (
        "ALTER TABLE `FS_s`.`roster_properties` DROP COLUMN `route_geom`, DROP COLUMN `route`"
    )
    assert cm.drop_property_ddl("FS_s", "roster", "risk_factor", "integer") == (
        "ALTER TABLE `FS_s`.`roster_properties` DROP COLUMN `risk_factor`"
    )
    assert dict((c, t) for c, _, t in cm.PROPERTY_TYPES) == {
        "string": "varchar(255)",
        "integer": "int",
        "decimal": "decimal(10,3)",
        "date": "date",
        "datetime": "datetime",
        "geopoint": "varchar(80)",
        "geotrace": "text",
        "geoshape": "text",
    }


def test_the_creation_trigger_and_the_backfill_give_a_row_its_defaults():
    name, sql = cm.creation_trigger_sql("FS_s", "roster")
    assert name == "fs_cm_roster_properties"
    assert sql == (
        "CREATE TRIGGER `FS_s`.`fs_cm_roster_properties` AFTER INSERT ON `FS_s`.`roster` "
        "FOR EACH ROW INSERT IGNORE INTO `FS_s`.`roster_properties` (rowuuid) "
        "VALUES (NEW.rowuuid)"
    )
    assert cm.backfill_sql("FS_s", "roster") == (
        "INSERT IGNORE INTO `FS_s`.`roster_properties` (rowuuid) "
        "SELECT rowuuid FROM `FS_s`.`roster`"
    )


def test_a_served_property_joins_the_properties_table_and_a_plain_list_does_not():
    sql, headers = cm.build_list_select(
        "FS_s",
        "roster",
        "worker_name",
        [("eligible", None, "table"), ("registered_name", "reg_name", "property")],
    )
    assert headers == ["name", "label", "eligible", "reg_name"]
    assert sql == (
        "SELECT t.rowuuid AS name,t.`worker_name` AS label,t.`eligible` AS `eligible`,"
        "p.`registered_name` AS `reg_name` FROM `FS_s`.`roster` AS t "
        "LEFT JOIN `FS_s`.`roster_properties` AS p ON p.rowuuid = t.rowuuid "
        "WHERE t._active = 1 ORDER BY t.rowuuid"
    )
    # without a property the SELECT is what it always was: no alias, no join
    plain, plain_headers = cm.build_list_select(
        "FS_s", "roster", "worker_name", [("eligible", None)]
    )
    assert plain == (
        "SELECT rowuuid AS name,`worker_name` AS label,`eligible` AS `eligible` "
        "FROM `FS_s`.`roster` WHERE _active = 1 ORDER BY rowuuid"
    )
    assert plain_headers == ["name", "label", "eligible"]


def test_a_source_form_names_the_lists_it_feeds_for_the_delete_guard(db_request):
    """Before a consumer exists the consumer guard is silent, yet the source's
    foreign key would still refuse the delete: the lists are named instead."""
    fed = cm.lists_fed_by_form(db_request, "p", "tool1")
    assert [a_list["list_id"] for a_list in fed] == ["centre_lists", "roster"]
    assert fed[0]["list_filename"] == "centre_lists.csv"
    assert cm.lists_fed_by_form(db_request, "p", "tool2") == []


def test_only_the_tables_a_list_draws_from_can_carry_properties(db_request):
    """The fixture publishes two lists from tool1 (maintable and roster) and
    none from tool2: tool2 is not offered, and each table appears once."""
    assert cm.get_list_source_tables(db_request, "p") == {
        "tool1": ["maintable", "roster"]
    }


# ---------------------------------------------------------------------------
# The device mirror: what the server serves (formshare.md 3.10)
# ---------------------------------------------------------------------------

from lxml import etree  # noqa: E402


def test_properties_xml_is_create_xml_vocabulary_with_defaults():
    """One table per source table, properties="true", rowuuid as the key,
    each property with its type and default, _lastupdate last; a form with
    no properties still serves a complete, empty document."""
    xml = cm.properties_xml(
        {
            "roster": [
                {
                    "property_name": "risk_factor",
                    "property_type": "integer",
                    "property_default": "0",
                    "property_desc": "raised by each follow-up",
                },
                {
                    "property_name": "route",
                    "property_type": "geotrace",
                    "property_default": None,
                    "property_desc": None,
                },
            ]
        }
    )
    root = etree.fromstring(xml)
    assert root.tag == "XMLSchemaStructure" and root.get("version") == "3.0"
    (table,) = root.findall("./tables/table")
    assert table.get("name") == "roster_properties"
    assert table.get("properties") == "true"
    fields = [
        (
            f.get("name"),
            f.get("type"),
            f.get("size"),
            f.get("decsize"),
            f.get("default"),
            f.get("key"),
        )
        for f in table.findall("field")
    ]
    assert fields == [
        ("rowuuid", "varchar", "80", "0", None, "true"),
        ("risk_factor", "int", "9", "0", "0", None),
        ("route", "text", "0", "0", None, None),
        ("_lastupdate", "datetime", "0", "0", None, None),
    ]
    assert (
        table.find("field[@name='risk_factor']").get("desc")
        == "raised by each follow-up"
    )
    empty = etree.fromstring(cm.properties_xml({}))
    assert empty.find("tables") is not None and len(empty.find("tables")) == 0


def test_the_formlist_extension_says_which_mirror_a_form_belongs_to():
    """fs:repository once the form has a schema, fs:parent while a sub-version
    is in testing, fs:geopoint per geopoint question; rendered in FormShare's
    namespace beside the stock elements, which keep theirs."""
    from formshare.processes.odk.api import (
        formlist_extension,
        generate_form_list,
        FS_XFORMS_NS,
    )

    built = formlist_extension(
        {"form_schema": "FS_a", "parent_form": None, "form_geopoint": "gps, g1/loc"}
    )
    assert built == {"fs:repository": "FS_a", "fs:geopoint": ["gps", "g1/loc"]}
    assert formlist_extension(
        {"form_schema": None, "parent_form": "tool2", "form_geopoint": None}
    ) == {"fs:parent": "tool2"}
    assert formlist_extension({"form_schema": None, "parent_form": None}) == {}

    entry = {
        "formID": "tool1",
        "name": "Tool 1",
        "version": "1",
        "hash": "md5:x",
        "downloadUrl": "u",
        "manifestUrl": "m",
    }
    entry.update(built)
    root = etree.fromstring(generate_form_list([entry]))
    openrosa = "{http://openrosa.org/xforms/xformsList}"
    (xform,) = root.findall(openrosa + "xform")
    assert xform.findtext(openrosa + "formID") == "tool1"
    assert xform.findtext(openrosa + "manifestUrl") == "m"
    assert xform.findtext("{" + FS_XFORMS_NS + "}repository") == "FS_a"
    assert [e.text for e in xform.findall("{" + FS_XFORMS_NS + "}geopoint")] == [
        "gps",
        "g1/loc",
    ]
    assert xform.find("{" + FS_XFORMS_NS + "}parent") is None


# ---------------------------------------------------------------------------
# lists.xml: the rule behind a list, run by a device over its mirror
# ---------------------------------------------------------------------------

import sqlite3  # noqa: E402


def test_a_symbolic_select_names_the_tables_the_device_resolves():
    sql, headers = cm.build_list_select(
        "FS_s",
        "roster",
        "worker_name",
        [("eligible", None, "table"), ("risk_factor", None, "property")],
        symbolic=True,
    )
    assert sql == (
        "SELECT t.rowuuid AS name,t.`worker_name` AS label,t.`eligible` AS `eligible`,"
        "p.`risk_factor` AS `risk_factor` FROM {source.roster} AS t "
        "LEFT JOIN {source.roster_properties} AS p ON p.rowuuid = t.rowuuid "
        "WHERE t._active = 1 ORDER BY t.rowuuid"
    )
    assert headers == ["name", "label", "eligible", "risk_factor"]
    plain, _headers = cm.build_list_select(
        "FS_s", "roster", "worker_name", [("eligible", None)], symbolic=True
    )
    assert plain == (
        "SELECT rowuuid AS name,`worker_name` AS label,`eligible` AS `eligible` "
        "FROM {source.roster} WHERE _active = 1 ORDER BY rowuuid"
    )


def test_the_select_runs_on_sqlite_over_a_mirror_as_written():
    """The one claim lists.xml rests on: the server's SELECT, tables resolved,
    is what a device runs over its SQLite mirror, and it yields rows shaped
    exactly like the served CSV -- with the properties join, and as a value
    list with DISTINCT."""
    db = sqlite3.connect(":memory:")
    db.executescript(
        "CREATE TABLE roster (rowuuid TEXT, worker_name TEXT, district TEXT, "
        "eligible TEXT, _active INTEGER DEFAULT 1);"
        "CREATE TABLE roster_properties (rowuuid TEXT, risk_factor INTEGER DEFAULT 0);"
        "INSERT INTO roster VALUES ('u1', 'Juan', 'North', 'yes', 1);"
        "INSERT INTO roster VALUES ('u2', 'Ana', 'North', 'no', 1);"
        "INSERT INTO roster VALUES ('u3', 'Gone', 'South', 'yes', 0);"
        "INSERT INTO roster_properties VALUES ('u1', 3);"
    )

    def resolve(sql):
        return sql.replace("{source.roster_properties}", "roster_properties").replace(
            "{source.roster}", "roster"
        )

    sql, headers = cm.build_list_select(
        "FS_s",
        "roster",
        "worker_name",
        [("eligible", None, "table"), ("risk_factor", None, "property")],
        symbolic=True,
    )
    rows = db.execute(resolve(sql)).fetchall()
    assert headers == ["name", "label", "eligible", "risk_factor"]
    assert rows == [("u1", "Juan", "yes", 3), ("u2", "Ana", "no", None)]
    # restricted to what one submission produced, as the device wraps it
    only = db.execute(
        "SELECT * FROM ({}) WHERE name IN ('u2')".format(resolve(sql))
    ).fetchall()
    assert only == [("u2", "Ana", "no", None)]
    # a value list: DISTINCT on a column, no identity
    sql, headers = cm.build_list_select(
        "FS_s", "roster", "district", [], key_column="district", symbolic=True
    )
    assert db.execute(resolve(sql)).fetchall() == [("North", "North")]
    assert headers == ["name", "label"]


def test_lists_xml_carries_each_list_and_its_select():
    xml = cm.lists_xml(
        [
            {
                "list_id": "roster",
                "filename": "roster.csv",
                "repository": "FS_a",
                "source_form": "tool1",
                "source_table": "roster",
                "label_column": "worker_name",
                "key_column": None,
                "active": 1,
                "select": "SELECT rowuuid AS name FROM {source.roster}",
                "role": "updates",
                "selector": "worker_id",
                "link": True,
            },
            {
                "list_id": "districts",
                "filename": "districts.csv",
                "repository": "FS_a",
                "source_form": "tool1",
                "source_table": "maintable",
                "label_column": "district",
                "key_column": "district",
                "active": 0,
                "select": "SELECT DISTINCT `district` AS name FROM {source.maintable}",
            },
        ]
    )
    root = etree.fromstring(xml)
    assert root.tag == "XMLLists" and root.get("version") == "1.0"
    roster, districts = root.findall("list")
    assert (
        roster.get("id"),
        roster.get("file"),
        roster.get("kind"),
        roster.get("key"),
    ) == (
        "roster",
        "roster.csv",
        "row",
        None,
    )
    assert (roster.get("repository"), roster.get("form"), roster.get("table")) == (
        "FS_a",
        "tool1",
        "roster",
    )
    assert (roster.get("label"), roster.get("active")) == ("worker_name", "1")
    assert roster.findtext("select") == "SELECT rowuuid AS name FROM {source.roster}"
    # attached by this form, selected through worker_id, and its case link
    assert (roster.get("role"), roster.get("selector"), roster.get("link")) == (
        "updates",
        "worker_id",
        "true",
    )
    assert (districts.get("kind"), districts.get("key"), districts.get("active")) == (
        "value",
        "district",
        "0",
    )
    # fed by this form: no selector, the default role
    assert (districts.get("role"), districts.get("selector")) == ("feeds", None)
    assert len(etree.fromstring(cm.lists_xml([]))) == 0


# ---------------------------------------------------------------------------
# A GeoJSON list (feature 6): each case a feature on a map, written by
# RSTools' caselistgen from the location the list names
# ---------------------------------------------------------------------------

import json  # noqa: E402
import os  # noqa: E402
import stat  # noqa: E402

_GEO_COLUMNS = [
    {"field_name": "home", "field_odktype": "geopoint"},
    {"field_name": "route", "field_odktype": "geotrace"},
    {"field_name": "plot", "field_odktype": "geoshape"},
    # What RSTools derives from a trace or a shape: generated, bytes when
    # read, and of no ODK type, so never offered as a location.
    {"field_name": "plot_geom", "field_odktype": ""},
    {"field_name": "farmer", "field_odktype": "text"},
    {"field_name": "notes", "field_odktype": None},
]


def _geo_list():
    return {
        "source_project": "p",
        "source_form": "tool1",
        "source_table": "maintable",
        "label_column": "farmer",
        "geometry_column": "plot",
        "filter_sql": None,
        "list_active": 1,
    }


def test_a_geojson_list_is_drawn_from_a_geopoint_a_geotrace_or_a_geoshape():
    assert cm.geometry_columns(_GEO_COLUMNS) == {
        "home": "point",
        "route": "trace",
        "plot": "shape",
    }
    assert cm.geometry_columns([]) == {}


def test_the_select_of_a_geojson_list_carries_its_location_last(monkeypatch):
    monkeypatch.setattr(cm, "get_table_columns", lambda *args: _GEO_COLUMNS)
    sql, kind = cm.geojson_list_select(
        None, _geo_list(), "FS_s", [("farmer", "owner", "table")], limit=10
    )
    assert kind == "shape"
    assert sql == (
        "SELECT rowuuid AS name,`farmer` AS label,`farmer` AS `owner`,"
        "`plot` AS `fs_location` FROM `FS_s`.`maintable` WHERE _active = 1 "
        "ORDER BY rowuuid LIMIT 10"
    )
    # Only a location of the source table, and never the generated geometry.
    for column in ("plot_geom", "farmer", "", None):
        a_list = dict(_geo_list(), geometry_column=column)
        sql, message = cm.geojson_list_select(None, a_list, "FS_s", [])
        assert sql is None
        assert message.startswith("The location column")


def _fake_caselistgen(tmp_path, code, report, stderr=""):
    """A caselistgen that records its arguments one per line, prints the
    report it is given and ends with the code it is given."""
    folder = tmp_path / "tools" / "utilities" / "CaseListGen"
    folder.mkdir(parents=True)
    tool = folder / "caselistgen"
    tool.write_text(
        "#!/bin/sh\n"
        'for an_argument in "$@"; do printf "%s\\n" "$an_argument"; done'
        ' > "{}"\n'
        "cat <<'REPORT'\n{}\nREPORT\n"
        "printf '%s' '{}' >&2\n"
        "exit {}\n".format(tmp_path / "args.txt", report, stderr, code)
    )
    tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
    return {
        "odktools.path": str(tmp_path / "tools"),
        "mysql.host": "mysqlserver",
        "mysql.port": 3306,
        "mysql.user": "fs",
        "mysql.password": "secret",
    }


def test_caselistgen_writes_the_list_and_counts_the_cases_it_left_out(tmp_path):
    report = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<caselistgen><format>geojson</format><rows>3</rows>"
        '<skipped reason="emptygeometry">2</skipped>'
        '<skipped reason="invalidgeometry">1</skipped>'
        "<milliseconds>4</milliseconds></caselistgen>"
    )
    settings = _fake_caselistgen(tmp_path, 0, report)
    out = str(tmp_path / "plots.geojson")
    sql = "SELECT rowuuid AS name FROM `FS_s`.`maintable`"
    assert cm.write_list_geojson(settings, sql, "shape", out) == (True, "", 3)
    arguments = (tmp_path / "args.txt").read_text().splitlines()
    assert dict(zip(arguments[::2], arguments[1::2])) == {
        "-H": "mysqlserver",
        "-P": "3306",
        "-u": "fs",
        "-p": "secret",
        "-q": sql,
        "-f": "geojson",
        "-g": "fs_location",
        "-G": "shape",
        "-o": out,
    }


def test_a_refused_list_says_why_in_caselistgens_words(tmp_path):
    report = (
        "<caselistgen><format>geojson</format><rows>0</rows>"
        '<milliseconds>1</milliseconds><error code="3">the query was '
        "refused: Error 1146: Table 'FS_s.maintable' doesn't exist</error>"
        "</caselistgen>"
    )
    settings = _fake_caselistgen(tmp_path, 3, report)
    ok, message, skipped = cm.write_list_geojson(
        settings, "SELECT 1", "point", str(tmp_path / "a.geojson")
    )
    assert (ok, skipped) == (False, 0)
    assert message == (
        "the database refused the list's query: the query was refused: "
        "Error 1146: Table 'FS_s.maintable' doesn't exist"
    )


def test_a_code_formshare_has_not_heard_of_refuses_the_list(tmp_path):
    # Fails closed, as the merge check does: no report, so stderr is the why.
    settings = _fake_caselistgen(tmp_path, 7, "", stderr="something new")
    ok, message, _ = cm.write_list_geojson(
        settings, "SELECT 1", "trace", str(tmp_path / "a.geojson")
    )
    assert not ok
    assert message == "caselistgen failed with exit code 7: something new"


def test_a_missing_caselistgen_refuses_the_list(tmp_path):
    settings = {
        "odktools.path": str(tmp_path),
        "mysql.host": "localhost",
        "mysql.port": "3306",
        "mysql.user": "fs",
        "mysql.password": "secret",
    }
    ok, message, _ = cm.write_list_geojson(
        settings, "SELECT 1", "point", str(tmp_path / "a.geojson")
    )
    assert not ok and message.startswith("caselistgen could not be run")


def _odktools_path():
    """Where the suite's configuration says RSTools is: ODKTOOLS_PATH, as CI
    sets it, or the generated test_config.json."""
    if os.environ.get("ODKTOOLS_PATH"):
        return os.environ["ODKTOOLS_PATH"]
    config = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "test_config.json"
    )
    if not os.path.exists(config):
        return ""
    with open(config) as config_file:
        return json.load(config_file).get("odktools.path", "")


def test_the_installed_caselistgen_understands_what_it_is_asked(tmp_path):
    """The arguments are a contract with RSTools. With nothing listening
    where the server should be, a caselistgen that read them all gets as far
    as connecting (2); one that did not would stop at 1."""
    tools = _odktools_path()
    if not os.path.exists(
        os.path.join(tools, "utilities", "CaseListGen", "caselistgen")
    ):
        pytest.skip("caselistgen is not installed")
    settings = {
        "odktools.path": tools,
        "mysql.host": "127.0.0.1",
        "mysql.port": "1",
        "mysql.user": "fs",
        "mysql.password": "secret",
    }
    ok, message, _ = cm.write_list_geojson(
        settings,
        "SELECT rowuuid AS name, 'a' AS label, '' AS fs_location",
        "shape",
        str(tmp_path / "a.geojson"),
    )
    assert not ok
    assert message.startswith("the database could not be reached"), message


def test_lists_xml_says_a_geojson_list_and_where_its_location_is():
    common = {
        "repository": "FS_a",
        "source_form": "tool1",
        "source_table": "maintable",
        "label_column": "farmer",
        "key_column": None,
        "active": 1,
        "role": "reads",
        "selector": "plot_id",
        "link": True,
    }
    xml = cm.lists_xml(
        [
            dict(
                common,
                list_id="plots",
                filename="plots.geojson",
                select="SELECT rowuuid AS name,`plot` AS `fs_location` "
                "FROM {source.maintable}",
                format="geojson",
                geometry="shape",
            ),
            dict(
                common,
                list_id="farmers",
                filename="farmers.csv",
                select="SELECT rowuuid AS name FROM {source.maintable}",
                format="csv",
                geometry=None,
            ),
        ]
    )
    plots, farmers = etree.fromstring(xml).findall("list")
    assert (plots.get("format"), plots.get("location"), plots.get("geometry")) == (
        "geojson",
        "fs_location",
        "shape",
    )
    # A row list keyed by rowuuid, linkable like any other.
    assert (plots.get("kind"), plots.get("link")) == ("row", "true")
    # A CSV list reads as it always has.
    assert [farmers.get(name) for name in ("format", "location", "geometry")] == [
        None,
        None,
        None,
    ]


# ---------------------------------------------------------------------------
# Building a form that selects from a GeoJSON list: its copy is emptied, as a
# CSV list's is cut to its header, so the select stays external
# ---------------------------------------------------------------------------

import subprocess  # noqa: E402

from formshare.processes.odk.api import (  # noqa: E402
    EMPTY_FEATURE_COLLECTION,
    geojson_without_features,
)

# jxformtomysql's report for exit 28, as it writes it (-o m).
_EXIT_28 = """<!DOCTYPE XMLResult>
<XMLResult>
 <XMLLanguageNotFound>
  <languages/>
 </XMLLanguageNotFound>
 <XMLFileError>
  {}
 </XMLFileError>
</XMLResult>
"""


def _exit_28(*names):
    return _EXIT_28.format(
        "".join('<file name="{}"/>'.format(a_name) for a_name in names)
    )


def test_a_published_list_without_features_is_the_servers_rstools():
    message = geojson_without_features(
        _exit_28("plots.geojson"), {"plots.geojson"}, lambda text: text
    )
    assert message == (
        "The form selects from the published GeoJSON list plots.geojson. The "
        "RSTools installed on this server cannot build such a form yet: ask the "
        "administrator of the server to update it."
    )


def test_an_attached_geojson_without_features_is_the_forms():
    assert geojson_without_features(
        _exit_28("parcels.geojson"), {"plots.geojson"}, lambda text: text
    ) == ("The following GeoJSON file does not have features: \n\tparcels.geojson\n")
    both = geojson_without_features(
        _exit_28("parcels.geojson", "plots.geojson"),
        {"plots.geojson"},
        lambda text: text,
    )
    assert both.startswith(
        "The following GeoJSON file does not have features: \n\tparcels.geojson\n"
        "The form selects from the published GeoJSON list plots.geojson."
    )
    # A report that does not read still says what 28 means.
    assert geojson_without_features("", set(), lambda text: text).startswith(
        "The following GeoJSON file does not have features"
    )


def test_the_installed_jxformtomysql_keeps_a_select_from_an_empty_list_external(
    tmp_path,
):
    """What rstools.md 26 asked and 27 did (2026-10-07): a FeatureCollection
    without features is read as a CSV with only its header is -- the select
    stays external, with no lookup table, and the case link can point it at
    the list's source."""
    tool = os.path.join(_odktools_path(), "JXFormToMysql", "jxformtomysql")
    if not os.path.exists(tool):
        pytest.skip("jxformtomysql is not installed")
    survey = {
        "type": "survey",
        "name": "data",
        "title": "Visits",
        "id_string": "visits",
        "sms_keyword": "visits",
        "default_language": "default",
        "version": "1",
        "children": [
            {"type": "text", "name": "visit_id", "label": "Visit"},
            {
                "type": "select one",
                "name": "farm",
                "label": "Farm",
                "itemset": "plots.geojson",
                "parameters": {},
            },
            {
                "name": "meta",
                "type": "group",
                "control": {"bodyless": True},
                "children": [
                    {
                        "name": "instanceID",
                        "bind": {"readonly": "true()", "jr:preload": "uid"},
                        "type": "calculate",
                    }
                ],
            },
        ],
    }
    (tmp_path / "visits.srv").write_text(json.dumps(survey))
    (tmp_path / "plots.geojson").write_text(EMPTY_FEATURE_COLLECTION)
    (tmp_path / "tmp").mkdir()
    run = subprocess.run(
        [
            tool,
            "-j",
            str(tmp_path / "visits.srv"),
            "-t",
            "maintable",
            "-v",
            "visit_id",
            "-e",
            str(tmp_path / "tmp"),
            "-o",
            "m",
            str(tmp_path / "plots.geojson"),
        ],
        cwd=str(tmp_path),
        capture_output=True,
    )
    if run.returncode == 28:
        pytest.skip("this jxformtomysql predates rstools.md 27")
    assert run.returncode == 0, run.stdout
    create = etree.parse(str(tmp_path / "create.xml"))
    farm = create.find(".//table[@name='maintable']/field[@name='farm']")
    assert (farm.get("selecttype"), farm.get("externalfilename")) == (
        "6",
        "plots.geojson",
    )
    assert farm.get("rtable") in (None, "")
    assert create.find(".//table[@name='lkpfarm']") is None


# ---------------------------------------------------------------------------
# Who receives which cases (feature 7, stage 8, formshare.md 3.8)
# ---------------------------------------------------------------------------

_SUBMITTED_BY_ANA = "HEX({t}`_submitted_by`) = '616E61'"


def test_a_variant_clause_comes_after_the_lists_own_filter():
    sql, _ = cm.build_list_select(
        "FS_abc",
        "maintable",
        "hh_name",
        [],
        "status = 'open'",
        variant_sql=_SUBMITTED_BY_ANA,
    )
    assert (
        " WHERE _active = 1 AND status = 'open' AND HEX(`_submitted_by`) = '616E61' "
        in sql
    )


def test_a_variant_clause_takes_the_alias_when_properties_are_joined():
    sql, _ = cm.build_list_select(
        "FS_abc",
        "maintable",
        "hh_name",
        [("risk", None, "property")],
        variant_sql=_SUBMITTED_BY_ANA,
    )
    assert "HEX(t.`_submitted_by`) = '616E61'" in sql


def test_submitted_by_reads_maintable_and_a_repeat_row_its_root():
    assert (
        cm.login_clause("FS_abc", "maintable", "_submitted_by", "ana")
        == _SUBMITTED_BY_ANA
    )
    assert cm.login_clause("FS_abc", "rpt_members", "_submitted_by", "ana") == (
        "{t}`root_rowuuid` IN (SELECT `rowuuid` FROM `FS_abc`.`maintable` "
        "WHERE HEX(`_submitted_by`) = '616E61')"
    )


def test_a_login_cannot_change_the_statement():
    """The login is spelled in hexadecimal: whatever it holds, the clause is
    the same statement with other digits."""
    login = "o'neil@x.org; DROP"
    clause = cm.login_clause("FS_abc", "maintable", "_submitted_by", login)
    assert clause == (
        "HEX({t}`_submitted_by`) = '" + login.encode("utf-8").hex().upper() + "'"
    )


def test_a_list_in_mode_all_has_no_variant():
    roster = {"source_table": "maintable", "list_filter_mode": "all"}
    assert cm.list_variant_clause(roster, "FS_abc", "ana") is None
    assert (
        cm.list_variant_clause({"source_table": "maintable"}, "FS_abc", "ana") is None
    )


def test_no_assistant_and_an_unknown_mode_receive_no_cases():
    roster = {"source_table": "maintable", "list_filter_mode": "submitted_by"}
    assert cm.list_variant_clause(roster, "FS_abc", "ana") == _SUBMITTED_BY_ANA
    assert cm.list_variant_clause(roster, "FS_abc", None) == cm.NO_CASES
    assert cm.list_variant_clause(roster, "FS_abc", "public") == cm.NO_CASES
    roster["list_filter_mode"] = "a mode from a newer server"
    assert cm.list_variant_clause(roster, "FS_abc", "ana") == cm.NO_CASES


def test_a_crowdsourcing_project_serves_every_case_to_everyone():
    assert cm.valid_list_mode("all", True)
    assert not cm.valid_list_mode("submitted_by", True)
    assert not cm.valid_list_mode("assigned_to", True)
    assert cm.valid_list_mode("submitted_by", False)
    assert cm.valid_list_mode("assigned_to", False)
    assert not cm.valid_list_mode("whoever", False)


def test_assigned_to_reads_who_a_case_is_assigned_to():
    roster = {"source_table": "maintable", "list_filter_mode": "assigned_to"}
    assert cm.list_variant_clause(roster, "FS_abc", "ana") == (
        "HEX({t}`_assigned_to`) = '616E61'"
    )
    roster["source_table"] = "rpt_members"
    assert cm.list_variant_clause(roster, "FS_abc", "ana") == (
        "{t}`root_rowuuid` IN (SELECT `rowuuid` FROM `FS_abc`.`maintable` "
        "WHERE HEX(`_assigned_to`) = '616E61')"
    )
    assert cm.list_variant_clause(roster, "FS_abc", None) == cm.NO_CASES


def test_assistants_with_the_same_clause_share_a_variant():
    assert cm.variant_key(_SUBMITTED_BY_ANA) == cm.variant_key(_SUBMITTED_BY_ANA)
    assert cm.variant_key(_SUBMITTED_BY_ANA) != cm.variant_key(cm.NO_CASES)
    key = cm.variant_key(cm.NO_CASES)
    assert cm.variant_file_name(
        {"list_id": "roster", "list_filename": "roster.csv"}, key
    ) == "_fs_list_roster_{}.csv".format(key)


def test_a_variant_is_recorded_once_and_updated(db_request):
    first = datetime.datetime(2026, 10, 17, 9, 0, 0)
    second = datetime.datetime(2026, 10, 17, 9, 5, 0)
    assert cm.record_list_variant(db_request, "p", "roster", "k1", "md5a", first)
    assert cm.record_list_variant(db_request, "p", "roster", "k1", "md5b", second)
    variant = cm.get_list_variant(db_request, "p", "roster", "k1")
    assert (variant["variant_md5"], variant["variant_lastgen"]) == ("md5b", second)
    assert cm.get_list_variant(db_request, "p", "roster", "k2") is None


def test_a_change_to_the_list_makes_its_variants_stale(db_request):
    when = datetime.datetime(2026, 10, 17, 9, 0, 0)
    cm.record_list_variant(db_request, "p", "roster", "k1", "md5a", when)
    cm.record_list_variant(db_request, "p", "centre_lists", "k1", "md5c", when)
    assert cm.invalidate_list_copies(db_request, "p", "roster")[0]
    assert (
        cm.get_list_variant(db_request, "p", "roster", "k1")["variant_lastgen"] is None
    )
    assert (
        cm.get_list_variant(db_request, "p", "centre_lists", "k1")["variant_lastgen"]
        == when
    )


def test_forgetting_a_lists_variants_deletes_their_files(db_request, monkeypatch):
    deleted = []
    monkeypatch.setattr(
        cm,
        "delete_stream",
        lambda request, bucket, name: deleted.append((bucket, name)),
    )
    when = datetime.datetime(2026, 10, 17, 9, 0, 0)
    cm.record_list_variant(db_request, "p", "roster", "k1", "md5a", when)
    cm.record_list_variant(db_request, "p", "roster", "k2", "md5b", when)
    cm.record_list_variant(db_request, "p", "centre_lists", "k1", "md5c", when)
    assert cm.forget_list_variants(db_request, "p", "roster")
    assert sorted(deleted) == [
        ("p", "_fs_list_roster_k1.csv"),
        ("p", "_fs_list_roster_k2.csv"),
    ]
    assert cm.get_list_variant(db_request, "p", "roster", "k1") is None
    assert cm.get_list_variant(db_request, "p", "centre_lists", "k1") is not None


def test_in_mode_filters_an_assistant_receives_what_any_filter_matches():
    roster = {"source_table": "maintable", "list_filter_mode": "filters"}
    assert cm.list_variant_clause(roster, "FS_abc", "ana", []) == cm.NO_CASES
    assert cm.list_variant_clause(roster, "FS_abc", "ana", None) == cm.NO_CASES
    assert (
        cm.list_variant_clause(roster, "FS_abc", None, ["{t}`zone` = 2"]) == cm.NO_CASES
    )
    assert cm.list_variant_clause(
        roster, "FS_abc", "ana", ["{t}`zone` = 2", "{p}`risk` > 3"]
    ) == ("({t}`zone` = 2) OR ({p}`risk` > 3)")


def test_a_filter_of_a_property_joins_the_properties():
    sql, _ = cm.build_list_select(
        "FS_abc", "maintable", "hh_name", [], variant_sql="({p}`risk` > 3)"
    )
    assert "LEFT JOIN `FS_abc`.`maintable_properties` AS p" in sql
    assert "(p.`risk` > 3)" in sql


def test_filters_are_saved_given_and_resolved_through_groups(db_request):
    from formshare.models.formshare import Collingroup

    db_request.dbsession.add(
        Collingroup(project_id="p", group_id="g1", coll_uuid="ben-uuid", coll_id="ben")
    )
    db_request.dbsession.commit()
    saved, zone2 = cm.save_list_filter(
        db_request,
        "p",
        "roster",
        None,
        "Zone 2",
        '{"rules": []}',
        "{t}`zone` = 2",
        [("assistant", "ana-uuid"), ("group", "g1")],
    )
    assert saved
    saved, zone3 = cm.save_list_filter(
        db_request,
        "p",
        "roster",
        None,
        "Zone 3",
        None,
        "{t}`zone` = 3",
        [("assistant", "ben-uuid")],
    )
    assert saved
    # A name is a list's once
    assert cm.save_list_filter(
        db_request, "p", "roster", None, "Zone 2", None, "1 = 1", []
    ) == (False, 'The list already has a filter called "Zone 2"')
    filters = cm.get_list_filters(db_request, "p", "roster")
    assert [a_filter["filter_name"] for a_filter in filters] == ["Zone 2", "Zone 3"]
    assert sorted(
        (an["assignee_type"], an["assignee_id"]) for an in filters[0]["assignees"]
    ) == [("assistant", "ana-uuid"), ("group", "g1")]
    # Ben has Zone 3 himself and Zone 2 through his group; the order is the
    # filters' ids, so the same filters make the same clause
    expected = [
        sql for _, sql in sorted([(zone2, "{t}`zone` = 2"), (zone3, "{t}`zone` = 3")])
    ]
    assert cm.assistant_filter_sql(db_request, "p", "roster", "ben-uuid") == expected
    assert cm.assistant_filter_sql(db_request, "p", "roster", "ana-uuid") == [
        "{t}`zone` = 2"
    ]
    assert cm.assistant_filter_sql(db_request, "p", "roster", "carol-uuid") == []
    # Changed, it is given anew
    assert cm.save_list_filter(
        db_request,
        "p",
        "roster",
        zone2,
        "Zone 2 north",
        None,
        "{t}`zone` = 22",
        [("assistant", "carol-uuid")],
    ) == (True, zone2)
    assert cm.assistant_filter_sql(db_request, "p", "roster", "carol-uuid") == [
        "{t}`zone` = 22"
    ]
    assert cm.assistant_filter_sql(db_request, "p", "roster", "ana-uuid") == []
    assert cm.delete_list_filter(db_request, "p", "roster", zone3) == (True, "")
    assert cm.assistant_filter_sql(db_request, "p", "roster", "ben-uuid") == []
    assert cm.get_list_filter(db_request, "p", "roster", zone3) is None


def test_the_cases_nobody_receives():
    """The coverage warning (formshare.md 3.8): in mode filters the cases no
    filter matches, otherwise those whose registrar or assignee cannot
    download the list."""
    roster = {"source_table": "maintable", "list_filter_mode": "filters"}
    assert cm.unreceived_clause(roster, "FS_abc", [], []) == "1 = 1"
    assert (
        cm.unreceived_clause(roster, "FS_abc", [], ["{t}`zone` = 2", "1 = 1"])
        == "NOT COALESCE(({t}`zone` = 2) OR (1 = 1), 0)"
    )
    roster["list_filter_mode"] = "assigned_to"
    assert cm.unreceived_clause(roster, "FS_abc", [], None) == "1 = 1"
    assert cm.unreceived_clause(roster, "FS_abc", ["ben", "ana", "ana"], None) == (
        "({t}`_assigned_to` IS NULL OR HEX({t}`_assigned_to`) NOT IN "
        "('616E61','62656E'))"
    )
    roster.update(source_table="rpt_members", list_filter_mode="submitted_by")
    assert cm.unreceived_clause(roster, "FS_abc", ["ana"], None) == (
        "{t}`root_rowuuid` NOT IN (SELECT `rowuuid` FROM `FS_abc`.`maintable` "
        "WHERE HEX(`_submitted_by`) IN ('616E61'))"
    )
    roster["list_filter_mode"] = "all"
    assert cm.unreceived_clause(roster, "FS_abc", ["ana"], None) is None


# ---------------------------------------------------------------------------
# A resolved edit keeps the case's assignee (owner, 2026-10-18)
# ---------------------------------------------------------------------------


class _OneRow:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class _AuditSession:
    """Answers every statement with one row, and keeps them."""

    def __init__(self, row):
        self.row = row
        self.statements = []

    def execute(self, statement, params=None):
        self.statements.append((str(statement), params))
        return _OneRow(self.row)

    def commit(self):
        pass

    def rollback(self):
        pass


def test_a_deleted_row_is_read_from_the_audit():
    """createaudittriggers keeps a deleted row as (name)value pairs, the
    value cast as text in hexadecimal, nothing for NULL; the rowuuid is the
    entry's key, not one of them."""
    row = (
        "(surveyid)36346664,(_submitted_by)616E61,(_assigned_to)62656E,"
        "(_cellid),(nombre)4A6F73C3A9,(_lastupdate)323032362D31302D3138"
    )
    assert cm.audited_row_value(row, "_assigned_to") == "ben"
    assert cm.audited_row_value(row, "_submitted_by") == "ana"
    assert cm.audited_row_value(row, "nombre") == "José"
    assert cm.audited_row_value(row, "_cellid") is None
    assert cm.audited_row_value(row, "rowuuid") is None
    assert cm.audited_row_value("", "_assigned_to") is None
    assert cm.audited_row_value(None, "_assigned_to") is None
    # An odd number of digits, or bytes that are not UTF-8: nobody
    assert cm.audited_row_value("(_assigned_to)ABC", "_assigned_to") is None
    assert cm.audited_row_value("(_assigned_to)FF", "_assigned_to") is None


def test_a_resolved_edit_takes_the_assignee_the_case_had(monkeypatch):
    monkeypatch.setattr(cm, "repository_assigns_cases", lambda request, schema: True)
    session = _AuditSession(("(_submitted_by)616E61,(_assigned_to)62656E",))
    assert cm.assignee_before_deletion(_Req(session), "FS_abc", " r1 ") == "ben"
    statement, params = session.statements[0]
    assert "FROM `FS_abc`.`audit_log`" in statement
    assert "audit_action = 'DELETE' AND audit_table = 'maintable'" in statement
    assert "ORDER BY audit_date DESC LIMIT 1" in statement
    assert params == {"rowuuid": "r1"}
    # A case never deleted
    assert (
        cm.assignee_before_deletion(_Req(_AuditSession(None)), "FS_abc", "r1") is None
    )
    # An edit with no identity of its own, or a repository that assigns no
    # cases, asks nothing
    quiet = _AuditSession(("(_assigned_to)62656E",))
    assert cm.assignee_before_deletion(_Req(quiet), "FS_abc", "") is None
    assert cm.assignee_before_deletion(_Req(quiet), "FS_abc", None) is None
    monkeypatch.setattr(cm, "repository_assigns_cases", lambda request, schema: False)
    assert cm.assignee_before_deletion(_Req(quiet), "FS_abc", "r1") is None
    assert quiet.statements == []


def test_an_unassigned_case_goes_to_its_registrar_or_to_whoever_held_it(
    monkeypatch,
):
    monkeypatch.setattr(cm, "repository_assigns_cases", lambda request, schema: True)
    session = _AuditSession(None)
    assert cm.assign_case_to_registrar(_Req(session), "FS_abc", "r1", "ben")
    statement, params = session.statements[0]
    assert "SET `_assigned_to` = COALESCE(:assignee, `_submitted_by`)" in statement
    assert "`_assigned_to` IS NULL" in statement
    assert params == {"rowuuid": "r1", "assignee": "ben"}
    assert cm.assign_case_to_registrar(_Req(session), "FS_abc", "r2")
    assert session.statements[1][1] == {"rowuuid": "r2", "assignee": None}


def test_a_case_is_reassigned_by_a_person_and_audited_as_them():
    """Only the Case Explorer reassigns (owner, 2026-10-18): the submission's
    _assigned_to, under the person's name, and nothing when it is theirs."""
    from formshare.processes.audit_triggers import CLEAR_AUDIT, SET_AUDIT

    session = _AuditSession(None)
    assert cm.reassign_case(_Req(session), "FS_abc", "r1", "ben", "carlos")
    (who, set_user), (statement, params), (nobody, _) = session.statements
    # With no reason: one left on the connection is never recorded with it
    assert who == SET_AUDIT and set_user == {"user": "carlos", "reason": None}
    assert statement.startswith("UPDATE `FS_abc`.`maintable` SET `_assigned_to`")
    assert "NOT (`_assigned_to` <=> :assignee)" in statement
    assert params == {"assignee": "ben", "rowuuid": "r1"}
    # Cleared before the commit (test_32 has the order)
    assert nobody == CLEAR_AUDIT

    class _Refusing(_AuditSession):
        def execute(self, statement, params=None):
            if str(statement).startswith("UPDATE"):
                raise RuntimeError("refused")
            return super().execute(statement, params)

    assert not cm.reassign_case(_Req(_Refusing(None)), "FS_abc", "r1", "ben", "c")


# ---------------------------------------------------------------------------
# A CSV list by caselistgen, one regeneration at a time (2026-10-19)
# ---------------------------------------------------------------------------


def test_a_csv_list_is_written_by_caselistgen(tmp_path):
    """Stage 7: the list's SELECT, whole, written as CSV by RSTools'
    caselistgen, which writes what write_list_csv wrote
    (caselist_handshake.py), many times faster."""
    report = (
        "<caselistgen><format>csv</format><rows>2</rows>"
        "<milliseconds>1</milliseconds></caselistgen>"
    )
    settings = _fake_caselistgen(tmp_path, 0, report)
    out = str(tmp_path / "cases.csv")
    sql = "SELECT t.rowuuid AS name, t.`n` AS label FROM `FS_s`.`maintable` AS t"
    assert cm.write_list_csv_file(settings, sql, out) == (True, "")
    arguments = (tmp_path / "args.txt").read_text().splitlines()
    assert dict(zip(arguments[::2], arguments[1::2])) == {
        "-H": "mysqlserver",
        "-P": "3306",
        "-u": "fs",
        "-p": "secret",
        "-q": sql,
        "-f": "csv",
        "-o": out,
    }


def test_a_refused_csv_list_says_why(tmp_path):
    report = (
        '<caselistgen><format>csv</format><rows>0</rows><error code="2">'
        "the database could not be reached</error></caselistgen>"
    )
    settings = _fake_caselistgen(tmp_path, 2, report)
    assert cm.write_list_csv_file(settings, "SELECT 1", str(tmp_path / "a.csv")) == (
        False,
        "the database could not be reached: the database could not be reached",
    )


def _lock_client():
    import redis

    # A database of its own, as the export lock's test uses
    return redis.StrictRedis(host="localhost", port=6379, db=15)


def test_one_regeneration_of_a_list_at_a_time():
    from formshare.processes.list_lock import list_lock

    client = _lock_client()
    key = "pytest:" + uuid.uuid4().hex
    settings = {"lists.lock_wait": "0", "lists.lock_expire": "30"}
    with list_lock(settings, key, client) as held:
        assert held
        assert 0 < client.ttl("list-lock:" + key) <= 30
        with list_lock(settings, key, client) as other:
            assert not other
    assert client.get("list-lock:" + key) is None
    with list_lock(settings, key, client) as held:
        assert held


def test_a_request_that_waits_gets_the_lock_when_it_is_let_go():
    import threading
    import time

    from formshare.processes.list_lock import list_lock

    client = _lock_client()
    key = "pytest:" + uuid.uuid4().hex
    taken = threading.Event()

    def regenerate():
        with list_lock({}, key, _lock_client()):
            taken.set()
            time.sleep(0.4)

    other = threading.Thread(target=regenerate)
    other.start()
    taken.wait(5)
    started = time.monotonic()
    with list_lock({"lists.lock_wait": "5"}, key, client) as held:
        assert held
        assert time.monotonic() - started >= 0.2
    other.join()


def test_a_lock_another_request_took_over_is_not_let_go():
    """A request whose lock expired while it worked must not remove the one
    another request holds now."""
    from formshare.processes.list_lock import list_lock

    client = _lock_client()
    key = "pytest:" + uuid.uuid4().hex
    with list_lock({}, key, client) as held:
        assert held
        client.set("list-lock:" + key, "someone else", ex=30)
    assert client.get("list-lock:" + key) == b"someone else"
    client.delete("list-lock:" + key)


def test_without_redis_lists_regenerate_unlocked():
    import redis

    from formshare.processes.list_lock import list_lock

    nowhere = redis.StrictRedis(host="localhost", port=1, socket_connect_timeout=1)
    with list_lock({}, "pytest:nowhere", nowhere) as held:
        assert held


def test_the_lock_names_each_copy_of_a_list():
    from formshare.processes.list_lock import form_copy_key, variant_lock_key

    assert form_copy_key("p1", "f1", "cases.csv") == "p1:f1:cases.csv"
    assert variant_lock_key("p1", "cases", "abc") == "p1:cases:variant:abc"


def test_a_submissions_date_is_moved_onto_the_databases_clock():
    """A list's stamp is the database's clock and _submitted_date
    FormShare's (2026-10-19): production's MySQL ran in CEST and FormShare
    in UTC, and every regeneration hid the next two hours of submissions."""
    from formshare.processes.odk import api

    class _Clock:
        def __init__(self, ahead):
            self.ahead = ahead

        def execute(self, statement, params=None):
            assert str(statement) == "SELECT NOW(6)"
            return self

        def scalar(self):
            return datetime.datetime.now() + self.ahead

    class _Request:
        def __init__(self, ahead):
            self.dbsession = _Clock(ahead)

    two_hours = datetime.timedelta(hours=2, milliseconds=300)
    assert api.database_clock_offset(_Request(two_hours)) == datetime.timedelta(hours=2)
    behind = -datetime.timedelta(hours=5, minutes=30, milliseconds=400)
    assert api.database_clock_offset(_Request(behind)) == -datetime.timedelta(
        hours=5, minutes=30
    )
    assert api.database_clock_offset(
        _Request(datetime.timedelta(0))
    ) == datetime.timedelta(0)


# ---------------------------------------------------------------------------
# The classic (2021) case file: the list a project with case support serves
# its follow-ups, built from the creator's maintable by generate_lookup_file
# ---------------------------------------------------------------------------


def _classic_case_project(tmp_path, cases):
    """A session over SQLite holding a case project's lookup definition and,
    attached as its own database as a repository is in MySQL, the creator's
    maintable. SQLite reads a backtick-quoted name as MySQL does, so a SELECT
    MySQL would refuse fails here too."""
    import sqlalchemy as sa
    from sqlalchemy.orm import sessionmaker

    from formshare.models import CaseLookUp

    engine = sa.create_engine("sqlite:///{}".format(tmp_path / "formshare.db"))
    repository = str(tmp_path / "repository.db")

    @sa.event.listens_for(engine, "connect")
    def _attach(connection, _record):
        connection.execute("ATTACH DATABASE '{}' AS FS_case".format(repository))

    CaseLookUp.__table__.create(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE FS_case.maintable (surveyid TEXT, hid TEXT, fname TEXT, "
            "canton TEXT, distrito INTEGER, _active INTEGER, _submitted_date TEXT)"
        )
        for case in cases:
            connection.exec_driver_sql(
                "INSERT INTO FS_case.maintable VALUES (?, ?, ?, ?, ?, ?, ?)", case
            )
    session = sessionmaker(bind=engine)()
    # What the case lookup page stores: the creator's key served as the
    # name, its label, and two more columns, one under another name
    for field_name, field_as, editable in [
        ("canton", "canton", 1),
        ("distrito", "distrito_id", 1),
        ("fname", "label", 0),
        ("hid", "name", 0),
    ]:
        session.add(
            CaseLookUp(
                project_id="p1",
                field_name=field_name,
                field_as=field_as,
                field_editable=editable,
            )
        )
    session.commit()

    class _Request:
        dbsession = session

    return _Request()


def _classic_case_file(tmp_path, cases, only_inactive=False):
    from formshare.processes.db.form import generate_lookup_file

    request = _classic_case_project(tmp_path, cases)
    out = tmp_path / "cases.csv"
    assert generate_lookup_file(request, "p1", "FS_case", str(out), only_inactive)
    with open(out, newline="") as f:
        return list(csv.reader(f))


_CASES = [
    ("s1", "001", "Carlos", "4_7", 40701, 1, "2026-01-01 10:00:00"),
    ("s2", "002", "Ana", "4_8", 40702, 0, "2026-01-02 10:00:00"),
    ("s3", "003", None, "4_9", 40703, 1, "2026-01-03 10:00:00"),
    ("s4", "004", "Luis", "4_7", 40701, 1, "2026-01-04 10:00:00"),
]


def test_the_classic_case_file_serves_the_active_cases(tmp_path):
    """From 9de2fb9d (2026-09-12) to 2026-11-10 each expression of this SELECT
    was quoted whole, `hid as name`. MySQL refused it (1054) as soon as the
    creator had a case, so the list stayed as it was before: new cases never
    reached the devices, and closed ones stayed on them."""
    assert _classic_case_file(tmp_path, _CASES) == [
        ["list_name", "name", "label", "canton", "distrito_id"],
        ["list_caseselector", "001", "Carlos", "4_7", "40701"],
        ["list_caseselector", "004", "Luis", "4_7", "40701"],
    ]


def test_an_activation_form_is_served_the_inactive_cases(tmp_path):
    assert _classic_case_file(tmp_path, _CASES, only_inactive=True) == [
        ["list_name", "name", "label", "canton", "distrito_id"],
        ["list_caseselector", "002", "Ana", "4_8", "40702"],
    ]


def test_a_creator_without_cases_gets_the_placeholder_row(tmp_path):
    assert _classic_case_file(tmp_path, []) == [
        ["list_name", "name", "label", "canton", "distrito_id"],
        ["list_caseselector", "empty", "empty", "empty", "empty"],
    ]
