import datetime
import glob
import io
import json
import logging
from formshare.processes.logging.loggerclass import SecretLogger
import mimetypes
import os
import re
import shutil
from contextlib import contextmanager
import traceback
import uuid
import zipfile
from hashlib import md5
from subprocess import Popen, PIPE
from uuid import uuid4
from urllib.parse import quote
import pandas as pd
from sqlalchemy import text
import formshare.plugins as plugins
from bs4 import BeautifulSoup
from formshare.processes.color_hash import ColorHash
from formshare.processes.option_values import (
    invalid_option_values_heading,
    describe_invalid_option_values,
)
from formshare.processes.actions.server import main_rowuuid_of, run_after_load
from formshare.processes.db.encryption import (
    KEY_NEEDED,
    describe_invalid_encrypted_fields,
    get_active_project_key,
    invalid_encrypted_fields_heading,
    manifest_marks,
    no_key_message,
    seal_json_text,
    seal_xml,
    submission_digest,
    survey_marks,
)
from formshare.processes.odk_audit import (
    AUDIT_FILE,
    AUDIT_TABLE,
    AuditFormatError,
    audit_file_of,
    audit_table_taken,
    load_audit,
    seal_audit,
)
from formshare.processes.logging.loggerclass import masked_command
from formshare.processes.db.actions import (
    actions_json,
    get_action_mode,
    get_action_module,
)
from formshare.processes.odk.geojson import (
    check_geojson,
    update_lookup_from_geo_json,
)
from formshare.processes.db import (
    get_project_published_lists,
    get_published_list_by_filename,
    get_list_source_schema,
    generate_published_list_file,
    list_variant_clause,
    variant_key,
    variant_file_name,
    manifest_assigns_cases,
    assign_case_to_registrar,
    assignee_before_deletion,
    list_variant_state,
    media_file_state,
    is_form_blocked,
    assistant_filter_sql,
    get_list_variant,
    record_list_variant,
    list_is_stale,
    update_media_lastgen,
    get_case_link_consumer,
    inherit_consumers,
    inherit_properties,
    get_form_properties,
    properties_xml,
    lists_xml,
    get_list_columns,
    get_form_consumers,
    build_list_select,
    GEOMETRY_ALIAS,
    geometry_columns,
    get_table_columns,
    get_consumer_sources,
    apply_link_attributes,
    sync_form_consumers,
    assistant_has_form,
    get_assistant_forms,
    get_project_id_from_name,
    add_new_form,
    form_exists,
    form_version_exists,
    get_form_directory,
    update_form_directory,
    get_form_xml_file,
    get_form_survey_file,
    update_form,
    get_form_data,
    get_form_schema,
    get_submission_data,
    add_submission,
    add_json_log,
    update_json_status,
    add_json_history,
    form_file_exists,
    get_form_files,
    get_project_code_from_id,
    get_form_geopoints,
    get_form_geoshapes,
    get_media_files,
    add_file_to_form,
    add_submission_same_as,
    get_case_lookup_file,
    get_case_schema,
    get_last_clean_date_from_schema,
    get_last_submission_date_from_schema,
    get_last_clean_date_from_log_history,
    generate_lookup_file,
    get_case_form,
    get_field_details,
    get_assistant_password,
    get_assistant_login,
    project_has_crowdsourcing,
    form_has_crowdsourcing,
    get_all_project_forms,
    is_file_a_lookup,
    get_name_and_label_from_file,
    get_form_xml_insert_file,
    update_lookup_from_csv,
    update_media_lastgen,
    update_submission_size,
)
from formshare.processes.elasticsearch.record_index import (
    add_record,
)
from formshare.processes.geometry import add_location, geoshape_variables_of
from formshare.processes.elasticsearch.repository_index import (
    add_dataset,
    get_dataset_stats_for_form,
)
from formshare.processes.email.send_email import send_error_to_technical_team
from formshare.processes.odk.processes import (
    update_form_repository_info,
    get_form_case_params,
)
from formshare.processes.project_logo import logo_manifest_entries
from formshare.processes.list_lock import (
    form_copy_key,
    list_lock,
    variant_lock_key,
)
from formshare.processes.storage import (
    get_stream,
    response_stream,
    store_file,
    delete_stream,
)
from formshare.products.fs1import.fs1import import formshare_one_import_json
from formshare.products.repository import create_database_repository
from formshare.products.xmlimport.xmlimport import xml_import
from lxml import etree
from formshare.middleware.httpexceptions import HTTPNotFound
from formshare.middleware.response import FileResponse
from formshare.middleware.response import Response
from pyxform import xls2xform
from pyxform.errors import PyXFormError
from pyxform.xls2json import parse_file_to_json

logging.setLoggerClass(SecretLogger)
log = logging.getLogger("formshare")

__all__ = [
    "generate_form_list",
    "generate_manifest",
    "get_form_list",
    "get_manifest",
    "get_xml_form",
    "get_media_file",
    "get_submission_file",
    "move_media_files",
    "convert_xml_to_json",
    "store_submission",
    "store_json_submission",
    "get_html_from_diff",
    "generate_diff",
    "store_new_version",
    "restore_from_revision",
    "push_revision",
    "upload_odk_form",
    "retrieve_form_file",
    "get_odk_path",
    "store_file_in_directory",
    "update_odk_form",
    "import_external_data",
    "store_json_file",
    "check_jxform_file",
    "describe_ambiguous_selects",
    "ambiguous_selects_heading",
    "get_missing_support_files",
    "create_repository",
    "merge_versions",
    "get_fields_from_table_in_file",
]

_GPS_types = [
    "add location prompt",
    "geopoint",
    "start-geopoint",
    "gps",
    "location",
    "q geopoint",
    "q location",
]


def report_critical_error(
    request, user, project, form, error_code, message
):  # pragma: no cover
    send_error_to_technical_team(
        request,
        "Error while creating the repository for form {} in "
        "project {}. \nURL:{} \nAccount: {}\nError: {}\nMessage: {}\n".format(
            form, project, request.url, user, error_code, message
        ),
    )


def get_fields_from_table_in_file(create_file, table_name):
    tree = etree.parse(create_file)
    root = tree.getroot()
    table = root.find(".//table[@name='" + table_name + "']")
    result = []
    if table is not None:
        for field in table.getchildren():
            if field.tag == "field":
                desc = field.get("desc")
                if desc == "" or desc == "Without label":
                    desc = field.get("name") + " - Without description"
                data = {
                    "name": field.get("name"),
                    "desc": desc,
                    "type": field.get("type"),
                    "xmlcode": field.get("xmlcode"),
                    "size": field.get("size"),
                    "odktype": field.get("odktype"),
                    "selecttype": field.get("selecttype", "0"),
                    "externalfilename": field.get("externalfilename", ""),
                    "decsize": field.get("decsize"),
                    "sensitive": field.get("sensitive"),
                    "protection": field.get("protection", "None"),
                    "key": field.get("key", "false"),
                    "rlookup": field.get("rlookup", "false"),
                    "rtable": field.get("rtable", "None"),
                    "rfield": field.get("rfield", "None"),
                    "encrypted": field.get("fs_encrypted") == "true",
                }
                result.append(data)
            else:
                break
    return result


def encrypted_case_variable(create_file, variables, translate):
    """Why a case form cannot have its case variables marked fs_encrypted,
    or None when none is (formshare.md 6.7). Case management reads them --
    the key and the label identify a case on the device, the date orders its
    visits, the selector finds it -- and an envelope does none of that. Asked
    before their types, which a mark turns into text: the type checks would
    otherwise refuse a marked date with a message about its type."""
    _ = translate
    marked = {
        a_field["name"]
        for a_field in get_fields_from_table_in_file(create_file, "maintable")
        if a_field["encrypted"]
    }
    for name in variables:
        if name and name in marked:
            return _(
                'The variable "{}" is encrypted (fs_encrypted), but case '
                "management reads it to identify, label, date or find cases. "
                "Remove fs_encrypted from it."
            ).format(name)
    return None


def get_odk_path(request):
    repository_path = request.registry.settings["repository.path"]
    if not os.path.exists(repository_path):
        os.makedirs(repository_path)
    return os.path.join(repository_path, *["odk"])


def store_file_in_directory(request, project, form, file_name, directory):
    if form_file_exists(request, project, form, file_name):
        bucket_id = project + form
        bucket_id = md5(bucket_id.encode("utf-8")).hexdigest()
        stream = get_stream(request, bucket_id, file_name)
        if stream is not None:
            target_file = os.path.join(directory, *[file_name])
            file = open(target_file, "wb")
            file.write(stream.read())
            file.close()


def retrieve_form_file_stream(request, project, form, file_name):
    bucket_id = project + form
    bucket_id = md5(bucket_id.encode("utf-8")).hexdigest()
    stream = get_stream(request, bucket_id, file_name)
    return stream


def retrieve_form_file(request, project, form, file_name):
    """
    Gets a resource file for ODK collect from the file storage or the a generated case lookup file
    :param request: Pyramid request object
    :param project: Project ID
    :param form: Form ID
    :param file_name: File name
    :return: A response Object for the file
    """
    if form_file_exists(request, project, form, file_name):
        stream = retrieve_form_file_stream(request, project, form, file_name)
        if stream is not None:
            response = Response()
            return response_stream(stream, file_name, response)
        else:
            raise HTTPNotFound
    else:
        raise HTTPNotFound


def get_missing_support_files(request, project, form, required_files, form_files):
    missing_files = []
    current_form_files = []
    for form_file in form_files:
        stream = retrieve_form_file_stream(
            request, project, form, form_file["file_name"]
        )
        if stream is not None:
            try:
                zip_file = zipfile.ZipFile(io.BytesIO(stream.read()))
                if form_file not in zip_file.namelist():
                    current_form_files.append(form_file["file_name"])
            except Exception as e:
                log.info(str(e))
                if form_file not in required_files:
                    current_form_files.append(form_file["file_name"])
    for required_file in required_files:
        if required_file not in current_form_files:
            missing_files.append(required_file)

    return missing_files


def get_geopoint_variables_from_json(json_dict, parent_array, variables):
    if json_dict["type"] == "survey" or json_dict["type"] == "group":
        if json_dict["type"] == "group":
            parent_array.append(json_dict["name"])
        for child in json_dict["children"]:
            get_geopoint_variables_from_json(child, parent_array, variables)
        if json_dict["type"] == "group":
            parent_array.pop()
    else:
        if json_dict["type"] in _GPS_types:
            form_geo_point = "/".join(parent_array) + "/" + json_dict["name"]
            if form_geo_point[0] == "/":
                form_geo_point = form_geo_point[1:]
            variables.append(form_geo_point)


def extract_sealed(archive, target_dir, marks, public_key):
    """Unpacks an import's zip with every JSON and XML submission sealed as
    it is read, so that no answer the form encrypts is written in clear. A
    member that would land outside the directory is left out."""
    root = os.path.realpath(target_dir)
    for member in archive.infolist():
        if member.is_dir():
            continue
        target = os.path.realpath(os.path.join(root, member.filename))
        if not target.startswith(root + os.sep):
            continue
        data = archive.read(member)
        name = member.filename.lower()
        if name.endswith(".json"):
            data, sealed = seal_json_text(data, marks, public_key)
        elif name.endswith(".xml"):
            data, sealed = seal_xml(data, marks, public_key)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as a_file:
            a_file.write(data)


def import_external_data(
    request,
    user,
    project,
    form,
    odk_dir,
    form_directory,
    schema,
    assistant_uuid,
    import_type,
    ignore_xform,
    form_post_data,
):
    input_file_name = request.POST["file"].filename
    if os.path.isabs(input_file_name):
        input_file_name = os.path.basename(input_file_name)
    slash_index = input_file_name.find("\\")
    if slash_index >= 0:
        input_file_name = input_file_name[slash_index + 1 :]
    input_file_name = input_file_name.lower()

    uid = str(uuid.uuid4())
    paths = ["tmp", uid]
    temp_dir = os.path.join(odk_dir, *paths)
    os.makedirs(temp_dir)

    input_file = request.POST["file"].file

    paths = ["tmp", uid, input_file_name]
    file_name = os.path.join(odk_dir, *paths)

    marks = manifest_marks(odk_dir, form_directory)
    if marks:
        # The form encrypts answers: the files are sealed as they are read,
        # and nothing of them is written in clear -- not the upload, not what
        # it unpacks to (field encryption, formshare.md 5.5).
        public_key = get_active_project_key(request, project)
        if public_key is None:
            input_file.close()
            shutil.rmtree(temp_dir, ignore_errors=True)
            return False, no_key_message(request.translate), None
        input_file.seek(0)
        data = input_file.read()
        input_file.close()
        if input_file_name[-3:] == "zip":
            try:
                archive = zipfile.ZipFile(io.BytesIO(data))
            except zipfile.BadZipFile:
                return False, "Invalid Zip file", None
            with archive:
                extract_sealed(archive, temp_dir, marks, public_key)
        elif import_type == 2:
            return False, "The import file must be Zip", None
        else:
            data, sealed = seal_json_text(data, marks, public_key)
            with open(file_name, "wb") as permanent_file:
                permanent_file.write(data)
    else:
        input_file.seek(0)
        with open(file_name, "wb") as permanent_file:
            shutil.copyfileobj(input_file, permanent_file)

        input_file.close()
        if input_file_name[-3:] == "zip":
            if zipfile.is_zipfile(file_name):
                with zipfile.ZipFile(file_name, "r") as zip_ref:
                    zip_ref.extractall(temp_dir)
            else:
                return False, "Invalid Zip file", None
        else:
            if import_type == 2:
                return False, "The import file must be Zip", None

    project_code = get_project_code_from_id(request, user, project)
    geopoint_variables = get_form_geopoints(request, project, form)

    if import_type == 1:
        # Call the background Celery task
        formshare_one_import_json(
            request,
            user,
            project,
            form,
            odk_dir,
            form_directory,
            schema,
            assistant_uuid,
            temp_dir,
            project_code,
            geopoint_variables,
            ignore_xform,
        )
        next_page = request.route_url(
            "form_details",
            userid=user,
            projcode=project_code,
            formid=form,
            _query={"tab": "task", "product": "fs1import"},
            _anchor="products_and_tasks",
        )
    if import_type == 2:
        assistant_password = get_assistant_password(request, assistant_uuid)
        assistant_login = get_assistant_login(request, assistant_uuid)
        xml_import(
            request,
            user,
            project,
            project_code,
            form,
            assistant_login,
            assistant_password,
            temp_dir,
        )
        next_page = request.route_url(
            "form_details",
            userid=user,
            projcode=project_code,
            formid=form,
            _query={"tab": "task", "product": "xmlimport"},
            _anchor="products_and_tasks",
        )

    if import_type > 2:
        # We call connected plugins to see if there is other ways to import
        next_page = None
        for a_plugin in plugins.PluginImplementations(plugins.IImportExternalData):
            next_page = a_plugin.import_external_data(
                request,
                user,
                project,
                form,
                odk_dir,
                form_directory,
                schema,
                assistant_uuid,
                temp_dir,
                project_code,
                geopoint_variables,
                import_type,
                form_post_data,
                ignore_xform,
            )
            break

    return True, "", next_page


def remove_column_from_array(column, array):
    idx = -1
    pos = 0
    for clm in array:
        if column.upper() == clm.upper():
            idx = pos
        pos = pos + 1
    if idx >= 0:
        array.pop(idx)


def describe_ambiguous_selects(root, translate):
    """
    Say what JXFormToMySQL refused about a select, in the terms it refused it.

    Exit code 9 covers two reports. The older one, <XMLDuplicatedSelects>, is a
    list whose options repeat in a form that did not declare
    allow_choice_duplicates, and "duplicated" is the right word for it. The
    newer one, <XMLAmbiguousSelects>, is a repeat the schema cannot resolve,
    and there "duplicated" is the wrong diagnosis: since schema 3.0 a repeated
    option code is legal where a choice_filter tells the repeats apart. What is
    wrong is named by the reason, and one of the four carries no repeated
    option at all.

    :param root: The parsed output of the tool
    :param translate: The request's translator
    :return: One message per question, empty if the report has neither shape
    """
    _ = translate
    messages = []
    for an_item in root.findall(".//ambiguousItem"):
        variable_name = an_item.get("variableName")
        options = ", ".join(
            a_value.get("duplicatedValue")
            for a_value in an_item.findall(".//duplicatedItem")
        )
        reason = an_item.get("reason")
        if reason == "nocolumn":
            messages.append(
                _(
                    'The choice_filter of "{}" names the column "{}", which the list it reads does not have'
                ).format(variable_name, an_item.get("missingColumn"))
            )
        elif reason == "nofilter":
            messages.append(
                _(
                    'The options {} of "{}" repeat, and it has no choice_filter to tell them apart'
                ).format(options, variable_name)
            )
        elif reason == "weakfilter":
            messages.append(
                _(
                    'The options {} of "{}" repeat, and its choice_filter does not tell them apart'
                ).format(options, variable_name)
            )
        elif reason == "multiselect":
            messages.append(
                _(
                    '"{}" is a multiple select over a list whose options {} repeat. A multiple select stores only the code, so the repeats cannot be resolved'
                ).format(variable_name, options)
            )
        else:
            messages.append(
                _('The options {} of "{}" cannot be told apart').format(
                    options, variable_name
                )
            )
    if messages:
        return messages
    # The older report: a flat list of values, with no question to attach them
    # to beyond the one each names.
    for a_value in root.findall(".//duplicatedItem"):
        messages.append(
            _("Option {} in variable {}").format(
                a_value.get("duplicatedValue"), a_value.get("variableName")
            )
        )
    return messages


def ambiguous_selects_heading(root, translate):
    """
    The line that introduces what describe_ambiguous_selects returned.

    :param root: The parsed output of the tool
    :param translate: The request's translator
    :return: The heading, without a trailing newline
    """
    _ = translate
    if root.find(".//ambiguousItem") is not None:
        return _(
            "The ODK you just submitted has selects whose options cannot be told apart:"
        )
    return _("The following options are duplicated in the ODK you just submitted:")


def machine_xml(output):
    """The XML of a tool's machine output (-o m).

    Since RSTools a2e1e3e (2026-08-05) jxformtomysql prints a note on stdout
    when it splits a table -- "Note: table maintable was split into 2 tables
    because it does not fit in a MySQL row." -- before the XML, even with -o m.
    A form that splits then failed to get a repository (500) and lost its
    missing-file list and languages at upload. Reported to RSTools, where the
    fix belongs (rstools.md 14); until it is everywhere, the two parses of a
    successful run read from the first tag.
    """
    if isinstance(output, bytes):
        output = output.decode("utf-8", "replace")
    start = output.find("<")
    return output[start:] if start > 0 else output


def output_file_errors(output):
    """The files an exit 38 of jxformtomysql names, as a list of
    {"name", "path", "reason"}; empty when the output says none.

    jxformtomysql ends with 38 when a file it was told to write -- create.sql,
    insert.sql, drop.sql, metadata.sql, the translation file, manifest.xml,
    create.xml or insert.xml -- cannot be opened or is not written whole, and
    the first such file ends the run (rstools.md 17.2). Before, the run ended
    with 0 and the file was simply not there. With -o m the report is an
    XMLOutputFileError holding a file element: ``name`` is the file by
    itself, ``path`` as the caller gave it, and ``reason`` the system's words
    ("Is a directory", "Permission denied", "No space left on device"), or
    "only part of it could be written" when a write was cut short.

    It is always a fault of the server and never of the form, so the owner is
    told the name and the reason, and only the technical team the path.
    """
    try:
        root = etree.fromstring(machine_xml(output).encode("utf-8"))
    except Exception:
        return []
    return [
        {
            "name": a_file.get("name", ""),
            "path": a_file.get("path", ""),
            "reason": a_file.get("reason", ""),
        }
        for a_file in root.findall(".//XMLOutputFileError/file")
    ]


def output_file_error_heading(translate):
    _ = translate
    return _(
        "FormShare could not write a file it needs on the server. This is a "
        "problem with the server, not with your form, and the technical team "
        "has been told. Please try again later."
    )


def describe_output_file_errors(files, translate):
    """One line per file for the owner: its name and the system's reason,
    never the server's path."""
    _ = translate
    return [
        _('The file "{}" could not be written: {}').format(
            a_file["name"], a_file["reason"]
        )
        for a_file in files
    ]


def output_file_error_report(files):
    """The same files for the technical team, with the path of each."""
    return "\n".join(
        "{} could not be written: {}".format(a_file["path"], a_file["reason"])
        for a_file in files
    )


# What the copy of a published GeoJSON list holds while a form that selects
# from it is built (create_repository): the GeoJSON equivalent of a CSV with
# only its header, so that the select stays external.
EMPTY_FEATURE_COLLECTION = '{"type":"FeatureCollection","features":[]}'


def geojson_without_features(output, published_files, translate):
    """What an exit 28 of jxformtomysql tells the owner.

    28 names the GeoJSON files that have no features. A file the owner
    attached that way is the form's to fix, and is reported as it always has
    been. A published list is not: create_repository emptied its copy
    itself, and a jxformtomysql from before rstools.md section 27
    (2026-10-07) refuses an empty FeatureCollection. That needs a newer
    RSTools on the server, and the message says so rather than blame a file
    the owner attached with features in it. Nothing ends with 28 since; this
    is for a server whose RSTools is older.
    """
    _ = translate
    try:
        root = etree.fromstring(machine_xml(output).encode("utf-8"))
        names = [a_file.get("name", "") for a_file in root.findall(".//file")]
    except Exception:
        names = []
    lists = [a_name for a_name in names if a_name in published_files]
    message = ""
    if len(lists) < len(names) or not names:
        message = "The following GeoJSON file does not have features: \n" + "".join(
            "\t" + a_name + "\n" for a_name in names if a_name not in lists
        )
    if lists:
        message += _(
            "The form selects from the published GeoJSON list {}. The RSTools "
            "installed on this server cannot build such a form yet: ask the "
            "administrator of the server to update it."
        ).format(", ".join(lists))
    return message


def check_jxform_file(
    request,
    user_id,
    project_id,
    form_id,
    json_file,
    create_xml_file,
    insert_xml_file,
    primary_key,
    external_files=None,
    get_languages=False,
    required_files=None,
    form_languages=None,
    extra_columns_in_survey=None,
    extra_columns_in_choices=None,
    extra_columns_invalid=None,
):
    if external_files is None:
        external_files = []
    if required_files is None:
        required_files = []
    if form_languages is None:
        form_languages = []
    if extra_columns_in_survey is None:
        extra_columns_in_survey = []
    if extra_columns_in_choices is None:
        extra_columns_in_choices = []
    if extra_columns_invalid is None:
        extra_columns_invalid = []
    _ = request.translate

    xlsx_file = json_file.replace(".srv", ".xlsx")
    if not os.path.isfile(xlsx_file):
        xlsx_file = json_file.replace(".srv", ".xls")

    jxform_to_mysql = os.path.join(
        request.registry.settings["odktools.path"], *["JXFormToMysql", "jxformtomysql"]
    )
    args = [
        jxform_to_mysql,
        "-j " + json_file,
        "-C " + create_xml_file,
        "-I " + insert_xml_file,
        # The XML-to-table map beside the two files, so a form in testing
        # has everything a device mirrors it from (formshare.md 3.10). In
        # check mode (-K) the tool keeps it only when told where to put it
        # (RSTools 67e7de9, rstools.md 10.1); the upload copies it into the
        # form's directory with the other two.
        "-f " + os.path.join(os.path.dirname(create_xml_file), "manifest.xml"),
        "-t maintable",
        "-v " + primary_key,
        "-e " + os.path.join(os.path.dirname(json_file), *["tmp"]),
        "-o m",
        "-K",
        # Every repository has _assigned_to, the assistant a case is
        # assigned to (formshare.md 3.8), so the check makes what the build
        # will: the same create.xml and manifest.xml
        "-a",
    ]
    if request.registry.settings.get("ignore_too_many_selects", "false") == "true":
        args.append("-x")
    if get_languages:
        args.append("-L")
    for a_file in external_files:
        args.append(a_file)
    p = Popen(args, stdout=PIPE, stderr=PIPE)
    stdout, stderr = p.communicate()

    log.info(" ".join(args))

    if p.returncode == 0:
        try:
            if not get_languages:
                # A repeat with that name would be a table of the name each
                # submission's ODK audit is kept in (processes/odk_audit.py)
                if audit_table_taken(create_xml_file):
                    return (
                        1,
                        _(
                            'The form has a repeat called "{}". FormShare keeps '
                            "the ODK audit of each submission in a table of that "
                            "name, so the repeat needs another name."
                        ).format(AUDIT_TABLE),
                    )
                root = etree.fromstring(machine_xml(stdout))
                missing_files = root.findall(".//missingFile")
                for a_file in missing_files:
                    required_files.append(a_file.get("fileName"))

                extra_columns = root.findall(".//extraColumn")
                for a_column in extra_columns:
                    if a_column.get("columType") == "survey":
                        extra_columns_in_survey.append(a_column.get("columnName"))
                    if a_column.get("columType") == "choices":
                        extra_columns_in_choices.append(a_column.get("columnName"))
                    if a_column.get("columType") == "invalid":
                        extra_columns_invalid.append(a_column.get("columnName"))
                # Remove internal columns. These will be added regardless
                remove_column_from_array("formshare_sensitive", extra_columns_in_survey)
                remove_column_from_array("formshare_encrypted", extra_columns_in_survey)
                # RSTools' own mark (field encryption): an older jxformtomysql
                # reports it as an extra column, which the repository page
                # would then offer as one.
                remove_column_from_array("fs_encrypted", extra_columns_in_survey)
                remove_column_from_array("formshare_unique", extra_columns_in_survey)
                remove_column_from_array(
                    "formshare_ontological_term", extra_columns_in_survey
                )
                remove_column_from_array(
                    "formshare_ontological_term", extra_columns_in_choices
                )

                # Remove any note or notes columns
                remove_column_from_array("fa", extra_columns_in_survey)
                remove_column_from_array("fa", extra_columns_in_choices)
                remove_column_from_array("fa::testing", extra_columns_in_survey)
                remove_column_from_array("fa::testing", extra_columns_in_choices)
                remove_column_from_array("note", extra_columns_in_survey)
                remove_column_from_array("note", extra_columns_in_choices)
                remove_column_from_array("notes", extra_columns_in_survey)
                remove_column_from_array("notes", extra_columns_in_choices)

                remove_column_from_array("nota", extra_columns_in_survey)
                remove_column_from_array("notas", extra_columns_in_choices)
                remove_column_from_array("nota", extra_columns_in_survey)
                remove_column_from_array("notas", extra_columns_in_choices)

                for a_plugin in plugins.PluginImplementations(plugins.IFormDataColumns):
                    a_plugin.filter_form_survey_columns(
                        request, user_id, project_id, form_id, extra_columns_in_survey
                    )
                    a_plugin.filter_form_choices_columns(
                        request, user_id, project_id, form_id, extra_columns_in_choices
                    )

                return 0, ""
            else:
                root = etree.fromstring(machine_xml(stdout))
                languages = root.findall(".//ODKlanguage")
                if languages:
                    for a_language in languages:
                        lng_code = a_language.get("code", "")
                        if lng_code != "":
                            if len(lng_code) > 2:
                                lng_code = ""
                        form_languages.append(
                            {
                                "code": lng_code,
                                "name": a_language.get("name")
                                or a_language.get("description"),
                            }
                        )
                return 0, ""

        except Exception as e:
            log.info(
                "Checking JXForm returned 0 with no addition messages: {}".format(
                    str(e)
                )
            )
            return 0, ""
    else:
        if p.returncode == 10:
            return (
                10,
                _("The primary key variable does not exist or is inside a repeat"),
            )
        if p.returncode == 19:
            log.error(
                ". Error: "
                + str(p.returncode)
                + "-"
                + stderr.decode()
                + " while checking PyXForm. Command line: "
                + " ".join(args)
            )
            root = etree.fromstring(stdout)
            duplicated_tables = root.findall(".//duplicatedTable")
            message = (
                _("FormShare thoroughly checks your ODK for inconsistencies.") + "\n"
            )
            message = (
                message
                + _(
                    "The following variables are duplicated within repeats or outside repeats "
                    "in the ODK you just submitted:"
                )
                + "\n"
            )
            if duplicated_tables:
                for a_table in duplicated_tables:
                    table_name = a_table.get("tableName")
                    if table_name == "maintable":
                        table_name = _("Outside any repeat")
                    message = (
                        message + "\t" + _("In repeat: {}").format(table_name) + ": \n"
                    )
                    duplicated_fields = a_table.findall(".//duplicatedField")
                    if duplicated_fields:
                        for a_field in duplicated_fields:
                            field_name = a_field.get("fieldName")
                            message = (
                                message
                                + "\t\t"
                                + _("Variable: {}").format(field_name)
                                + "\n"
                            )
                message = (
                    message
                    + "\n"
                    + _(
                        "Please note that FormShare only allows basic Latin letters, digits 0-9, dollar and underscore "
                        "in repeat, group and variable names."
                    )
                )
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 19, message
        if p.returncode == 20:
            log.error(
                ". Error: "
                + str(p.returncode)
                + "-"
                + stderr.decode()
                + " while checking PyXForm. Command line: "
                + " ".join(args)
            )
            root = etree.fromstring(stdout)
            invalid_names = root.findall(".//invalidName")
            message = (
                _("FormShare thoroughly checks your ODK for inconsistencies.") + "\n"
            )
            message = message + _("The following variables have invalid names:") + "\n"
            if invalid_names:
                for a_name in invalid_names:
                    variable_name = a_name.get("name")
                    message = message + "\t" + variable_name + " \n"

                message = message + "\n" + _("Please change those names and try again.")
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 20, message
        # Codes 21 (two choice lists with the same options) and 29 (a GeoJSON
        # without properties) are no longer returned by jxformtomysql: since
        # schema format 3.0 identical lists share a lookup, and an empty
        # feature is a row without a description. Code 2 (a table with more
        # than 60 selects) went with the index slots that limit cost, and
        # code 35 (an "or other" select) cannot come out because pyxform
        # rewrites the select before the checker sees it. The handlers stay
        # for a report written by an older checker.
        if p.returncode == 21:  # pragma: no cover
            log.error(
                ". Error: "
                + str(p.returncode)
                + "-"
                + stderr.decode()
                + " while checking PyXForm. Command line: "
                + " ".join(args)
            )
            root = etree.fromstring(stdout)
            duplicated_tables = root.findall(".//table")
            message = (
                _("FormShare thoroughly checks your ODK for inconsistencies.") + "\n"
            )
            message = message + _("The following choice lists are identical:") + "\n"
            if duplicated_tables:
                for a_table in duplicated_tables:
                    choice_name = a_table.get("name")
                    same_array = []
                    duplicated_names = a_table.findall(".//duplicate")
                    if duplicated_names:
                        for a_name in duplicated_names:
                            same_array.append(a_name.get("name"))
                    message = (
                        message
                        + "\t"
                        + choice_name
                        + _(" with the following duplicates: ")
                        + ", ".join(same_array)
                        + " \n"
                    )

                message = (
                    message
                    + "\n"
                    + _("Please remove the duplicated choices and try again.")
                )
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 21, message

        if p.returncode == 25:
            message = _(
                "This ODK form mixes coded and not coded languages. "
                "For example label::English (en) and label::Español. "
                "You need to code all the labels that are marked for translation."
            )
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 25, message

        if p.returncode == 17:
            message = _(
                "The variable to control duplicate submissions has an invalid type. "
                "E.g., the variable cannot be note, picture, video, sound, select_multiple, or geospatial. "
                "It cannot be instanceID. The most appropriate types are text, datetime, barcode, calculate, "
                "select_one, or integer"
            )
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 17, message

        if p.returncode == 24:
            log.error(
                ". Error: "
                + str(p.returncode)
                + "-"
                + stderr.decode()
                + " while checking PyXForm. Command line: "
                + " ".join(args)
            )
            root = etree.fromstring(stdout)
            tables_with_name_error = root.findall(".//table")
            message = (
                _("FormShare needs you to shorten the name of some of your tables.")
                + "\n"
            )
            message = (
                message
                + _("The following tables have a name longer than 64 characters:")
                + "\n"
            )
            if tables_with_name_error:
                for a_table in tables_with_name_error:
                    table_name = a_table.get("name")
                    table_msel = a_table.get("msel")
                    if table_msel == "false":
                        message = message + "\t" + table_name + "\n"
                    else:
                        parts = table_name.split("_msel_")
                        message = (
                            message
                            + "\t"
                            + parts[0]
                            + " with select "
                            + parts[1]
                            + "\n"
                        )
                message = (
                    message
                    + "\n"
                    + _(
                        "Please shorten the name of the tables and/or the selects and try again."
                    )
                )
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 24, message

        if (
            p.returncode == 18
        ):  # pragma: no cover . This only happens with old versions of PyXForm
            log.error(
                ". Error: "
                + str(p.returncode)
                + "-"
                + stderr.decode()
                + " while checking PyXForm. Command line: "
                + " ".join(args)
            )
            root = etree.fromstring(stdout)
            duplicated_tables = root.findall(".//duplicatedItem")
            message = (
                _("FormShare thoroughly checks your ODK for inconsistencies.") + "\n"
            )
            message = (
                message
                + _(
                    "The following repeats are duplicated in the ODK you just submitted:"
                )
                + "\n"
            )
            if duplicated_tables:
                for a_table in duplicated_tables:
                    table_name = a_table.get("tableName")
                    message = message + "\t" + _("Repeat: {}").format(table_name) + "\n"
                message = (
                    message
                    + "\n"
                    + _(
                        "Please note that FormShare only allows basic Latin letters, digits 0-9, dollar and underscore "
                        "in repeat, group and variable names."
                    )
                )
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 18, message
        if p.returncode == 14:
            message = (
                "The following CSV files have invalid characters in column headers. "
                'For example, like extra spaces". '
                "Only _ is allowed : \n"
            )
            root = etree.fromstring(stdout)
            files_with_problems = root.findall(".//file")
            if files_with_problems:
                for a_file in files_with_problems:
                    message = (
                        message + "\t" + os.path.basename(a_file.get("name", "")) + "\n"
                    )
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 14, message
        if p.returncode == 15:
            message = "The following files have an invalid structure: \n"
            root = etree.fromstring(stdout)
            files_with_problems = root.findall(".//file")
            if files_with_problems:
                for a_file in files_with_problems:
                    message = message + "\t" + a_file.get("name", "") + "\n"
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 15, message
        if p.returncode == 9:
            log.error(
                ". Error: "
                + str(p.returncode)
                + "-"
                + stderr.decode()
                + " while checking PyXForm. Command line: "
                + " ".join(args)
            )
            root = etree.fromstring(stdout)
            message = (
                _("FormShare thoroughly checks your ODK for inconsistencies.") + "\n"
            )
            message = message + ambiguous_selects_heading(root, _) + "\n"
            for a_message in describe_ambiguous_selects(root, _):
                message = message + "\t" + a_message + "\n"
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 9, message

        if p.returncode == 36:
            log.error(
                ". Error: "
                + str(p.returncode)
                + "-"
                + stderr.decode()
                + " while checking PyXForm. Command line: "
                + " ".join(args)
            )
            root = etree.fromstring(stdout)
            invalid_items = root.findall(".//invalidItem")
            message = (
                _("FormShare thoroughly checks your ODK for inconsistencies.") + "\n"
            )
            message = (
                message
                + _(
                    "The ODK you just submitted have multi-select variables with spaces in their options. "
                    "See details below:"
                )
                + "\n"
            )
            if invalid_items:
                for a_item in invalid_items:
                    variable_name = a_item.get("variableName")
                    duplicated_option = a_item.get("invalidValue")
                    message = (
                        message
                        + "\t"
                        + _('Option "{}" in variable {}').format(
                            duplicated_option, variable_name
                        )
                        + "\n"
                    )
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 36, message

        if p.returncode == 37:
            # An option value the repository could not keep as written
            # (rstools.md 8.9): a fault of the form, reported before any
            # repository exists.
            log.error(
                ". Error: "
                + str(p.returncode)
                + "-"
                + stderr.decode()
                + " while checking PyXForm. Command line: "
                + " ".join(args)
            )
            root = etree.fromstring(stdout)
            message = (
                _("FormShare thoroughly checks your ODK for inconsistencies.") + "\n"
            )
            message = message + invalid_option_values_heading(_) + "\n"
            for a_line in describe_invalid_option_values(root, _):
                message = message + "\t" + a_line + "\n"
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 37, message

        if p.returncode == 39:
            # Questions marked fs_encrypted that a mark cannot work on: the
            # key, a select, what a choice filter reads, a location, a file
            # (field encryption, README 4). Refused before any file is
            # written, in a check and in a build alike.
            log.error(
                ". Error: "
                + str(p.returncode)
                + "-"
                + stderr.decode()
                + " while checking PyXForm. Command line: "
                + " ".join(args)
            )
            root = etree.fromstring(machine_xml(stdout))
            message = (
                _("FormShare thoroughly checks your ODK for inconsistencies.") + "\n"
            )
            message = message + invalid_encrypted_fields_heading(_) + "\n"
            for a_line in describe_invalid_encrypted_fields(root, _):
                message = message + "\t" + a_line + "\n"
            return 39, message

        if p.returncode == 7:
            log.error(
                ". Error: "
                + str(p.returncode)
                + "-"
                + stderr.decode()
                + " while checking PyXForm. Command line: "
                + " ".join(args)
            )
            message = _(
                "Malformed language in your ODK. Labels must be translated in this way: label::Language (Language_code). "
                "For example, label::English (en), or label::English-Australia (es-au), or label::Gikuyu (kik)"
            )
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return (
                7,
                message,
            )

        if p.returncode == 8:
            log.error(
                ". Error: "
                + str(p.returncode)
                + "-"
                + stderr.decode()
                + " while checking PyXForm. Command line: "
                + " ".join(args)
            )
            message = _(
                "You have choice lists with names but not labels. "
                "Did you missed the :: between label and language? "
                "Like label:English (en)"
            )
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return (
                8,
                message,
            )
        if p.returncode == 26:
            message = "The following GeoJSON file cannot be opened: \n"
            root = etree.fromstring(stdout)
            files_with_problems = root.findall(".//file")
            if files_with_problems:
                for a_file in files_with_problems:
                    message = message + "\t" + a_file.get("name", "") + "\n"
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 26, message
        if p.returncode == 27:
            message = "The following GeoJSON file is not a FeatureCollection: \n"
            root = etree.fromstring(stdout)
            files_with_problems = root.findall(".//file")
            if files_with_problems:
                for a_file in files_with_problems:
                    message = message + "\t" + a_file.get("name", "") + "\n"
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 27, message
        if p.returncode == 28:  # pragma: no cover
            # Nothing ends with 28 since rstools.md 27 (2026-10-07): a server
            # with an older RSTools still gets here.
            message = "The following GeoJSON file does not have features: \n"
            root = etree.fromstring(stdout)
            files_with_problems = root.findall(".//file")
            if files_with_problems:
                for a_file in files_with_problems:
                    message = message + "\t" + a_file.get("name", "") + "\n"
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 28, message
        if p.returncode == 29:  # pragma: no cover
            message = "The following GeoJSON file does not have properties: \n"
            root = etree.fromstring(stdout)
            files_with_problems = root.findall(".//file")
            if files_with_problems:
                for a_file in files_with_problems:
                    message = message + "\t" + a_file.get("name", "") + "\n"
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 29, message
        if p.returncode == 30:
            message = (
                "The following GeoJSON file has features without an id. ODK reads the "
                "top level id of a feature, or a property of that name: \n"
            )
            root = etree.fromstring(stdout)
            files_with_problems = root.findall(".//file")
            if files_with_problems:
                for a_file in files_with_problems:
                    message = message + "\t" + a_file.get("name", "") + "\n"
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 30, message
        if p.returncode == 31:
            message = "The following GeoJSON file has features without geometry: \n"
            root = etree.fromstring(stdout)
            files_with_problems = root.findall(".//file")
            if files_with_problems:
                for a_file in files_with_problems:
                    message = message + "\t" + a_file.get("name", "") + "\n"
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 31, message
        if p.returncode == 32:
            message = (
                "The following GeoJSON file has features whose geometry ODK does not "
                "read. It reads Point, LineString and Polygon: \n"
            )
            root = etree.fromstring(stdout)
            files_with_problems = root.findall(".//file")
            if files_with_problems:
                for a_file in files_with_problems:
                    message = message + "\t" + a_file.get("name", "") + "\n"
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 32, message
        if p.returncode == 2:  # pragma: no cover
            log.error(
                ". Error: "
                + str(p.returncode)
                + "-"
                + stderr.decode()
                + " while checking PyXForm. Command line: "
                + " ".join(args)
            )
            message = (
                "\n"
                + _(
                    "FormShare manages your data in a better way but by doing so it has more restrictions."
                )
                + "\n"
            )
            message = (
                message + _("The following tables have more than 60 selects: ") + "\n"
            )
            root = etree.fromstring(stdout)
            tables_with_errors = root.findall(".//table")
            for a_table in tables_with_errors:
                table_name = a_table.get("name")
                num_selects = a_table.get("selects")
                message = (
                    message + table_name + _(" with ") + num_selects + _(" selects")
                )
            message = message + "\n\n"
            message = (
                message
                + _("Some information on this restriction and how to correct it:")
                + "\n\n"
            )
            message = (
                message
                + _(
                    "We tend to organize our ODK forms in sections with questions around a topic. "
                    'For example: "livestock inputs" or "crops sales".'
                )
                + "\n\n"
            )
            message = (
                message
                + _(
                    'These sections have type = "begin/end group". We also organize questions that '
                    'must be repeated in sections with type = "begin/end repeat."'
                )
                + "\n\n"
            )
            message = (
                message
                + _(
                    "FormShare stores repeats as separate tables (like different Excel sheets) "
                    "however groups are not stored as repeats. FormShare stores all items "
                    "(questions, notes, calculations, etc.) outside repeats into a table called "
                    '"maintable". Thus "maintable" usually end up with several items and if '
                    'your ODK form has many selects, then the "maintable" could potentially '
                    "have more than 60 selects. FormShare can only handle 60 selects per table."
                )
                + "\n\n"
            )
            message = (
                message
                + _(
                    "You can bypass this restriction by creating groups of items inside repeats "
                    "BUT WITH repeat_count = 1. A repeat with repeat_count = 1 will behave "
                    "in the same way as a group, but FormShare will create a new table for it "
                    "to store all its items. Eventually if you export the data to Excel your "
                    "items will be organized in different sheets each representing a table."
                )
                + "\n\n"
            )
            message = message + _(
                "Please edit your ODK XLSX/XLS file, group several items inside repeats with "
                "repeat_count = 1 and try to upload the form again."
            )
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 2, message

        if p.returncode == 34:
            log.error(
                ". Error: "
                + str(p.returncode)
                + "-"
                + stderr.decode()
                + " while checking PyXForm. Command line: "
                + " ".join(args)
            )
            message = (
                "\n"
                + _(
                    "FormShare manages your data in a better way, but by doing so, it has more restrictions."
                )
                + "\n"
            )
            message = message + _("The following tables have too many fields: ") + "\n"
            root = etree.fromstring(stdout)
            tables_with_errors = root.findall(".//table")
            one_table = ""
            one_table_fields = 0
            for a_table in tables_with_errors:
                table_name = a_table.get("name")
                one_table = table_name
                num_fields = a_table.get("fields")
                one_table_fields = num_fields
                message = message + table_name + _(" with ") + num_fields + _(" fields")
            message = message + "\n\n"
            message = (
                message
                + _("Some information on this restriction and how to correct it:")
                + "\n\n"
            )
            message = (
                message
                + _(
                    "We organize our ODK forms in sections with questions around a topic. "
                    'For example: "livestock inputs" or "crops sales".'
                )
                + "\n\n"
            )
            message = (
                message
                + _(
                    'These sections have type = "begin/end group." We also organize questions that repeat in '
                    'sections with type = "begin/end repeat."'
                )
                + "\n\n"
            )
            message = (
                message
                + _(
                    "FormShare stores repeats as separate tables (like different Excel sheets) however, "
                    "groups are not stored as repeats. FormShare stores all variables (questions, notes, calculations, "
                    'etc.) outside repeats into a table called "maintable". Thus, "maintable" usually end up '
                    "with several variables. In FormShare, each variable uses a certain amount of bytes to store data. "
                    "For example, a DateTime uses 8 bytes, and a text, independently of its content, uses 768. "
                    "In FormShare, a table cannot have more than 149,886 bytes. This amount of bytes may look "
                    "relatively small, but it is around 193 text variables or 16,654 decimal variables. "
                    "Most ODK forms do not reach that limit, but your form did."
                )
                + "\n\n"
            )
            message = (
                message
                + _(
                    "You can bypass this restriction by creating groups of variables inside repeats BUT WITH "
                    "repeat_count = 1. A repeat with repeat_count = 1 will behave the same way as a group, "
                    "but FormShare will create a new table to store all its variables. Basically, you need to split "
                    "several variables across different tables so each table will have fewer fields. For example, "
                    'separate the {} fields in table "{}" in independent repeats BUT WITH repeat_count = 1. '
                    "Eventually, if you export the data to Excel, your variables will be organized in different sheets, "
                    "each representing a table.".format(one_table_fields, one_table)
                )
                + "\n\n"
            )
            message = message + _(
                "Please edit your ODK XLSX/XLS file, split your variables across repeats with repeat_count = 1, "
                "and try to upload the form again."
            )
            email_message = "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
            email_message = email_message + message
            attachments = [xlsx_file]
            send_error_to_technical_team(
                request,
                email_message,
                "An user is having trouble uploading a form",
                attachments,
            )
            return 34, message

        if p.returncode == 35:  # pragma: no cover
            message = _(
                'Your ODK form uses select or multi-select variables with "or other." '
                'Using "or other" is a bad practice because FormShare would need to assume the code '
                'for "other" and the variable\'s name to store "other." '
                'Using "or other" was allowed before, but not anymore. '
                'Manually add an option for "other" in your select and multi-select variables and '
                'a text variable to store "other."'
            )
            return 35, message

        if p.returncode == 38:
            # A file the check writes could not be written (rstools.md 17.2):
            # one it keeps, or any on a full disk. The server's fault, not the
            # form's, so the owner is asked to try again and the technical
            # team gets the path. The check's scratch files are in its own
            # temporary directory (-e) since the same change, so the web
            # worker's working directory no longer matters.
            files = output_file_errors(stdout)
            log.error(
                "Error 38 while checking form {} of project {}: {} Command line: {}".format(
                    form_id,
                    project_id,
                    output_file_error_report(files) or stdout.decode(),
                    " ".join(args),
                )
            )
            message = output_file_error_heading(_) + "\n"
            for a_line in describe_output_file_errors(files, _):
                message = message + "\t" + a_line + "\n"
            send_error_to_technical_team(
                request,
                "FormShare could not write a file while checking the form {} of "
                "project {} for the user {}.\n{}\nCommand line: {}".format(
                    form_id,
                    project_id,
                    user_id,
                    output_file_error_report(files) or stdout.decode(),
                    " ".join(args),
                ),
                "FormShare could not write a file",
            )
            return 38, message

        message = (
            ". Error: {}".format(p.returncode)
            + "-"
            + stderr.decode()
            + stdout.decode()
            + " while checking PyXForm. Command line: "
            + " ".join(args)
        )
        log.error(message)
        email_message = (
            "The user {} was not able to upload the form {} in project {}.\n".format(
                user_id, project_id, form_id
            )
        )
        email_message = email_message + message
        attachments = [xlsx_file]
        send_error_to_technical_team(
            request,
            email_message,
            "An user is having trouble uploading a form",
            attachments,
        )
        return p.returncode, stderr.decode()


def upload_odk_form(
    request,
    project_id,
    user_id,
    odk_dir,
    form_data,
    primary_key,
    for_merging=False,
    project_case=0,
    form_casetype=None,
    form_caselabel=None,
    form_caseselector=None,
    form_casedatetime=None,
):
    _ = request.translate
    uid = str(uuid.uuid4())
    form_directory = uid
    paths = ["tmp", uid]
    os.makedirs(os.path.join(odk_dir, *paths))

    try:
        input_file = request.POST["xlsx"].file
        input_file_name = request.POST["xlsx"].filename.lower()
        if os.path.isabs(input_file_name):
            input_file_name = os.path.basename(input_file_name)
        slash_index = input_file_name.find("\\")
        if slash_index >= 0:
            input_file_name = input_file_name[slash_index + 1 :]
    except Exception as e:
        log.error("The post xlsx elements is empty. Error {}".format(str(e)))
        return False, _("No file was attached")
    input_file_name = input_file_name.replace(" ", "_")
    paths = ["tmp", uid, input_file_name.lower()]
    file_name = os.path.join(odk_dir, *paths)

    input_file.seek(0)
    with open(file_name, "wb") as permanent_file:
        shutil.copyfileobj(input_file, permanent_file)

    input_file.close()

    parts = os.path.splitext(input_file_name)

    paths = ["tmp", uid, parts[0] + ".xml"]
    xml_file = os.path.join(odk_dir, *paths)

    try:
        if (
            file_name.find(".xls") == -1
            and file_name.find(".xlsx") == -1
            and file_name.find(".xlsm") == -1
        ):
            return False, _("Invalid file type")

        xls2xform.xls2xform_convert(file_name, xml_file)

        warnings = []
        json_dict = parse_file_to_json(file_name, warnings=warnings)
        paths = ["tmp", uid, parts[0] + ".srv"]
        survey_file = os.path.join(odk_dir, *paths)

        paths = ["tmp", uid, "create.xml"]
        create_file = os.path.join(odk_dir, *paths)

        paths = ["tmp", uid, "insert.xml"]
        insert_file = os.path.join(odk_dir, *paths)

        with open(survey_file, "w") as outfile:
            json_string = json.dumps(json_dict, indent=4, ensure_ascii=False)
            outfile.write(json_string)

        # Check if the conversion created itemsets.csv
        output_dir = os.path.split(xml_file)[0]
        itemsets_csv = os.path.join(output_dir, "itemsets.csv")
        if not os.path.isfile(itemsets_csv):
            itemsets_csv = None

        tree = etree.parse(xml_file)
        root = tree.getroot()
        nsmap = root.nsmap[None]
        h_nsmap = root.nsmap["h"]
        eid = root.findall(".//{" + nsmap + "}data")
        if eid:
            form_id = eid[0].get("id")
            form_version = eid[0].get("version", None)
            if form_version is None:
                return False, _(
                    "The form does not have a version. Add the version column to the settings sheet."
                )
            if re.match(r"^[A-Za-z0-9_]+$", form_id):
                form_title = root.findall(".//{" + h_nsmap + "}title")
                if not form_exists(request, project_id, form_id):
                    external_files = []
                    required_files = []
                    extra_columns_in_survey = []
                    extra_columns_in_choices = []
                    extra_columns_invalid = []
                    if itemsets_csv is not None:
                        external_files.append(itemsets_csv)
                    error, message = check_jxform_file(
                        request,
                        user_id,
                        project_id,
                        form_id,
                        survey_file,
                        create_file,
                        insert_file,
                        primary_key,
                        external_files,
                        False,
                        required_files,
                        None,
                        extra_columns_in_survey,
                        extra_columns_in_choices,
                        extra_columns_invalid,
                    )
                    form_caseselector_file = None
                    if project_case == 1:
                        if error == 0:
                            marked_message = encrypted_case_variable(
                                create_file,
                                [
                                    primary_key,
                                    form_caselabel,
                                    form_casedatetime,
                                    form_caseselector,
                                ],
                                _,
                            )
                            if marked_message is not None:
                                error = 1
                                message = marked_message
                        if error == 0:
                            if form_casetype == 1:
                                fields = get_fields_from_table_in_file(
                                    create_file, "maintable"
                                )
                                case_id_type_correct = False
                                for a_field in fields:
                                    if a_field["name"] == primary_key:
                                        if (
                                            a_field["type"] == "varchar"
                                            or a_field["type"] == "text"
                                            or (
                                                a_field["type"] == "integer"
                                                and a_field["decsize"] == 0
                                            )
                                        ):
                                            case_id_type_correct = True
                                if not case_id_type_correct:
                                    error = 1
                                    message = _(
                                        "The variable {} used to identify the cases is invalid. "
                                        "Only text, calculates or integers are allowed.".format(
                                            form_caselabel
                                        )
                                    )

                                case_label_found = False
                                for a_field in fields:
                                    if a_field["name"] == form_caselabel:
                                        if (
                                            a_field["type"] == "varchar"
                                            or a_field["type"] == "text"
                                            or (
                                                a_field["type"] == "integer"
                                                and a_field["decsize"] == 0
                                            )
                                        ):
                                            case_label_found = True
                                if not case_label_found:
                                    error = 1
                                    message = _(
                                        "The variable {} used to label cases was not found or is invalid. "
                                        "Only text, calculates or integers are allowed.".format(
                                            form_caselabel
                                        )
                                    )

                                case_datetime_found = False
                                for a_field in fields:
                                    if a_field["name"] == form_casedatetime:
                                        if (
                                            a_field["type"] == "date"
                                            or a_field["type"] == "datetime"
                                        ):
                                            case_datetime_found = True

                                if not case_datetime_found:
                                    error = 1
                                    message = _(
                                        "The variable {} used to record a date or date and time was not found"
                                        " or is invalid. The variable must be date or datetime.".format(
                                            form_casedatetime
                                        )
                                    )
                            else:
                                fields = get_fields_from_table_in_file(
                                    create_file, "maintable"
                                )
                                case_selector_found = False
                                for a_field in fields:
                                    if a_field["name"] == form_caseselector:
                                        if (
                                            a_field["odktype"] == "select one"
                                            and a_field["selecttype"] == "3"
                                        ):
                                            case_selector_found = True
                                            form_caseselector_file = a_field[
                                                "externalfilename"
                                            ]
                                        if a_field["odktype"] == "barcode":
                                            case_selector_found = True
                                            form_caseselector_file = "barcode"

                                if not case_selector_found:
                                    error = 1
                                    message = _(
                                        "The variable {} used to search and select cases was not found or is invalid. "
                                        "The variable must be select_one_from_file using a CSV file "
                                        "or a barcode".format(form_caseselector)
                                    )
                                case_datetime_found = False
                                for a_field in fields:
                                    if a_field["name"] == form_casedatetime:
                                        if (
                                            a_field["type"] == "date"
                                            or a_field["type"] == "datetime"
                                        ):
                                            case_datetime_found = True

                                if not case_datetime_found:
                                    error = 1
                                    message = _(
                                        "The variable {} used to record a date or date and time was not found"
                                        " or is invalid. The variable must be date or datetime.".format(
                                            form_casedatetime
                                        )
                                    )

                    if error == 0:
                        continue_creation = True
                        plugin_message = ""
                        for a_plugin in plugins.PluginImplementations(plugins.IForm):
                            if continue_creation:
                                (
                                    continue_creation,
                                    plugin_message,
                                ) = a_plugin.after_odk_form_checks(
                                    request,
                                    user_id,
                                    project_id,
                                    form_id,
                                    form_data,
                                    form_directory,
                                    survey_file,
                                    create_file,
                                    insert_file,
                                    itemsets_csv,
                                )
                        if continue_creation:
                            paths = ["forms", form_directory, "media"]
                            if not os.path.exists(os.path.join(odk_dir, *paths)):
                                os.makedirs(os.path.join(odk_dir, *paths))

                                paths = ["forms", form_directory, "submissions"]
                                os.makedirs(os.path.join(odk_dir, *paths))

                                paths = ["forms", form_directory, "submissions", "logs"]
                                os.makedirs(os.path.join(odk_dir, *paths))

                                paths = ["forms", form_directory, "submissions", "maps"]
                                os.makedirs(os.path.join(odk_dir, *paths))

                                paths = ["forms", form_directory, "repository"]
                                os.makedirs(os.path.join(odk_dir, *paths))
                                paths = ["forms", form_directory, "repository", "temp"]
                                os.makedirs(os.path.join(odk_dir, *paths))

                            xls_file_fame = os.path.basename(file_name)
                            xml_file_name = os.path.basename(xml_file)
                            survey_file_name = os.path.basename(survey_file)
                            paths = ["forms", form_directory, xls_file_fame]
                            final_xls = os.path.join(odk_dir, *paths)
                            paths = ["forms", form_directory, xml_file_name]
                            final_xml = os.path.join(odk_dir, *paths)
                            paths = ["forms", form_directory, survey_file_name]
                            final_survey = os.path.join(odk_dir, *paths)
                            paths = [
                                "forms",
                                form_directory,
                                "repository",
                                "create.xml",
                            ]
                            final_create_xml = os.path.join(odk_dir, *paths)
                            paths = [
                                "forms",
                                form_directory,
                                "repository",
                                "insert.xml",
                            ]
                            final_insert_xml = os.path.join(odk_dir, *paths)
                            shutil.copyfile(file_name, final_xls)
                            shutil.copyfile(xml_file, final_xml)
                            shutil.copyfile(survey_file, final_survey)
                            shutil.copyfile(create_file, final_create_xml)
                            shutil.copyfile(insert_file, final_insert_xml)
                            # The manifest the check kept beside them, since it was told where
                            # to put it (-f, rstools.md 10.1): a device loads a submission into
                            # the scratch mirror of a form still in testing through it.
                            manifest_file = os.path.join(
                                os.path.dirname(create_file), "manifest.xml"
                            )
                            if os.path.exists(manifest_file):
                                shutil.copyfile(
                                    manifest_file,
                                    os.path.join(
                                        odk_dir,
                                        *[
                                            "forms",
                                            form_directory,
                                            "repository",
                                            "manifest.xml",
                                        ]
                                    ),
                                )
                            parent_array = []
                            try:
                                geo_variables = []
                                get_geopoint_variables_from_json(
                                    json_dict, parent_array, geo_variables
                                )
                            except Exception as e:
                                geo_variables = []
                                log.warning(
                                    "Unable to extract GeoPoint from file {}. Error: {}".format(
                                        final_survey, str(e)
                                    )
                                )
                            form_data["project_id"] = project_id
                            form_data["form_id"] = form_id
                            form_data["form_version"] = form_version
                            if for_merging:
                                form_data["form_incversion"] = 1
                            form_data["form_name"] = form_title[0].text
                            form_data["form_cdate"] = datetime.datetime.now()
                            form_data["form_directory"] = form_directory
                            project_code = request.matchdict["projcode"]
                            form_data["form_index"] = (
                                user_id.lower()
                                + "_"
                                + project_code.lower()
                                + "_"
                                + form_id.lower()
                            )
                            form_data["form_accsub"] = 1
                            form_data["form_testing"] = 1
                            form_data["form_xlsfile"] = final_xls
                            form_data["form_xmlfile"] = final_xml
                            form_data["form_jsonfile"] = final_survey
                            form_data["form_createxmlfile"] = final_create_xml
                            form_data["form_insertxmlfile"] = final_insert_xml
                            form_data["form_pubby"] = user_id
                            form_data["form_hexcolor"] = ColorHash(form_id).hex
                            if geo_variables:
                                form_geo_points = ",".join(geo_variables)
                                form_data["form_geopoint"] = form_geo_points
                            form_data["form_geoshape"] = (
                                ",".join(geoshape_variables_of(json_dict)) or None
                            )
                            if len(required_files) > 0:
                                form_data["form_reqfiles"] = ",".join(required_files)
                            if len(extra_columns_in_survey) > 0:
                                form_data["form_surveycolumns"] = ",".join(
                                    extra_columns_in_survey
                                )
                            if len(extra_columns_in_choices) > 0:
                                form_data["form_choicescolumns"] = ",".join(
                                    extra_columns_in_choices
                                )
                            if len(extra_columns_invalid) > 0:
                                form_data["form_invalidcolumns"] = ",".join(
                                    extra_columns_invalid
                                )

                            if project_case == 1:
                                form_data["form_case"] = 1
                                form_data["form_casetype"] = form_casetype
                                form_data["form_caselabel"] = form_caselabel
                                form_data["form_caseselector"] = form_caseselector
                                form_data["form_casedatetime"] = form_casedatetime
                                form_data["form_caseselectorfilename"] = (
                                    form_caseselector_file
                                )

                            continue_adding = True
                            for a_plugin in plugins.PluginImplementations(
                                plugins.IForm
                            ):
                                if continue_adding:
                                    (
                                        continue_adding,
                                        message,
                                        form_data,
                                    ) = a_plugin.before_adding_form(
                                        request,
                                        "ODK",
                                        user_id,
                                        project_id,
                                        form_id,
                                        form_data,
                                    )
                            if continue_adding:
                                added, message = add_new_form(request, form_data)
                                if not added:
                                    paths = ["forms", form_directory]
                                    dir_to_delete = os.path.join(odk_dir, *paths)
                                    shutil.rmtree(dir_to_delete)
                                    return added, message
                                else:
                                    for a_plugin in plugins.PluginImplementations(
                                        plugins.IForm
                                    ):
                                        a_plugin.after_adding_form(
                                            request,
                                            "ODK",
                                            user_id,
                                            project_id,
                                            form_id,
                                            form_data,
                                        )
                            else:
                                paths = ["forms", form_directory]
                                dir_to_delete = os.path.join(odk_dir, *paths)
                                shutil.rmtree(dir_to_delete)
                                return False, message

                            # If we have itemsets.csv add it as media files
                            if itemsets_csv is not None:
                                with open(itemsets_csv, "rb") as itemset_file:
                                    md5sum = md5(itemset_file.read()).hexdigest()
                                    added, message = add_file_to_form(
                                        request,
                                        project_id,
                                        form_id,
                                        "itemsets.csv",
                                        True,
                                        md5sum,
                                    )
                                    if added:
                                        itemset_file.seek(0)
                                        bucket_id = project_id + form_id
                                        bucket_id = md5(
                                            bucket_id.encode("utf-8")
                                        ).hexdigest()
                                        store_file(
                                            request,
                                            bucket_id,
                                            "itemsets.csv",
                                            itemset_file,
                                        )

                            paths = ["forms", form_directory, parts[0] + ".json"]
                            json_file = os.path.join(odk_dir, *paths)

                            metadata = {
                                "formID": form_id,
                                "name": form_title[0].text,
                                "majorMinorVersion": "",
                                "version": datetime.datetime.now().strftime("%Y%m%d"),
                                "hash": "md5:"
                                + md5(open(final_xml, "rb").read()).hexdigest(),
                                "descriptionText": form_title[0].text,
                            }

                            with open(json_file, "w") as outfile:
                                json_string = json.dumps(
                                    metadata, indent=4, ensure_ascii=False
                                )
                                outfile.write(json_string)
                            return True, form_id
                        else:
                            paths = ["forms", form_directory]
                            dir_to_delete = os.path.join(odk_dir, *paths)
                            shutil.rmtree(dir_to_delete)
                            return False, plugin_message
                    else:
                        message = (
                            message
                            + "\n\n The technical team has been contacted about this issue and someone will get back to you with a solution ASAP. In the meantime you can read more about this issue at https://docs.formshare.org/fundamentals/forms/common-errors-in-a-form ."
                        )
                        return False, message
                else:
                    return False, _("The form already exists in this project")
            else:
                return (
                    False,
                    _(
                        "The form ID has especial characters. FormShare only allows letters, numbers and underscores(_)"
                    ),
                )
        else:
            return (
                False,
                _("Cannot find XForm ID. Please include this ODK form in an issue on  ")
                + "https://github.com/qlands/FormShare",
            )
    except PyXFormError as e:
        traceback.print_exc()
        log.error(
            "Error {} while adding form {} in project {}".format(
                str(e), input_file_name, project_id
            )
        )
        return False, str(e).replace("'", "").replace('"', "").replace("\n", "")
    except Exception as e:
        traceback.print_exc()
        log.error(
            "Error {} while adding form {} in project {}".format(
                str(e), input_file_name, project_id
            )
        )
        return False, str(e).replace("'", "").replace('"', "").replace("\n", "")


def update_odk_form(
    request,
    user_id,
    project_id,
    for_form_id,
    odk_dir,
    form_data,
    primary_key,
    project_case=0,
    form_casetype=None,
    form_caselabel=None,
    form_caseselector=None,
    form_casedatetime=None,
):
    _ = request.translate
    uid = str(uuid.uuid4())
    paths = ["tmp", uid]
    os.makedirs(os.path.join(odk_dir, *paths))

    try:
        input_file = request.POST["xlsx"].file
        input_file_name = request.POST["xlsx"].filename.lower()
        if os.path.isabs(input_file_name):
            input_file_name = os.path.basename(input_file_name)
        slash_index = input_file_name.find("\\")
        if slash_index >= 0:
            input_file_name = input_file_name[slash_index + 1 :]
    except Exception as e:
        log.error("The post xlsx elements is empty. Error {}".format(str(e)))
        return False, _("No file was attached")
    input_file_name = input_file_name.replace(" ", "_")
    paths = ["tmp", uid, input_file_name]
    file_name = os.path.join(odk_dir, *paths)
    file_name = file_name.lower()

    input_file.seek(0)
    with open(file_name, "wb") as permanent_file:
        shutil.copyfileobj(input_file, permanent_file)

    input_file.close()

    parts = os.path.splitext(input_file_name)

    paths = ["tmp", uid, parts[0] + ".xml"]
    xml_file = os.path.join(odk_dir, *paths)

    try:
        if (
            file_name.find(".xls") == -1
            and file_name.find(".xlsx") == -1
            and file_name.find(".xlsm") == -1
        ):
            return False, _("Invalid file type")

        xls2xform.xls2xform_convert(file_name, xml_file)

        warnings = []
        json_dict = parse_file_to_json(file_name, warnings=warnings)
        paths = ["tmp", uid, parts[0] + ".srv"]
        survey_file = os.path.join(odk_dir, *paths)

        paths = ["tmp", uid, "create.xml"]
        create_file = os.path.join(odk_dir, *paths)

        paths = ["tmp", uid, "insert.xml"]
        insert_file = os.path.join(odk_dir, *paths)

        with open(survey_file, "w") as outfile:
            json_string = json.dumps(json_dict, indent=4, ensure_ascii=False)
            outfile.write(json_string)

        # Check if the conversion created itemsets.csv
        output_dir = os.path.split(xml_file)[0]
        itemsets_csv = os.path.join(output_dir, "itemsets.csv")
        if not os.path.isfile(itemsets_csv):
            itemsets_csv = None

        tree = etree.parse(xml_file)
        root = tree.getroot()
        nsmap = root.nsmap[None]
        h_nsmap = root.nsmap["h"]
        eid = root.findall(".//{" + nsmap + "}data")
        if eid:
            form_id = eid[0].get("id")
            form_version = eid[0].get("version")
            if form_version is None:
                return False, _(
                    "The form does not have a version. Add the version column to the settings sheet."
                )
            if re.match(r"^[A-Za-z0-9_]+$", form_id):
                if form_id == for_form_id:
                    form_title = root.findall(".//{" + h_nsmap + "}title")
                    if form_exists(request, project_id, form_id):
                        if not form_version_exists(
                            request, project_id, form_id, form_version
                        ):
                            external_files = []
                            required_files = []
                            extra_columns_in_survey = []
                            extra_columns_in_choices = []
                            extra_columns_invalid = []
                            if itemsets_csv is not None:
                                external_files.append(itemsets_csv)
                            error, message = check_jxform_file(
                                request,
                                user_id,
                                project_id,
                                form_id,
                                survey_file,
                                create_file,
                                insert_file,
                                primary_key,
                                external_files,
                                False,
                                required_files,
                                None,
                                extra_columns_in_survey,
                                extra_columns_in_choices,
                                extra_columns_invalid,
                            )

                            form_caseselector_file = None
                            if project_case == 1:
                                if error == 0:
                                    marked_message = encrypted_case_variable(
                                        create_file,
                                        [
                                            primary_key,
                                            form_caselabel,
                                            form_casedatetime,
                                            form_caseselector,
                                        ],
                                        _,
                                    )
                                    if marked_message is not None:
                                        error = 1
                                        message = marked_message
                                if error == 0:
                                    if form_casetype == 1:
                                        fields = get_fields_from_table_in_file(
                                            create_file, "maintable"
                                        )
                                        case_id_type_correct = False
                                        for a_field in fields:
                                            if a_field["name"] == primary_key:
                                                if (
                                                    a_field["type"] == "varchar"
                                                    or a_field["type"] == "text"
                                                    or (
                                                        a_field["type"] == "integer"
                                                        and a_field["decsize"] == 0
                                                    )
                                                ):
                                                    case_id_type_correct = True
                                        if not case_id_type_correct:
                                            error = 1
                                            message = _(
                                                "The variable {} used to identify the cases is invalid. "
                                                "Only text, calculates or integers are allowed.".format(
                                                    form_caselabel
                                                )
                                            )

                                        case_label_found = False
                                        for a_field in fields:
                                            if a_field["name"] == form_caselabel:
                                                if (
                                                    a_field["type"] == "varchar"
                                                    or a_field["type"] == "text"
                                                    or (
                                                        a_field["type"] == "integer"
                                                        and a_field["decsize"] == 0
                                                    )
                                                ):
                                                    case_label_found = True
                                        if not case_label_found:
                                            error = 1
                                            message = _(
                                                "The variable {} used to label cases was not found or is invalid. "
                                                "Only text, calculates or integers are allowed.".format(
                                                    form_caselabel
                                                )
                                            )

                                        case_datetime_found = False
                                        for a_field in fields:
                                            if a_field["name"] == form_casedatetime:
                                                if (
                                                    a_field["type"] == "date"
                                                    or a_field["type"] == "datetime"
                                                ):
                                                    case_datetime_found = True

                                        if not case_datetime_found:
                                            error = 1
                                            message = _(
                                                "The variable {} used to record a date or date and time was not found"
                                                " or is invalid. The variable must be date or datetime.".format(
                                                    form_casedatetime
                                                )
                                            )
                                    else:
                                        fields = get_fields_from_table_in_file(
                                            create_file, "maintable"
                                        )
                                        case_selector_found = False
                                        for a_field in fields:
                                            if a_field["name"] == form_caseselector:
                                                if (
                                                    a_field["odktype"] == "select one"
                                                    and a_field["selecttype"] == "3"
                                                ):
                                                    case_selector_found = True
                                                    form_caseselector_file = a_field[
                                                        "externalfilename"
                                                    ]
                                                if a_field["odktype"] == "barcode":
                                                    case_selector_found = True
                                                    form_caseselector_file = "barcode"
                                        if not case_selector_found:
                                            error = 1
                                            message = _(
                                                "The variable {} used to search and select cases was not found or "
                                                "is invalid. "
                                                "The variable must be select_one_from_file using a CSV file "
                                                "or a barcode.".format(
                                                    form_caseselector
                                                )
                                            )

                                        case_datetime_found = False
                                        for a_field in fields:
                                            if a_field["name"] == form_casedatetime:
                                                if (
                                                    a_field["type"] == "date"
                                                    or a_field["type"] == "datetime"
                                                ):
                                                    case_datetime_found = True

                                        if not case_datetime_found:
                                            error = 1
                                            message = _(
                                                "The variable {} used to record a date or date and time was not found"
                                                " or is invalid. The variable must be date or datetime.".format(
                                                    form_casedatetime
                                                )
                                            )

                            if error == 0:
                                old_form_directory = get_form_directory(
                                    request, project_id, form_id
                                )
                                form_directory = uid
                                continue_creation = True
                                for a_plugin in plugins.PluginImplementations(
                                    plugins.IForm
                                ):
                                    if continue_creation:
                                        (
                                            continue_creation,
                                            message,
                                        ) = a_plugin.after_odk_form_checks(
                                            request,
                                            user_id,
                                            project_id,
                                            form_id,
                                            form_data,
                                            form_directory,
                                            survey_file,
                                            create_file,
                                            insert_file,
                                            itemsets_csv,
                                        )
                                if continue_creation:
                                    paths = ["forms", form_directory, "media"]
                                    if not os.path.exists(
                                        os.path.join(odk_dir, *paths)
                                    ):
                                        os.makedirs(os.path.join(odk_dir, *paths))

                                        paths = ["forms", form_directory, "submissions"]
                                        os.makedirs(os.path.join(odk_dir, *paths))

                                        paths = [
                                            "forms",
                                            form_directory,
                                            "submissions",
                                            "logs",
                                        ]
                                        os.makedirs(os.path.join(odk_dir, *paths))

                                        paths = [
                                            "forms",
                                            form_directory,
                                            "submissions",
                                            "maps",
                                        ]
                                        os.makedirs(os.path.join(odk_dir, *paths))

                                        paths = ["forms", form_directory, "repository"]
                                        os.makedirs(os.path.join(odk_dir, *paths))
                                        paths = [
                                            "forms",
                                            form_directory,
                                            "repository",
                                            "temp",
                                        ]
                                        os.makedirs(os.path.join(odk_dir, *paths))

                                    xls_file_fame = os.path.basename(file_name)
                                    xml_file_name = os.path.basename(xml_file)
                                    survey_file_name = os.path.basename(survey_file)
                                    paths = ["forms", form_directory, xls_file_fame]
                                    final_xls = os.path.join(odk_dir, *paths)
                                    paths = ["forms", form_directory, xml_file_name]
                                    final_xml = os.path.join(odk_dir, *paths)
                                    paths = ["forms", form_directory, survey_file_name]
                                    final_survey = os.path.join(odk_dir, *paths)
                                    paths = [
                                        "forms",
                                        form_directory,
                                        "repository",
                                        "create.xml",
                                    ]
                                    final_create_xml = os.path.join(odk_dir, *paths)
                                    paths = [
                                        "forms",
                                        form_directory,
                                        "repository",
                                        "insert.xml",
                                    ]
                                    final_insert_xml = os.path.join(odk_dir, *paths)
                                    shutil.copyfile(file_name, final_xls)
                                    shutil.copyfile(xml_file, final_xml)
                                    shutil.copyfile(survey_file, final_survey)
                                    shutil.copyfile(create_file, final_create_xml)
                                    shutil.copyfile(insert_file, final_insert_xml)
                                    # The manifest the check kept beside them, since it was told where
                                    # to put it (-f, rstools.md 10.1): a device loads a submission into
                                    # the scratch mirror of a form still in testing through it.
                                    manifest_file = os.path.join(
                                        os.path.dirname(create_file), "manifest.xml"
                                    )
                                    if os.path.exists(manifest_file):
                                        shutil.copyfile(
                                            manifest_file,
                                            os.path.join(
                                                odk_dir,
                                                *[
                                                    "forms",
                                                    form_directory,
                                                    "repository",
                                                    "manifest.xml",
                                                ]
                                            ),
                                        )
                                    parent_array = []
                                    try:
                                        geo_point_variables = []
                                        get_geopoint_variables_from_json(
                                            json_dict, parent_array, geo_point_variables
                                        )
                                    except Exception as e:
                                        geo_point_variables = []
                                        log.warning(
                                            "Unable to extract GeoPoint from file {}. Error: {}".format(
                                                final_survey, str(e)
                                            )
                                        )
                                    form_data["project_id"] = project_id
                                    form_data["form_id"] = form_id
                                    form_data["form_version"] = form_version
                                    form_data["form_directory"] = form_directory
                                    form_data["form_name"] = form_title[0].text
                                    form_data["form_lupdate"] = datetime.datetime.now()
                                    form_data["form_xlsfile"] = final_xls
                                    form_data["form_xmlfile"] = final_xml
                                    form_data["form_createxmlfile"] = final_create_xml
                                    form_data["form_insertxmlfile"] = final_insert_xml
                                    form_data["form_jsonfile"] = final_survey
                                    form_data["form_abletomerge"] = -1
                                    form_data["form_repositorypossible"] = -1
                                    form_data["form_mergerrors"] = None
                                    form_data["form_mergetask"] = None
                                    form_data["form_reptask"] = None
                                    if geo_point_variables:
                                        form_geo_points = ",".join(geo_point_variables)
                                        form_data["form_geopoint"] = form_geo_points
                                    form_data["form_geoshape"] = (
                                        ",".join(geoshape_variables_of(json_dict))
                                        or None
                                    )

                                    if len(required_files) > 0:
                                        form_data["form_reqfiles"] = ",".join(
                                            required_files
                                        )
                                    else:
                                        form_data["form_reqfiles"] = None

                                    if len(extra_columns_in_survey) > 0:
                                        form_data["form_surveycolumns"] = ",".join(
                                            extra_columns_in_survey
                                        )
                                    else:
                                        form_data["form_surveycolumns"] = None
                                    if len(extra_columns_in_choices) > 0:
                                        form_data["form_choicescolumns"] = ",".join(
                                            extra_columns_in_choices
                                        )
                                    else:
                                        form_data["form_choicescolumns"] = None
                                    if len(extra_columns_invalid) > 0:
                                        form_data["form_invalidcolumns"] = ",".join(
                                            extra_columns_invalid
                                        )
                                    else:
                                        form_data["form_invalidcolumns"] = None

                                    if project_case == 1:
                                        form_data["form_case"] = 1
                                        form_data["form_casetype"] = form_casetype
                                        form_data["form_caselabel"] = form_caselabel
                                        form_data["form_caseselector"] = (
                                            form_caseselector
                                        )
                                        form_data["form_casedatetime"] = (
                                            form_casedatetime
                                        )
                                        form_data["form_caseselectorfilename"] = (
                                            form_caseselector_file
                                        )

                                    continue_updating = True
                                    for a_plugin in plugins.PluginImplementations(
                                        plugins.IForm
                                    ):
                                        if continue_updating:
                                            (
                                                continue_updating,
                                                message,
                                                form_data,
                                            ) = a_plugin.before_updating_form(
                                                request,
                                                "ODK",
                                                user_id,
                                                project_id,
                                                form_id,
                                                form_data,
                                            )
                                    if continue_updating:
                                        updated, message = update_form(
                                            request, project_id, for_form_id, form_data
                                        )
                                        if not updated:
                                            # Rollbacks the form directory
                                            update_form_directory(
                                                request,
                                                project_id,
                                                for_form_id,
                                                old_form_directory,
                                            )
                                            return updated, message

                                        for a_plugin in plugins.PluginImplementations(
                                            plugins.IForm
                                        ):
                                            a_plugin.after_updating_form(
                                                request,
                                                "ODK",
                                                user_id,
                                                project_id,
                                                form_id,
                                                form_data,
                                            )

                                        # If we have itemsets.csv add it as media files
                                        if itemsets_csv is not None:
                                            bucket_id = project_id + form_id
                                            bucket_id = md5(
                                                bucket_id.encode("utf-8")
                                            ).hexdigest()
                                            try:
                                                delete_stream(
                                                    request, bucket_id, "itemsets.csv"
                                                )
                                            except Exception as e:
                                                log.error(
                                                    "Error {} removing filename {} from bucket {}".format(
                                                        str(e),
                                                        "itemsets.csv",
                                                        bucket_id,
                                                    )
                                                )
                                            with open(
                                                itemsets_csv, "rb"
                                            ) as itemset_file:
                                                md5sum = md5(
                                                    itemset_file.read()
                                                ).hexdigest()
                                                added, message = add_file_to_form(
                                                    request,
                                                    project_id,
                                                    form_id,
                                                    "itemsets.csv",
                                                    True,
                                                    md5sum,
                                                )
                                                if added:
                                                    itemset_file.seek(0)
                                                    store_file(
                                                        request,
                                                        bucket_id,
                                                        "itemsets.csv",
                                                        itemset_file,
                                                    )

                                        paths = [
                                            "forms",
                                            form_directory,
                                            parts[0] + ".json",
                                        ]
                                        json_file = os.path.join(odk_dir, *paths)

                                        metadata = {
                                            "formID": form_id,
                                            "name": form_title[0].text,
                                            "majorMinorVersion": "",
                                            "version": datetime.datetime.now().strftime(
                                                "%Y%m%d"
                                            ),
                                            "hash": "md5:"
                                            + md5(
                                                open(final_xml, "rb").read()
                                            ).hexdigest(),
                                            "descriptionText": form_title[0].text,
                                        }

                                        with open(json_file, "w") as outfile:
                                            json_string = json.dumps(
                                                metadata, indent=4, ensure_ascii=False
                                            )
                                            outfile.write(json_string)
                                        return True, form_id
                                    else:
                                        paths = ["forms", form_directory]
                                        dir_to_delete = os.path.join(odk_dir, *paths)
                                        shutil.rmtree(dir_to_delete)
                                        return False, message
                                else:
                                    paths = ["forms", form_directory]
                                    dir_to_delete = os.path.join(odk_dir, *paths)
                                    shutil.rmtree(dir_to_delete)
                                    return False, message
                            else:
                                message = (
                                    message
                                    + "\n\n The technical team has been contacted about this issue and someone will get back to you with a solution ASAP. In the meantime you can read more about this issue at https://docs.formshare.org/fundamentals/forms/common-errors-in-a-form ."
                                )
                                return False, message
                        else:
                            return False, _(
                                "The version of this form already exists. Update its version and try again"
                            )
                    else:
                        return False, _("The form does not exist in this project")
                else:
                    return (
                        False,
                        _(
                            'The "form_id" of the current form does not match the "form_id" of '
                            "the one you uploaded. You cannot update a form with another form."
                        ),
                    )
            else:
                return (
                    False,
                    _(
                        "The form ID has especial characters. FormShare only allows letters, numbers and underscores(_)"
                    ),
                )
        else:
            return (
                False,
                _("Cannot find XForm ID. Please post the form as an issue on ")
                + "https://github.com/qlands/FormShare",
            )
    except PyXFormError as e:
        traceback.print_exc()
        log.error(
            "Error {} while adding form {} in project {}".format(
                str(e), input_file_name, project_id
            )
        )
        return False, str(e)
    except Exception as e:
        traceback.print_exc()
        log.error(
            "Error {} while adding form {} in project {}".format(
                str(e), input_file_name, project_id
            )
        )
        return False, str(e)


def generate_form_list(project_array):
    """The OpenRosa formList. A key spelled fs:<name> becomes an element in
    FormShare's namespace, which stock parsers skip; a list value becomes one
    element per item (fs:geopoint)."""
    extended = any(
        key.startswith("fs:") for project in project_array for key in project
    )
    # The namespace is declared only when an element uses it, so the formList
    # of a project without lists is byte for byte what it was.
    root = etree.Element(
        "xforms",
        xmlns="http://openrosa.org/xforms/xformsList",
        nsmap={"fs": FS_XFORMS_NS} if extended else None,
    )
    for project in project_array:
        xform_tag = etree.Element("xform")
        for key, value in project.items():
            tag = "{" + FS_XFORMS_NS + "}" + key[3:] if key.startswith("fs:") else key
            for a_value in value if isinstance(value, list) else [value]:
                atag = etree.SubElement(xform_tag, tag)
                atag.text = a_value
        root.append(xform_tag)
    return etree.tostring(root, encoding="utf-8")


def generate_manifest(media_file_array):
    """Builds the OpenRosa manifest.

    Every key of a media file dict becomes a child element, except "type",
    which the OpenRosa spec puts on the mediaFile as an attribute when present.
    Nothing in FormShare sets it today; the handling stays because it is the
    spec's, not a feature's. Any other key stays a child, so <integrityUrl>
    and the rest are unaffected.
    """
    root = etree.Element("manifest", xmlns="http://openrosa.org/xforms/xformsManifest")
    for file in media_file_array:
        xform_tag = etree.Element("mediaFile")
        for key, value in file.items():
            if key == "type":
                if value:
                    xform_tag.set("type", value)
                continue
            atag = etree.Element(key)
            atag.text = value
            xform_tag.append(atag)
        root.append(xform_tag)
    return etree.tostring(root, encoding="utf-8")


DEVICE_HEADER = "X-FormShare-Device"
_DEVICE = re.compile(r"[A-Za-z0-9-]{1,64}")


def device_of(request):
    """The device asking, as FormShare Collect names it in every request: the
    _device_uuid it writes into each submission's <meta>, which fills
    maintable._device_uuid (varchar(64)). None when the client names none, or
    names it in a shape no device has (docs/device-journeys.md 6.1)."""
    value = request.headers.get(DEVICE_HEADER)
    if value is not None and _DEVICE.fullmatch(value.strip()):
        return value.strip()
    return None


def form_list_varies():
    """Whether a plugin chooses the forms of a list by the device asking, so
    the list's response varies with its header."""
    return any(True for _ in plugins.PluginImplementations(plugins.IFormList))


def get_form_list(
    request, user, project_code, assistant_uuid, api=False, device_uuid=None
):
    project_id = get_project_id_from_name(request, user, project_code)
    prj_list = []
    odk_dir = get_odk_path(request)
    crowdsourcing = project_has_crowdsourcing(request, project_id)
    if not crowdsourcing:
        if not api:
            forms = get_assistant_forms(request, project_id, assistant_uuid)
        else:
            forms = get_all_project_forms(request, project_id, True)
    else:
        forms = get_all_project_forms(request, project_id, True)
    # A plugin may choose, of these, the forms for the device asking, and add
    # elements to their entries (IFormList): a journey offers each device the
    # forms of its stage (docs/device-journeys.md). Each entry starts with
    # what the phones do with the form (phone_settings)
    entries = [(form, phone_settings(form, crowdsourcing)) for form in forms]
    for a_plugin in plugins.PluginImplementations(plugins.IFormList):
        entries = a_plugin.filter_form_list(
            request,
            project_id,
            None if crowdsourcing else assistant_uuid,
            device_uuid,
            entries,
        )
    uses_registry = project_uses_registry(request, project_id)
    for form, elements in entries:
        path = os.path.join(odk_dir, *["forms", form["form_directory"], "*.json"])
        files = glob.glob(path)
        if files:
            with io.open(files[0], encoding="utf8") as data_file:
                data = json.load(data_file)
                data["downloadUrl"] = request.route_url(
                    "odkxmlform",
                    userid=user,
                    projcode=project_code,
                    formid=form["form_id"],
                )
                data["manifestUrl"] = request.route_url(
                    "odkmanifest",
                    userid=user,
                    projcode=project_code,
                    formid=form["form_id"],
                )
                if uses_registry:
                    data.update(
                        formlist_extension(
                            get_form_data(request, project_id, form["form_id"]) or {}
                        )
                    )
                data.update(elements)
            prj_list.append(data)
    return generate_form_list(prj_list)


def is_csv_usable(file_path):
    try:
        pd.read_csv(file_path, header=None)
        return True
    except Exception as e:
        log.error("Unable to read {}. Error {}".format(file_path, str(e)))
    return False


def is_geojson_usable(file_path):
    """
    Whether a generated GeoJSON is worth putting in front of a device.

    Only that it parses and is a feature collection with something in it.
    Whether its features suit the lookup is check_geojson's question, and it
    needs the form to answer it.

    :param file_path: The file the plugin generated
    :return: True if the file can be read
    """
    try:
        with open(file_path) as a_file:
            data = json.load(a_file)
        if data.get("type", "") != "FeatureCollection":
            log.error("{} is not a Feature Collection".format(file_path))
            return False
        if len(data.get("features", [])) == 0:
            log.error("{} does not have features".format(file_path))
            return False
        return True
    except Exception as e:
        log.error("Unable to read {}. Error {}".format(file_path, str(e)))
    return False


def is_csv_a_select(request, project_id, form_id, file_name, file_path):
    csv_data = pd.read_csv(file_path)
    name, label = get_name_and_label_from_file(request, project_id, form_id, file_name)
    if name not in csv_data.columns or label not in csv_data.columns:
        return False
    return True


def caller_clause(request, project_id, list_data, schema, assistant_uuid):
    """The clause of the variant of a list that the assistant asking receives
    (list_variant_clause): their login, and in mode "filters" the filters
    given to them. assistant_uuid is None when nobody is asking."""
    login = None
    assistant_filters = None
    if assistant_uuid is not None:
        login = get_assistant_login(request, assistant_uuid)
        if list_data.get("list_filter_mode") == "filters":
            assistant_filters = assistant_filter_sql(
                request, project_id, list_data["list_id"], assistant_uuid
            )
    return list_variant_clause(list_data, schema, login, assistant_filters)


@contextmanager
def _list_generation_folder(request):
    """A folder of its own under the repository's tmp for one regeneration of
    a list, deleted after: every regeneration used to leave its copy there."""
    folder = os.path.join(get_odk_path(request), *["tmp", str(uuid.uuid4())])
    os.makedirs(folder)
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def database_clock_offset(request):
    """How far the database's clock is ahead of FormShare's, to the second:
    NOW() in the database's session time zone minus datetime.now() here.

    A list's stamp is the database's clock, read before generating, and a
    submission's _submitted_date is FormShare's own. The two differ when
    MySQL and FormShare run in different time zones. Production's MySQL ran
    in CEST and FormShare in UTC (2026-10-19), so every regeneration hid the
    next two hours of submissions from its copy: a school followed up at
    11:58 UTC was missing from a list stamped 13:19 CEST.
    """
    database_now = request.dbsession.execute(text("SELECT NOW(6)")).scalar()
    offset = database_now - datetime.datetime.now()
    return datetime.timedelta(seconds=round(offset.total_seconds()))


def _source_last_changes(request, schema):
    """When a list's source last changed, on the database's clock, which a
    list's stamp is on: (the newest submission, moved onto it by
    database_clock_offset; the newest edit, audit_date, which is on it
    already)."""
    last_submission = get_last_submission_date_from_schema(request, schema)
    if last_submission is not None:
        last_submission += database_clock_offset(request)
    return last_submission, get_last_clean_date_from_schema(request, schema)


def _variant_is_current(request, project_id, file_name, variant, schema):
    """A variant generated after its source last changed, whose file is in
    the project's storage."""
    if variant is None or not variant["variant_md5"]:
        return False
    last_submission, last_clean = _source_last_changes(request, schema)
    if list_is_stale(variant["variant_lastgen"], last_submission, last_clean):
        return False
    stream = get_stream(request, project_id, file_name)
    if stream is None:
        return False
    stream.close()
    return True


def refresh_list_variant(request, project_id, list_data, schema, clause):
    """Makes sure the variant of a list with this clause (caller_clause) is
    current, generating it when it is missing or older than its source's last
    change (formshare.md 3.8). Returns its MD5 and the name its file is kept
    under in the project's storage, or (None, None) when it could not be
    generated.

    Assistants whose clauses are the same share the variant, so one pull
    generates it for all of them, under the same freshness rule as a form's
    copy of a list in mode "all". One request regenerates it at a time
    (list_lock): one that waited serves what the other made, and one that
    waited too long serves the variant as it is.
    """
    key = variant_key(clause)
    file_name = variant_file_name(list_data, key)
    variant = get_list_variant(request, project_id, list_data["list_id"], key)
    if _variant_is_current(request, project_id, file_name, variant, schema):
        return variant["variant_md5"], file_name
    with list_lock(
        request.registry.settings,
        variant_lock_key(project_id, list_data["list_id"], key),
    ) as held:
        if not held:
            if variant is not None and variant["variant_md5"]:
                return variant["variant_md5"], file_name
            return None, None
        # Another request may have made it while this one waited
        variant = list_variant_state(request, project_id, list_data["list_id"], key)
        if _variant_is_current(request, project_id, file_name, variant, schema):
            return variant["variant_md5"], file_name
        # The database's clock, read before generating, as for a copy
        started = request.dbsession.execute(text("SELECT NOW()")).scalar()
        with _list_generation_folder(request) as folder:
            temp_file = os.path.join(folder, list_data["list_filename"])
            generated, message = generate_published_list_file(
                request, list_data, temp_file, clause
            )
            if not generated:
                log.error(
                    "Unable to generate a variant of list {} of project {}: {}".format(
                        list_data["list_id"], project_id, message
                    )
                )
                return None, None
            with open(temp_file, "rb") as generated_file:
                md5sum = md5(generated_file.read()).hexdigest()
            with open(temp_file, "rb") as generated_file:
                store_file(request, project_id, file_name, generated_file)
        record_list_variant(
            request, project_id, list_data["list_id"], key, md5sum, started
        )
        return md5sum, file_name


def _regenerate_form_copy(request, project_id, form, a_list, file_name, current_md5):
    """Regenerates a form's copy of a list served to everyone, holding its
    lock. Returns the new MD5 when the file changed, or None.

    - **The file goes before its MD5.** It is stored first, replaced whole
      (PTOFS), so a manifest never names a file that is not there yet. A
      blocked form's files are left as they are.
    - **The copy is stamped as generated** even when the content did not
      change, so the per-file gate closes and the next pull does not
      regenerate on every request.
    - **The stamp is the database's clock, read before generating.** The
      dates it is compared with are the database's (audit_date) and the
      loader's, and a change that lands while the file is being written must
      count against the next pull, not be hidden behind a stamp taken after
      it.
    """
    started = request.dbsession.execute(text("SELECT NOW()")).scalar()
    changed = None
    with _list_generation_folder(request) as folder:
        temp_file = os.path.join(folder, file_name)
        generated, message = generate_published_list_file(request, a_list, temp_file)
        if not generated:
            log.error(
                "Unable to generate list {} of project {}: {}".format(
                    a_list["list_id"], project_id, message
                )
            )
            return None
        with open(temp_file, "rb") as generated_file:
            md5sum = md5(generated_file.read()).hexdigest()
        if md5sum != current_md5 and not is_form_blocked(request, project_id, form):
            bucket_id = md5((project_id + form).encode("utf-8")).hexdigest()
            with open(temp_file, "rb") as generated_file:
                store_file(request, bucket_id, file_name, generated_file)
            added, message = add_file_to_form(
                request, project_id, form, file_name, True, md5sum
            )
            if added:
                changed = md5sum
            else:
                log.error(
                    "The new MD5 of list {} in form {} of project {} could not be "
                    "recorded: {}".format(file_name, form, project_id, message)
                )
    update_media_lastgen(request, project_id, form, file_name, started)
    return changed


def refresh_published_lists(request, project_id, form, form_files, assistant_uuid=None):
    """Regenerates any published list this form attaches, when stale.

    A published list is served as a plain attachment -- the registry's whole
    wire contract is the file name -- so this runs before the manifest is
    built and only replaces the stored file; serving stays the ordinary
    media-file path. Returns {file_name: new_md5} for the entries it
    replaced, so the caller can refresh the hashes it already fetched.

    A list that serves each assistant their own cases (any mode but "all")
    is not regenerated in the form's copy: the entry takes the MD5 of the
    variant of the assistant asking, assistant_uuid, which get_media_file
    serves under the same name.

    One request regenerates a copy at a time (list_lock, 2026-10-19): two
    devices pulling a stale list at once both wrote it, and the later write
    emptied the file while the other's device downloaded it. One that waited
    serves what the other made.

    A list whose generation fails keeps its previous edition: stale data a
    device can use beats a manifest error it cannot.
    """
    published = get_project_published_lists(request, project_id)
    if not published:
        return {}
    lists_by_filename = {}
    for a_list in published:
        lists_by_filename[a_list["list_filename"]] = a_list
    refreshed = {}
    for a_file in form_files:
        a_list = lists_by_filename.get(a_file["file_name"])
        if a_list is None:
            continue
        schema = get_list_source_schema(request, a_list)
        if schema is None or schema == "":
            # The source repository is not built yet; there is nothing to
            # generate from and the stored file (if any) stands.
            continue
        if (a_list.get("list_filter_mode") or "all") != "all":
            md5sum, _ = refresh_list_variant(
                request,
                project_id,
                a_list,
                schema,
                caller_clause(request, project_id, a_list, schema, assistant_uuid),
            )
            if md5sum is not None:
                refreshed[a_file["file_name"]] = md5sum
            continue
        last_submission, last_clean = _source_last_changes(request, schema)
        # The regeneration decision is per stored file, not per registry list.
        # The list's list_lastgen is the edition marker (shared across every
        # form that serves the list); whether *this* form's copy needs
        # regenerating is answered by the media file's own file_lastgen. A
        # file_lastgen of None means this copy was never generated by us --
        # it is the placeholder or sample the user attached when the form was
        # uploaded -- so it is stale by definition and must be generated over,
        # or the manifest would serve the upload verbatim. Gating on
        # list_lastgen instead let a re-added form (or a second consumer of
        # the same list) serve whatever was uploaded.
        if not list_is_stale(a_file.get("file_lastgen"), last_submission, last_clean):
            continue
        with list_lock(
            request.registry.settings,
            form_copy_key(project_id, form, a_file["file_name"]),
        ) as held:
            if not held:
                continue
            # Another request may have regenerated it while this one waited
            current = media_file_state(request, project_id, form, a_file["file_name"])
            if current is None:
                continue
            if not list_is_stale(current["file_lastgen"], last_submission, last_clean):
                if current["file_md5"] != a_file["file_md5"]:
                    refreshed[a_file["file_name"]] = current["file_md5"]
                continue
            md5sum = _regenerate_form_copy(
                request,
                project_id,
                form,
                a_list,
                a_file["file_name"],
                current["file_md5"],
            )
            if md5sum is not None:
                refreshed[a_file["file_name"]] = md5sum
    return refreshed


# The device mirror (docs/formshare_case_management/formshare.md 3.10). A
# FormShare Collect device keeps a SQLite copy of the repository, built from
# the same files the repository was built from and served here as ordinary
# manifest attachments: stock clients download and ignore them. These four
# names are reserved in a manifest.
REPOSITORY_FILES = (
    "create.xml",
    "insert.xml",
    "manifest.xml",
    "properties.xml",
    "lists.xml",
    "actions.json",
)
# The formList extension, elements a stock parser skips and FormShare Collect
# reads: which mirror a form belongs to, and which questions are geopoints.
FS_XFORMS_NS = "https://formshare.org/xforms/extensions"


def project_uses_registry(request, project_id):
    """Whether the project publishes any list -- the one case in which a
    device has a mirror to build and a stock client has anything new to
    download. Everywhere else the wire is exactly what it was: no
    repository files in the manifest, no fs: elements in the formList, so a
    team collecting with ODK Collect on an ordinary project sees no "form
    updated" and downloads nothing on an upgrade (2026-09-21)."""
    return len(get_project_published_lists(request, project_id)) > 0


def get_repository_file_content(request, project_id, form_id, file_name):
    """The bytes of one of the files a device mirrors the repository from, or
    None while the form has no repository. create.xml and insert.xml are the
    ones the form's repository was built from: the build's own, as
    JXFormToMySQL wrote them (create.xml with the registry links applied,
    section 3.4), and after a merge C's, for every version that shares the
    repository. manifest.xml is the form's own, or the merged one for the
    version merged in (rstools.md 36.5). properties.xml is made from the
    registry each time, so a property added an hour ago is in it."""
    if file_name not in REPOSITORY_FILES:
        return None
    if not project_uses_registry(request, project_id):
        return None
    form_data = get_form_data(request, project_id, form_id)
    if form_data is None:
        return None
    # A form in testing has its files too -- the upload check wrote them --
    # and a device keeps a scratch mirror of it; the manifest just says no
    # fs:repository yet.
    if file_name == "properties.xml":
        return properties_xml(get_form_properties(request, project_id, form_id))
    if file_name == "lists.xml":
        return lists_xml(get_form_list_definitions(request, project_id, form_id))
    if file_name == "actions.json":
        # The form's module, compiled or written, empty for a form without
        # actions (actions-api.md 2); made from the form row on every
        # request so a rule saved a minute ago is in it.
        return actions_json(
            get_action_mode(request, project_id, form_id),
            get_action_module(request, project_id, form_id),
        )
    path = os.path.join(
        get_odk_path(request),
        *["forms", form_data["form_directory"], "repository", file_name]
    )
    # The files a form records are the ones its repository was built from.
    # They are the build's own until a merge moves every version of the
    # repository to C, which a mirror must follow: the merged manifest puts
    # answers where C keeps them, and a mirror built from the version's own
    # create.xml may not have them there.
    if form_data.get("form_schema"):
        recorded = {
            "create.xml": form_data.get("form_createxmlfile"),
            "insert.xml": form_data.get("form_insertxmlfile"),
        }.get(file_name)
        if recorded and os.path.exists(recorded):
            path = recorded
    if not os.path.exists(path):
        return None
    with open(path, "rb") as a_file:
        return a_file.read()


def get_form_list_definitions(request, project_id, form_id):
    """The rule behind each published list the form is part of, for lists.xml:
    first the lists it feeds (a source table of this form), then the lists it
    attaches, with the consumer's selector and whether it is the case link.
    A list whose source has no repository yet is left out; there is no
    mirror for it on the device either."""
    published = get_project_published_lists(request, project_id)
    if not published:
        return []
    definitions = []

    def definition(a_list, role, consumer=None):
        schema = get_list_source_schema(request, a_list)
        if not schema:
            return None
        columns = [
            (c["column_name"], c["column_as"], c.get("column_source") or "table")
            for c in get_list_columns(request, a_list["project_id"], a_list["list_id"])
        ]
        # A GeoJSON list's SELECT carries its location under GEOMETRY_ALIAS,
        # the column the device draws each case from, as caselistgen does.
        geometry_kind = None
        if a_list.get("list_format") == "geojson":
            geometry_kind = geometry_columns(
                get_table_columns(
                    request,
                    a_list["source_project"],
                    a_list["source_form"],
                    a_list["source_table"],
                )
            ).get(a_list.get("geometry_column") or "")
            if geometry_kind is not None:
                columns = columns + [
                    (a_list["geometry_column"], GEOMETRY_ALIAS, "table")
                ]
        sql, headers = build_list_select(
            schema,
            a_list["source_table"],
            a_list["label_column"],
            columns,
            a_list.get("filter_sql"),
            active=a_list.get("list_active", 1),
            key_column=a_list.get("list_key_column"),
            symbolic=True,
        )
        return {
            "list_id": a_list["list_id"],
            "filename": a_list["list_filename"],
            "role": role,
            "repository": schema,
            "source_form": a_list["source_form"],
            "source_table": a_list["source_table"],
            "label_column": a_list["label_column"],
            "key_column": a_list.get("list_key_column"),
            "active": a_list.get("list_active", 1),
            "select": sql,
            "format": "geojson" if geometry_kind else "csv",
            "geometry": geometry_kind,
            "selector": consumer["selector_field"] if consumer else None,
            "link": bool(consumer["consumer_is_link"]) if consumer else False,
        }

    for a_list in published:
        if a_list["source_project"] == project_id and a_list["source_form"] == form_id:
            d = definition(a_list, "feeds")
            if d:
                definitions.append(d)
    consumers = {
        c["list_id"]: c for c in get_form_consumers(request, project_id, form_id)
    }
    by_filename = {a_list["list_filename"]: a_list for a_list in published}
    for a_file in get_form_files(request, project_id, form_id):
        a_list = by_filename.get(a_file["file_name"])
        if a_list is None:
            continue
        consumer = consumers.get(a_list["list_id"])
        d = definition(
            a_list, consumer["consumer_role"] if consumer else "reads", consumer
        )
        if d:
            definitions.append(d)
    return definitions


def get_repository_file(request, project_id, form_id, file_name):
    """The response serving a repository file to a device, 404 otherwise."""
    content = get_repository_file_content(request, project_id, form_id, file_name)
    if content is None:
        raise HTTPNotFound
    return response_stream(io.BytesIO(content), file_name, Response())


def repository_manifest_entries(request, user, project, project_id, form):
    """The manifest entries of the repository files, hashed by content so a
    merge or a new property changes what the device sees."""
    entries = []
    if not project_uses_registry(request, project_id):
        return entries
    for file_name in REPOSITORY_FILES:
        content = get_repository_file_content(request, project_id, form, file_name)
        if content is None:
            continue
        entries.append(
            {
                "filename": file_name,
                "hash": "md5:" + md5(content).hexdigest(),
                "downloadUrl": request.route_url(
                    "odkrepositoryfile",
                    userid=user,
                    projcode=project,
                    formid=form,
                    filename=file_name,
                ),
            }
        )
    return entries


def formlist_extension(form_data):
    """The fs: elements of a form's formList entry (pure): fs:repository, the
    schema, once the form has one -- forms that share it share the device's
    mirror; fs:parent, the form it will merge into, while a sub-version is
    still in testing; fs:geopoint, one per geopoint question, the list
    store_json_file stamps _geopoint from, so the device stamps the same."""
    extension = {}
    if form_data.get("form_schema"):
        extension["fs:repository"] = form_data["form_schema"]
    elif form_data.get("parent_form"):
        extension["fs:parent"] = form_data["parent_form"]
    geopoints = [
        g.strip()
        for g in (form_data.get("form_geopoint") or "").split(",")
        if g.strip()
    ]
    if geopoints:
        extension["fs:geopoint"] = geopoints
    return extension


# What the phones do with a form, in its formList entry
# (docs/form_lock/formshare_collect.md). Each value names the kind, so that
# another kind can come later: the apps read a value they do not know as
# these.
LOCK_DEVICE = "device"
LOGIN_ASSISTANT = "assistant"


def phone_settings(form_data, crowdsourcing):
    """The fs: elements of a form's formList entry that say what the phones do
    with it (pure), set on the form's Edit page and read at each form-list
    fetch, so that neither needs a new version:

    - fs:lock, "device", for a form locked on the phones (form_lock): the app
      asks for the phone's own unlock each time the form opens;
    - fs:requires_login, "assistant", for a crowdsourcing project's form that
      only its assistants send (form_requireslogin): the app signs one in
      before it sends. Never in another project, whose list is itself signed
      in.

    Nothing for any other form, so that its entry stays as it was."""
    settings = {}
    if form_data.get("form_lock") == 1:
        settings["fs:lock"] = LOCK_DEVICE
    if crowdsourcing and form_data.get("form_requireslogin") == 1:
        settings["fs:requires_login"] = LOGIN_ASSISTANT
    return settings


def get_manifest(request, user, project, project_id, form, assistant_uuid=None):
    """The form's manifest for the assistant asking (assistant_uuid, None in a
    crowdsourcing project): a list that serves each assistant their own cases
    carries the hash of theirs."""
    form_files = get_form_files(request, project_id, form)
    if form_files:
        file_array = []
        refreshed_lists = refresh_published_lists(
            request, project_id, form, form_files, assistant_uuid
        )
        if refreshed_lists:
            for a_form_file in form_files:
                if a_form_file["file_name"] in refreshed_lists:
                    a_form_file["file_md5"] = refreshed_lists[a_form_file["file_name"]]
        case_lookup_file, last_gen, case_type, case_selector = get_case_lookup_file(
            request, project_id, form
        )
        if case_lookup_file is not None:
            for file in form_files:
                if case_lookup_file == file["file_name"]:
                    generate_file = False
                    schema = get_case_schema(request, project_id)
                    log.info(
                        "File {} was generated last {}".format(
                            file["file_name"], last_gen
                        )
                    )
                    if last_gen is None:
                        generate_file = True
                    else:
                        last_submission_date = get_last_submission_date_from_schema(
                            request, schema
                        )
                        last_clean_date = get_last_clean_date_from_schema(
                            request, schema
                        )
                        case_form = get_case_form(request, project_id)
                        last_clean_date_in_logs = get_last_clean_date_from_log_history(
                            request, project_id, case_form
                        )
                        # A change in the second of the last generation counts,
                        # as for a published list. With "later than" alone, a
                        # case that arrived in that second stayed off the
                        # devices until another one arrived.
                        generate_file = list_is_stale(
                            last_gen,
                            last_submission_date,
                            last_clean_date,
                            last_clean_date_in_logs,
                        )
                    if generate_file:
                        log.info("Generating file {}".format(file["file_name"]))
                        # Taken before the file reads the cases, so one that
                        # arrives meanwhile counts as newer, and in whole
                        # seconds, as the dates it is compared with: MySQL
                        # rounds a fraction, and a stamp rounded up made a case
                        # of the same second look older than the file.
                        generated_on = datetime.datetime.now().replace(microsecond=0)
                        odk_dir = get_odk_path(request)
                        uid = str(uuid.uuid4())
                        paths = ["tmp", uid]
                        temp_dir = os.path.join(odk_dir, *paths)
                        os.makedirs(temp_dir)
                        paths = ["tmp", uid, file["file_name"]]
                        temp_csv = os.path.join(odk_dir, *paths)
                        if case_type == 4:
                            generated = generate_lookup_file(
                                request,
                                project_id,
                                schema,
                                temp_csv,
                                True,
                            )
                        else:
                            generated = generate_lookup_file(
                                request,
                                project_id,
                                schema,
                                temp_csv,
                                False,
                            )
                        if generated:
                            log.info("File {} generated".format(file["file_name"]))
                            try:
                                csv_file = open(temp_csv, "rb")
                                md5sum = md5(csv_file.read()).hexdigest()
                                added, message = add_file_to_form(
                                    request,
                                    project_id,
                                    form,
                                    file["file_name"],
                                    True,
                                    md5sum,
                                )
                                if added:
                                    csv_file.seek(0)
                                    bucket_id = project_id + form
                                    bucket_id = md5(
                                        bucket_id.encode("utf-8")
                                    ).hexdigest()
                                    store_file(
                                        request, bucket_id, file["file_name"], csv_file
                                    )
                                    csv_file.close()
                                    if case_selector:
                                        update_form(
                                            request,
                                            project_id,
                                            form,
                                            {"form_caseselectorlastgen": generated_on},
                                        )
                                    else:
                                        update_media_lastgen(
                                            request,
                                            project_id,
                                            form,
                                            file["file_name"],
                                            generated_on,
                                        )
                                    file_name = file["file_name"]
                                    file_array.append(
                                        {
                                            "filename": file_name,
                                            "hash": "md5:" + md5sum,
                                            "downloadUrl": request.route_url(
                                                "odkmediafile",
                                                userid=user,
                                                projcode=project,
                                                formid=form,
                                                fileid=file_name,
                                            ),
                                        }
                                    )
                                else:
                                    csv_file.close()
                                    file_name = file["file_name"]
                                    file_array.append(
                                        {
                                            "filename": file_name,
                                            "hash": "md5:" + file["file_md5"],
                                            "downloadUrl": request.route_url(
                                                "odkmediafile",
                                                userid=user,
                                                projcode=project,
                                                formid=form,
                                                fileid=file_name,
                                            ),
                                        }
                                    )
                            except Exception as e:
                                log.error(
                                    "Error while storing case lookup file for project {}. Error: {}".format(
                                        project_id, str(e)
                                    )
                                )
                                file_name = file["file_name"]
                                file_array.append(
                                    {
                                        "filename": file_name,
                                        "hash": "md5:" + file["file_md5"],
                                        "downloadUrl": request.route_url(
                                            "odkmediafile",
                                            userid=user,
                                            projcode=project,
                                            formid=form,
                                            fileid=file_name,
                                        ),
                                    }
                                )
                        else:
                            file_name = file["file_name"]
                            file_array.append(
                                {
                                    "filename": file_name,
                                    "hash": "md5:" + file["file_md5"],
                                    "downloadUrl": request.route_url(
                                        "odkmediafile",
                                        userid=user,
                                        projcode=project,
                                        formid=form,
                                        fileid=file_name,
                                    ),
                                }
                            )
                    else:
                        log.error(
                            "File {} will not be generated. Using stored file".format(
                                file["file_name"]
                            )
                        )
                        file_name = file["file_name"]
                        file_array.append(
                            {
                                "filename": file_name,
                                "hash": "md5:" + file["file_md5"],
                                "downloadUrl": request.route_url(
                                    "odkmediafile",
                                    userid=user,
                                    projcode=project,
                                    formid=form,
                                    fileid=file_name,
                                ),
                            }
                        )
                else:
                    file_name = file["file_name"]
                    plugin_form_file = None
                    plugin_file_generated = False
                    for a_plugin in plugins.PluginImplementations(
                        plugins.IFormFileGenerator
                    ):
                        plugin_form_file = a_plugin.generate_form_file(
                            request, user, project_id, form, file_name
                        )
                    if plugin_form_file is not None and os.path.exists(
                        plugin_form_file
                    ):
                        file_is_usable = True
                        if file_name.upper().find(".CSV") > 0:
                            file_is_usable = is_csv_usable(plugin_form_file)
                        if file_name.upper().find(".GEOJSON") > 0:
                            file_is_usable = is_geojson_usable(plugin_form_file)
                        file_stats = os.stat(plugin_form_file)
                        if file_stats.st_size > 0 and file_is_usable:
                            plugin_file = open(plugin_form_file, "rb")
                            md5sum = md5(plugin_file.read()).hexdigest()
                            if file["file_md5"] != md5sum:
                                added, message = add_file_to_form(
                                    request,
                                    project_id,
                                    form,
                                    file["file_name"],
                                    True,
                                    md5sum,
                                )
                                if added:
                                    plugin_file.seek(0)
                                    bucket_id = project_id + form
                                    bucket_id = md5(
                                        bucket_id.encode("utf-8")
                                    ).hexdigest()
                                    store_file(
                                        request,
                                        bucket_id,
                                        file["file_name"],
                                        plugin_file,
                                    )
                                    plugin_file.close()
                                    file_array.append(
                                        {
                                            "filename": file_name,
                                            "hash": "md5:" + md5sum,
                                            "downloadUrl": request.route_url(
                                                "odkmediafile",
                                                userid=user,
                                                projcode=project,
                                                formid=form,
                                                fileid=file_name,
                                            ),
                                        }
                                    )
                                    form_schema = get_form_schema(
                                        request, project_id, form
                                    )
                                    if form_schema is not None:
                                        lookup_type = is_file_a_lookup(
                                            request, project_id, form, file_name
                                        )
                                        if lookup_type != 0:
                                            if file_name.upper().find(".CSV") > 0:
                                                if is_csv_a_select(
                                                    request,
                                                    project_id,
                                                    form,
                                                    file["file_name"],
                                                    plugin_form_file,
                                                ):
                                                    form_xml_insert_file = (
                                                        get_form_xml_insert_file(
                                                            request, project_id, form
                                                        )
                                                    )
                                                    csv_data = pd.read_csv(
                                                        plugin_form_file,
                                                        keep_default_na=False,
                                                    )
                                                    (
                                                        result,
                                                        message,
                                                    ) = update_lookup_from_csv(
                                                        request,
                                                        user,
                                                        project_id,
                                                        form,
                                                        form_schema,
                                                        form_xml_insert_file,
                                                        file_name,
                                                        csv_data,
                                                        lookup_type,
                                                    )
                                                    error = not result
                                                    if error:
                                                        log.error(
                                                            "Error {} while updating lookup from file {}. "
                                                            "Schema {}".format(
                                                                message,
                                                                plugin_form_file,
                                                                form_schema,
                                                            )
                                                        )
                                            if file_name.upper().find(".GEOJSON") > 0:
                                                name, label = (
                                                    get_name_and_label_from_file(
                                                        request,
                                                        project_id,
                                                        form,
                                                        file_name,
                                                    )
                                                )
                                                file_ok, error_message = check_geojson(
                                                    request,
                                                    plugin_form_file,
                                                    name,
                                                    label,
                                                )
                                                if file_ok:
                                                    form_xml_insert_file = (
                                                        get_form_xml_insert_file(
                                                            request, project_id, form
                                                        )
                                                    )
                                                    result, message = (
                                                        update_lookup_from_geo_json(
                                                            request,
                                                            user,
                                                            project_id,
                                                            form,
                                                            form_schema,
                                                            form_xml_insert_file,
                                                            file_name,
                                                            plugin_form_file,
                                                        )
                                                    )
                                                else:
                                                    result = False
                                                    message = error_message
                                                if not result:
                                                    error = True
                                                    log.error(
                                                        "Error {} while updating lookup from file {}. "
                                                        "Schema {}".format(
                                                            message,
                                                            plugin_form_file,
                                                            form_schema,
                                                        )
                                                    )
                                    plugin_file_generated = True
                                else:
                                    plugin_file.close()
                    if not plugin_file_generated:
                        file_array.append(
                            {
                                "filename": file_name,
                                "hash": "md5:" + file["file_md5"],
                                "downloadUrl": request.route_url(
                                    "odkmediafile",
                                    userid=user,
                                    projcode=project,
                                    formid=form,
                                    fileid=file_name,
                                ),
                            }
                        )
        else:
            for file in form_files:
                file_name = file["file_name"]
                plugin_form_file = None
                plugin_file_generated = False
                for a_plugin in plugins.PluginImplementations(
                    plugins.IFormFileGenerator
                ):
                    plugin_form_file = a_plugin.generate_form_file(
                        request, user, project_id, form, file_name
                    )
                if plugin_form_file is not None and os.path.exists(plugin_form_file):
                    file_is_usable = True
                    if file_name.upper().find(".CSV") > 0:
                        file_is_usable = is_csv_usable(plugin_form_file)
                    if file_name.upper().find(".GEOJSON") > 0:
                        file_is_usable = is_geojson_usable(plugin_form_file)
                    file_stats = os.stat(plugin_form_file)
                    if file_stats.st_size > 0 and file_is_usable:
                        plugin_file = open(plugin_form_file, "rb")
                        md5sum = md5(plugin_file.read()).hexdigest()
                        if file["file_md5"] != md5sum:
                            added, message = add_file_to_form(
                                request,
                                project_id,
                                form,
                                file["file_name"],
                                True,
                                md5sum,
                            )
                            if added:
                                plugin_file.seek(0)
                                bucket_id = project_id + form
                                bucket_id = md5(bucket_id.encode("utf-8")).hexdigest()
                                store_file(
                                    request, bucket_id, file["file_name"], plugin_file
                                )
                                plugin_file.close()
                                file_array.append(
                                    {
                                        "filename": file_name,
                                        "hash": "md5:" + md5sum,
                                        "downloadUrl": request.route_url(
                                            "odkmediafile",
                                            userid=user,
                                            projcode=project,
                                            formid=form,
                                            fileid=file_name,
                                        ),
                                    }
                                )
                                form_schema = get_form_schema(request, project_id, form)
                                if form_schema is not None:
                                    lookup_type = is_file_a_lookup(
                                        request, project_id, form, file_name
                                    )
                                    if lookup_type != 0:
                                        if file_name.upper().find(".CSV") > 0:
                                            if is_csv_a_select(
                                                request,
                                                project_id,
                                                form,
                                                file["file_name"],
                                                plugin_form_file,
                                            ):
                                                form_xml_insert_file = (
                                                    get_form_xml_insert_file(
                                                        request, project_id, form
                                                    )
                                                )
                                                csv_data = pd.read_csv(
                                                    plugin_form_file,
                                                    keep_default_na=False,
                                                )
                                                (
                                                    result,
                                                    message,
                                                ) = update_lookup_from_csv(
                                                    request,
                                                    user,
                                                    project_id,
                                                    form,
                                                    form_schema,
                                                    form_xml_insert_file,
                                                    file_name,
                                                    csv_data,
                                                    lookup_type,
                                                )
                                                error = not result
                                                if error:
                                                    log.error(
                                                        "Error {} while updating lookup from file {}. "
                                                        "Schema {}".format(
                                                            message,
                                                            plugin_form_file,
                                                            form_schema,
                                                        )
                                                    )
                                        if file_name.upper().find(".GEOJSON") > 0:
                                            name, label = get_name_and_label_from_file(
                                                request, project_id, form, file_name
                                            )
                                            file_ok, error_message = check_geojson(
                                                request, plugin_form_file, name, label
                                            )
                                            if file_ok:
                                                form_xml_insert_file = (
                                                    get_form_xml_insert_file(
                                                        request, project_id, form
                                                    )
                                                )
                                                result, message = (
                                                    update_lookup_from_geo_json(
                                                        request,
                                                        user,
                                                        project_id,
                                                        form,
                                                        form_schema,
                                                        form_xml_insert_file,
                                                        file_name,
                                                        plugin_form_file,
                                                    )
                                                )
                                            else:
                                                result = False
                                                message = error_message
                                            if not result:
                                                error = True
                                                log.error(
                                                    "Error {} while updating lookup from file {}. "
                                                    "Schema {}".format(
                                                        message,
                                                        plugin_form_file,
                                                        form_schema,
                                                    )
                                                )
                                plugin_file_generated = True
                            else:
                                plugin_file.close()
                if not plugin_file_generated:
                    file_array.append(
                        {
                            "filename": file_name,
                            "hash": "md5:" + file["file_md5"],
                            "downloadUrl": request.route_url(
                                "odkmediafile",
                                userid=user,
                                projcode=project,
                                formid=form,
                                fileid=file_name,
                            ),
                        }
                    )
        file_array.extend(
            repository_manifest_entries(request, user, project, project_id, form)
        )
        # The project's logo, when it has one (processes/project_logo.py).
        file_array.extend(logo_manifest_entries(request, project_id, form_files))
        return generate_manifest(file_array)
    else:
        return generate_manifest(
            repository_manifest_entries(request, user, project, project_id, form)
            + logo_manifest_entries(request, project_id)
        )


def get_xml_form(request, project, form):
    xml_file = get_form_xml_file(request, project, form)
    if xml_file is not None:
        content_type, content_enc = mimetypes.guess_type(xml_file)
        file_name = os.path.basename(xml_file)
        response = FileResponse(
            xml_file, request=request, content_type=content_type, cache_max_age=0
        )
        encoded_name = quote(file_name.encode("utf-8"), safe="")
        response.content_disposition = "attachment; filename*=UTF-8''" + encoded_name
        return response
    else:
        return None


def get_media_file(request, project_id, form_id, file_id, assistant_uuid=None):
    """A form's media file. A published list that serves each assistant their
    own cases is answered with the variant of the assistant asking
    (formshare.md 3.8), under the list's name: the manifest gave its hash."""
    if form_file_exists(request, project_id, form_id, file_id):
        list_data = get_published_list_by_filename(request, project_id, file_id)
        if (
            list_data is not None
            and (list_data.get("list_filter_mode") or "all") != "all"
        ):
            schema = get_list_source_schema(request, list_data)
            if schema:
                clause = caller_clause(
                    request, project_id, list_data, schema, assistant_uuid
                )
                file_name = variant_file_name(list_data, variant_key(clause))
                stream = get_stream(request, project_id, file_name)
                if stream is None:
                    # A device that did not ask for the manifest first: the
                    # variant is made now. One the manifest made is served as
                    # it is, so that its hash is the one the manifest gave.
                    _, file_name = refresh_list_variant(
                        request, project_id, list_data, schema, clause
                    )
                    if file_name is not None:
                        stream = get_stream(request, project_id, file_name)
                if stream is None:
                    raise HTTPNotFound
                return response_stream(stream, file_id, Response())
    return retrieve_form_file(request, project_id, form_id, file_id)


def get_submission_file(request, project, form, submission):
    odk_dir = get_odk_path(request)
    form_directory = get_form_directory(request, project, form)
    if form_directory is not None:
        path = os.path.join(
            odk_dir, *["forms", form_directory, "submissions", submission + ".json"]
        )
        if os.path.isfile(path):
            content_type, content_enc = mimetypes.guess_type(path)
            file_name = os.path.basename(path)
            response = FileResponse(
                path, request=request, content_type=content_type, cache_max_age=0
            )
            encoded_name = quote(file_name.encode("utf-8"), safe="")
            response.content_disposition = (
                "attachment; filename*=UTF-8''" + encoded_name
            )
            return response
        else:
            raise HTTPNotFound()
    else:
        raise HTTPNotFound()


def merge_versions(
    request,
    odk_dir,
    xform_directory,
    a_create,
    a_insert,
    b_create,
    b_insert,
    survey_data_columns,
    ignore_string=None,
):
    """Runs mergeversions over a new version (A) and the repository it merges
    into (B), writing C and the diff into A's merging_files.

    It also rewrites A's manifest, the one beside A's create.xml, to follow
    C, as merging_files/manifest.xml (-m, -M; rstools.md 36.5), which the
    merge task makes the form's own. A merge keeps every column of a split
    table where B has it, whatever A's own split says, so A's own manifest
    can send an answer to a table that does not hold it, and JSONToMySQL
    then refuses the whole submission. -a makes that certain for a wide
    form whose repository was built before it: the column takes room in
    A's first table, and A splits a little earlier than B. The check writes
    it too, so that a manifest the tool cannot rewrite stops the merge
    there.
    """
    odk_tools_merge_versions = os.path.join(
        request.registry.settings["odktools.path"],
        *["utilities", "mergeVersions", "mergeversions"]
    )
    merge_directory = os.path.join(
        odk_dir, *["forms", xform_directory, "merging_files"]
    )
    if not os.path.exists(merge_directory):
        os.makedirs(merge_directory)
    args = [
        odk_tools_merge_versions,
        "-a " + a_create,
        "-b " + b_create,
        "-A " + a_insert,
        "-B " + b_insert,
        "-c "
        + os.path.join(
            odk_dir, *["forms", xform_directory, "merging_files", "create.xml"]
        ),
        "-C "
        + os.path.join(
            odk_dir, *["forms", xform_directory, "merging_files", "insert.xml"]
        ),
        "-d "
        + os.path.join(
            odk_dir, *["forms", xform_directory, "merging_files", "create.sql"]
        ),
        "-D "
        + os.path.join(
            odk_dir, *["forms", xform_directory, "merging_files", "insert.sql"]
        ),
        "-s",
        "-o "
        + os.path.join(
            odk_dir, *["forms", xform_directory, "merging_files", "output.xml"]
        ),
        "-t m",
        "-p {}".format(survey_data_columns),
    ]
    if ignore_string is not None:
        args.append("-i " + ignore_string)
    a_manifest = os.path.join(os.path.dirname(a_create), "manifest.xml")
    c_manifest = os.path.join(
        odk_dir, *["forms", xform_directory, "merging_files", "manifest.xml"]
    )
    if os.path.exists(a_manifest):
        args.append("-m " + a_manifest)
        args.append("-M " + c_manifest)
    else:  # pragma: no cover
        # Both callers build A with create_repository first, which writes
        # the manifest (-f). Nor may an earlier check's be taken for this one
        if os.path.exists(c_manifest):
            os.remove(c_manifest)
        log.warning(
            "{} has no manifest beside it: the merge cannot rewrite it to follow "
            "the repository's split".format(a_create)
        )

    log.info(" ".join(args))

    p = Popen(args, stdout=PIPE, stderr=PIPE)
    stdout, stderr = p.communicate()
    if p.returncode == 0:
        return 0, " ".join(args)
    else:
        return p.returncode, stdout.decode()


def apply_registry_links(request, project, form, create_xml_file, create_file):
    """Wires a form's list consumers into its schema at repository build.

    Because a published list is generated *after* the form is built, the form
    is converted against a placeholder file, so RSTools cannot infer a
    select_one_from_file column's type and emits it as int -- which cannot even
    hold the rowuuid the device stores. So for every consumer this retypes the
    selector to the source's rowuuid and adds a foreign key to
    ``<source>.<table>(rowuuid)`` ON DELETE RESTRICT. The one consumer marked
    the case link additionally gets the membership trigger (via the maintable
    creator_* / block_trigger attributes RSTools reads), making the form a
    child of that table -- the equivalent of the classic case follow-up.

    All of it is expressed as create.xml attributes and realised by one
    createFromXML run, so a form with no consumers is left untouched.
    docs/formshare_case_management/formshare.md section 3.4.
    """
    sources = get_consumer_sources(request, project, form)
    if not sources:
        return 0, ""
    tree = etree.parse(create_xml_file)
    root = tree.getroot()
    # Read the rowuuid type of each distinct source once. rowuuid is a control
    # column RSTools writes, not a form field, so it is read from the built
    # source schema rather than the dictionary.
    # Keyed by schema.table.column: rowuuid for a row list, the key column for
    # a value list (whose selector holds a value and only needs its type).
    key_types = {}
    for a_source in sources:
        ref = a_source["source_schema"] + "." + a_source["source_table"]
        key_column = a_source.get("key_column") or "rowuuid"
        cache_key = ref + "." + key_column
        if cache_key not in key_types:
            key_row = request.dbsession.execute(
                "SELECT DATA_TYPE, CHARACTER_MAXIMUM_LENGTH "
                "FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = :s "
                "AND TABLE_NAME = :t AND COLUMN_NAME = :c",
                {
                    "s": a_source["source_schema"],
                    "t": a_source["source_table"],
                    "c": key_column,
                },
            ).fetchone()
            if key_row is None:
                return 1, "The source table {} has no {} column".format(ref, key_column)
            key_types[cache_key] = (key_row[0], str(key_row[1] or 80))
    # The foreign keys enforce existence (MySQL 1452) and protect the source
    # (ON DELETE RESTRICT); the active case link additionally gets a membership
    # trigger. All of it is create.xml attributes, realised by one
    # createFromXML run. docs/formshare_case_management/formshare.md section 3.4.
    applied, message = apply_link_attributes(root, sources, key_types)
    if not applied:
        return 1, message
    if not os.path.exists(create_xml_file + ".case.bk"):
        shutil.copy(create_xml_file, create_xml_file + ".case.bk")
    tree.write(
        create_xml_file, pretty_print=True, xml_declaration=True, encoding="utf-8"
    )
    create_from_xml = os.path.join(
        request.registry.settings["odktools.path"],
        *["utilities", "createFromXML", "createfromxml"]
    )
    args = [create_from_xml, "-i " + create_xml_file, "-o " + create_file]
    proc = Popen(args, stdout=PIPE, stderr=PIPE)
    stdout, stderr = proc.communicate()
    if proc.returncode != 0:
        log.error(
            "Registry links createFromXML error {}. Message: {}. Command: {}".format(
                proc.returncode,
                stdout.decode() + " - " + stderr.decode(),
                " ".join(args),
            )
        )
        return (
            proc.returncode,
            stdout.decode() + " - " + stderr.decode() + " - " + " ".join(args),
        )
    return 0, ""


def link_merge_child(
    request, project, old_form, new_form, new_create_file, new_create_sql
):
    """Gives a new version the list links of the version it replaces, in the
    create.xml that mergeversions is about to compare.

    The repository a new version merges into was built on its parent's links:
    the selectors were retyped to the source's rowuuid and given a foreign
    key, and the case link's selector carries the membership trigger. The
    fresh jxformtomysql run that precedes a merge knows none of that and
    emits the same selectors as plain ints, and mergeversions -- which
    compares the two files field by field -- refuses the type change. Applying
    the links to the new file first makes the two shapes agree, which is what
    the classic case block in check_merge does for a classic follow-up.

    Both check_merge (the verdict on the form's page) and RepositoryMergeForm
    (the merge itself) regenerate the file, so both call this. The consumers
    are inherited first (a no-op after AddNewForm did it at upload) and synced
    to the fields the new version actually has; a version that dropped or
    changed its case link is refused with the reason, because merging it
    would strand the trigger on a column the form no longer fills, or leave
    the form pointing at rows the schema does not guard.

    Returns (0, "") or (1, translated message).
    docs/formshare_case_management/formshare.md section 3.6b.
    """
    _ = request.translate
    inherit_consumers(request, project, old_form, new_form)
    inherit_properties(request, project, old_form, new_form)
    sync_form_consumers(
        request,
        project,
        new_form,
        get_fields_from_table_in_file(new_create_file, "maintable"),
    )
    parent_link = get_case_link_consumer(request, project, old_form)
    child_link = get_case_link_consumer(request, project, new_form)
    if parent_link is not None and (
        child_link is None or child_link["list_id"] != parent_link["list_id"]
    ):
        return 1, _(
            "The new version must select its cases from the same list as the "
            'version it replaces ("{}"), which is its case link. A new version '
            "cannot change the case link."
        ).format(parent_link["list_id"])
    return apply_registry_links(
        request, project, new_form, new_create_file, new_create_sql
    )


def create_repository(
    request,
    user,
    project,
    form,
    odk_dir,
    xform_directory,
    primary_key,
    discard_testing_data,
    survey_data_columns,
    choices_data_columns,
    default_language=None,
    other_languages=None,
    for_merging=False,
):
    jxform_to_mysql = os.path.join(
        request.registry.settings["odktools.path"], *["JXFormToMysql", "jxformtomysql"]
    )
    _ = request.translate
    form_data = get_form_data(request, project, form)
    survey_file = get_form_survey_file(request, project, form)
    if survey_file is not None:
        # A form that encrypts answers gets a repository -- or a new
        # version of one -- only in a project with a key to seal them with
        # (formshare.md 6.6). Asked before anything runs, so that nothing is
        # built that could take no submission.
        marked = survey_marks(survey_file)
        if marked and get_active_project_key(request, project) is None:
            return KEY_NEEDED, marked
        args = [
            jxform_to_mysql,
            "-j " + survey_file,
            "-t maintable",
            "-v " + primary_key,
            # maintable gets _assigned_to, the assistant a case is assigned
            # to (formshare.md 3.8): every repository, so that any list may
            # serve each assistant the cases assigned to them
            "-a",
            "-c "
            + os.path.join(
                odk_dir, *["forms", xform_directory, "repository", "create.sql"]
            ),
            "-C "
            + os.path.join(
                odk_dir, *["forms", xform_directory, "repository", "create.xml"]
            ),
            "-i "
            + os.path.join(
                odk_dir, *["forms", xform_directory, "repository", "insert.sql"]
            ),
            "-D "
            + os.path.join(
                odk_dir, *["forms", xform_directory, "repository", "drop.sql"]
            ),
            "-I "
            + os.path.join(
                odk_dir, *["forms", xform_directory, "repository", "insert.xml"]
            ),
            "-m "
            + os.path.join(
                odk_dir, *["forms", xform_directory, "repository", "metadata.sql"]
            ),
            "-f "
            + os.path.join(
                odk_dir, *["forms", xform_directory, "repository", "manifest.xml"]
            ),
            "-y " + survey_data_columns,
            "-s " + choices_data_columns,
        ]

        if other_languages is not None:
            args.append("-l '" + other_languages + "'")
        if default_language is not None:
            args.append("-d '" + default_language + "'")
        args.append(
            "-T "
            + os.path.join(
                odk_dir, *["forms", xform_directory, "repository", "iso639.sql"]
            )
        )
        args.append(
            "-e "
            + os.path.join(odk_dir, *["forms", xform_directory, "repository", "temp"])
        )
        args.append("-L")
        args.append("-o m")

        # Append all media files

        media_files = get_media_files(request, project, form)
        tmp_uid = str(uuid.uuid4())
        target_dir = os.path.join(odk_dir, *["tmp", tmp_uid])
        os.makedirs(target_dir)
        for media_file in media_files:
            store_file_in_directory(
                request, project, form, media_file.file_name, target_dir
            )
        # A published list is regenerated from its source on every manifest
        # pull, so the attached copy is only a snapshot. Handing that snapshot
        # to jxformtomysql makes RSTools freeze it into a lookup table
        # (lkp<selector>) and point the selector at it -- wrong twice over: the
        # list is dynamic, and the case link needs the selector to reference
        # the *source* table's rowuuid, not a copy. A header-only file keeps
        # the select external (selecttype 3, no lookup), which is the state
        # apply_registry_links expects and the state a placeholder gives.
        # A GeoJSON list's copy becomes a FeatureCollection without features,
        # its equivalent since rstools.md section 27 (2026-10-07); an older
        # jxformtomysql refuses that with 28 (geojson_without_features says
        # why). Only the build's temp copy is emptied; the stored attachment
        # the device downloads is untouched.
        registry_files = {
            a_list["list_filename"]
            for a_list in get_project_published_lists(request, project)
        }
        for a_name in registry_files:
            a_copy = os.path.join(target_dir, a_name)
            if not os.path.exists(a_copy):
                continue
            if a_name.endswith(".geojson"):
                with io.open(a_copy, "w", encoding="utf-8") as list_copy:
                    list_copy.write(EMPTY_FEATURE_COLLECTION)
                continue
            with io.open(a_copy, "r", encoding="utf-8") as list_copy:
                header = list_copy.readline()
            with io.open(a_copy, "w", encoding="utf-8") as list_copy:
                list_copy.write(header)
        path = os.path.join(odk_dir, *["tmp", tmp_uid, "*.*"])
        files = glob.glob(path)
        if files:
            for aFile in files:
                args.append(aFile)
        p = Popen(args, stdout=PIPE, stderr=PIPE)
        stdout, stderr = p.communicate()

        log.info(" ".join(args))
        args_create = args

        if p.returncode == 0:
            if not for_merging:
                if default_language is None:
                    root = etree.fromstring(machine_xml(stdout))
                    language_array = root.findall(".//ODKlanguage")
                    if language_array:
                        return 3, machine_xml(stdout)

                update_form_repository_info(
                    request,
                    project,
                    form,
                    {
                        "form_pkey": primary_key,
                        "form_deflang": default_language,
                        "form_othlangs": other_languages,
                        "form_surveycolumns": survey_data_columns,
                        "form_choicescolumns": choices_data_columns,
                    },
                )

                schema = "FS_" + str(uuid.uuid4()).replace("-", "_")
                create_file = os.path.join(
                    odk_dir, *["forms", xform_directory, "repository", "create.sql"]
                )
                insert_file = os.path.join(
                    odk_dir, *["forms", xform_directory, "repository", "insert.sql"]
                )
                create_xml_file = os.path.join(
                    odk_dir, *["forms", xform_directory, "repository", "create.xml"]
                )
                insert_xml_file = os.path.join(
                    odk_dir, *["forms", xform_directory, "repository", "insert.xml"]
                )

                # If it is a case form and its follow up, activate or deactivate then
                # we modify the create XML file to:
                # - Link the form_caseselector of the form with the form_pkey of the creator form.
                # - For activate and deactivate, Indicate in the maintable of the form
                #   information that we need to create an after insert trigger to activate or deactivate a case.
                # - Then we call createFromXML to generate a new SQL file with such changes
                if form_data["form_case"] == 1 and form_data["form_casetype"] > 1:
                    form_creator = get_case_form(request, project)
                    form_creator_data = get_form_data(request, project, form_creator)
                    # Which column of the creator a follow-up points at: the
                    # case identifier the project owner nominated. The native
                    # case-management registry will link on rowuuid instead
                    # (docs/formshare_case_management/), but that arrives with
                    # the registry, not before.
                    link_field = form_creator_data["form_pkey"]
                    creator_pkey_data = get_field_details(
                        request,
                        project,
                        form_creator,
                        "maintable",
                        link_field,
                    )
                    tree = etree.parse(create_xml_file)
                    root = tree.getroot()
                    table = root.find(".//table[@name='maintable']")
                    if form_data["form_casetype"] >= 2:
                        table.set("case_followup", "true")
                        if form_data["form_casetype"] > 2:
                            table.set("case_action", "true")
                        table.set(
                            "creator_table",
                            form_creator_data["form_schema"] + ".maintable",
                        )
                        table.set("creator_field", link_field)
                        table.set("selector_field", form_data["form_caseselector"])
                        table.set(
                            "block_trigger", "T" + str(uuid.uuid4()).replace("-", "_")
                        )
                        if form_data["form_casetype"] > 2:
                            table.set(
                                "action_trigger",
                                "T" + str(uuid.uuid4()).replace("-", "_"),
                            )
                            if form_data["form_casetype"] == 3:
                                table.set("case_action_type", "deactivate")
                            else:
                                table.set("case_action_type", "activate")
                    if table is not None:
                        field = root.find(
                            ".//field[@name='" + form_data["form_caseselector"] + "']"
                        )
                        if field is not None:
                            field.set("type", creator_pkey_data["field_type"])
                            field.set("size", str(creator_pkey_data["field_size"]))
                            field.set(
                                "rtable",
                                form_creator_data["form_schema"] + ".maintable",
                            )
                            field.set("rfield", link_field)
                            field.set(
                                "rname", "fk_" + str(uuid.uuid4()).replace("-", "_")
                            )
                            field.set("rlookup", "false")
                            field.set("on_delete", "RESTRICT")
                            # Save the changes in the XML Create file
                            if not os.path.exists(create_xml_file + ".case.bk"):
                                shutil.copy(
                                    create_xml_file, create_xml_file + ".case.bk"
                                )
                            tree.write(
                                create_xml_file,
                                pretty_print=True,
                                xml_declaration=True,
                                encoding="utf-8",
                            )
                            # Run CreateFromXML
                            create_from_xml = os.path.join(
                                request.registry.settings["odktools.path"],
                                *["utilities", "createFromXML", "createfromxml"]
                            )
                            args = [
                                create_from_xml,
                                "-i " + create_xml_file,
                                "-o " + create_file,
                            ]
                            p = Popen(args, stdout=PIPE, stderr=PIPE)
                            stdout, stderr = p.communicate()
                            if p.returncode != 0:
                                log.error(
                                    "Case createFromXML error {}. Message: {}. Command: {}".format(
                                        p.returncode,
                                        stdout.decode() + " - " + stderr.decode(),
                                        " ".join(args),
                                    )
                                )
                                return (
                                    p.returncode,
                                    stdout.decode()
                                    + " - "
                                    + stderr.decode()
                                    + " - "
                                    + " ".join(args),
                                )
                        else:
                            log.error(
                                "The selector field {} was not found in {}".format(
                                    form_data["form_caseselector"], create_xml_file
                                )
                            )
                            return (
                                1,
                                "The selector field {} was not found in {}".format(
                                    form_data["form_caseselector"], create_xml_file
                                ),
                            )
                    else:
                        log.error(
                            "Main table was not found in {}".format(create_xml_file)
                        )
                        return (
                            1,
                            "Main table was not found in {}".format(create_xml_file),
                        )

                # A form that consumes a published list marked as the case link
                # becomes a child of that list's source table. This is the
                # native case-management equivalent of the classic block above
                # and is mutually exclusive with it: a registry follow-up is not
                # a classic case form, so form_case is 0 and the block above did
                # nothing. docs/formshare_case_management/formshare.md section 3.4.
                if not (form_data["form_case"] == 1 and form_data["form_casetype"] > 1):
                    # Reconcile the stored consumers with what the form now
                    # references, then wire them in. Sync here as well as in the
                    # UI so a build always reflects the current form even if the
                    # owner never opened the case-links page.
                    sync_form_consumers(
                        request,
                        project,
                        form,
                        get_fields_from_table_in_file(create_xml_file, "maintable"),
                    )
                    link_code, link_message = apply_registry_links(
                        request, project, form, create_xml_file, create_file
                    )
                    if link_code != 0:
                        return link_code, link_message

                formshare_create_repository = True
                cnf_file = request.registry.settings["mysql.cnf"]
                for a_plugin in plugins.PluginImplementations(plugins.IRepository):
                    formshare_create_repository = a_plugin.before_creating_repository(
                        request,
                        user,
                        project,
                        form,
                        cnf_file,
                        create_file,
                        insert_file,
                        schema,
                    )
                    break
                if formshare_create_repository:
                    # Calls the Celery task
                    task = create_database_repository(
                        request,
                        user,
                        project,
                        form,
                        odk_dir,
                        xform_directory,
                        schema,
                        primary_key,
                        cnf_file,
                        create_file,
                        insert_file,
                        create_xml_file,
                        insert_xml_file,
                        " ".join(args_create),
                        discard_testing_data,
                    )
                    form_data = {"form_reptask": task}
                    update_form(request, project, form, form_data)
                    for a_plugin in plugins.PluginImplementations(plugins.IRepository):
                        a_plugin.on_creating_repository(
                            request, user, project, form, task
                        )
                else:  # pragma: no cover because we cannot test both at the same time
                    custom_task = None
                    for a_plugin in plugins.PluginImplementations(plugins.IRepository):
                        custom_task = a_plugin.custom_repository_process(
                            request,
                            user,
                            project,
                            form,
                            odk_dir,
                            xform_directory,
                            schema,
                            primary_key,
                            cnf_file,
                            create_file,
                            insert_file,
                            create_xml_file,
                            " ".join(args),
                        )
                        break  # Only one plugin implementing custom_repository_process will be called

                    form_data = {"form_reptask": custom_task}
                    update_form(request, project, form, form_data)
                    for a_plugin in plugins.PluginImplementations(plugins.IRepository):
                        a_plugin.on_creating_repository(
                            request, user, project, form, custom_task
                        )

                return 0, ""
            else:
                update_form_repository_info(
                    request,
                    project,
                    form,
                    {
                        "form_pkey": primary_key,
                        "form_deflang": default_language,
                        "form_othlangs": other_languages,
                    },
                )
                if default_language is not None:
                    df_language = default_language.replace(")", "|")
                    df_language = df_language.replace("(", "")
                    parts = df_language.split("|")
                    root = etree.fromstring(machine_xml(stdout))
                    language_array = root.findall(".//ODKlanguage")  # language
                    language_found = False
                    if language_array:
                        for a_language in language_array:
                            if (
                                a_language.get("description", "").lower()
                                == parts[1].lower()
                            ):
                                language_found = True
                                break
                    if not language_found:
                        lng_message = _(
                            'The language "{}" is missing in this version of the form '
                            'and cannot be merged.\n\nUse the "Fix language" button to set the languages '
                            "in this version of the ODK Form.".format(parts[1])
                        )
                        if parts[1] == "default":
                            lng_message = (
                                lng_message
                                + "\n\n"
                                + _(
                                    'The language called "default" appears when you have a '
                                    '"label" without indicating a language. '
                                    'For example if you had a column called "label" '
                                    'and another called "label:English (es)" then "default" '
                                    'refers to the language of "label" which was not '
                                    "indicated in the previous version of this ODK Form."
                                    '\n\nIn this new version you added the language to the "label" therefore "default" '
                                    "does not exists"
                                )
                            )
                        return 22, lng_message
                else:
                    root = etree.fromstring(machine_xml(stdout))
                    language_array = root.findall(".//ODKlanguage")  # language
                    if language_array:
                        return 23, _(
                            "This version of the form is in multiple languages but the previous one "
                            'was not and therefore and cannot be merged.\n\nUse the "Fix language" '
                            "button to set the languages in this version of the ODK Form."
                        )

                return 0, ""
        else:
            if p.returncode == 1 or p.returncode < 0:
                return (
                    p.returncode,
                    stdout.decode() + " - " + stderr.decode() + " - " + " ".join(args),
                )
            else:
                return p.returncode, stdout.decode()
    else:
        return -1, "Form data cannot be found"


def move_media_files(odk_dir, xform_directory, src_submission, trg_submission):
    source_path = os.path.join(
        odk_dir, *["forms", xform_directory, "submissions", src_submission, "*.*"]
    )
    target_path = os.path.join(
        odk_dir, *["forms", xform_directory, "submissions", trg_submission]
    )
    files = glob.glob(source_path)
    for file in files:
        try:
            shutil.move(file, target_path)
        except Exception as e:
            log.error(
                "moveMediaFiles. Error moving from "
                + src_submission
                + " to "
                + trg_submission
                + " . Message: "
                + str(e)
            )


def set_rowuuid_from_meta(submission_data):
    """Adopts a device-minted rowuuid as the row's rowuuid.

    A client that mints the row identity on the device (FormShare Collect,
    through KotlinRosa) sends it as meta/rowuuid. Taking it as the rowuuid
    gives the row one identity instead of two: JSONToMySQL stores an explicit
    rowuuid, and the unique index on that column then makes a resend of the
    same submission collide rather than insert a second row.

    Does nothing when the key is absent or empty, which is every submission
    from a client that does not mint it -- those rows keep the server-minted
    default, exactly as before.
    """
    row_uuid = str(submission_data.get("meta/rowuuid", "") or "").strip()
    if row_uuid:
        submission_data["rowuuid"] = row_uuid


def get_directory_size(path):
    total = 0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            entries = os.scandir(current)
        except OSError:
            continue
        with entries:
            for entry in entries:
                try:
                    # is_dir/is_file use the type readdir already returned, so
                    # they are free; only entry.stat() costs a syscall.
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        total += entry.stat(follow_symlinks=False).st_size
                except OSError:
                    continue
    return total


def store_json_file(
    request,
    submission_id,
    temp_json_file,
    json_file,
    ordered_json_file,
    odk_dir,
    xform_directory,
    schema,
    user,
    project,
    form,
    assistant_uuid,
):
    _ = request.translate
    # What the form encrypts: its answers arrive sealed (store_submission,
    # store_json_submission), and a resend is recognised without them.
    marks = manifest_marks(odk_dir, xform_directory)
    if schema is not None:
        if schema != "":
            # Add the controlling fields to the JSON file
            project_code = get_project_code_from_id(request, user, project)
            original_file = ordered_json_file.replace(".ordered.json", ".original.json")
            shutil.copyfile(temp_json_file, original_file)
            with open(temp_json_file, "r") as f:
                submission_data = json.load(f)
                # The stamp: what FormShare adds to a submission's JSON before
                # JSONToMySQL. The device library (RSTools kotlinrstools,
                # Stamp.apply, transcribed in RSTools' tests/golden.py) adds
                # the same so its mirror holds what the repository holds. A
                # key added or removed here must be added or removed there
                # (docs/formshare_case_management/rstools.md, 6.8).
                submission_data["_submitted_by"] = get_assistant_login(
                    request, assistant_uuid
                )
                # A case is assigned to whoever registers it (formshare.md
                # 3.8). A revision reloads this JSON; one that edits a case
                # takes the case's assignee instead (push_revision)
                submission_data["_assigned_to"] = submission_data["_submitted_by"]
                submission_data["_submitted_date"] = datetime.datetime.now().isoformat()
                submission_data["_user_id"] = user
                submission_data.pop("_version", "")
                submission_data.pop("_id", "")
                submission_data["_submission_id"] = submission_id
                submission_data["_project_code"] = project_code
                submission_data["_active"] = 1
                set_rowuuid_from_meta(submission_data)
                geopoint_variables = get_form_geopoints(request, project, form)
                if geopoint_variables:
                    for geopoint_variable in geopoint_variables:
                        if geopoint_variable in submission_data.keys():
                            submission_data[geopoint_variable] = submission_data[
                                geopoint_variable
                            ].replace("\\n", " ")
                            submission_data[geopoint_variable] = submission_data[
                                geopoint_variable
                            ].replace("\n", " ")
                            if submission_data[geopoint_variable] != "":
                                submission_data["_geopoint"] = submission_data[
                                    geopoint_variable
                                ]
                                parts = submission_data["_geopoint"].split(" ")
                                if len(parts) >= 4:
                                    submission_data["_latitude"] = parts[0]
                                    submission_data["_longitude"] = parts[1]
                                    submission_data["_elevation"] = parts[2]
                                    submission_data["_precision"] = parts[3]
                                else:
                                    if len(parts) == 3:
                                        submission_data["_latitude"] = parts[0]
                                        submission_data["_longitude"] = parts[1]
                                        submission_data["_elevation"] = parts[2]
                                    else:
                                        if len(parts) == 2:
                                            submission_data["_latitude"] = parts[0]
                                            submission_data["_longitude"] = parts[1]
                                if len(parts) >= 2:
                                    submission_data["_geolocation"] = {
                                        "lat": submission_data["_latitude"],
                                        "lon": submission_data["_longitude"],
                                    }
                                break  # Only one gps point is stored
                # pkey_variable = get_form_primary_key(request, project, form)
                # if pkey_variable is not None:
                #     if geopoint_variable in submission_data.keys():
                #         submission_data["_geopoint"] = submission_data[geopoint_variable]

            with open(temp_json_file, "w") as outfile:
                json_string = json.dumps(submission_data, indent=4, ensure_ascii=False)
                outfile.write(json_string)

            # Second we pass the temporal JSON to jQ to order its elements
            # this will help later on if we want to compare between JSONs
            # print("Calling JQ for submission {}".format(submission_id))
            args = ["jq", "-S", ".", temp_json_file]

            final = open(ordered_json_file, "w")
            p = Popen(args, stdout=final, stderr=PIPE)
            stdout, stderr = p.communicate()
            final.close()
            if p.returncode == 0:
                try:
                    shutil.copyfile(temp_json_file, json_file)
                    os.remove(temp_json_file)
                except Exception as e:
                    log.error(
                        "XMLToJSON error. Temporary file "
                        + temp_json_file
                        + " might not exist! Error: "
                        + str(e)
                    )
                    return 1, ""

                # Get the MD5Sum of the JSON file and looks for it in the submissions
                # This will get an exact match that will not move into the database
                if marks:
                    with open(original_file, "r") as a_file:
                        original_md5 = submission_digest(json.load(a_file))
                else:
                    original_md5 = md5(open(original_file, "rb").read()).hexdigest()
                md5sum = md5(open(json_file, "rb").read()).hexdigest()
                sameas = get_submission_data(request, project, form, original_md5)
                if sameas is None:
                    # Third we try to move the JSON data into the database
                    mysql_user = request.registry.settings["mysql.user"]
                    mysql_password = request.registry.settings["mysql.password"]
                    mysql_host = request.registry.settings["mysql.host"]
                    mysql_port = request.registry.settings["mysql.port"]
                    log_file_name = os.path.splitext(json_file)[0] + ".xml"
                    uuid_file_name = os.path.splitext(json_file)[0] + ".log"
                    log_file = os.path.join(
                        odk_dir,
                        *[
                            "forms",
                            xform_directory,
                            "submissions",
                            "logs",
                            os.path.basename(log_file_name),
                        ]
                    )
                    uuid_file = os.path.join(
                        odk_dir,
                        *["forms", xform_directory, "submissions", uuid_file_name]
                    )
                    maps_directory = os.path.join(
                        odk_dir, *["forms", xform_directory, "submissions", "maps"]
                    )
                    manifest_file = os.path.join(
                        odk_dir,
                        *["forms", xform_directory, "repository", "manifest.xml"]
                    )
                    args = []
                    json_to_mysql = os.path.join(
                        request.registry.settings["odktools.path"],
                        *["JSONToMySQL", "jsontomysql"]
                    )
                    args.append(json_to_mysql)
                    args.append("-H " + mysql_host)
                    args.append("-P " + mysql_port)
                    args.append("-u " + mysql_user)
                    args.append("-p " + mysql_password)
                    args.append("-s " + schema)
                    args.append("-o " + log_file)
                    args.append("-j " + json_file)
                    args.append("-M " + maps_directory)
                    args.append("-m " + manifest_file)
                    args.append("-U " + uuid_file)
                    args.append("-O m")
                    args.append("-w")
                    # The project's public key whenever it has one: jsontomysql
                    # seals with it what a marked column receives in clear,
                    # and refuses a marked form without it.
                    public_key = get_active_project_key(request, project)
                    if public_key is not None:
                        args.append("-k " + public_key)
                    elif marks:
                        log.error(
                            "Submission {} of {} cannot be loaded: the form "
                            "encrypts answers and project {} has no key".format(
                                submission_id, form, project
                            )
                        )
                        return 1, ""

                    json_file_name = os.path.basename(json_file)
                    json_file_base = os.path.splitext(json_file_name)[0]
                    submission_files = os.path.join(
                        odk_dir,
                        *[
                            "forms",
                            xform_directory,
                            "submissions",
                            json_file_base,
                            "*.osm",
                        ]
                    )
                    files = glob.glob(submission_files)
                    if files:
                        for file in files:
                            args.append(file)
                    # log.error(" ".join(args))

                    continue_processing = True
                    for a_plugin in plugins.PluginImplementations(
                        plugins.IJSONSubmission
                    ):
                        continue_processing, message = (
                            a_plugin.before_storing_submission(
                                request,
                                user,
                                project,
                                form,
                                assistant_uuid,
                                json_file,
                            )
                        )
                        if not continue_processing:
                            break
                    if not continue_processing:
                        return 1, message

                    # print(
                    #     "Calling JSONToMySQL for submission {} {}".format(
                    #         submission_id, " ".join(args)
                    #     )
                    # )
                    p = Popen(args, stdout=PIPE, stderr=PIPE)
                    stdout, stderr = p.communicate()
                    # An error 2 is an SQL error that goes to the logs
                    if p.returncode == 0 or p.returncode == 2:

                        # Account the submission media
                        submission_directory = os.path.join(
                            odk_dir,
                            *[
                                "forms",
                                xform_directory,
                                "submissions",
                                submission_id,
                            ]
                        )
                        bytes_used = get_directory_size(submission_directory)

                        # Account the original submission from Collect
                        submission_file = os.path.join(
                            odk_dir,
                            *[
                                "forms",
                                xform_directory,
                                "submissions",
                                submission_id + ".xml",
                            ]
                        )
                        if os.path.exists(submission_file):
                            file_stats = os.stat(submission_file)
                            bytes_used = bytes_used + file_stats.st_size

                        # Account the original JSON transformation
                        submission_file = os.path.join(
                            odk_dir,
                            *[
                                "forms",
                                xform_directory,
                                "submissions",
                                submission_id + ".original.json",
                            ]
                        )
                        if os.path.exists(submission_file):
                            file_stats = os.stat(submission_file)
                            bytes_used = bytes_used + file_stats.st_size

                        # Account the ordered JSON transformation
                        submission_file = os.path.join(
                            odk_dir,
                            *[
                                "forms",
                                xform_directory,
                                "submissions",
                                submission_id + ".ordered.json",
                            ]
                        )
                        if os.path.exists(submission_file):
                            file_stats = os.stat(submission_file)
                            bytes_used = bytes_used + file_stats.st_size

                        # Account the JSON transformation
                        submission_file = os.path.join(
                            odk_dir,
                            *[
                                "forms",
                                xform_directory,
                                "submissions",
                                submission_id + ".json",
                            ]
                        )
                        if os.path.exists(submission_file):
                            file_stats = os.stat(submission_file)
                            bytes_used = bytes_used + file_stats.st_size

                        # print("Storing submission {}".format(submission_id))
                        if form_has_crowdsourcing(request, project, form):
                            assistant_uuid = None
                        added, message = add_submission(
                            request,
                            project,
                            form,
                            assistant_uuid,
                            submission_id,
                            md5sum,
                            original_md5,
                            p.returncode,
                            bytes_used,
                        )

                        if not added:
                            log.error(
                                "FormShare was not able to store submission {}. Error: {}".format(
                                    submission_id, message
                                )
                            )
                            return 1, message

                        if p.returncode == 0:
                            # The submission's ODK audit goes into its
                            # repository before any plugin hears of its
                            # media: one may move the file off the disk, and
                            # the data quality checks read the rows
                            # (processes/odk_audit.py)
                            load_audit(
                                request.dbsession.get_bind(),
                                schema,
                                submission_id,
                                audit_file_of(odk_dir, xform_directory, submission_id),
                                marks,
                                public_key,
                            )

                        media_path = os.path.join(
                            odk_dir,
                            *[
                                "forms",
                                xform_directory,
                                "submissions",
                                submission_id,
                                "*.*",
                            ]
                        )
                        files = glob.glob(media_path)
                        for file in files:
                            for a_plugin in plugins.PluginImplementations(
                                plugins.IMediaSubmission
                            ):
                                a_plugin.after_storing_media_in_repository(
                                    request,
                                    user,
                                    project,
                                    form,
                                    assistant_uuid,
                                    submission_id,
                                    json_file,
                                    file,
                                )

                        if p.returncode == 2:
                            log.error(
                                "Submission ID {} did not enter the repository. Command executed: {}".format(
                                    submission_id, " ".join(args)
                                )
                            )
                            added, message = add_json_log(
                                request,
                                project,
                                form,
                                submission_id,
                                json_file,
                                log_file,
                                1,
                                assistant_uuid,
                                masked_command(args),
                            )
                            if not added:
                                log.error(message)
                                return 1, message
                        else:
                            # An older version of a form whose repository a
                            # merge gave _assigned_to does not map it, so the
                            # load left the case unassigned: it goes to whoever
                            # registered it, as every case does (formshare.md
                            # 3.8)
                            if not manifest_assigns_cases(manifest_file):
                                assign_case_to_registrar(
                                    request, schema, main_rowuuid_of(uuid_file)
                                )
                            # The form's actions run now, before anything
                            # answers the device, over the rows the load just
                            # wrote (actions-api.md; formshare.md 3.3). A
                            # failure is recorded beside the load errors and
                            # never touches the submission.
                            run_after_load(
                                request,
                                project,
                                form,
                                schema,
                                submission_id,
                                uuid_file,
                                submission_data.get("_submitted_by", ""),
                                instance_id=submission_data.get("meta/instanceID"),
                            )
                            # Add the JSON to the Elastic Search index but only submissions without error

                            index_data = {
                                "_submitted_date": submission_data.get(
                                    "_submitted_date", ""
                                ),
                                "_xform_id_string": submission_data.get(
                                    "_xform_id_string", ""
                                ),
                                "_submitted_by": submission_data.get(
                                    "_submitted_by", ""
                                ),
                                "_user_id": submission_data.get("_user_id", ""),
                                "_project_code": submission_data.get(
                                    "_project_code", ""
                                ),
                                "_geopoint": submission_data.get("_geopoint", ""),
                            }
                            if submission_data.get("_geolocation", "") != "":
                                index_data["_geolocation"] = submission_data.get(
                                    "_geolocation", ""
                                )
                            # Every location of the main table, for the map
                            # (processes/geometry.py).
                            add_location(
                                index_data,
                                submission_data,
                                get_form_geoshapes(request, project, form),
                                get_form_geopoints(request, project, form),
                            )
                            add_dataset(
                                request.registry.settings,
                                project,
                                form,
                                submission_id,
                                index_data,
                            )
                            # Add the inserted records in the record index
                            with open(uuid_file) as f:
                                lines = f.readlines()
                                for line in lines:
                                    parts = line.split(",")
                                    add_record(
                                        request.registry.settings,
                                        project,
                                        form,
                                        submission_id,
                                        schema,
                                        parts[0],
                                        parts[1].replace("\n", ""),
                                    )

                        for a_plugin in plugins.PluginImplementations(
                            plugins.IJSONSubmission
                        ):
                            a_plugin.after_processing_submission_in_repository(
                                request,
                                user,
                                project,
                                form,
                                assistant_uuid,
                                submission_id,
                                p.returncode,
                                json_file,
                            )

                        # A return code of 2 means the submission was accepted but did
                        # not enter the repository: a trigger or another constraint
                        # rejected it, and it is now in the JSON logs to be cleaned.
                        # Hand a message back so the enumerator is told rather than
                        # left believing the record was stored.
                        if p.returncode == 2:
                            return p.returncode, _(
                                "This submission could not be stored and has been sent "
                                "to the logs. A colleague will contact you to fix it."
                            )

                        return p.returncode, ""
                    else:
                        log.error(
                            "JSONToMySQL error. Inserting "
                            + json_file
                            + ". Error: "
                            + stdout.decode()
                            + "-"
                            + stderr.decode()
                            + ". Command line: "
                            + " ".join(args)
                        )
                        return 1, ""
                else:
                    log.error(
                        "Submission {} is the same as {}.".format(
                            submission_id, sameas.submission_id
                        )
                    )
                    # If the MD5Sum is the same then add it to the submission table
                    # indicating the "sameas" field. Any media files of the
                    # duplicated submission moves to the "sameas" submission.
                    # This will fix the issue when the media files are so big
                    # that multiple posts are done by ODK Collect for the same
                    # submission

                    if form_has_crowdsourcing(request, project, form):
                        assistant_uuid = None

                    if (
                        request.registry.settings.get(
                            "store_submission_same_as", "True"
                        )
                        == "True"
                    ):
                        added, message = add_submission_same_as(
                            request,
                            project,
                            form,
                            assistant_uuid,
                            submission_id,
                            md5sum,
                            0,
                            sameas.submission_id,
                        )
                        if not added:
                            log.error(message)
                            return 1, message

                    media_path = os.path.join(
                        odk_dir,
                        *["forms", xform_directory, "submissions", submission_id, "*.*"]
                    )
                    files = glob.glob(media_path)
                    for file in files:
                        for a_plugin in plugins.PluginImplementations(
                            plugins.IMediaSubmission
                        ):
                            a_plugin.after_storing_media_in_repository(
                                request,
                                user,
                                project,
                                form,
                                assistant_uuid,
                                sameas.submission_id,
                                json_file,
                                file,
                            )

                    move_media_files(
                        odk_dir, xform_directory, submission_id, sameas.submission_id
                    )

                    # A later part of a submission Collect sent in parts may
                    # bring its audit, now with the first part's files
                    # (processes/odk_audit.py)
                    if any(os.path.basename(a_file) == AUDIT_FILE for a_file in files):
                        load_audit(
                            request.dbsession.get_bind(),
                            schema,
                            sameas.submission_id,
                            audit_file_of(
                                odk_dir, xform_directory, sameas.submission_id
                            ),
                            marks,
                            get_active_project_key(request, project) if marks else None,
                        )

                    # Account for the media files
                    submission_directory = os.path.join(
                        odk_dir,
                        *[
                            "forms",
                            xform_directory,
                            "submissions",
                            sameas.submission_id,
                        ]
                    )
                    bytes_used = get_directory_size(submission_directory)

                    # Account the XML from Collect
                    submission_file = os.path.join(
                        odk_dir,
                        *[
                            "forms",
                            xform_directory,
                            "submissions",
                            sameas.submission_id + ".xml",
                        ]
                    )
                    if os.path.exists(submission_file):
                        file_stats = os.stat(submission_file)
                        bytes_used = bytes_used + file_stats.st_size

                    # Account the original JSON transformation
                    submission_file = os.path.join(
                        odk_dir,
                        *[
                            "forms",
                            xform_directory,
                            "submissions",
                            sameas.submission_id + ".original.json",
                        ]
                    )
                    if os.path.exists(submission_file):
                        file_stats = os.stat(submission_file)
                        bytes_used = bytes_used + file_stats.st_size

                    # Account the ordered JSON transformation
                    submission_file = os.path.join(
                        odk_dir,
                        *[
                            "forms",
                            xform_directory,
                            "submissions",
                            sameas.submission_id + ".ordered.json",
                        ]
                    )
                    if os.path.exists(submission_file):
                        file_stats = os.stat(submission_file)
                        bytes_used = bytes_used + file_stats.st_size

                    # Account the JSON transformation
                    submission_file = os.path.join(
                        odk_dir,
                        *[
                            "forms",
                            xform_directory,
                            "submissions",
                            sameas.submission_id + ".json",
                        ]
                    )
                    if os.path.exists(submission_file):
                        file_stats = os.stat(submission_file)
                        bytes_used = bytes_used + file_stats.st_size

                    update_submission_size(request, sameas.submission_id, bytes_used)

                    for a_plugin in plugins.PluginImplementations(
                        plugins.IJSONSubmission
                    ):
                        a_plugin.after_processing_submission_in_repository(
                            request,
                            user,
                            project,
                            form,
                            assistant_uuid,
                            sameas.submission_id,
                            0,
                            json_file,
                        )

                    return 0, ""
            else:
                log.error(
                    "jQ error. Converting "
                    + temp_json_file
                    + "  to "
                    + json_file
                    + ". Error: "
                    + "-"
                    + stderr.decode()
                    + ". Command line: "
                    + " ".join(args)
                )
                return 1, ""
        else:
            log.error(
                "Schema is black while processing submission {} in form {} of project {}".format(
                    submission_id, form, project
                )
            )
    else:
        # print("Submission ID {} will not go into the repository".format(submission_id))
        # We compare the MD5Sum of the testing submissions so the
        # media files are stored in the proper way if ODK Collect
        # send the media files in separate submissions when such
        # file are so big that separation is required
        try:
            shutil.move(temp_json_file, json_file)
            original_file = json_file.replace(".json", ".original")
            shutil.copyfile(json_file, original_file)
            project_code = get_project_code_from_id(request, user, project)
            with open(json_file, "r") as f:
                submission_data = json.load(f)
                submission_data["_submitted_by"] = get_assistant_login(
                    request, assistant_uuid
                )
                # Assigned to whoever registers it, as at a repository's load
                submission_data["_assigned_to"] = submission_data["_submitted_by"]
                submission_data["_submitted_date"] = datetime.datetime.now().isoformat()
                submission_data["_user_id"] = user
                submission_data["_submission_id"] = submission_id
                submission_data["_project_code"] = project_code
                geopoint_variables = get_form_geopoints(request, project, form)
                if geopoint_variables:
                    for geopoint_variable in geopoint_variables:
                        if geopoint_variable in submission_data.keys():
                            submission_data[geopoint_variable] = submission_data[
                                geopoint_variable
                            ].replace("\\n", " ")
                            submission_data[geopoint_variable] = submission_data[
                                geopoint_variable
                            ].replace("\n", " ")
                            if submission_data[geopoint_variable] != "":
                                submission_data["_geopoint"] = submission_data[
                                    geopoint_variable
                                ]
                                parts = submission_data["_geopoint"].split(" ")
                                if len(parts) >= 4:
                                    submission_data["_latitude"] = parts[0]
                                    submission_data["_longitude"] = parts[1]
                                    submission_data["_elevation"] = parts[2]
                                    submission_data["_precision"] = parts[3]
                                else:
                                    if len(parts) == 3:
                                        submission_data["_latitude"] = parts[0]
                                        submission_data["_longitude"] = parts[1]
                                        submission_data["_elevation"] = parts[2]
                                    else:
                                        if len(parts) == 2:
                                            submission_data["_latitude"] = parts[0]
                                            submission_data["_longitude"] = parts[1]
                                if len(parts) >= 2:
                                    submission_data["_geolocation"] = {
                                        "lat": submission_data["_latitude"],
                                        "lon": submission_data["_longitude"],
                                    }
                                break  # Only one gps point will be stored

            submission_exists = None
            submissions_path = os.path.join(
                odk_dir, *["forms", xform_directory, "submissions", "*.original"]
            )
            files = glob.glob(submissions_path)

            def testing_digest(a_path):
                if marks:
                    with open(a_path, "r") as a_file:
                        return submission_digest(json.load(a_file))
                return md5(open(a_path, "rb").read()).hexdigest()

            md5sum = testing_digest(original_file)
            for aFile in files:
                if aFile != original_file:
                    if md5sum == testing_digest(aFile):
                        submission_exists = aFile
                        break

            if submission_exists is None:
                # Adds the dataset to the Elastic Search index
                index_data = {
                    "_submitted_date": submission_data.get("_submitted_date", ""),
                    "_xform_id_string": submission_data.get("_xform_id_string", ""),
                    "_submitted_by": submission_data.get("_submitted_by", ""),
                    "_user_id": submission_data.get("_user_id", ""),
                    "_project_code": submission_data.get("_project_code", ""),
                    "_geopoint": submission_data.get("_geopoint", ""),
                }
                if submission_data.get("_geolocation", "") != "":
                    index_data["_geolocation"] = submission_data.get("_geolocation", "")
                # Every location of the main table, for the map
                # (processes/geometry.py).
                add_location(
                    index_data,
                    submission_data,
                    get_form_geoshapes(request, project, form),
                    get_form_geopoints(request, project, form),
                )
                add_dataset(
                    request.registry.settings,
                    project,
                    form,
                    submission_id,
                    index_data,
                )

                with open(json_file, "w") as outfile:
                    json_string = json.dumps(
                        submission_data, indent=4, ensure_ascii=False
                    )
                    outfile.write(json_string)

                media_path = os.path.join(
                    odk_dir,
                    *["forms", xform_directory, "submissions", submission_id, "*.*"]
                )
                files = glob.glob(media_path)
                for file in files:
                    for a_plugin in plugins.PluginImplementations(
                        plugins.IMediaSubmission
                    ):
                        a_plugin.after_storing_media_not_in_repository(
                            request,
                            user,
                            project,
                            form,
                            assistant_uuid,
                            submission_id,
                            json_file,
                            file,
                        )

                for a_plugin in plugins.PluginImplementations(plugins.IJSONSubmission):
                    a_plugin.after_processing_submission_not_in_repository(
                        request,
                        user,
                        project,
                        form,
                        assistant_uuid,
                        submission_id,
                        json_file,
                    )

            else:
                target_submission_id = os.path.basename(submission_exists)
                target_submission_id = target_submission_id.replace(".original", "")
                log.error(
                    "Submission {source} and {target} are the same. Moving media from {source} to {target}".format(
                        source=submission_id, target=target_submission_id
                    )
                )

                media_path = os.path.join(
                    odk_dir,
                    *["forms", xform_directory, "submissions", submission_id, "*.*"]
                )
                files = glob.glob(media_path)
                for file in files:
                    for a_plugin in plugins.PluginImplementations(
                        plugins.IMediaSubmission
                    ):
                        a_plugin.after_storing_media_not_in_repository(
                            request,
                            user,
                            project,
                            form,
                            assistant_uuid,
                            target_submission_id,
                            json_file,
                            file,
                        )

                move_media_files(
                    odk_dir, xform_directory, submission_id, target_submission_id
                )
                # Remove the submission files because already exist
                os.remove(original_file)
                os.remove(json_file)
                submission_path = os.path.join(
                    odk_dir, *["forms", xform_directory, "submissions", submission_id]
                )
                shutil.rmtree(submission_path)

                for a_plugin in plugins.PluginImplementations(plugins.IJSONSubmission):
                    a_plugin.after_processing_submission_not_in_repository(
                        request,
                        user,
                        project,
                        form,
                        assistant_uuid,
                        target_submission_id,
                        json_file,
                    )

            return 0, ""
        except Exception as e:
            log.error(
                "Store JSON error. Temporary file "
                + temp_json_file
                + " might not exist! Error: "
                + str(e)
            )
            return 1, ""


def convert_xml_to_json(
    odk_dir,
    xml_file,
    xform_directory,
    schema,
    xml_form_file,
    user,
    project,
    form,
    assistant_uuid,
    request,
):
    xml_to_json = os.path.join(
        request.registry.settings["odktools.path"], *["XMLtoJSON", "xmltojson"]
    )
    temp_json_file = xml_file.replace(".xml", ".tmp.json")
    ordered_json_file = xml_file.replace(".xml", ".ordered.json")
    json_file = xml_file.replace(".xml", ".json")
    submission_id = os.path.basename(xml_file)
    submission_id = submission_id.replace(".xml", "")

    # First we convert the XML to a temporal JSON
    args = [
        xml_to_json,
        "-i " + xml_file,
        "-o " + temp_json_file,
        "-x " + xml_form_file,
    ]
    # The XML holds its marked answers sealed already (store_submission).
    # xmltojson is given the manifest and the key all the same: it keeps an
    # envelope as it is, and would seal an answer FormShare had missed.
    if manifest_marks(odk_dir, xform_directory):
        public_key = get_active_project_key(request, project)
        if public_key is None:
            log.error(
                "Submission {} of {} cannot be converted: the form encrypts "
                "answers and project {} has no key".format(submission_id, form, project)
            )
            return 1, ""
        args.append(
            "-m "
            + os.path.join(
                odk_dir, *["forms", xform_directory, "repository", "manifest.xml"]
            )
        )
        args.append("-k " + public_key)
    p = Popen(args, stdout=PIPE, stderr=PIPE)

    # print("Calling xml_to_json: {}".format(" ".join(args)))
    stdout, stderr = p.communicate()
    if p.returncode == 0:
        continue_processing = 0
        for a_plugin in plugins.PluginImplementations(plugins.IJSONSubmission):
            continue_processing, message = a_plugin.before_processing_submission(
                request,
                user,
                project,
                form,
                assistant_uuid,
                temp_json_file,
            )
        if continue_processing == 0:
            stored, message = store_json_file(
                request,
                submission_id,
                temp_json_file,
                json_file,
                ordered_json_file,
                odk_dir,
                xform_directory,
                schema,
                user,
                project,
                form,
                assistant_uuid,
            )
            return stored, message
        else:
            return continue_processing, message
    else:
        log.error(
            "XMLToJSON error. Converting "
            + xml_file
            + "  to "
            + json_file
            + ". Error: "
            + stdout.decode()
            + "-"
            + stderr.decode()
            + ". Command line: "
            + " ".join(args)
        )
        return 1, ""


def store_json_submission(request, user, project, assistant_uuid):
    _ = request.translate
    odk_dir = get_odk_path(request)
    unique_id = uuid4()
    path = os.path.join(odk_dir, *["submissions", str(unique_id)])
    os.makedirs(path)
    json_file = ""
    json_raw = None
    audit_file = None
    audit_data = None
    for key in request.POST.keys():
        try:
            if key != "*isIncomplete*":
                filename = request.POST[key].filename
                if os.path.isabs(filename):
                    filename = os.path.basename(filename)
                slash_index = filename.find("\\")
                if slash_index >= 0:
                    filename = filename[slash_index + 1 :]
                if filename.upper().find(".JSON") >= 0:
                    filename = str(unique_id) + ".json"
                else:
                    if filename == "xml_submission_file":
                        filename = str(unique_id) + ".json"
                input_file = request.POST[key].file
                file_path = os.path.join(path, filename)
                input_file.seek(0)
                if file_path.upper().find(".JSON") >= 0:
                    # Kept in memory until the form is known, so that an
                    # answer it encrypts is sealed before the JSON is written
                    # anywhere (field encryption, formshare.md 5.2).
                    json_file = file_path
                    json_raw = input_file.read()
                elif filename == AUDIT_FILE:
                    # Kept in memory too: its old and new values are answers
                    # (processes/odk_audit.py)
                    audit_file = file_path
                    audit_data = input_file.read()
                else:
                    temp_file_path = file_path + "~"
                    with open(temp_file_path, "wb") as output_file:
                        shutil.copyfileobj(input_file, output_file)
                    os.rename(temp_file_path, file_path)
            else:
                log.error(
                    "Incomplete submission {} in project {} of user {} with assistant {}".format(
                        unique_id, project, user, assistant_uuid
                    )
                )
        except Exception as e:
            log.error(
                "Submission "
                + str(unique_id)
                + " has POST error key: "
                + key
                + " Error: "
                + str(e)
                + ". URL: "
                + request.url
            )
    if json_raw is not None:
        try:
            json_file_data = json.loads(json_raw)
        except ValueError as e:
            log.error("Submission {} is not JSON: {}".format(unique_id, str(e)))
            return False, 500, ""
        xform_id = json_file_data.get("_xform_id_string")
        form_data = None
        if xform_id is not None:
            form_data = get_form_data(request, project, xform_id)
        keep_json = True
        if form_data is not None:
            marks = manifest_marks(odk_dir, form_data["form_directory"])
            if marks:
                public_key = get_active_project_key(request, project)
                if public_key is None:
                    log.error(
                        "Submission {} to {} was refused: the form encrypts "
                        "answers and project {} has no key".format(
                            unique_id, xform_id, project
                        )
                    )
                    shutil.rmtree(path, ignore_errors=True)
                    return False, 403, no_key_message(_)
                # An API client may have sealed answers itself: they are
                # kept as they came.
                json_raw, sealed = seal_json_text(json_raw, marks, public_key)
                audit_data, _left_out = _sealed_audit(
                    unique_id, audit_data, marks, public_key
                )
        elif get_active_project_key(request, project) is not None:
            # A form FormShare does not know cannot say what it encrypts; in
            # a project that seals answers nothing of it is kept.
            keep_json = False
            shutil.rmtree(path, ignore_errors=True)
        if keep_json:
            with open(json_file, "wb") as json_output:
                json_output.write(json_raw)
            _write_audit(audit_file, audit_data)
        if xform_id is not None:
            if form_data is not None:
                if form_data["form_accsub"] == 1:
                    total, t1, t2 = get_dataset_stats_for_form(
                        request.registry.settings, project, xform_id
                    )
                    if (
                        total
                        >= int(request.registry.settings.get("maximum.testing", "200"))
                        and form_data["form_schema"] is None
                    ):
                        form_data["form_blocked"] = 1
                    if form_data["form_blocked"] == 0:
                        if assistant_has_form(
                            request, user, project, xform_id, assistant_uuid
                        ) or form_has_crowdsourcing(request, project, xform_id):

                            continue_processing = True
                            for a_plugin in plugins.PluginImplementations(
                                plugins.ISubmissionStorage
                            ):
                                processed = a_plugin.process_submission(
                                    request.registry.settings,
                                    unique_id,
                                    user,
                                    project,
                                    xform_id,
                                    assistant_uuid,
                                    form_data["form_directory"],
                                    form_data["form_schema"],
                                    form_data["form_xmlfile"],
                                )
                                if processed:
                                    continue_processing = False
                                    break
                            if not continue_processing:
                                log.error(
                                    "Submission {} has been processed by a plugin".format(
                                        unique_id
                                    )
                                )
                                return True, 201, ""

                            log.error(
                                "Submission {} has will be processed by FormShare".format(
                                    unique_id
                                )
                            )

                            media_path = os.path.join(
                                odk_dir,
                                *[
                                    "forms",
                                    form_data["form_directory"],
                                    "submissions",
                                    str(unique_id),
                                    "diffs",
                                ]
                            )
                            os.makedirs(media_path)
                            media_path = os.path.join(
                                odk_dir,
                                *[
                                    "forms",
                                    form_data["form_directory"],
                                    "submissions",
                                    str(unique_id),
                                ]
                            )
                            target_path = os.path.join(
                                odk_dir,
                                *["forms", form_data["form_directory"], "submissions"]
                            )
                            path = os.path.join(path, *["*.*"])
                            files = glob.glob(path)
                            json_file = ""
                            for file in files:
                                base_file = os.path.basename(file)
                                if base_file.upper().find(".JSON") >= 0:
                                    target_file = os.path.join(target_path, base_file)
                                    json_file = target_file
                                    shutil.move(file, target_file)

                            for file in files:
                                base_file = os.path.basename(file)
                                if base_file.upper().find(".JSON") < 0:
                                    target_file = os.path.join(media_path, base_file)
                                    shutil.move(file, target_file)

                            if json_file != "":
                                # ---------
                                temp_json_file = json_file.replace(".json", ".tmp.json")
                                shutil.copyfile(json_file, temp_json_file)
                                ordered_json_file = json_file.replace(
                                    ".json", ".ordered.json"
                                )
                                submission_id = os.path.basename(json_file)
                                submission_id = submission_id.replace(".json", "")
                                continue_processing = 0
                                for a_plugin in plugins.PluginImplementations(
                                    plugins.IJSONSubmission
                                ):
                                    (
                                        continue_processing,
                                        message,
                                    ) = a_plugin.before_processing_submission(
                                        request,
                                        user,
                                        project,
                                        xform_id,
                                        assistant_uuid,
                                        temp_json_file,
                                    )
                                if continue_processing == 0:
                                    res_code, message = store_json_file(
                                        request,
                                        submission_id,
                                        temp_json_file,
                                        json_file,
                                        ordered_json_file,
                                        odk_dir,
                                        form_data["form_directory"],
                                        form_data["form_schema"],
                                        user,
                                        project,
                                        xform_id,
                                        assistant_uuid,
                                    )
                                else:
                                    res_code = continue_processing
                                if res_code == 0:
                                    return True, 201, ""
                                else:
                                    if res_code == 1:
                                        return False, 500, ""
                                    else:
                                        # Accepted, but it did not enter the
                                        # repository: it is in the JSON logs to
                                        # be cleaned. message says so, and is
                                        # relayed to the enumerator.
                                        return True, 201, message
                            else:
                                return False, 404, ""
                        else:
                            log.error(
                                "Enumerator %s cannot submit data to %s",
                                assistant_uuid,
                                xform_id,
                            )
                            return False, 404, ""
                    else:
                        log.error(
                            "The form {} is blocked and cannot accept submissions at the moment".format(
                                xform_id
                            )
                        )
                        return False, 404, ""
                else:
                    log.error(
                        "The form {} does not accept submissions".format(xform_id)
                    )
                    return False, 404, ""
            else:
                log.error(
                    "Submission for ID %s does not exist in the database", xform_id
                )
                return False, 404, ""
        else:
            log.error("Submission does not have and ID")
            return False, 404, ""
    else:
        log.error("Submission does not have an JSON file")
        return False, 500, ""


class _Upload:
    """A part of a submission's POST, as a plugin reads one."""

    def __init__(self, filename, data):
        self.filename = filename
        self.file = io.BytesIO(data)


def post_with_sealed_xml(post, xml_key, sealed_xml):
    """A submission's POST with its XML in the form FormShare keeps: what the
    plugins that see a submission as it came (IRawSubmission) are given when
    the form encrypts answers, so that none of them sees one in clear."""
    return post_with_sealed_parts(post, {xml_key: sealed_xml})


def _sealed_audit(unique_id, audit_data, marks, public_key):
    """A received audit.csv as FormShare keeps it for a form that encrypts
    answers: (the bytes to keep, its marked values sealed, False), or (None,
    True) when it cannot be read. It is then not kept at all, since what it
    holds in clear could not be sealed. (None, False) when none was sent."""
    if audit_data is None:
        return None, False
    try:
        return seal_audit(audit_data, marks, public_key)[0], False
    except AuditFormatError as e:
        log.error(
            "The ODK audit of submission {} was not kept: it cannot be read, so "
            "the answers it holds could not be sealed. {}".format(unique_id, str(e))
        )
        return None, True


def _write_audit(audit_file, audit_data):
    """Writes a received audit.csv where the submission's other media are
    written as they arrive, whole or not at all."""
    if audit_file is None or audit_data is None:
        return
    temp_file_path = audit_file + "~"
    with open(temp_file_path, "wb") as output_file:
        output_file.write(audit_data)
    os.rename(temp_file_path, audit_file)


def post_with_sealed_parts(post, sealed, left_out=()):
    """A submission's POST with the parts FormShare seals as it keeps them:
    sealed maps a part to its sealed bytes (the XML, the ODK audit), and a
    part in left_out, which FormShare does not keep, is not handed on."""
    parts = {}
    for key in post.keys():
        if key in left_out:
            continue
        if key in sealed:
            parts[key] = _Upload(post[key].filename, sealed[key])
        else:
            parts[key] = post[key]
    return parts


# How a submission's XML is tidied before anything reads it. tidy breaks
# a line at column 68 unless told not to, and the break went into the
# answer: a long text answer reached the repository with a line break
# where the person typed a space ("they now walk\ntwo hours"). Wrapping
# also broke an envelope, which an XML that arrives sealed carries. It still
# folds a run of spaces into one.
TIDY_XML = ["tidy", "-xml", "-wrap", "0"]


def submitted_form_id(request, json_part=False):
    """The ODK form ID a submission names, read before anything of it is
    kept: in a crowdsourcing project, a form that requires a login asks the
    device to sign in before its submission is stored (ODKSubmissionView).

    The part read is the one store_submission takes for the XML, the root's
    id, or store_json_submission for the JSON (json_part), its
    _xform_id_string: the last whose file name holds .xml (.json), or is
    xml_submission_file. Each part is left at its start, for the store to
    read. None when no part names a form that can be read; the store then
    finds none either, or a form anyone sends."""
    extension = ".JSON" if json_part else ".XML"
    found = None
    for key in request.POST.keys():
        if key == "*isIncomplete*":
            continue
        filename = getattr(request.POST[key], "filename", None)
        if not filename:
            continue
        if os.path.isabs(filename):
            filename = os.path.basename(filename)
        slash_index = filename.find("\\")
        if slash_index >= 0:
            filename = filename[slash_index + 1 :]
        if filename.upper().find(extension) >= 0 or filename == "xml_submission_file":
            found = key
    if found is None:
        return None
    a_file = request.POST[found].file
    try:
        a_file.seek(0)
        data = a_file.read()
    finally:
        a_file.seek(0)
    try:
        if json_part:
            form_id = json.loads(data).get("_xform_id_string")
        else:
            # Before tidy, which store_submission runs first: what XML it
            # repairs is read as far as it can be
            root = etree.fromstring(
                data,
                etree.XMLParser(resolve_entities=False, no_network=True, recover=True),
            )
            form_id = root.get("id") if root is not None else None
    except (ValueError, AttributeError, etree.XMLSyntaxError):
        return None
    return form_id if isinstance(form_id, str) and form_id else None


def store_submission(request, user, project, assistant_uuid):
    _ = request.translate
    odk_dir = get_odk_path(request)
    unique_id = uuid4()
    path = os.path.join(odk_dir, *["submissions", str(unique_id)])
    os.makedirs(path)
    xml_file = ""
    xml_key = None
    xml_data = None
    audit_file = None
    audit_key = None
    audit_data = None
    submission_message = ""
    if request.registry.settings.get("log_submissions", "false").upper() == "TRUE":
        if not "*isIncomplete*" in request.POST.keys():
            submission_message = (
                "Received submission {}. user: {}, project: {}, assistant: {}. "
                "It contains the following files:\n".format(
                    unique_id, user, project, assistant_uuid
                )
            )
        else:
            submission_message = (
                "Received incomplete submission {}. user: {}, project: {}, assistant: {}. "
                "It contains the following files:\n".format(
                    unique_id, user, project, assistant_uuid
                )
            )
    for key in request.POST.keys():
        try:
            if key != "*isIncomplete*":
                filename = request.POST[key].filename
                if os.path.isabs(filename):
                    filename = os.path.basename(filename)
                slash_index = filename.find("\\")
                if slash_index >= 0:
                    filename = filename[slash_index + 1 :]
                if filename.upper().find(".XML") >= 0:
                    filename = str(unique_id) + ".xml"
                else:
                    if filename == "xml_submission_file":
                        filename = str(unique_id) + ".xml"
                if (
                    request.registry.settings.get("log_submissions", "false").upper()
                    == "TRUE"
                ):
                    submission_message = submission_message + filename + "\n"
                input_file = request.POST[key].file
                file_path = os.path.join(path, filename)
                input_file.seek(0)
                if file_path.upper().find(".XML") >= 0:
                    # Tidied through a pipe and kept in memory until the form
                    # is known: an answer the form encrypts is sealed before
                    # the XML is written anywhere (field encryption,
                    # formshare.md 5.1), so its clear text never reaches a
                    # file. tidy wraps nothing (-wrap 0), so an XML that
                    # arrives sealed -- an import, a device that seals --
                    # keeps its envelopes whole; wrapping broke them.
                    xml_file = file_path
                    xml_key = key
                    p = Popen(TIDY_XML, stdin=PIPE, stdout=PIPE, stderr=PIPE)
                    xml_data, stderr = p.communicate(input_file.read())
                    if p.returncode != 0:
                        log.error(
                            "Tidy error. Formatting "
                            + file_path
                            + ". Error: "
                            + "-"
                            + stderr.decode()
                            + ". Command line: "
                            + " ".join(TIDY_XML)
                        )
                        return False, 500, ""
                elif filename == AUDIT_FILE:
                    # Kept in memory until the form is known, as the XML is:
                    # with track-changes it holds every answer, and those the
                    # form encrypts are sealed before it is written
                    # (processes/odk_audit.py)
                    audit_file = file_path
                    audit_key = key
                    audit_data = input_file.read()
                else:
                    temp_file_path = file_path + "~"
                    with open(temp_file_path, "wb") as output_file:
                        shutil.copyfileobj(input_file, output_file)
                    # Now that the file is fully saved to disk move it into place.
                    os.rename(temp_file_path, file_path)
            else:
                log.error(
                    "Incomplete submission {} in project {} of user {} with assistant {}".format(
                        unique_id, project, user, assistant_uuid
                    )
                )
        except Exception as e:
            log.error(
                "Submission "
                + str(unique_id)
                + " has POST error key: "
                + key
                + " Error: "
                + str(e)
                + ". URL: "
                + request.url
            )
    if request.registry.settings.get("log_submissions", "false").upper() == "TRUE":
        submission_message = submission_message + "End of submission {}".format(
            unique_id
        )
        log.error(submission_message)
    if xml_data is not None:
        try:
            root = etree.fromstring(
                xml_data, etree.XMLParser(resolve_entities=False, no_network=True)
            )
        except etree.XMLSyntaxError as e:
            log.error("Submission {} is not XML: {}".format(unique_id, str(e)))
            return False, 500, ""
        xform_id = root.get("id")
        xform_version = root.get("version")
        form_data = None
        if xform_id is not None:
            form_data = get_form_data(request, project, xform_id, xform_version)
        posted = request.POST
        keep_xml = True
        if form_data is not None:
            marks = manifest_marks(odk_dir, form_data["form_directory"])
            if marks:
                public_key = get_active_project_key(request, project)
                if public_key is None:
                    # Nothing kept: sealing needs the project's key, and an
                    # answer the form encrypts is never written in clear.
                    log.error(
                        "Submission {} to {} was refused: the form encrypts "
                        "answers and project {} has no key".format(
                            unique_id, xform_id, project
                        )
                    )
                    shutil.rmtree(path, ignore_errors=True)
                    return False, 403, no_key_message(_)
                xml_data, sealed = seal_xml(xml_data, marks, public_key)
                sealed_parts = {xml_key: xml_data}
                audit_data, audit_left_out = _sealed_audit(
                    unique_id, audit_data, marks, public_key
                )
                if audit_data is not None:
                    sealed_parts[audit_key] = audit_data
                # The plugins that see a submission as it came get it sealed.
                posted = post_with_sealed_parts(
                    request.POST,
                    sealed_parts,
                    [audit_key] if audit_left_out else [],
                )
        elif get_active_project_key(request, project) is not None:
            # A form FormShare does not know cannot say what it encrypts; in
            # a project that seals answers nothing of it is kept.
            keep_xml = False
            shutil.rmtree(path, ignore_errors=True)
        if keep_xml:
            with open(xml_file, "wb") as xml_output:
                xml_output.write(xml_data)
            _write_audit(audit_file, audit_data)
        if xform_id is not None:
            if form_data is not None:
                if form_data["form_accsub"] == 1:
                    for a_plugin in plugins.PluginImplementations(
                        plugins.IRawSubmission
                    ):
                        a_plugin.process_submission(
                            request,
                            user,
                            project,
                            form_data,
                            assistant_uuid,
                            str(unique_id),
                            posted,
                        )
                    if form_data["form_schema"] is None:
                        total, t1, t2 = get_dataset_stats_for_form(
                            request.registry.settings, project, xform_id
                        )
                        if total >= int(
                            request.registry.settings.get("maximum.testing", "200")
                        ):
                            form_data["form_blocked"] = 1
                    if form_data["form_blocked"] == 0:
                        if assistant_has_form(
                            request, user, project, xform_id, assistant_uuid
                        ) or form_has_crowdsourcing(request, project, xform_id):

                            continue_processing = True
                            for a_plugin in plugins.PluginImplementations(
                                plugins.ISubmissionStorage
                            ):
                                processed = a_plugin.process_submission(
                                    request.registry.settings,
                                    unique_id,
                                    user,
                                    project,
                                    xform_id,
                                    assistant_uuid,
                                    form_data["form_directory"],
                                    form_data["form_schema"],
                                    form_data["form_xmlfile"],
                                )
                                if processed:
                                    continue_processing = False
                                    break
                            if not continue_processing:
                                log.error(
                                    "Submission {} has been processed by a plugin".format(
                                        unique_id
                                    )
                                )
                                return True, 201, ""

                            log.error(
                                "Submission {} will be processed by FormShare".format(
                                    unique_id
                                )
                            )

                            media_path = os.path.join(
                                odk_dir,
                                *[
                                    "forms",
                                    form_data["form_directory"],
                                    "submissions",
                                    str(unique_id),
                                    "diffs",
                                ]
                            )
                            os.makedirs(media_path)
                            media_path = os.path.join(
                                odk_dir,
                                *[
                                    "forms",
                                    form_data["form_directory"],
                                    "submissions",
                                    str(unique_id),
                                ]
                            )
                            target_path = os.path.join(
                                odk_dir,
                                *["forms", form_data["form_directory"], "submissions"]
                            )
                            path = os.path.join(path, *["*.*"])
                            files = glob.glob(path)
                            xml_file = ""
                            for file in files:
                                base_file = os.path.basename(file)
                                if base_file.upper().find(".XML") >= 0:
                                    target_file = os.path.join(target_path, base_file)
                                    xml_file = target_file
                                    shutil.move(file, target_file)

                            for file in files:
                                base_file = os.path.basename(file)
                                if base_file.upper().find(".XML") < 0:
                                    target_file = os.path.join(media_path, base_file)
                                    shutil.move(file, target_file)

                            if xml_file != "":
                                continue_processing = True
                                res_code = 0
                                for a_plugin in plugins.PluginImplementations(
                                    plugins.IXMLSubmission
                                ):
                                    (
                                        continue_processing,
                                        res_code,
                                    ) = a_plugin.before_processing_submission(
                                        request,
                                        user,
                                        project,
                                        xform_id,
                                        assistant_uuid,
                                        xml_file,
                                    )
                                if continue_processing:
                                    res_code, message = convert_xml_to_json(
                                        odk_dir,
                                        xml_file,
                                        form_data["form_directory"],
                                        form_data["form_schema"],
                                        form_data["form_xmlfile"],
                                        user,
                                        project,
                                        xform_id,
                                        assistant_uuid,
                                        request,
                                    )
                                    for a_plugin in plugins.PluginImplementations(
                                        plugins.IXMLSubmission
                                    ):
                                        a_plugin.after_processing_submission(
                                            request,
                                            user,
                                            project,
                                            xform_id,
                                            assistant_uuid,
                                            res_code,
                                            xml_file,
                                        )
                                if res_code == 0:
                                    return True, 201, ""
                                else:
                                    if res_code == 1:
                                        return False, 500, ""
                                    else:
                                        # Accepted, but it did not enter the
                                        # repository: it is in the JSON logs to
                                        # be cleaned. message says so, and is
                                        # relayed to the enumerator.
                                        return True, 201, message
                            else:
                                return False, 404, ""
                        else:
                            log.error(
                                "Enumerator %s cannot submit data to %s",
                                assistant_uuid,
                                xform_id,
                            )
                            return False, 404, ""
                    else:
                        log.error(
                            "The form {} is blocked and cannot accept submissions at the moment".format(
                                xform_id
                            )
                        )
                        return False, 404, ""
                else:
                    log.error(
                        "The form {} does not accept submissions".format(xform_id)
                    )
                    return False, 404, ""
            else:
                log.error(
                    "Submission for ID {} with version {} does not exist in the database".format(
                        xform_id, xform_version
                    )
                )
                return False, 404, ""
        else:
            log.error("Submission does not have and ID")
            return False, 404, ""
    else:
        log.error("Submission does not have an XML file")
        return False, 500, ""


def get_html_from_diff(request, project, form, submission, revision):
    odk_dir = get_odk_path(request)
    form_directory = get_form_directory(request, project, form)
    _ = request.translate
    diff_file = os.path.join(
        odk_dir,
        *[
            "forms",
            form_directory,
            "submissions",
            submission,
            "diffs",
            revision,
            revision + ".diff",
        ]
    )
    html_file = os.path.join(
        odk_dir,
        *[
            "forms",
            form_directory,
            "submissions",
            submission,
            "diffs",
            revision,
            revision + ".html",
        ]
    )

    if not os.path.exists(diff_file):
        message = (
            "Generating Diff HTML file error. Diff file for commit {} "
            "does not exist".format(diff_file)
        )
        log.error(message)
        return 1, _(
            "Generating Diff HTML file error. Diff file for such commit does not exist"
        )

    if not os.path.exists(html_file):
        args = ["diff2html", "-s", "side", "-o", "stdout", "-i", "file", diff_file]

        final = open(html_file, "w")
        p = Popen(args, stdout=final, stderr=PIPE)
        nada, stderr = p.communicate()
        final.close()
        if p.returncode == 0:
            soup = BeautifulSoup(open(html_file), "html.parser")
            for diff in soup.find_all("div", {"class": "d2h-files-diff"}):
                return 0, diff
            log.error(
                "BeautifulSoup was not able to find difference data in file {}".format(
                    html_file
                )
            )
            return 1, "BeautifulSoup was not able to find difference data"
        else:
            message = (
                "Generating HTML "
                + html_file
                + ". Error: "
                + "-"
                + stderr.decode()
                + ". Command line: "
                + " ".join(args)
            )
            log.error(message)
            return 1, message
    else:
        soup = BeautifulSoup(open(html_file), "html.parser")
        for diff in soup.find_all("div", {"class": "d2h-files-diff"}):
            return 0, diff
        log.error(
            "BeautifulSoup was not able to find difference data in file {}".format(
                html_file
            )
        )
        return 1, "BeautifulSoup was not able to find difference data"


def generate_diff(request, project, form_a, json_file_a, form_b, json_file_b):
    odk_dir = get_odk_path(request)
    form_directory_a = get_form_directory(request, project, form_a)
    form_directory_b = get_form_directory(request, project, form_b)
    file_a = os.path.join(
        odk_dir,
        *["forms", form_directory_a, "submissions", json_file_a + ".ordered.json"]
    )
    file_b = os.path.join(
        odk_dir,
        *["forms", form_directory_b, "submissions", json_file_b + ".ordered.json"]
    )

    diff_id = str(uuid.uuid4())
    temp_dir = os.path.join(odk_dir, *["tmp", diff_id])
    os.makedirs(temp_dir)
    diff_file = os.path.join(odk_dir, *["tmp", diff_id, diff_id + ".diff"])
    html_file = os.path.join(odk_dir, *["tmp", diff_id, diff_id + ".html"])

    args = ["diff", "-u", file_a, file_b]

    final = open(diff_file, "w")
    p = Popen(args, stdout=final, stderr=PIPE)
    nada, stderr = p.communicate()
    final.close()
    if p.returncode == 1:
        args = ["diff2html", "-s", "side", "-o", "stdout", "-i", "file", diff_file]

        final = open(html_file, "w")
        p = Popen(args, stdout=final, stderr=PIPE)
        nada, stderr = p.communicate()
        final.close()
        if p.returncode == 0:
            soup = BeautifulSoup(open(html_file), "html.parser")
            for diff in soup.find_all("div", {"class": "d2h-files-diff"}):
                return 0, diff
            return 0, ""
        else:
            message = (
                "Generating HTML "
                + html_file
                + ". Error: "
                + "-"
                + stderr.decode()
                + ". Command line: "
                + " ".join(args)
            )
            log.error(message)
            return 1, message
    else:
        if p.returncode != 0:
            message = (
                "DIFF Error. Comparing "
                + file_a
                + "  to "
                + file_b
                + ". Error: "
                + "-"
                + stderr.decode()
                + ". Command line: "
                + " ".join(args)
            )
            log.error(message)
            return 1, message
        else:
            return 1, "The files are the same"


def store_new_version(
    request, user, project, form, submission, assistant_uuid, sequence, new_file, notes
):
    odk_dir = get_odk_path(request)
    form_directory = get_form_directory(request, project, form)
    diff_path = os.path.join(
        odk_dir,
        *["forms", form_directory, "submissions", submission, "diffs", sequence]
    )
    try:
        os.makedirs(diff_path)
        current_file = os.path.join(
            odk_dir, *["forms", form_directory, "submissions", submission + ".json"]
        )
        backup_file = os.path.join(
            odk_dir,
            *[
                "forms",
                form_directory,
                "submissions",
                submission,
                "diffs",
                sequence,
                submission + ".json",
            ]
        )
        diff_file = os.path.join(
            odk_dir,
            *[
                "forms",
                form_directory,
                "submissions",
                submission,
                "diffs",
                sequence,
                sequence + ".diff",
            ]
        )
        try:
            shutil.copyfile(current_file, backup_file)
            temp_file_path = current_file + "~"
            try:
                # A person fixing a submission may type an answer the form
                # encrypts: it is sealed before it replaces the stored JSON
                # or goes into a diff (field encryption, formshare.md 5.4).
                new_data = new_file.read()
                marks = manifest_marks(odk_dir, form_directory)
                if marks:
                    public_key = get_active_project_key(request, project)
                    if public_key is None:
                        os.remove(backup_file)
                        return 1, no_key_message(request.translate)
                    new_data, sealed = seal_json_text(new_data, marks, public_key)
                with open(temp_file_path, "wb") as output_file:
                    output_file.write(new_data)
                os.remove(current_file)
                os.rename(temp_file_path, current_file)

                args = ["diff", "-u", backup_file, current_file]

                final = open(diff_file, "w")
                p = Popen(args, stdout=final, stderr=PIPE)
                nada, stderr = p.communicate()
                final.close()
                if p.returncode == 1:
                    update_json_status(request, project, form, submission, 3)
                    added, message = add_json_history(
                        request,
                        project,
                        form,
                        submission,
                        sequence,
                        3,
                        assistant_uuid,
                        notes,
                    )
                    if not added:
                        return 1, message

                    return 0, ""
                else:
                    shutil.copyfile(backup_file, current_file)
                    if p.returncode != 0:
                        message = (
                            "DIFF Error. Comparing "
                            + current_file
                            + "  to "
                            + backup_file
                            + ". Error: "
                            + "-"
                            + stderr.decode()
                            + ". Command line: "
                            + " ".join(args)
                        )
                        log.error(message)
                        return 1, message
                    else:
                        return 1, "The files are the same"
            except Exception as e:
                log.error(str(e))
                if not os.path.exists(current_file):
                    shutil.copyfile(backup_file, current_file)
                return 1, "Cannot save new submission"
        except Exception as e:
            log.error(str(e))
            return 1, "Cannot create backup of current submission"
    except Exception as e:
        log.error(str(e))
        return 1, "Cannot created path for submission"


def restore_from_revision(request, project, form, submission, sequence):
    dok_dir = get_odk_path(request)
    form_directory = get_form_directory(request, project, form)
    current_file = os.path.join(
        dok_dir, *["forms", form_directory, "submissions", submission + ".json"]
    )
    backup_file = os.path.join(
        dok_dir,
        *[
            "forms",
            form_directory,
            "submissions",
            submission,
            "diffs",
            sequence,
            submission + ".json",
        ]
    )
    try:
        shutil.copyfile(backup_file, current_file)
        return 0, ""
    except Exception as e:
        log.error(str(e))
        return 1, "Cannot restore from revision " + sequence


def push_revision(request, user, project, form, submission):
    odk_dir = get_odk_path(request)
    form_directory = get_form_directory(request, project, form)
    schema = get_form_schema(request, project, form)
    current_file = os.path.join(
        odk_dir, *["forms", form_directory, "submissions", submission + ".json"]
    )

    # Third we try to move the JSON data into the database
    mysql_user = request.registry.settings["mysql.user"]
    mysql_password = request.registry.settings["mysql.password"]
    mysql_host = request.registry.settings["mysql.host"]
    mysql_port = request.registry.settings["mysql.port"]
    log_file = os.path.join(
        odk_dir, *["forms", form_directory, "submissions", "logs", submission + ".xml"]
    )

    maps_directory = os.path.join(
        odk_dir, *["forms", form_directory, "submissions", "maps"]
    )
    manifest_file = os.path.join(
        odk_dir, *["forms", form_directory, "repository", "manifest.xml"]
    )
    uuid_file = os.path.join(
        odk_dir, *["forms", form_directory, "submissions", submission + ".log"]
    )

    args = []
    json_to_mysql = os.path.join(
        request.registry.settings["odktools.path"], *["JSONToMySQL", "jsontomysql"]
    )

    with open(current_file, "r") as f:
        submission_data = json.load(f)
        try:
            submission_data["_geopoint"] = submission_data["_geopoint"].replace(
                "\\n", " "
            )
            submission_data["_geopoint"] = submission_data["_geopoint"].replace(
                "\n", " "
            )
            parts = submission_data["_geopoint"].split(" ")
            if len(parts) >= 4:
                submission_data["_latitude"] = parts[0]
                submission_data["_longitude"] = parts[1]
                submission_data["_elevation"] = parts[2]
                submission_data["_precision"] = parts[3]
            else:
                if len(parts) == 3:
                    submission_data["_latitude"] = parts[0]
                    submission_data["_longitude"] = parts[1]
                    submission_data["_elevation"] = parts[2]
                else:
                    if len(parts) == 2:
                        submission_data["_latitude"] = parts[0]
                        submission_data["_longitude"] = parts[1]
            if len(parts) >= 2:
                submission_data["_geolocation"] = {
                    "lat": submission_data["_latitude"],
                    "lon": submission_data["_longitude"],
                }
        except KeyError:
            pass
    # A resolved edit keeps the case's assignee (owner, 2026-10-18). It is
    # loaded after the submission it edits was deleted, and its stamp names
    # its sender: it takes the assignee the case had when its main row was
    # deleted instead.
    held = assignee_before_deletion(request, schema, submission_data.get("rowuuid"))
    if held is not None:
        submission_data["_assigned_to"] = held
    with open(current_file, "w") as outfile:
        json_string = json.dumps(submission_data, indent=4, ensure_ascii=False)
        outfile.write(json_string)

    args.append(json_to_mysql)
    args.append("-H " + mysql_host)
    args.append("-P " + mysql_port)
    args.append("-u " + mysql_user)
    args.append("-p " + mysql_password)
    args.append("-s " + schema)
    args.append("-o " + log_file)
    args.append("-j " + current_file)

    args.append("-M " + maps_directory)
    args.append("-m " + manifest_file)
    args.append("-U " + uuid_file)
    args.append("-O m")
    args.append("-w")
    # As a live load does (store_json_file): what a marked column receives in
    # clear -- a person fixing the submission typed it -- is sealed.
    public_key = get_active_project_key(request, project)
    if public_key is not None:
        args.append("-k " + public_key)
    p = Popen(args, stdout=PIPE, stderr=PIPE)
    stdout, stderr = p.communicate()
    if p.returncode == 0:
        # Its ODK audit comes with it: a submission that went to the logs, or
        # left the repository for them, had no rows (processes/odk_audit.py)
        load_audit(
            request.dbsession.get_bind(),
            schema,
            submission,
            audit_file_of(odk_dir, form_directory, submission),
            manifest_marks(odk_dir, form_directory),
            public_key,
        )
        # An unassigned case goes to whoever registered it, as after a live
        # load (store_json_file), or to whoever held it before the edit
        if not manifest_assigns_cases(manifest_file):
            assign_case_to_registrar(request, schema, main_rowuuid_of(uuid_file), held)
        # The form's actions, as after a live load (store_json_file).
        run_after_load(
            request,
            project,
            form,
            schema,
            submission,
            uuid_file,
            submission_data.get("_submitted_by", ""),
            instance_id=submission_data.get("meta/instanceID"),
        )
        # Add the JSON to the Elastic Search index
        index_data = {
            "_submitted_date": submission_data.get("_submitted_date", ""),
            "_xform_id_string": submission_data.get("_xform_id_string", ""),
            "_submitted_by": submission_data.get("_submitted_by", ""),
            "_user_id": submission_data.get("_user_id", ""),
            "_project_code": submission_data.get("_project_code", ""),
            "_geopoint": submission_data.get("_geopoint", ""),
        }
        if submission_data.get("_geolocation", "") != "":
            index_data["_geolocation"] = submission_data.get("_geolocation", "")
        # Every location of the main table, for the map (processes/geometry.py).
        add_location(
            index_data,
            submission_data,
            get_form_geoshapes(request, project, form),
            get_form_geopoints(request, project, form),
        )
        try:
            add_dataset(
                request.registry.settings,
                project,
                form,
                submission,
                index_data,
            )
        except Exception as e:
            message = (
                "ES Error while inserting on the dataset index. "
                "Project: {}. Form {}. Submission: {}.".format(
                    project, form, submission
                )
            )
            report_critical_error(request, user, project, form, "ES01", message)
            log.error(
                'ES Error "{}" with ID while inserting on the dataset index. '
                "Project: {}. Form {}. Submission: {}. Index data {}".format(
                    str(e), project, form, submission, index_data
                )
            )

        # Add the inserted records in the record index
        with open(uuid_file) as f:
            lines = f.readlines()
            for line in lines:
                parts = line.split(",")
                try:
                    add_record(
                        request.registry.settings,
                        project,
                        form,
                        submission,
                        schema,
                        parts[0],
                        parts[1].replace("\n", ""),
                    )
                except Exception as e:
                    message = (
                        "ES Error while inserting on the record index. "
                        "Project: {}. Form {}. Schema: {}. Table: {}. RowUUID: {}".format(
                            project, form, schema, parts[0], parts[1].replace("\n", "")
                        )
                    )
                    report_critical_error(request, user, project, form, "ES01", message)
                    log.error(
                        'ES Error "{}" while inserting on the record index. '
                        "Project: {}. Form {}. Schema: {}. Table: {}. RowUUID: {}".format(
                            str(e),
                            project,
                            form,
                            schema,
                            parts[0],
                            parts[1].replace("\n", ""),
                        )
                    )

        return 0, ""
    else:
        log.error(
            "JSONToMySQL error. Pushing "
            + current_file
            + ". Error: "
            + stdout.decode()
            + "-"
            + stderr.decode()
            + ". Command line: "
            + " ".join(args)
        )
        return 2, ""
