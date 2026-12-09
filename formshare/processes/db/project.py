import datetime
import logging
from formshare.processes.db.encryption import (
    grants_before_deletion,
    record_deleted_grants,
)
from formshare.processes.logging.loggerclass import SecretLogger
import uuid
from sqlalchemy import or_
import dateutil.parser
from formshare.models import (
    Project,
    Userproject,
    map_to_schema,
    map_from_schema,
    Odkform,
    ProjectFile,
    CaseLookUp,
    User,
)
from formshare.processes.db.form import get_by_details, get_form_data
from formshare.processes.db.user import get_user_name
from formshare.processes.db.case_management import (
    project_is_longitudinal,
    project_has_lists,
)
from formshare.processes.elasticsearch.repository_index import (
    get_dataset_stats_for_project,
)
from sqlalchemy.exc import IntegrityError

__all__ = [
    "get_project_id_from_name",
    "get_user_projects",
    "get_user_archived_projects",
    "get_active_project",
    "add_project",
    "modify_project",
    "delete_project",
    "is_collaborator",
    "add_file_to_project",
    "get_project_files",
    "remove_file_from_project",
    "get_project_code_from_id",
    "get_project_details",
    "get_extended_project_details",
    "set_project_as_active",
    "get_project_owner",
    "get_project_access_type",
    "api_get_project_access_type",
    "get_active_project_access_type",
    "get_owned_project",
    "get_number_of_case_creators",
    "get_number_of_case_creators_with_repository",
    "get_case_form",
    "get_case_forms",
    "get_case_creator_forms",
    "get_case_schema",
    "project_has_case_lookup_table",
    "invalid_aliases",
    "project_has_crowdsourcing",
    "form_has_crowdsourcing",
    "form_requires_login",
    "get_forms_number",
    "get_project_tenant",
    "get_project_query_users",
    "is_project_archived",
]

logging.setLoggerClass(SecretLogger)
log = logging.getLogger("formshare")

invalid_aliases = [
    "ACCESSIBLE",
    "ACCOUNT",
    "ACTION",
    "ACTIVE",
    "ADD",
    "ADMIN",
    "AFTER",
    "AGAINST",
    "AGGREGATE",
    "ALGORITHM",
    "ALL",
    "ALTER",
    "ALWAYS",
    "ANALYSE",
    "ANALYZE",
    "AND",
    "ANY",
    "AS",
    "ASC",
    "ASCII",
    "ASENSITIVE",
    "AT",
    "AUTOEXTEND_SIZE",
    "AUTO_INCREMENT",
    "AVG",
    "AVG_ROW_LENGTH",
    "BACKUP",
    "BEFORE",
    "BEGIN",
    "BETWEEN",
    "BIGINT",
    "BINARY",
    "BINLOG",
    "BIT",
    "BLOB",
    "BLOCK",
    "BOOL",
    "BOOLEAN",
    "BOTH",
    "BTREE",
    "BUCKETS",
    "BY",
    "BYTE",
    "CACHE",
    "CALL",
    "CASCADE",
    "CASCADED",
    "CASE",
    "CATALOG_NAME",
    "CHAIN",
    "CHANGE",
    "CHANGED",
    "CHANNEL",
    "CHAR",
    "CHARACTER",
    "CHARSET",
    "CHECK",
    "CHECKSUM",
    "CIPHER",
    "CLASS_ORIGIN",
    "CLIENT",
    "CLONE",
    "CLOSE",
    "COALESCE",
    "CODE",
    "COLLATE",
    "COLLATION",
    "COLUMN",
    "COLUMNS",
    "COLUMN_FORMAT",
    "COLUMN_NAME",
    "COMMENT",
    "COMMIT",
    "COMMITTED",
    "COMPACT",
    "COMPLETION",
    "COMPONENT",
    "COMPRESSED",
    "COMPRESSION",
    "CONCURRENT",
    "CONDITION",
    "CONNECTION",
    "CONSISTENT",
    "CONSTRAINT",
    "CONSTRAINT_CATALOG",
    "CONSTRAINT_NAME",
    "CONSTRAINT_SCHEMA",
    "CONTAINS",
    "CONTEXT",
    "CONTINUE",
    "CONVERT",
    "CPU",
    "CREATE",
    "CROSS",
    "CUBE",
    "CUME_DIST",
    "CURRENT",
    "CURRENT_DATE",
    "CURRENT_TIME",
    "CURRENT_TIMESTAMP",
    "CURRENT_USER",
    "CURSOR",
    "CURSOR_NAME",
    "DATA",
    "DATABASE",
    "DATABASES",
    "DATAFILE",
    "DATE",
    "DATETIME",
    "DAY",
    "DAY_HOUR",
    "DAY_MICROSECOND",
    "DAY_MINUTE",
    "DAY_SECOND",
    "DEALLOCATE",
    "DEC",
    "DECIMAL",
    "DECLARE",
    "DEFAULT",
    "DEFAULT_AUTH",
    "DEFINER",
    "DEFINITION",
    "DELAYED",
    "DELAY_KEY_WRITE",
    "DELETE",
    "DENSE_RANK",
    "DESC",
    "DESCRIBE",
    "DESCRIPTION",
    "DES_KEY_FILE",
    "DETERMINISTIC",
    "DIAGNOSTICS",
    "DIRECTORY",
    "DISABLE",
    "DISCARD",
    "DISK",
    "DISTINCT",
    "DISTINCTROW",
    "DIV",
    "DO",
    "DOUBLE",
    "DROP",
    "DUAL",
    "DUMPFILE",
    "DUPLICATE",
    "DYNAMIC",
    "EACH",
    "ELSE",
    "ELSEIF",
    "EMPTY",
    "ENABLE",
    "ENCLOSED",
    "ENCRYPTION",
    "END",
    "ENDS",
    "ENFORCED",
    "ENGINE",
    "ENGINES",
    "ENUM",
    "ERROR",
    "ERRORS",
    "ESCAPE",
    "ESCAPED",
    "EVENT",
    "EVENTS",
    "EVERY",
    "EXCEPT",
    "EXCHANGE",
    "EXCLUDE",
    "EXECUTE",
    "EXISTS",
    "EXIT",
    "EXPANSION",
    "EXPIRE",
    "EXPLAIN",
    "EXPORT",
    "EXTENDED",
    "EXTENT_SIZE",
    "FALSE",
    "FAST",
    "FAULTS",
    "FETCH",
    "FIELDS",
    "FILE",
    "FILE_BLOCK_SIZE",
    "FILTER",
    "FIRST",
    "FIRST_VALUE",
    "FIXED",
    "FLOAT",
    "FLOAT4",
    "FLOAT8",
    "FLUSH",
    "FOLLOWING",
    "FOLLOWS",
    "FOR",
    "FORCE",
    "FOREIGN",
    "FORMAT",
    "FOUND",
    "FROM",
    "FULL",
    "FULLTEXT",
    "FUNCTION",
    "GENERAL",
    "GENERATED",
    "GEOMCOLLECTION",
    "GEOMETRY",
    "GEOMETRYCOLLECTION",
    "GET",
    "GET_FORMAT",
    "GET_MASTER_PUBLIC_KEY",
    "GLOBAL",
    "GRANT",
    "GRANTS",
    "GROUP",
    "GROUPING",
    "GROUPS",
    "GROUP_REPLICATION",
    "HANDLER",
    "HASH",
    "HAVING",
    "HELP",
    "HIGH_PRIORITY",
    "HISTOGRAM",
    "HISTORY",
    "HOST",
    "HOSTS",
    "HOUR",
    "HOUR_MICROSECOND",
    "HOUR_MINUTE",
    "HOUR_SECOND",
    "IDENTIFIED",
    "IF",
    "IGNORE",
    "IGNORE_SERVER_IDS",
    "IMPORT",
    "IN",
    "INACTIVE",
    "INDEX",
    "INDEXES",
    "INFILE",
    "INITIAL_SIZE",
    "INNER",
    "INOUT",
    "INSENSITIVE",
    "INSERT",
    "INSERT_METHOD",
    "INSTALL",
    "INSTANCE",
    "INT",
    "INT1",
    "INT2",
    "INT3",
    "INT4",
    "INT8",
    "INTEGER",
    "INTERVAL",
    "INTO",
    "INVISIBLE",
    "INVOKER",
    "IO",
    "IO_AFTER_GTIDS",
    "IO_BEFORE_GTIDS",
    "IO_THREAD",
    "IPC",
    "IS",
    "ISOLATION",
    "ISSUER",
    "ITERATE",
    "JOIN",
    "JSON",
    "JSON_TABLE",
    "KEY",
    "KEYS",
    "KEY_BLOCK_SIZE",
    "KILL",
    "LAG",
    "LAG ",
    "LANGUAGE",
    "LAST",
    "LAST_VALUE",
    "LATERAL",
    "LEAD",
    "LEADING",
    "LEAVE",
    "LEAVES",
    "LEFT",
    "LESS",
    "LEVEL",
    "LIKE",
    "LIMIT",
    "LINEAR",
    "LINES",
    "LINESTRING",
    "LIST",
    "LOAD",
    "LOCAL",
    "LOCALTIME",
    "LOCALTIMESTAMP",
    "LOCK",
    "LOCKED",
    "LOCKS",
    "LOGFILE",
    "LOGS",
    "LONG",
    "LONGBLOB ",
    "LONGTEXT",
    "LOOP",
    "LOW_PRIORITY",
    "MASTER",
    "MASTER_AUTO_POSITION",
    "MASTER_BIND",
    "MASTER_CONNECT_RETRY",
    "MASTER_DELAY",
    "MASTER_HEARTBEAT_PERIOD",
    "MASTER_HOST",
    "MASTER_LOG_FILE",
    "MASTER_LOG_POS",
    "MASTER_PASSWORD",
    "MASTER_PORT",
    "MASTER_PUBLIC_KEY_PATH",
    "MASTER_RETRY_COUNT",
    "MASTER_SERVER_ID",
    "MASTER_SSL",
    "MASTER_SSL_CA",
    "MASTER_SSL_CAPATH",
    "MASTER_SSL_CERT",
    "MASTER_SSL_CIPHER",
    "MASTER_SSL_CRL",
    "MASTER_SSL_CRLPATH",
    "MASTER_SSL_KEY",
    "MASTER_SSL_VERIFY_SERVER_CERT",
    "MASTER_TLS_VERSION",
    "MASTER_USER",
    "MATCH",
    "MAXVALUE",
    "MAX_CONNECTIONS_PER_HOUR",
    "MAX_QUERIES_PER_HOUR",
    "MAX_ROWS",
    "MAX_SIZE",
    "MAX_UPDATES_PER_HOUR",
    "MAX_USER_CONNECTIONS",
    "MEDIUM",
    "MEDIUMBLOB",
    "MEDIUMINT",
    "MEDIUMTEXT",
    "MEMORY",
    "MERGE",
    "MESSAGE_TEXT",
    "MICROSECOND",
    "MIDDLEINT",
    "MIGRATE",
    "MINUTE",
    "MINUTE_MICROSECOND",
    "MINUTE_SECOND",
    "MIN_ROWS",
    "MOD",
    "MODE",
    "MODIFIES",
    "MODIFY",
    "MONTH",
    "MULTILINESTRING",
    "MULTIPOINT",
    "MULTIPOLYGON",
    "MUTEX",
    "MYSQL_ERRNO",
    "NAME",
    "NAMES",
    "NATIONAL",
    "NATURAL",
    "NCHAR",
    "NDB",
    "NDBCLUSTER",
    "NESTED",
    "NETWORK_NAMESPACE",
    "NEVER",
    "NEW",
    "NEXT",
    "NO",
    "NODEGROUP",
    "NONE",
    "NOT",
    "NOWAIT",
    "NO_WAIT",
    "NO_WRITE_TO_BINLOG",
    "NTH_VALUE",
    "NTILE",
    "NULL",
    "NULLS",
    "NUMBER",
    "NUMERIC",
    "NVARCHAR",
    "OF",
    "OFFSET",
    "OJ",
    "OLD",
    "ON",
    "ONE",
    "ONLY",
    "OPEN",
    "OPTIMIZE",
    "OPTIMIZER_COSTS",
    "OPTION",
    "OPTIONAL",
    "OPTIONALLY",
    "OPTIONS",
    "OR",
    "ORDER",
    "ORDINALITY",
    "ORGANIZATION",
    "OTHERS",
    "OUT",
    "OUTER",
    "OUTFILE",
    "OVER",
    "OWNER",
    "PACK_KEYS",
    "PAGE",
    "PARSER",
    "PARSE_GCOL_EXPR",
    "PARTIAL",
    "PARTITION",
    "PARTITIONING",
    "PARTITIONS",
    "PASSWORD",
    "PATH",
    "PERCENT_RANK",
    "PERSIST",
    "PERSIST_ONLY",
    "PHASE",
    "PLUGIN",
    "PLUGINS",
    "PLUGIN_DIR",
    "POINT",
    "POLYGON",
    "PORT",
    "PRECEDES",
    "PRECEDING",
    "PRECISION",
    "PREPARE",
    "PRESERVE",
    "PREV",
    "PRIMARY",
    "PRIVILEGES",
    "PROCEDURE",
    "PROCESS",
    "PROCESSLIST",
    "PROFILE",
    "PROFILES",
    "PROXY",
    "PURGE",
    "QUARTER",
    "QUERY",
    "QUICK",
    "RANGE",
    "RANK",
    "READ",
    "READS",
    "READ_ONLY",
    "READ_WRITE",
    "REAL",
    "REBUILD",
    "RECOVER",
    "RECURSIVE",
    "REDOFILE",
    "REDO_BUFFER_SIZE",
    "REDUNDANT",
    "REFERENCE",
    "REFERENCES",
    "REGEXP",
    "RELAY",
    "RELAYLOG",
    "RELAY_LOG_FILE",
    "RELAY_LOG_POS",
    "RELAY_THREAD",
    "RELEASE",
    "RELOAD",
    "REMOTE",
    "REMOVE",
    "RENAME",
    "REORGANIZE",
    "REPAIR",
    "REPEAT",
    "REPEATABLE",
    "REPLACE",
    "REPLICATE_DO_DB",
    "REPLICATE_DO_TABLE",
    "REPLICATE_IGNORE_DB",
    "REPLICATE_IGNORE_TABLE",
    "REPLICATE_REWRITE_DB",
    "REPLICATE_WILD_DO_TABLE",
    "REPLICATE_WILD_IGNORE_TABLE",
    "REPLICATION",
    "REQUIRE",
    "RESET",
    "RESIGNAL",
    "RESOURCE",
    "RESPECT",
    "RESTART",
    "RESTORE",
    "RESTRICT",
    "RESUME",
    "RETAIN",
    "RETURN",
    "RETURNED_SQLSTATE",
    "RETURNS",
    "REUSE",
    "REVERSE",
    "REVOKE",
    "RIGHT",
    "RLIKE",
    "ROLE",
    "ROLLBACK",
    "ROLLUP",
    "ROTATE",
    "ROUTINE",
    "ROW",
    "ROWS",
    "ROW_COUNT",
    "ROW_FORMAT",
    "ROW_NUMBER",
    "RTREE",
    "SAVEPOINT",
    "SCHEDULE",
    "SCHEMA",
    "SCHEMAS",
    "SCHEMA_NAME",
    "SECOND",
    "SECONDARY",
    "SECONDARY_ENGINE",
    "SECONDARY_LOAD",
    "SECONDARY_UNLOAD",
    "SECOND_MICROSECOND",
    "SECURITY",
    "SELECT",
    "SENSITIVE",
    "SEPARATOR",
    "SERIAL",
    "SERIALIZABLE",
    "SERVER",
    "SESSION",
    "SET",
    "SHARE",
    "SHOW",
    "SHUTDOWN",
    "SIGNAL",
    "SIGNED",
    "SIMPLE",
    "SKIP",
    "SLAVE",
    "SLOW",
    "SMALLINT",
    "SNAPSHOT",
    "SOCKET",
    "SOME",
    "SONAME",
    "SOUNDS",
    "SOURCE",
    "SPATIAL",
    "SPECIFIC",
    "SQL",
    "SQLEXCEPTION",
    "SQLSTATE",
    "SQLWARNING",
    "SQL_AFTER_GTIDS",
    "SQL_AFTER_MTS_GAPS",
    "SQL_BEFORE_GTIDS",
    "SQL_BIG_RESULT",
    "SQL_BUFFER_RESULT",
    "SQL_CACHE",
    "SQL_CALC_FOUND_ROWS",
    "SQL_NO_CACHE",
    "SQL_SMALL_RESULT",
    "SQL_THREAD",
    "SQL_TSI_DAY",
    "SQL_TSI_HOUR",
    "SQL_TSI_MINUTE",
    "SQL_TSI_MONTH",
    "SQL_TSI_QUARTER",
    "SQL_TSI_SECOND",
    "SQL_TSI_WEEK",
    "SQL_TSI_YEAR",
    "SRID",
    "SSL",
    "STACKED",
    "START",
    "STARTING",
    "STARTS",
    "STATS_AUTO_RECALC",
    "STATS_PERSISTENT",
    "STATS_SAMPLE_PAGES",
    "STATUS",
    "STOP",
    "STORAGE",
    "STORED",
    "STRAIGHT_JOIN",
    "STRING",
    "SUBCLASS_ORIGIN",
    "SUBJECT",
    "SUBPARTITION",
    "SUBPARTITIONS",
    "SUPER",
    "SUSPEND",
    "SWAPS",
    "SWITCHES",
    "SYSTEM",
    "TABLE",
    "TABLES",
    "TABLESPACE",
    "TABLE_CHECKSUM",
    "TABLE_NAME",
    "TEMPORARY",
    "TEMPTABLE",
    "TERMINATED",
    "TEXT",
    "THAN",
    "THEN",
    "THREAD_PRIORITY",
    "TIES",
    "TIME",
    "TIMESTAMP",
    "TIMESTAMPADD",
    "TIMESTAMPDIFF",
    "TINYBLOB",
    "TINYINT",
    "TINYTEXT",
    "TO",
    "TRAILING",
    "TRANSACTION",
    "TRIGGER",
    "TRIGGERS",
    "TRUE",
    "TRUNCATE",
    "TYPE",
    "TYPES",
    "UNBOUNDED",
    "UNCOMMITTED",
    "UNDEFINED",
    "UNDO",
    "UNDOFILE",
    "UNDO_BUFFER_SIZE",
    "UNICODE",
    "UNINSTALL",
    "UNION",
    "UNIQUE",
    "UNKNOWN",
    "UNLOCK",
    "UNSIGNED",
    "UNTIL",
    "UPDATE",
    "UPGRADE",
    "USAGE",
    "USE",
    "USER",
    "USER_RESOURCES",
    "USE_FRM",
    "USING",
    "UTC_DATE",
    "UTC_TIME",
    "UTC_TIMESTAMP",
    "VALIDATION",
    "VALUE",
    "VALUES",
    "VARBINARY",
    "VARCHAR",
    "VARCHARACTER",
    "VARIABLES",
    "VARYING",
    "VCPU",
    "VIEW",
    "VIRTUAL",
    "VISIBLE",
    "WAIT",
    "WARNINGS",
    "WEEK",
    "WEIGHT_STRING",
    "WHEN",
    "WHERE",
    "WHILE",
    "WINDOW",
    "WITH",
    "WITHOUT",
    "WORK",
    "WRAPPER",
    "WRITE",
    "X509",
    "XA",
    "XID",
    "XML",
    "XOR",
    "YEAR",
    "YEAR_MONTH",
    "ZEROFILL",
    "AVG",
    "BIT_AND",
    "BIT_OR",
    "BIT_XOR",
    "COUNT",
    "COUNT(DISTINCT)",
    "GROUP_CONCAT",
    "JSON_ARRAYAGG",
    "JSON_OBJECTAGG",
    "MAX",
    "MIN",
    "STD",
    "STDDEV",
    "STDDEV_POP",
    "STDDEV_SAMP",
    "SUM",
    "VAR_POP",
    "VAR_SAMP",
    "VARIANCE",
]


def project_has_case_lookup_table(request, project):
    """
    Gets whether a project has a case lookup table
    :param request: Pyramid request object
    :param project: Project ID
    :return: True or False
    """
    res = (
        request.dbsession.query(CaseLookUp.field_name)
        .filter(CaseLookUp.project_id == project)
        .count()
    )
    if res == 0:
        return False
    else:
        return True


def project_has_crowdsourcing(request, project_id):
    res = (
        request.dbsession.query(Project.project_formlist_auth)
        .filter(Project.project_id == project_id)
        .first()
    )
    if res is not None:
        if res[0] == 0:
            return True
        else:
            return False
    return False


def _crowdsourcing_and_login(request, project_id, form_id):
    """(project uses crowdsourcing, form requires login), or None when the
    project has no such form."""
    res = (
        request.dbsession.query(
            Project.project_formlist_auth, Odkform.form_requireslogin
        )
        .filter(Project.project_id == project_id)
        .filter(Odkform.project_id == Project.project_id)
        .filter(Odkform.form_id == form_id)
        .first()
    )
    if res is None:
        return None
    return res[0] == 0, res[1] == 1


def form_requires_login(request, project_id, form_id):
    """Whether a crowdsourcing project's form takes submissions only from its
    assistants who can submit, signed in as in a project without
    crowdsourcing (form_requireslogin, owner 2026-12-08). False in any other
    project, where every form requires it anyway, and for a form the project
    does not have."""
    found = _crowdsourcing_and_login(request, project_id, form_id)
    return found is not None and found[0] and found[1]


def form_has_crowdsourcing(request, project_id, form_id):
    """Whether anyone sends a form without signing in: its project uses
    crowdsourcing and the form does not require a login. What decides a
    submission's assistant, form by form, where project_has_crowdsourcing
    decided it for the whole project: such a submission is "public"'s, with
    no assistant recorded."""
    found = _crowdsourcing_and_login(request, project_id, form_id)
    return found is not None and found[0] and not found[1]


def get_project_id_from_name(request, user, project_code, filter_archived=True):
    if filter_archived:
        res = (
            request.dbsession.query(Project)
            .filter(Project.project_id == Userproject.project_id)
            .filter(Userproject.user_id == user)
            .filter(Project.project_code == project_code)
            .filter(Userproject.access_type == 1)
            .filter(Project.project_archived == 0)
            .filter(Project.project_archiving == 0)
            .filter(Project.project_restoring == 0)
            .first()
        )
    else:
        res = (
            request.dbsession.query(Project)
            .filter(Project.project_id == Userproject.project_id)
            .filter(Userproject.user_id == user)
            .filter(Project.project_code == project_code)
            .filter(Userproject.access_type == 1)
            .first()
        )

    if res is not None:
        return res.project_id
    return None


def get_project_tenant(request, project_id):
    res = (
        request.dbsession.query(Project)
        .filter(Project.project_id == project_id)
        .first()
    )
    if res is not None:
        return res.project_tenant
    return None


# Not called by FormShare or by any plugin. Kept for the plugins that may.
def api_get_project_access_type(request, user, project_id):  # pragma: no cover
    res = (
        request.dbsession.query(Userproject.access_type)
        .filter(Userproject.user_id == user)
        .filter(Userproject.project_id == project_id)
        .filter(Userproject.project_id == Project.project_id)
        .filter(Project.project_archived == 0)
        .filter(Project.project_archiving == 0)
        .filter(Project.project_restoring == 0)
        .first()
    )
    if res is not None:
        return res.access_type
    else:
        return None


def get_project_code_from_id(request, user, project_id):
    res = (
        request.dbsession.query(Project)
        .filter(Project.project_id == Userproject.project_id)
        .filter(Userproject.user_id == user)
        .filter(Project.project_id == project_id)
        .filter(Userproject.access_type == 1)
        .filter(Project.project_archived == 0)
        .filter(Project.project_archiving == 0)
        .filter(Project.project_restoring == 0)
        .first()
    )
    if res is not None:
        return res.project_code
    return None


def get_forms_number(request, project, with_repository=False):
    if with_repository:
        total = (
            request.dbsession.query(Odkform)
            .filter(Odkform.project_id == project)
            .filter(Odkform.form_schema != None)
            .count()
        )
        return total
    else:
        total = (
            request.dbsession.query(Odkform)
            .filter(Odkform.project_id == project)
            .count()
        )
        return total


def get_number_of_case_creators(request, project):
    total = (
        request.dbsession.query(Odkform)
        .filter(Odkform.project_id == project)
        .filter(Odkform.form_casetype == 1)
        .count()
    )
    return total


def get_number_of_case_creators_with_repository(request, project):
    total = (
        request.dbsession.query(Odkform)
        .filter(Odkform.project_id == project)
        .filter(Odkform.form_casetype == 1)
        .filter(Odkform.form_schema.isnot(None))
        .count()
    )
    return total


def get_case_forms(request, project):
    """
    This will return the follow-up forms of a case. If a follow-up form is merged then it will
    take the latest form.
    :param request: Pyramid request object
    :param project: FormShare project
    :return: A form ID or None
    """
    result = []
    res = (
        request.dbsession.query(
            Odkform.form_id,
            Odkform.form_name,
            Odkform.form_hexcolor,
            Odkform.form_schema,
            Odkform.form_casedatetime,
            Odkform.form_casetype,
            Odkform.form_pkey,
            Odkform.form_caseselector,
        )
        .filter(Odkform.project_id == project)
        .filter(Odkform.form_casetype > 0)
        .filter(Odkform.form_schema.isnot(None))
        .order_by(Odkform.form_cdate.asc())
        .all()
    )
    for a_table in res:
        found = False
        for a_followup in result:
            if a_followup["form_schema"] == a_table["form_schema"]:
                a_followup["form_id"] = a_table["form_id"]
                a_followup["form_name"] = a_table["form_name"]
                found = True
        if not found:
            new_table = {
                "form_id": a_table.form_id,
                "form_name": a_table.form_name,
                "form_hexcolor": a_table.form_hexcolor,
                "form_schema": a_table.form_schema,
                "form_pkey": a_table.form_pkey,
                "form_casetype": a_table.form_casetype,
                "form_caseselector": a_table.form_caseselector,
            }
            if a_table.form_casedatetime is not None:
                new_table["form_casedatetime"] = a_table.form_casedatetime
            else:
                new_table["form_casedatetime"] = "_submitted_date"
            result.append(new_table)
    return result


def get_case_form(request, project):
    """
    This will return the case form of a project. If the form is merged then it will return any
    because the dictionary and database are the same across merged forms.
    :param request: Pyramid request object
    :param project: FormShare project
    :return: A form ID or None
    """
    res = (
        request.dbsession.query(Odkform.form_id)
        .filter(Odkform.project_id == project)
        .filter(Odkform.form_casetype == 1)
        .filter(Odkform.form_schema.isnot(None))
        .first()
    )
    if res is not None:
        return res.form_id
    else:
        return None


def get_case_creator_forms(request, project):
    """
    This will return the case form of a project. If the form is merged then it will return any
    because the dictionary and database are the same across merged forms.
    :param request: Pyramid request object
    :param project: FormShare project
    :return: A form ID or None
    """
    res = (
        request.dbsession.query(Odkform.form_id)
        .filter(Odkform.project_id == project)
        .filter(Odkform.form_casetype == 1)
        .filter(Odkform.form_schema.isnot(None))
        .all()
    )
    if res is not None:
        result = []
        for a_form in res:
            result.append(a_form.form_id)
        return result
    else:
        return []


def get_case_schema(request, project):
    res = (
        request.dbsession.query(Odkform.form_schema)
        .filter(Odkform.project_id == project)
        .filter(Odkform.form_casetype == 1)
        .filter(Odkform.form_schema.isnot(None))
        .first()
    )
    if res is not None:
        return res[0]
    else:
        return None


def get_project_owner(request, project, filter_archived=True):
    if filter_archived:
        res = (
            request.dbsession.query(Userproject.user_id)
            .filter(Userproject.project_id == project)
            .filter(Userproject.project_id == Project.project_id)
            .filter(Project.project_archived == 0)
            .filter(Project.project_archiving == 0)
            .filter(Project.project_restoring == 0)
            .filter(Userproject.access_type == 1)
            .first()
        )
    else:
        res = (
            request.dbsession.query(Userproject.user_id)
            .filter(Userproject.project_id == project)
            .filter(Userproject.access_type == 1)
            .first()
        )
    if res is not None:
        return res.user_id
    else:
        return None


# Not called by FormShare or by any plugin. Kept for the plugins that may.
def get_project_query_users(request, project_id):  # pragma: no cover
    res = (
        request.dbsession.query(
            Odkform.form_schema,
            Odkform.form_id,
            User.user_query_user,
        )
        .distinct(Odkform.form_schema)
        .filter(Odkform.project_id == Userproject.project_id)
        .filter(Userproject.user_id == User.user_id)
        .filter(Userproject.project_id == Project.project_id)
        .filter(Userproject.project_accepted == 1)
        .filter(Project.project_archived == 0)
        .filter(Project.project_archiving == 0)
        .filter(Project.project_restoring == 0)
        .filter(Odkform.project_id == project_id)
        .filter(Odkform.form_schema.isnot(None))
        .filter(User.user_query_user.isnot(None))
        .all()
    )
    if res is not None:
        query_users = []
        for a_query_user in res:
            query_users.append(
                {
                    "form_id": a_query_user.form_id,
                    "form_schema": a_query_user.form_schema,
                    "user_query_user": a_query_user.user_query_user,
                }
            )
        if query_users:
            return query_users
    return None


def is_project_archived(request, project_id):
    res = (
        request.dbsession.query(Project.project_id)
        .filter(Project.project_id == project_id)
        .filter(Project.project_archived == 1)
        .count()
    )
    if res == 0:
        return False
    return True


def is_collaborator(request, user, project, accepted_status=1):
    res = (
        request.dbsession.query(Userproject.user_id)
        .filter(Userproject.project_id == project)
        .filter(Userproject.user_id == user)
        .filter(Userproject.project_id == Project.project_id)
        .filter(Project.project_archived == 0)
        .filter(Project.project_archiving == 0)
        .filter(Project.project_restoring == 0)
        .filter(Userproject.project_accepted == accepted_status)
        .first()
    )
    if res is not None:
        return True
    else:
        return False


def get_owned_project(request, user):
    res = (
        request.dbsession.query(Project)
        .filter(Project.project_id == Userproject.project_id)
        .filter(Userproject.project_id == Project.project_id)
        .filter(Userproject.user_id == user)
        .filter(Userproject.access_type == 1)
        .filter(Project.project_archived == 0)
        .filter(Project.project_archiving == 0)
        .filter(Project.project_restoring == 0)
        .all()
    )
    return map_from_schema(res)


def get_user_projects(request, user, logged_user):
    if user == logged_user:
        # The logged account is the user account = Seeing my projects
        res = (
            request.dbsession.query(Project, Userproject)
            .filter(Project.project_id == Userproject.project_id)
            .filter(Userproject.user_id == user)
            .filter(Userproject.project_accepted == 1)
            .filter(Project.project_archived == 0)
            .filter(Project.project_archiving == 0)
            .filter(Project.project_restoring == 0)
            .order_by(Userproject.project_active.desc())
            .order_by(Project.project_cdate.desc())
            .all()
        )
        projects = map_from_schema(res)
    else:  # pragma: no cover
        # Every caller passes the logged user as the user, so this branch,
        # for seeing someone else's projects, is not reached today
        projects = []
        # The logged account is different as the user account =  Seeing someone else projects

        # Get all the projects of that user
        all_user_projects = (
            request.dbsession.query(Project)
            .filter(Project.project_id == Userproject.project_id)
            .filter(Userproject.user_id == user)
            .filter(Project.project_archived == 0)
            .filter(Project.project_archiving == 0)
            .filter(Project.project_restoring == 0)
            .filter(Userproject.project_accepted == 1)
            .all()
        )
        all_user_projects = map_from_schema(all_user_projects)
        for project in all_user_projects:
            # Check each project to see if the logged user collaborate with it
            res = (
                request.dbsession.query(Project, Userproject)
                .filter(Project.project_id == Userproject.project_id)
                .filter(Userproject.user_id == logged_user)
                .filter(Userproject.project_id == project["project_id"])
                .filter(Project.project_archived == 0)
                .filter(Project.project_archiving == 0)
                .filter(Project.project_restoring == 0)
                .filter(Userproject.project_accepted == 1)
                .first()
            )
            collaborative_project = map_from_schema(res)
            if collaborative_project:
                collaborative_project["collaborate"] = True
                collaborative_project["user_id"] = user
                projects.append(collaborative_project)

    for project in projects:
        submissions, last, by, form = get_dataset_stats_for_project(
            request.registry.settings, project["project_id"]
        )
        if last is not None:
            project["last_submission"] = dateutil.parser.parse(last)
        else:
            project["last_submission"] = None
        project["total_submissions"] = submissions
        project["last_submission_by"] = by
        project["last_submission_by_details"] = get_by_details(
            request, user, project["project_id"], by
        )
        project["last_submission_form"] = form
        project["last_submission_form_details"] = get_form_data(
            request, project["project_id"], form
        )
        project["total_forms"] = get_forms_number(request, project["project_id"])
        project["owner"] = get_project_owner(request, project["project_id"])
        project["total_case_creators"] = get_number_of_case_creators(
            request, project["project_id"]
        )
        project["total_case_creators_with_repository"] = (
            get_number_of_case_creators_with_repository(request, project["project_id"])
        )
        project["is_longitudinal"] = project_is_longitudinal(
            request, project["project_id"]
        )
        project["case_form"] = get_case_form(request, project["project_id"])
        project["case_schema"] = get_case_schema(request, project["project_id"])
        project["has_case_lookup_table"] = project_has_case_lookup_table(
            request, project["project_id"]
        )
        if project["project_archived"] == 1:
            project["project_archived_by"] = get_user_name(
                request, project["project_archived_by"]
            )
        else:
            if project["project_unarchived_by"] is not None:
                project["project_unarchived_by"] = get_user_name(
                    request, project["project_unarchived_by"]
                )

    projects = sorted(projects, key=lambda prj: project["project_cdate"], reverse=True)
    return projects


def get_user_archived_projects(request, user, logged_user):
    if user == logged_user:
        # The logged account is the user account = Seeing my projects
        res = (
            request.dbsession.query(Project, Userproject)
            .filter(Project.project_id == Userproject.project_id)
            .filter(Userproject.user_id == user)
            .filter(Userproject.project_accepted == 1)
            .filter(
                or_(
                    Project.project_archived == 1,
                    Project.project_archiving == 1,
                    Project.project_restoring == 1,
                )
            )
            .order_by(Userproject.project_active.desc())
            .order_by(Project.project_cdate.desc())
            .all()
        )
        projects = map_from_schema(res)
    else:  # pragma: no cover
        # As in get_user_projects: no caller asks for someone else's projects
        projects = []
        # The logged account is different as the user account =  Seeing someone else projects

        # Get all the projects of that user
        all_user_projects = (
            request.dbsession.query(Project)
            .filter(Project.project_id == Userproject.project_id)
            .filter(Userproject.user_id == user)
            .filter(
                or_(
                    Project.project_archived == 1,
                    Project.project_archiving == 1,
                    Project.project_restoring == 1,
                )
            )
            .filter(Userproject.project_accepted == 1)
            .all()
        )
        all_user_projects = map_from_schema(all_user_projects)
        for project in all_user_projects:
            # Check each project to see if the logged user collaborate with it
            res = (
                request.dbsession.query(Project, Userproject)
                .filter(Project.project_id == Userproject.project_id)
                .filter(Userproject.user_id == logged_user)
                .filter(Userproject.project_id == project["project_id"])
                .filter(
                    or_(
                        Project.project_archived == 1,
                        Project.project_archiving == 1,
                        Project.project_restoring == 1,
                    )
                )
                .filter(Userproject.project_accepted == 1)
                .first()
            )
            collaborative_project = map_from_schema(res)
            if collaborative_project:
                collaborative_project["collaborate"] = True
                collaborative_project["user_id"] = user
                projects.append(collaborative_project)

    for project in projects:
        submissions, last, by, form = get_dataset_stats_for_project(
            request.registry.settings, project["project_id"]
        )
        if last is not None:
            project["last_submission"] = dateutil.parser.parse(last)
        else:
            project["last_submission"] = None
        project["total_submissions"] = submissions
        project["last_submission_by"] = by
        project["last_submission_by_details"] = get_by_details(
            request, user, project["project_id"], by
        )
        project["last_submission_form"] = form
        project["last_submission_form_details"] = get_form_data(
            request, project["project_id"], form
        )
        project["total_forms"] = get_forms_number(request, project["project_id"])
        project["total_case_creators"] = get_number_of_case_creators(
            request, project["project_id"]
        )
        project["total_case_creators_with_repository"] = (
            get_number_of_case_creators_with_repository(request, project["project_id"])
        )
        project["case_form"] = get_case_form(request, project["project_id"])
        project["case_schema"] = get_case_schema(request, project["project_id"])
        project["has_case_lookup_table"] = project_has_case_lookup_table(
            request, project["project_id"]
        )

        project["project_archived_by"] = get_user_name(
            request, project["project_archived_by"]
        )
        project["owner"] = get_project_owner(request, project["project_id"], False)

    projects = sorted(projects, key=lambda prj: project["project_cdate"], reverse=True)
    return projects


def get_active_project(request, user):
    res = (
        request.dbsession.query(Project, Userproject)
        .filter(Project.project_id == Userproject.project_id)
        .filter(Userproject.user_id == user)
        .filter(Userproject.project_active == 1)
        .filter(Userproject.project_accepted == 1)
        .filter(Project.project_archived == 0)
        .filter(Project.project_archiving == 0)
        .filter(Project.project_restoring == 0)
        .first()
    )
    mapped_data = map_from_schema(res)
    if mapped_data:
        if mapped_data["access_type"] == 1:
            mapped_data["owner"] = user
            return mapped_data
        else:
            res = (
                request.dbsession.query(Userproject.user_id)
                .filter(Userproject.project_id == mapped_data["project_id"])
                .filter(Userproject.project_id == Project.project_id)
                .filter(Project.project_archived == 0)
                .filter(Project.project_archiving == 0)
                .filter(Project.project_restoring == 0)
                .filter(Userproject.access_type == 1)
                .first()
            )
            if res is not None:
                mapped_data["owner"] = res.user_id
                return mapped_data
            else:
                log.error(
                    "Project {} does not have an owner".format(
                        mapped_data["project_id"]
                    )
                )
                return {}
    else:
        res = (
            request.dbsession.query(Project, Userproject)
            .filter(Project.project_id == Userproject.project_id)
            .filter(Userproject.user_id == user)
            .filter(Userproject.project_accepted == 1)
            .filter(Project.project_archived == 0)
            .filter(Project.project_archiving == 0)
            .filter(Project.project_restoring == 0)
            .first()
        )
        if res is not None:
            mapped_data = map_from_schema(res)
            if mapped_data["access_type"] == 1:
                try:
                    request.dbsession.query(Userproject).filter(
                        Userproject.project_id == mapped_data["project_id"]
                    ).filter(Userproject.user_id == user).update({"project_active": 1})
                    request.dbsession.commit()
                except Exception as e:
                    log.error(
                        "Unable to activate project {} for user {}. Error: {}".format(
                            mapped_data["project_id"], user, str(e)
                        )
                    )
                    request.dbsession.rollback()

                mapped_data["owner"] = user
                return mapped_data
            else:
                res = (
                    request.dbsession.query(Userproject.user_id)
                    .filter(Userproject.project_id == mapped_data["project_id"])
                    .filter(Userproject.project_id == Project.project_id)
                    .filter(Userproject.access_type == 1)
                    .filter(Project.project_archived == 0)
                    .filter(Project.project_archiving == 0)
                    .filter(Project.project_restoring == 0)
                    .first()
                )
                if res is not None:
                    try:
                        request.dbsession.query(Userproject).filter(
                            Userproject.project_id == mapped_data["project_id"]
                        ).filter(Userproject.user_id == user).update(
                            {"project_active": 1}
                        )
                        request.dbsession.commit()
                    except Exception as e:
                        log.error(
                            "Unable to activate project {} for user {}. Error: {}".format(
                                mapped_data["project_id"], user, str(e)
                            )
                        )
                    mapped_data["owner"] = res.user_id
                    return mapped_data
                else:
                    return {}
        else:
            return {}


def add_project(request, user, project_data):
    _ = request.translate
    res = (
        request.dbsession.query(Project)
        .filter(Project.project_id == Userproject.project_id)
        .filter(Userproject.user_id == user)
        .filter(Userproject.access_type == 1)
        .filter(Project.project_code == project_data["project_code"])
        .first()
    )
    if res is None:
        if "project_id" not in project_data.keys():
            project_data["project_id"] = str(uuid.uuid4())
        project_data["project_cdate"] = datetime.datetime.now()

        mapped_data = map_to_schema(Project, project_data)
        new_project = Project(**mapped_data)
        try:
            request.dbsession.add(new_project)

            request.dbsession.query(Userproject).filter(
                Userproject.user_id == user
            ).update({"project_active": 0})

            new_access = Userproject(
                user_id=user,
                project_id=project_data["project_id"],
                access_type=1,
                access_date=project_data["project_cdate"],
                project_active=1,
                project_accepted=1,
                project_accepted_date=project_data["project_cdate"],
            )
            request.dbsession.add(new_access)
            request.dbsession.commit()
            return True, project_data["project_id"]
        except IntegrityError:
            request.dbsession.rollback()
            log.error("Duplicated project {}".format(mapped_data["project_id"]))
            return False, _("The project already exist or the access to it exist")
        except Exception as e:
            request.dbsession.rollback()
            log.error(
                "Error {} while inserting project {}".format(
                    str(e), mapped_data["project_id"]
                )
            )
            return False, str(e)
    else:
        return (
            False,
            _("A project with name '{}' already exists in your account").format(
                project_data["project_code"]
            ),
        )


def modify_project(request, project, project_data):
    if project_data.get("project_code", None) is not None:
        project_data.pop("project_code")
    mapped_data = map_to_schema(Project, project_data)
    try:
        request.dbsession.query(Project).filter(Project.project_id == project).update(
            mapped_data
        )
        request.dbsession.commit()
    except Exception as e:
        request.dbsession.rollback()
        log.error("Error {} while updating project {}".format(str(e), project))
        return False, str(e)
    return True, ""


def set_project_logo_md5(request, project, logo_md5):
    """Records which logo the project has, by its MD5 (None: it has none).
    processes/project_logo.py stores the image itself."""
    try:
        request.dbsession.query(Project).filter(Project.project_id == project).update(
            {"project_logo_md5": logo_md5}
        )
        request.dbsession.commit()
    except Exception as e:
        request.dbsession.rollback()
        log.error(
            "Error {} while recording the logo of project {}".format(str(e), project)
        )
        return False
    return True


def get_project_logo_md5(request, project):
    """The MD5 of the project's logo, or None when it has none."""
    return (
        request.dbsession.query(Project.project_logo_md5)
        .filter(Project.project_id == project)
        .scalar()
    )


def delete_project(request, user, project):
    _ = request.translate
    # The project's keys and every grant to them go with it (ON DELETE
    # CASCADE): the record says so once it has gone.
    held = grants_before_deletion(request, project_id=project)
    try:
        request.dbsession.query(Project).filter(Project.project_id == project).delete()
        res = (
            request.dbsession.query(Userproject)
            .filter(Userproject.user_id == user)
            .filter(Userproject.project_active == 1)
            .filter(Userproject.project_id == Project.project_id)
            .filter(Project.project_archived == 0)
            .filter(Project.project_archiving == 0)
            .filter(Project.project_restoring == 0)
            .first()
        )
        if res is None:
            res = (
                request.dbsession.query(Userproject)
                .filter(Userproject.user_id == user)
                .filter(Userproject.project_id == Project.project_id)
                .filter(Project.project_archived == 0)
                .filter(Project.project_archiving == 0)
                .filter(Project.project_restoring == 0)
                .order_by(Userproject.access_date.desc())
                .first()
            )
            if res is not None:
                new_active_project = res.project_id
                request.dbsession.query(Userproject).filter(
                    Userproject.user_id == user
                ).filter(Userproject.project_id == new_active_project).update(
                    {"project_active": 1}
                )
        request.dbsession.commit()
        record_deleted_grants(request, held, "project deleted")
        return True, ""
    except IntegrityError as e:
        request.dbsession.rollback()
        log.error("Error {} while deleting project {}".format(str(e), project))
        return (
            False,
            _("If this project has forms, first you need to delete such forms"),
        )
    except Exception as e:
        request.dbsession.rollback()
        log.error("Error {} while deleting project {}".format(str(e), project))
        return False, str(e)


def set_project_as_active(request, user, project):
    try:
        request.dbsession.query(Userproject).filter(Userproject.user_id == user).update(
            {"project_active": 0}
        )
        request.dbsession.query(Userproject).filter(Userproject.user_id == user).filter(
            Userproject.project_id == project
        ).update({"project_active": 1})
        request.dbsession.commit()
    except Exception as e:
        request.dbsession.rollback()
        log.error("Error {} while setting project {} as active".format(str(e), project))
        return False, str(e)
    return True, ""


def add_file_to_project(request, project, file_name, overwrite=False):
    _ = request.translate
    res = (
        request.dbsession.query(ProjectFile)
        .filter(ProjectFile.project_id == project)
        .filter(ProjectFile.file_name == file_name)
        .first()
    )
    if res is None:
        new_file_id = str(uuid.uuid4())
        new_file = ProjectFile(
            file_id=new_file_id,
            project_id=project,
            file_name=file_name,
            file_udate=datetime.datetime.now(),
        )
        try:
            request.dbsession.add(new_file)
            request.dbsession.commit()
        except Exception as e:
            request.dbsession.rollback()
            log.error(
                "Error {} while adding file {} in project {}".format(
                    str(e), file_name, project
                )
            )
            return False, str(e)
        return True, new_file_id
    else:
        if not overwrite:
            return False, _("The file {} already exist").format(file_name)
        else:
            return True, res.file_id


def get_project_files(request, project):
    res = (
        request.dbsession.query(ProjectFile)
        .filter(ProjectFile.project_id == project)
        .all()
    )
    return map_from_schema(res)


def remove_file_from_project(request, project, file_name):
    try:
        request.dbsession.query(ProjectFile).filter(
            ProjectFile.project_id == project
        ).filter(ProjectFile.file_name == file_name).delete()
        request.dbsession.commit()
        return True, ""
    except Exception as e:
        request.dbsession.rollback()
        log.error(
            "Error {} while removing file {} in project {}".format(
                str(e), file_name, project
            )
        )
        return False, str(e)


def get_project_details(request, project, filter_archived=True):
    res = request.dbsession.query(Project).filter(Project.project_id == project).first()
    if res is not None:
        mapped_data = map_from_schema(res)
        if filter_archived:
            res = (
                request.dbsession.query(Userproject.user_id)
                .filter(Userproject.project_id == project)
                .filter(Userproject.access_type == 1)
                .filter(Userproject.project_id == Project.project_id)
                .filter(Project.project_archived == 0)
                .filter(Project.project_archiving == 0)
                .filter(Project.project_restoring == 0)
                .first()
            )
        else:
            res = (
                request.dbsession.query(Userproject.user_id)
                .filter(Userproject.project_id == project)
                .filter(Userproject.access_type == 1)
                .first()
            )
        if res is not None:
            mapped_data["owner"] = res.user_id
        else:
            log.error("Cannot find owner for project {}".format(project))
            return {}
        return mapped_data
    else:
        return None


def get_extended_project_details(request, user, project_id):
    res = (
        request.dbsession.query(Project)
        .filter(Project.project_id == project_id)
        .first()
    )
    project = map_from_schema(res)

    submissions, last, by, form = get_dataset_stats_for_project(
        request.registry.settings, project["project_id"]
    )
    if last is not None:
        project["last_submission"] = dateutil.parser.parse(last)
    else:
        project["last_submission"] = None
    project["total_submissions"] = submissions
    project["last_submission_by"] = by
    project["last_submission_by_details"] = get_by_details(
        request, user, project["project_id"], by
    )
    project["last_submission_form"] = form
    project["last_submission_form_details"] = get_form_data(
        request, project["project_id"], form
    )
    project["total_forms"] = get_forms_number(request, project["project_id"])
    project["total_forms_with_repository"] = get_forms_number(
        request, project["project_id"], True
    )
    project["has_lists"] = project_has_lists(request, project["project_id"])
    project["owner"] = get_project_owner(request, project["project_id"])
    project["total_case_creators"] = get_number_of_case_creators(
        request, project["project_id"]
    )
    project["total_case_creators_with_repository"] = (
        get_number_of_case_creators_with_repository(request, project["project_id"])
    )
    project["case_form"] = get_case_form(request, project["project_id"])
    project["case_schema"] = get_case_schema(request, project["project_id"])
    project["has_case_lookup_table"] = project_has_case_lookup_table(
        request, project["project_id"]
    )

    return project


def get_project_access_type(
    request, project_id, user_id, logged_user, filter_archived=True
):
    if user_id == logged_user:
        return 1
    else:
        if filter_archived:
            res = (
                request.dbsession.query(Userproject.access_type)
                .filter(Userproject.project_id == project_id)
                .filter(Userproject.project_id == Project.project_id)
                .filter(Userproject.user_id == logged_user)
                .filter(Userproject.project_accepted == 1)
                .filter(Project.project_archived == 0)
                .filter(Project.project_archiving == 0)
                .filter(Project.project_restoring == 0)
                .first()
            )
        else:
            res = (
                request.dbsession.query(Userproject.access_type)
                .filter(Userproject.project_id == project_id)
                .filter(Userproject.user_id == logged_user)
                .filter(Userproject.project_accepted == 1)
                .first()
            )
        if res is None:
            return 5  # Five is not access at all
        return res.access_type


def get_active_project_access_type(request, project_id, logged_user):
    res = (
        request.dbsession.query(Userproject.access_type)
        .filter(Userproject.project_id == project_id)
        .filter(Userproject.project_id == Project.project_id)
        .filter(Userproject.user_id == logged_user)
        .filter(Userproject.project_accepted == 1)
        .filter(Project.project_archived == 0)
        .filter(Project.project_archiving == 0)
        .filter(Project.project_restoring == 0)
        .first()
    )
    if res is None:
        return 5  # Five is not access at all
    return res.access_type
