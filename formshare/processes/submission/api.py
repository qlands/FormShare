import datetime
import glob
import filetype
import json
import logging
from formshare.processes.logging.loggerclass import SecretLogger
import os
import re
import shutil
import uuid
from decimal import Decimal
from subprocess import Popen, PIPE
from sqlalchemy.exc import IntegrityError
import paginate
from formshare import plugins as p
from formshare.processes.actions.server import take_back_runs
from formshare.processes.audit_triggers import audited_as
import pandas as pd
from PIL import Image
from formshare.models.formshare import Submission, Jsonlog
from formshare.processes.color_hash import ColorHash
from formshare.processes.db.encryption import (
    encrypted_edit_message,
    is_encrypted_refusal,
)
from formshare.processes.db import (
    get_form_schema,
    get_form_directory,
    get_form_xml_create_file,
    get_project_form_colors,
    add_json_log,
    get_dictionary_fields,
    get_dictionary_table_desc,
    get_dictionary_tables,
    get_primary_keys,
    update_dictionary_table_desc,
    update_dictionary_field_desc,
    update_dictionary_field_sensitive,
    get_form_survey_columns,
    forms_not_being_deleted,
    get_lookup_desc_field,
)
from formshare.processes.elasticsearch.record_index import (
    delete_form_records,
    delete_from_record_index,
)
from formshare.processes.elasticsearch.repository_index import (
    delete_dataset_from_index,
    delete_from_dataset_index,
    get_datasets_from_form,
    get_datasets_from_project,
)
from formshare.processes.odk import get_odk_path
from lxml import etree
from pandas import read_csv
from sqlalchemy import create_engine
from sqlalchemy import exc
from sqlalchemy import text as sqlalchemy_text
from sqlalchemy.orm.session import Session
from sqlalchemy.pool import NullPool
from jinja2.utils import htmlsafe_json_dumps

__all__ = [
    "get_submission_media_files",
    "json_to_csv",
    "get_gps_points_from_form",
    "get_gps_points_from_project",
    "map_point",
    "map_points",
    "get_tables_from_form",
    "get_tables_from_original_form",
    "update_table_desc",
    "update_field_metadata",
    "update_field_sensitive",
    "get_fields_from_table",
    "get_table_desc",
    "update_data",
    "get_request_data_jqgrid",
    "delete_submission",
    "delete_all_submission",
    "update_record_with_id",
    "get_dataset_info_from_file",
    "list_submission_media_files",
    "get_submission_media_file",
    "get_submission_json_files",
    "get_primary_key_data",
    "get_lookup_options",
]

logging.setLoggerClass(SecretLogger)
log = logging.getLogger("formshare")


def get_submission_media_file(
    request, project, form, submission, file_name, thumbnail=False
):
    form_directory = get_form_directory(request, project, form)
    odk_dir = get_odk_path(request)
    if not thumbnail:
        submissions_file = os.path.join(
            odk_dir, *["forms", form_directory, "submissions", submission, file_name]
        )
    else:
        submissions_file = os.path.join(
            odk_dir,
            *[
                "forms",
                form_directory,
                "submissions",
                submission,
                "thumbnails",
                file_name,
            ]
        )
    if os.path.exists(submissions_file):
        return submissions_file
    else:
        return None


def list_submission_media_files(request, project, form, submission):
    for plugin in p.PluginImplementations(p.IMediaStorage):
        res = plugin.get_submission_media_list(request, project, form, submission)
        if res is not None:
            return res
    form_directory = get_form_directory(request, project, form)
    odk_dir = get_odk_path(request)
    submissions_path = os.path.join(
        odk_dir, *["forms", form_directory, "submissions", submission, "*.*"]
    )

    thumbnails_path = os.path.join(
        odk_dir, *["forms", form_directory, "submissions", submission, "thumbnails"]
    )
    if not os.path.exists(thumbnails_path):
        os.makedirs(thumbnails_path)

    files_array = []
    files = glob.glob(submissions_path)
    if files:
        for file in files:
            image = filetype.is_image(file)
            files_array.append({"file": os.path.basename(file), "image": image})
            if image:
                thumbnail_file = os.path.join(
                    odk_dir,
                    *[
                        "forms",
                        form_directory,
                        "submissions",
                        submission,
                        "thumbnails",
                        os.path.basename(file),
                    ]
                )
                if not os.path.exists(thumbnail_file):
                    try:
                        im = Image.open(file)
                        im.thumbnail((100, 100))
                        im.save(thumbnail_file)
                    except Exception as e:
                        log.error(
                            "Unable to create thumbnail file for {}. Error: {}".format(
                                file, str(e)
                            )
                        )
    return files_array


def get_dataset_info_from_file(request, project_id, form, submission_id):
    form_directory = get_form_directory(request, project_id, form)
    odk_path = get_odk_path(request)
    submission_file = os.path.join(
        odk_path, *["forms", form_directory, "submissions", submission_id + ".json"]
    )
    if not os.path.exists(submission_file):
        return None
    result = {}
    with open(submission_file) as json_file:
        data = json.load(json_file)
        for key, value in data.items():
            if type(value) is not list:
                result[key] = value
    return result


def map_point(dataset):
    """Where the core map places a submission: its geopoint, or, for one
    located by a trace or a shape alone, the point on it the dataset index
    keeps as _geolocation (processes/geometry.py). (lat, lon) as text, or
    None when the submission has neither."""
    geopoint = (dataset.get("_geopoint") or "").strip()
    if geopoint:
        parts = geopoint.split(" ")
        if len(parts) >= 2:
            try:
                float(parts[0])
                float(parts[1])
                return parts[0], parts[1]
            except ValueError as e:
                log.error(str(e) + " in " + str(dataset.get("_xform_id_string")))
    location = dataset.get("_geolocation")
    if isinstance(location, dict):
        lat, lon = location.get("lat"), location.get("lon")
        if lat not in (None, "") and lon not in (None, ""):
            return str(lat), str(lon)
    return None


def map_points(dataset):
    """Every point the core map places a submission by: each geopoint of its
    main table, which the index keeps in _geoshape when there is more than
    one (processes/geometry.py), or else the one map_point. (lat, lon) as
    text; empty when the submission has no location."""
    geoshape = dataset.get("_geoshape")
    if isinstance(geoshape, dict):
        parts = (
            geoshape.get("geometries", [])
            if geoshape.get("type") == "GeometryCollection"
            else [geoshape]
        )
        points = [
            (str(a_part["coordinates"][1]), str(a_part["coordinates"][0]))
            for a_part in parts
            if isinstance(a_part, dict) and a_part.get("type") == "Point"
        ]
        if points:
            return points
    point = map_point(dataset)
    return [point] if point is not None else []


def get_gps_points_from_project(request, project_id, query_from=None, query_size=None):
    total, datasets = get_datasets_from_project(
        request.registry.settings, project_id, query_from, query_size
    )
    data = []
    colors = get_project_form_colors(request, project_id)
    # A form being deleted draws no point, nor does a form that is gone. One
    # query for the page: a page holds up to 10,000 submissions
    forms = forms_not_being_deleted(request.dbsession, project_id)
    for dataset in datasets:
        if dataset["_xform_id_string"] not in forms:
            continue
        if dataset["_xform_id_string"] not in colors.keys():
            color = ColorHash(dataset["_xform_id_string"]).hex
        else:
            color = colors[dataset["_xform_id_string"]]
        for point in map_points(dataset):
            data.append(
                {
                    "key": dataset["_xform_id_string"],
                    "lati": point[0],
                    "long": point[1],
                    "options": {
                        "iconShape": "circle-dot",
                        "borderWidth": 5,
                        "borderColor": color,
                    },
                }
            )
    return True, {"points": data}


def get_gps_points_from_form(
    request, project_id, form_id, query_from=None, query_size=None
):
    total, datasets = get_datasets_from_form(
        request.registry.settings, project_id, form_id, query_from, query_size
    )
    data = []
    for dataset in datasets:
        for point in map_points(dataset):
            data.append(
                {
                    "key": dataset["_submission_id"],
                    "lati": point[0],
                    "long": point[1],
                }
            )
    return True, {"points": data}


def get_submission_json_files(request, project, form, just_for_submissions=None):
    if just_for_submissions is None:
        just_for_submissions = []
    _ = request.translate
    uid = str(uuid.uuid4())
    form_directory = get_form_directory(request, project, form)
    odk_dir = get_odk_path(request)

    submissions_path = os.path.join(
        odk_dir, *["forms", form_directory, "submissions", "*.json"]
    )
    submissions = glob.glob(submissions_path)
    tmp_dir = os.path.join(odk_dir, *["tmp", uid])
    os.makedirs(tmp_dir)
    if submissions:
        created = False
        for submission in submissions:
            submission_id = os.path.basename(submission).replace(".json", "")
            if just_for_submissions:
                if submission_id not in just_for_submissions:
                    continue

            shutil.copy(submission, tmp_dir)
            created = True
        if created:
            zip_file = os.path.join(odk_dir, *["tmp", uid])
            shutil.make_archive(zip_file, "zip", tmp_dir)
            return True, zip_file + ".zip"

    return False, _("There are no submissions to download")


def get_submission_media_files(request, project, form, just_for_submissions=None):
    if just_for_submissions is None:
        just_for_submissions = []
    _ = request.translate
    uid = str(uuid.uuid4())
    form_directory = get_form_directory(request, project, form)
    odk_dir = get_odk_path(request)

    submissions_path = os.path.join(
        odk_dir, *["forms", form_directory, "submissions", "*.json"]
    )
    submissions = glob.glob(submissions_path)
    if submissions:
        created = False
        for submission in submissions:
            submission_id = os.path.basename(submission).replace(".json", "")
            if just_for_submissions:
                if submission_id not in just_for_submissions:
                    continue
            tmp_dir = os.path.join(odk_dir, *["tmp", uid, submission_id])
            os.makedirs(tmp_dir)
            placed = None
            for plugin in p.PluginImplementations(p.IMediaStorage):
                placed = plugin.fetch_submission_media_to_dir(
                    request.registry.settings, project, form, submission_id, tmp_dir
                )
                if placed is not None:
                    created = created or placed
                    break
            if placed is not None:
                continue
            submissions_path = os.path.join(
                odk_dir, *["forms", form_directory, "submissions", submission_id, "*.*"]
            )
            files = glob.glob(submissions_path)
            if files:
                for file in files:
                    shutil.copy(file, tmp_dir)
                    created = True
        if created:
            tmp_dir = os.path.join(odk_dir, *["tmp", uid])
            zip_file = os.path.join(odk_dir, *["tmp", uid])
            shutil.make_archive(zip_file, "zip", tmp_dir)
            return True, zip_file + ".zip"

    return False, _("There are no media files to download")


def gather_array_sizes(data, array_dict):
    if type(data) is dict:
        for key, value in data.items():
            if type(value) is list:
                current_size = array_dict.get(key, 0)
                if len(value) > current_size:
                    array_dict[key] = len(value)
                for an_item in value:
                    gather_array_sizes(an_item, array_dict)


# def flatten_json(y, separator="/"):
#     out = OrderedDict()
#
#     def flatten(x, name=""):
#         if type(x) is OrderedDict:
#             for a in x:
#                 flatten(x[a], name + a + separator)
#         elif type(x) is list:
#             i = 1
#             for a in x:
#                 flatten(a, name + "[" + str(i) + "]" + separator)
#                 i += 1
#         else:
#             out[name[:-1]] = x
#
#     flatten(y)
#     return out


def flatten_json_2(request, temp_directory, input_file):
    repository_path = request.registry.settings["repository.path"]
    paths = ["tmp", temp_directory]
    temp_dir = os.path.join(repository_path, *paths)
    if not os.path.exists(temp_dir):
        os.makedirs(temp_dir)

    temp_id = str(uuid.uuid4())
    paths = ["tmp", temp_directory, temp_id + ".csv"]
    output_file = os.path.join(repository_path, *paths)

    args = [
        "json2csv",
        "--flatten-objects",
        "--flatten-arrays",
        "--flatten-separator",
        "/",
        "-i",
        input_file,
        "-o",
        output_file,
    ]

    p = Popen(args, stdout=PIPE, stderr=PIPE)
    stdout, stderr = p.communicate()
    if p.returncode == 0:
        return output_file
    else:
        log.error(stderr)
    return None


def separate_multi_selects(data, table_name, tree_root):
    target_table = tree_root.find(".//table[@name='" + table_name + "']")
    copy_of_data = dict(data)
    for key, value in copy_of_data.items():
        if key.find("/") > 0:
            parts = key.split("/")
            variable_name = parts[len(parts) - 1]
        else:
            variable_name = key

        if type(value) is list:
            for an_item in value:
                separate_multi_selects(an_item, variable_name, tree_root)
        else:
            if target_table is not None:
                target_field = target_table.find(
                    ".//field[@name='" + variable_name + "']"
                )
                if target_field is not None:
                    if target_field.get("isMultiSelect", "false") == "true":
                        values = value.split(" ")
                        for a_value in values:
                            data[key + "/" + a_value] = "true"
                        data.pop(key)


def json_to_csv(request, project, form):
    _ = request.translate
    uid = str(uuid.uuid4())
    form_directory = get_form_directory(request, project, form)
    odk_dir = get_odk_path(request)
    # Create temporary directory
    tmp_dir = os.path.join(odk_dir, *["tmp", uid])
    os.makedirs(tmp_dir)
    # Copy all submissions to the temporary directory
    paths = ["forms", form_directory, "submissions", "*.json"]
    path = os.path.join(odk_dir, *paths)
    files = glob.glob(path)
    if files:
        for aFile in files:
            shutil.copy(aFile, tmp_dir)
    # Get all submissions
    paths = ["tmp", uid, "*.json"]
    path = os.path.join(odk_dir, *paths)
    files = glob.glob(path)
    if files:
        array_dict = {}
        create_xml_file = get_form_xml_create_file(request, project, form)
        tree_create = etree.parse(create_xml_file)
        root_create = tree_create.getroot()

        for aFile in files:
            with open(aFile) as json_file:
                data = json.load(json_file)
                gather_array_sizes(data, array_dict)
                new_data = data
            if new_data is not None:
                with open(aFile, "w") as outfile:
                    json_string = json.dumps(new_data, indent=4, ensure_ascii=False)
                    outfile.write(json_string)

        array_sizes = []
        for key, value in array_dict.items():
            array_sizes.append(key + ":" + str(value))

        # Create the dummy file
        paths = ["utilities", "createDummyJSON", "createdummyjson"]

        create_dummy_json = os.path.join(
            request.registry.settings["odktools.path"], *paths
        )

        if not os.path.exists(create_xml_file):
            return (
                False,
                _(
                    "This form was uploaded using an old version of ODK Tools. Please upload it again."
                ),
            )

        paths = ["dummy.djson"]
        dummy_json = os.path.join(tmp_dir, *paths)

        args = [
            create_dummy_json,
            "-c " + create_xml_file,
            "-o " + dummy_json,
        ]
        if len(array_sizes) > 0:
            args.append("-a " + ",".join(array_sizes))

        p = Popen(args, stdout=PIPE, stderr=PIPE)
        p.communicate()
        if p.returncode == 0:
            # try:
            temp_directory = str(uuid.uuid4())
            dataframe_array = []
            # Adds the dummy
            csv_file = flatten_json_2(request, temp_directory, dummy_json)
            if csv_file is not None:
                temp = read_csv(csv_file)
                cols = []
                for col in temp.columns:
                    cols.append(col.replace(".", ""))
                temp.columns = cols
                dataframe_array.append(temp)

            for file in files:
                csv_file = flatten_json_2(request, temp_directory, file)
                if csv_file is not None:
                    temp = read_csv(csv_file)
                    cols = []
                    for col in temp.columns:
                        cols.append(col.replace(".", ""))
                    temp.columns = cols
                    dataframe_array.append(temp)
            join = pd.concat(dataframe_array, sort=False)
            join = join.iloc[1:]
            paths = ["tmp", uid + ".csv"]
            csv_file = os.path.join(odk_dir, *paths)

            join.to_csv(csv_file, index=False, encoding="utf-8")
            return True, csv_file
            # except Exception as e:
            #     return False, str(e)
        else:
            return False, _("Error while creating dummy file")
    else:
        return False, _("There are no submissions to download")


def get_tables_from_original_form(request, project, form, include_lookups=False):
    """
    Get the tables as an array of dict from the original create XML file (Before merging)
    :param request: Pyramid request object
    :param project: Project ID
    :param form: Form ID
    :param include_lookups: If include lookups
    :return: Return an array of tables as dict
    """
    _ = request.translate
    result = []
    odk_dir = get_odk_path(request)
    form_directory = get_form_directory(request, project, form)
    create_file = os.path.join(
        odk_dir, *["forms", form_directory, "repository", "create.xml"]
    )
    if not os.path.isfile(create_file):
        return []
    tree = etree.parse(create_file)
    root = tree.getroot()
    element_lkp_tables = root.find(".//lkptables")
    element_tables = root.find(".//tables")
    # Append all tables
    tables = element_tables.findall(".//table")
    if tables:
        for table in tables:
            fields = []
            sfields = []
            num_sensitive = 0
            for field in table.getchildren():
                if field.tag == "field":
                    desc = field.get("desc", "")
                    if desc == "":
                        desc = _("Without description")
                    fields.append({"name": field.get("name"), "desc": desc})
                    sfields.append(field.get("name") + "-" + desc)
                    sensitive = field.get("sensitive", "false")
                    if sensitive == "true":
                        num_sensitive = num_sensitive + 1
            if table.get("name").find("_msel_") >= 0:
                multi = True
            else:
                multi = False
            result.append(
                {
                    "name": table.get("name"),
                    "desc": table.get("desc"),
                    "fields": fields,
                    "lookup": False,
                    "multi": multi,
                    "sfields": ",".join(sfields),
                    "numsensitive": num_sensitive,
                }
            )
    if include_lookups:
        # Append all lookup tables
        tables = element_lkp_tables.findall(".//table")
        if tables:
            for table in tables:
                fields = []
                sfields = []
                num_sensitive = 0
                for field in table.getchildren():
                    if field.tag == "field":
                        desc = field.get("desc", "")
                        if desc == "":
                            desc = _("Without description")
                        fields.append({"name": field.get("name"), "desc": desc})
                        sfields.append(field.get("name") + "-" + desc)
                        sensitive = field.get("sensitive", "false")
                        if sensitive == "true":
                            num_sensitive = num_sensitive + 1
                result.append(
                    {
                        "name": table.get("name"),
                        "desc": table.get("desc"),
                        "fields": fields,
                        "lookup": True,
                        "multi": False,
                        "sfields": ",".join(sfields),
                        "numsensitive": num_sensitive,
                    }
                )

    return result


def get_tables_from_form(request, project, form):
    """
    Get the tables as an array of dict from the DB or the create XML file
    :param request: Pyramid request object
    :param project: Project ID
    :param form: Form ID
    :return: Return an array of tables as dict
    """
    _ = request.translate
    result = []
    tables = get_dictionary_tables(request, project, form, 1)
    if tables:
        for table in tables:
            fields = []
            sfields = []
            num_sensitive = 0
            db_fields = get_dictionary_fields(
                request, project, form, table["table_name"]
            )
            for field in db_fields:
                desc = field.get("field_desc", "")
                if desc == "":
                    desc = _("Without description")
                fields.append({"name": field.get("field_name"), "desc": desc})
                sfields.append(field.get("field_name") + "-" + desc)
                sensitive = _to_string(field.get("field_sensitive", 0))
                if sensitive == "true":
                    num_sensitive = num_sensitive + 1
            if table.get("table_name").find("_msel_") >= 0:
                multi = True
            else:
                multi = False
            result.append(
                {
                    "name": table.get("table_name"),
                    "desc": table.get("table_desc"),
                    "fields": fields,
                    "lookup": False,
                    "multi": multi,
                    "sfields": ",".join(sfields),
                    "numsensitive": num_sensitive,
                }
            )
    tables = get_dictionary_tables(request, project, form, 2)
    if tables:
        for table in tables:
            fields = []
            sfields = []
            num_sensitive = 0
            db_fields = get_dictionary_fields(
                request, project, form, table["table_name"]
            )
            for field in db_fields:
                desc = field.get("field_desc", "")
                if desc == "":
                    desc = _("Without description")
                fields.append({"name": field.get("field_name"), "desc": desc})
                sfields.append(field.get("field_name") + "-" + desc)
                sensitive = _to_string(field.get("field_sensitive", 0))
                if sensitive == "true":
                    num_sensitive = num_sensitive + 1
            result.append(
                {
                    "name": table.get("table_name"),
                    "desc": table.get("table_desc"),
                    "fields": fields,
                    "lookup": True,
                    "multi": False,
                    "sfields": ",".join(sfields),
                    "numsensitive": num_sensitive,
                }
            )
    if len(result) > 0:
        return result

    # If result is empty then use the create XML file
    log.info(
        "get_tables_from_form using XML file for form {} in project {}".format(
            form, project
        )
    )
    create_file = get_form_xml_create_file(request, project, form)
    if not os.path.isfile(create_file):
        return []
    tree = etree.parse(create_file)
    root = tree.getroot()
    element_lkp_tables = root.find(".//lkptables")
    element_tables = root.find(".//tables")
    # Append all tables
    tables = element_tables.findall(".//table")
    if tables:
        for table in tables:
            fields = []
            sfields = []
            num_sensitive = 0
            for field in table.getchildren():
                if field.tag == "field":
                    desc = field.get("desc", "")
                    if desc == "":
                        desc = _("Without description")
                    fields.append({"name": field.get("name"), "desc": desc})
                    sfields.append(field.get("name") + "-" + desc)
                    sensitive = field.get("sensitive", "false")
                    if sensitive == "true":
                        num_sensitive = num_sensitive + 1
            if table.get("name").find("_msel_") >= 0:
                multi = True
            else:
                multi = False
            result.append(
                {
                    "name": table.get("name"),
                    "desc": table.get("desc"),
                    "fields": fields,
                    "lookup": False,
                    "multi": multi,
                    "sfields": ",".join(sfields),
                    "numsensitive": num_sensitive,
                }
            )
    # Append all lookup tables
    tables = element_lkp_tables.findall(".//table")
    if tables:
        for table in tables:
            fields = []
            sfields = []
            num_sensitive = 0
            for field in table.getchildren():
                if field.tag == "field":
                    desc = field.get("desc", "")
                    if desc == "":
                        desc = _("Without description")
                    fields.append({"name": field.get("name"), "desc": desc})
                    sfields.append(field.get("name") + "-" + desc)
                    sensitive = field.get("sensitive", "false")
                    if sensitive == "true":
                        num_sensitive = num_sensitive + 1
            result.append(
                {
                    "name": table.get("name"),
                    "desc": table.get("desc"),
                    "fields": fields,
                    "lookup": True,
                    "multi": False,
                    "sfields": ",".join(sfields),
                    "numsensitive": num_sensitive,
                }
            )

    return result


def update_table_desc(request, project, form, table_name, description):
    """
    Update the description of a table in the DB and XML file
    :param request: Pyramid request object
    :param project: Project ID
    :param form: Form ID
    :param table_name: Table name
    :param description: New description
    :return: Return True if successful or False
    """
    update_dictionary_table_desc(request, project, form, table_name, description)
    create_file = get_form_xml_create_file(request, project, form)
    if os.path.exists(create_file):
        tree = etree.parse(create_file)
        root = tree.getroot()
        table = root.find(".//table[@name='" + table_name + "']")
        if table is not None:
            table.set("desc", description)
        else:
            log.error("updateTables. Cannot find table " + table_name)
            return False

        try:
            # Crete a backup the first time the file is edited
            if not os.path.exists(create_file + ".bk"):
                shutil.copy(create_file, create_file + ".bk")
            tree.write(
                create_file, pretty_print=True, xml_declaration=True, encoding="utf-8"
            )
            return True
        except Exception as e:
            log.error("updateTables. Error updating create XML. Error:" + str(e))
        return False
    else:
        return False


def update_field_metadata(request, project, form, table_name, field_name, new_metadata):
    """
    Update the description of a field in the DB and in the XML file
    :param request: Pyramid request object
    :param project: Project ID
    :param form: Form ID
    :param table_name: Table name
    :param field_name: Field name
    :param new_metadata: New metadata
    :return:
    """
    new_field_data = {}
    new_xml_data = {}
    for key, value in new_metadata.items():
        if key == "desc":
            new_field_data["field_desc"] = value
            new_xml_data["desc"] = value
        else:
            if key == "ontology":
                new_field_data["field_ontology"] = value
                new_xml_data["formshare_ontological_term"] = value
            else:
                new_field_data[key] = value
                new_xml_data[key] = value

    update_dictionary_field_desc(
        request, project, form, table_name, field_name, new_field_data
    )
    create_file = get_form_xml_create_file(request, project, form)
    if os.path.exists(create_file):
        tree = etree.parse(create_file)
        root = tree.getroot()
        table = root.find(".//table[@name='" + table_name + "']")
        if table is not None:
            field = table.find(".//field[@name='" + field_name + "']")
            if field is not None:
                for key, value in new_xml_data.items():
                    field.set(key, value)
            try:
                # Crete a backup the first time the file is edited
                if not os.path.exists(create_file + ".bk"):
                    shutil.copy(create_file, create_file + ".bk")
                tree.write(
                    create_file,
                    pretty_print=True,
                    xml_declaration=True,
                    encoding="utf-8",
                )
                return True
            except Exception as e:
                log.error("updateField. Error updating create XML. Error:" + str(e))
            return False
        else:
            return False
    else:
        return False


def update_field_sensitive(
    request, project, form, table_name, field_name, sensitive, protection="None"
):
    """
    Updates the sensitivity of a field in the DB and XML file
    :param request: Pyramid request Object
    :param project: Project ID
    :param form: Form ID
    :param table_name: Table name
    :param field_name: Field name
    :param sensitive: New sensitivity
    :param protection: New type of protection
    :return:
    """
    if sensitive:
        sensitive = "true"
        update_dictionary_field_sensitive(
            request, project, form, table_name, field_name, 1, protection
        )
    else:
        sensitive = "false"
        protection = "None"
        update_dictionary_field_sensitive(
            request, project, form, table_name, field_name, 0, "None"
        )
    create_file = get_form_xml_create_file(request, project, form)
    if os.path.exists(create_file):
        tree = etree.parse(create_file)
        root = tree.getroot()
        table = root.find(".//table[@name='" + table_name + "']")
        if table is not None:
            field = table.find(".//field[@name='" + field_name + "']")
            if field is not None:
                field.set("sensitive", sensitive)
                field.set("protection", protection)
                if sensitive == "true":
                    field.set("formshare_sensitive", "yes")
                else:
                    field.set("formshare_sensitive", "no")
            try:
                # Crete a backup the first time the file is edited
                if not os.path.exists(create_file + ".bk"):
                    shutil.copy(create_file, create_file + ".bk")
                tree.write(
                    create_file,
                    pretty_print=True,
                    xml_declaration=True,
                    encoding="utf-8",
                )
                return True
            except Exception as e:
                log.error("updateField. Error updating create XML. Error:" + str(e))
            return False
        else:
            return False
    else:
        return False


_IDENTIFIER = re.compile(r"[A-Za-z0-9_]+")


def _quoted(name):
    """A schema, table or column name, quoted, once it is known to be one. A
    name that came with a request goes into SQL only like this, and a value
    only as a parameter."""
    if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name):
        raise ValueError("{} is not a name".format(name))
    return "`{}`".format(name)


def _table_columns(request, schema, table):
    """{column: generated} of a repository table, as MySQL has it."""
    rows = request.dbsession.execute(
        sqlalchemy_text(
            "SELECT COLUMN_NAME, GENERATION_EXPRESSION FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = :schema AND TABLE_NAME = :table"
        ),
        {"schema": schema, "table": table},
    ).fetchall()
    return {row[0]: bool(row[1]) for row in rows}


def _grid_tables(request, project, form):
    """The tables the cleaning grid offers for a form: its dictionary's data
    tables, the multi-selects' included (get_tables_from_form). A table that
    comes with a request -- the URL names it -- is written only if it is one
    of them: not a case's property table, which only actions change
    (CLAUDE.md), nor a lookup, nor anything else the repository holds."""
    return {
        table["table_name"]
        for table in get_dictionary_tables(request, project, form, 1)
    }


def _write_refusal(error, translate, for_api=False):
    """What to tell whoever wrote a value MySQL refused for being an answer
    in clear in an encrypted column (3819); None for any other error."""
    if is_encrypted_refusal(error):
        return encrypted_edit_message(translate, for_api)
    return None


# Why a person changed answers or deleted a submission goes into the
# repository's audit_log, in audit_reason (a TEXT, RSTools f0757d9): the
# audit triggers read it from @odktools_update_reason, which is set right
# after @odktools_current_user. Past 65,535 bytes MySQL would refuse the
# UPDATE or DELETE that carries it (1406, rstools.md 43.3), so a reason is
# held to a thousand characters, far below.
REASON_MAX_LENGTH = 1000
# What a reason is posted as, beside the answers: the cleaning grid, the
# multi-select editor, the API and the deletion all take it under this name.
# A leading underscore marks the control columns FormShare and RSTools add,
# not a form's questions; a column called so could not be changed through
# them.
REASON_FIELD = "_reason"


def change_reason(value):
    """A reason for a change as given, without the spaces around it; None
    when there is none."""
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def reason_too_long(reason):
    return reason is not None and len(reason) > REASON_MAX_LENGTH


def reason_too_long_message(translate):
    return translate("A reason can have at most {} characters").format(
        REASON_MAX_LENGTH
    )


def submission_cleaned(request, user, project, form, table, row_uuid, changes, reason):
    """Tells the plugins (ICleanSubmission) that answers of a row were changed
    and stored. The change is committed: a plugin that fails is logged, and
    the change stands."""
    for plugin in p.PluginImplementations(p.ICleanSubmission):
        try:
            plugin.after_cleaning_submission(
                request, user, project, form, table, row_uuid, changes, reason
            )
        except Exception as e:
            log.error(
                "Plugin {} failed after the cleaning of row {} of table {} in "
                "form {} of project {}: {}".format(
                    type(plugin).__name__, row_uuid, table, form, project, str(e)
                )
            )


def field_is_editable(field_name):
    read_only_fields = [
        "surveyid",
        "originid",
        "_submitted_by",
        # Who a case is assigned to changes by the rule decided for it, not
        # by editing a cell (formshare.md 3.8)
        "_assigned_to",
        "_xform_id_string",
        "_submitted_date",
        "_geopoint",
        "_longitude",
        "_latitude",
        "instanceid",
        "rowuuid",
        "root_rowuuid",
        "_lastupdate",
        "_cellid",
        "rowindex",
        "_cellxpos",
        "_cellypos",
        "link_rowuuid",
        "_device_uuid",
        # The Data Quality Score is computed from a record's open flags
        # (docs/formshare_data_quality): a score typed in would hide what
        # lowered it, and the next computation would overwrite it anyway
        "_dqscore",
    ]
    if field_name in read_only_fields:
        return "false"
    return "true"


def get_lookup_values(request, project, form, rtable, rfield):
    schema = get_form_schema(request, project, form)
    sql = (
        "SELECT `"
        + rfield
        + "`,`"
        + get_lookup_desc_field(rfield)
        + "` FROM "
        + schema
        + ".`"
        + rtable
        + "`"
    )
    records = request.dbsession.execute(sql).fetchall()
    res_dict = {"": ""}
    for record in records:
        res_dict[record[0]] = record[1]
    # The cleaning grid prints this into its script. The labels are the
    # form's, and json.dumps would leave a "</script>" in one to close the
    # script; this escapes it, and prints as it is.
    return htmlsafe_json_dumps(res_dict)


def get_protection_desc(request, protection_code):
    _ = request.translate
    if protection_code == "exclude":
        return _("Exclude it")
    if protection_code == "recode":
        return _("Recode it")
    if protection_code == "unlink":
        return _("Unlink it")
    return ""


def _to_string(value):
    if value == 1:
        return "true"
    else:
        return "false"


def get_fields_from_table(
    request, project, form, table_name, current_fields, get_values=True
):
    """
    This function get the fields of a table from the DB or the XML file
    :param request: Pyramid request
    :param project: Project ID
    :param form: Form ID
    :param table_name: Table
    :param current_fields: Current selected fields
    :param get_values: Get lookup values
    :return: Dict array of fields, whether or not some fields are checked
    """
    result = []
    checked = 0
    dict_fields = get_dictionary_fields(request, project, form, table_name)
    survey_columns = get_form_survey_columns(request, project, form)
    if dict_fields:
        for field in dict_fields:
            found = False
            if len(current_fields) != 0:
                if "rowuuid" not in current_fields:
                    current_fields.append("rowuuid")
            for cfield in current_fields:
                if field.get("field_name") == cfield:
                    found = True
                    checked = checked + 1
            desc = field.get("field_desc", "")
            if desc == "" or desc == "Without label":
                desc = field.get("field_name") + " - Without description"
            if field.get("field_key", 0) == 1:
                editable = "false"
            else:
                editable = field_is_editable(field.get("field_name"))
            # MySQL generates the column -- the geometry RSTools derives from a
            # geotrace or geoshape answer -- and refuses any write to it
            # (3105). The answer it comes from stays editable.
            if field.get("field_generatedas"):
                editable = "false"

            relfield = field.get("field_rtable", "")
            if relfield is None:
                relfield = ""
            if relfield.find("FS_") == 0:
                related_to_case = "true"
                editable = "false"
            else:
                related_to_case = "false"

            data = {
                "name": field.get("field_name"),
                "desc": desc,
                "type": field.get("field_type"),
                "xmlcode": field.get("field_xmlcode"),
                "size": field.get("field_size"),
                "decsize": field.get("field_decsize"),
                "checked": found,
                "sensitive": _to_string(field.get("field_sensitive", 0)),
                "encrypted": _to_string(field.get("field_encrypted", 0)),
                "unique": _to_string(field.get("field_unique", 0)),
                "protection": field.get("field_protection", "None"),
                "ontology": field.get("field_ontology", "None"),
                "protection_desc": get_protection_desc(
                    request, field.get("field_protection", "None")
                ),
                "key": _to_string(field.get("field_key", 0)),
                "rlookup": _to_string(field.get("field_rlookup", 0)),
                "rtable": field.get("field_rtable", "None"),
                "rfield": field.get("field_rfield", "None"),
                "related_to_case": related_to_case,
                "field_selecttype": field.get("field_selecttype", 0),
                "editable": editable,
            }

            if survey_columns is not None:
                for a_column in survey_columns:
                    data[a_column] = field.get(a_column)

            if data["rlookup"] == "true" and get_values:
                data["lookupvalues"] = get_lookup_values(
                    request, project, form, data["rtable"], data["rfield"]
                )
            result.append(data)
        return result, checked

    # If the dictionary does not exists in DB then use the XML file
    log.info(
        "get_fields_from_table using XML file for form {} in project {}".format(
            form, project
        )
    )
    create_file = get_form_xml_create_file(request, project, form)
    tree = etree.parse(create_file)
    root = tree.getroot()
    table = root.find(".//table[@name='" + table_name + "']")
    if table is not None:
        for field in table.getchildren():
            if field.tag == "field":
                found = False
                if len(current_fields) != 0:
                    if "rowuuid" not in current_fields:
                        current_fields.append("rowuuid")
                for cfield in current_fields:
                    if field.get("name") == cfield:
                        found = True
                        checked = checked + 1
                desc = field.get("desc")
                if desc == "" or desc == "Without label":
                    desc = field.get("name") + " - Without description"
                if field.get("key", "false") == "true":
                    editable = "false"
                else:
                    editable = field_is_editable(field.get("name"))
                data = {
                    "name": field.get("name"),
                    "desc": desc,
                    "type": field.get("type"),
                    "xmlcode": field.get("xmlcode"),
                    "size": field.get("size"),
                    "decsize": field.get("decsize"),
                    "checked": found,
                    "sensitive": field.get("sensitive"),
                    "protection": field.get("protection", "None"),
                    "protection_desc": get_protection_desc(
                        request, field.get("protection", "None")
                    ),
                    "key": field.get("key", "false"),
                    "rlookup": field.get("rlookup", "false"),
                    "rtable": field.get("rtable", "None"),
                    "rfield": field.get("rfield", "None"),
                    "editable": editable,
                }

                if data["rlookup"] == "true" and get_values:
                    data["lookupvalues"] = get_lookup_values(
                        request, project, form, data["rtable"], data["rfield"]
                    )
                result.append(data)
            else:
                break
    return result, checked


def get_table_desc(request, project, form, table_name):
    """
    Return the description of a table from DB or XML file
    :param request: Pyramid request object
    :param project: Project ID
    :param form: Form ID
    :param table_name: Table Name
    :return: Description of a table or ""
    """
    desc = get_dictionary_table_desc(request, project, form, table_name)
    if desc is not None:
        return desc
    create_file = get_form_xml_create_file(request, project, form)
    tree = etree.parse(create_file)
    root = tree.getroot()
    table = root.find(".//table[@name='" + table_name + "']")
    if table is not None:
        return table.get("desc")
    return ""


def get_request_data_jqgrid(
    request,
    project,
    form,
    table_name,
    fields,
    current_page,
    length,
    table_order,
    order_direction,
    search_field,
    search_string,
    search_operator,
    fixed_filter_field=None,
    fixed_filter_value=None,
):
    _ = request.translate
    schema = get_form_schema(request, project, form)
    # MySQL hands a geometry back as bytes, which JSON cannot carry: a grid
    # over a form with a geotrace or a geoshape failed outright, since RSTools
    # derives a geometry beside each answer (<name>_geom). The grid reads it
    # as WKT, and a search on it searches the WKT, which is what it shows.
    geometries = {
        a_field["field_name"]
        for a_field in get_dictionary_fields(request, project, form, table_name)
        if a_field.get("field_type") == "geometry"
    }
    query_fields = []
    for a_field in fields:
        if a_field in geometries:
            query_fields.append("ST_AsText(`{0}`) AS `{0}`".format(a_field))
        elif a_field.find("(") < 0:
            query_fields.append("`{}`".format(a_field))
        else:
            # The field is a function
            query_fields.append("{}".format(a_field))
    sql_fields = ",".join(query_fields)

    if search_field is None or search_string == "":
        if fixed_filter_field is None:
            sql = "SELECT " + sql_fields + " FROM " + schema + ".`" + table_name + "`"
            where_clause = ""
        else:
            sql = (
                "SELECT "
                + sql_fields
                + " FROM "
                + schema
                + ".`"
                + table_name
                + "` WHERE `{}` = '{}'".format(fixed_filter_field, fixed_filter_value)
            )
            where_clause = " WHERE `{}` = '{}'".format(
                fixed_filter_field, fixed_filter_value
            )
    else:
        if search_field in geometries:
            searched = "LOWER(ST_AsText(`" + search_field + "`))"
        else:
            searched = "LOWER(`" + search_field + "`)"
        sql = "SELECT " + sql_fields + " FROM " + schema + ".`" + table_name + "`"
        if search_operator == "like":
            sql = sql + " WHERE " + searched + " like '%" + search_string.lower() + "%'"
            where_clause = (
                " WHERE " + searched + " like '%" + search_string.lower() + "%'"
            )
        else:
            sql = (
                sql
                + " WHERE "
                + searched
                + " not like '%"
                + search_string.lower()
                + "%'"
            )
            where_clause = (
                " WHERE " + searched + " not like '%" + search_string.lower() + "%'"
            )
        if fixed_filter_field is not None:
            sql = sql + " AND `{}` = '{}'".format(
                fixed_filter_field, fixed_filter_value
            )
            where_clause = where_clause + " AND `{}` = '{}'".format(
                fixed_filter_field, fixed_filter_value
            )

    count_sql = (
        "SELECT count(*) as total FROM "
        + schema
        + ".`"
        + table_name
        + "`"
        + where_clause
    )
    records = request.dbsession.execute(count_sql).fetchone()
    total = records.total

    collection = list(range(total))
    page = paginate.Page(collection, current_page, length)
    if page.first_item is not None:
        start = page.first_item - 1
    else:
        start = 0

    if table_order is not None:
        sql = sql + " ORDER BY `" + table_order + "` " + order_direction
    sql = sql + " LIMIT " + str(start) + "," + str(length)

    records = request.dbsession.execute(sql).fetchall()
    data = []

    for i in range(len(fields)):
        if fields[i].find(" as ") >= 0:
            parts = fields[i].split(" as ")
            fields[i] = parts[1]

    if records is not None:
        for record in records:
            a_record = {}
            for field in fields:
                try:
                    if (
                        isinstance(record[field], datetime.datetime)
                        or isinstance(record[field], datetime.date)
                        or isinstance(record[field], datetime.time)
                    ):
                        a_record[field] = record[field].isoformat().replace("T", " ")
                    else:
                        if isinstance(record[field], float):
                            a_record[field] = str(record[field])
                        else:
                            if isinstance(record[field], Decimal):
                                a_record[field] = str(record[field])
                            else:
                                if isinstance(record[field], datetime.timedelta):
                                    a_record[field] = str(record[field])
                                else:
                                    a_record[field] = record[field]
                except Exception as e:
                    a_record[field] = (
                        _("AJAX Data error. Report this error as an issue on ")
                        + "https://github.com/qlands/FormShare"
                    )
                    log.error("AJAX Error in field " + field + ". Error: " + str(e))
            data.append(a_record)

    result = {
        "records": total,
        "page": current_page,
        "total": page.page_count,
        "rows": data,
    }
    return result


def get_lookup_options(
    request,
    project,
    form,
    lookup_table,
    lookup_field,
    multiselect_table,
    multiselect_field,
    key_data,
):
    schema = get_form_schema(request, project, form)
    field_desc = get_lookup_desc_field(lookup_field)
    key_array = []
    for key, value in key_data.items():
        key_array.append("`{}` = '{}'".format(key, value))
    # Select the available items in the lookup table
    sql = "SELECT `{}`,`{}` FROM {}.`{}` WHERE `{}` NOT IN (SELECT `{}` FROM {}.`{}` WHERE {})".format(
        lookup_field,
        field_desc,
        schema,
        lookup_table,
        lookup_field,
        multiselect_field,
        schema,
        multiselect_table,
        " AND ".join(key_array),
    )
    res = request.dbsession.execute(sql).fetchall()
    available_options = []
    if res is not None:
        for a_row in res:
            available_options.append({"code": a_row[0], "desc": a_row[1]})

    # Select the items selected from the lookup table
    sql = "SELECT `{}`,`{}` from {}.`{}`, {}.`{}` WHERE `{}` = `{}` AND {} ORDER BY `{}`.rowindex ASC".format(
        lookup_field,
        field_desc,
        schema,
        lookup_table,
        schema,
        multiselect_table,
        lookup_field,
        multiselect_field,
        " AND ".join(key_array),
        multiselect_table,
    )
    res = request.dbsession.execute(sql).fetchall()
    selected_options = []
    if res is not None:
        for a_row in res:
            selected_options.append({"code": a_row[0], "desc": a_row[1]})

    return available_options, selected_options


def get_primary_key_data(request, project, form, table_name, keys, row_uuid):
    """{key: value} of a row's keys, found by its rowuuid; None when there
    is no such row. The table and the row come with the multi-select
    editor's address: names go into the SQL quoted once known to be names,
    the row only as a parameter. The row used to be pasted in."""
    schema = get_form_schema(request, project, form)
    if not keys:
        return None
    try:
        sql = sqlalchemy_text(
            "SELECT {} FROM {}.{} WHERE rowuuid = :rowuuid".format(
                ",".join(_quoted(a_key) for a_key in keys),
                _quoted(schema),
                _quoted(table_name),
            )
        )
    except ValueError:
        return None
    res = request.dbsession.execute(sql, {"rowuuid": row_uuid}).fetchone()
    if res is not None:
        return {a_key: res[index] for index, a_key in enumerate(keys)}
    return None


def multiselect_options(value):
    """The options of a multi-select's answer as given: ODK writes them
    separated by spaces, and a list is taken as the options themselves. Each
    is kept once, in the order given; no answer is no option."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        parts = [str(a_part).strip() for a_part in value if a_part is not None]
    else:
        parts = str(value).split()
    return list(dict.fromkeys(a_part for a_part in parts if a_part))


def option_refused_message(translate, option, field):
    return translate('The option "{}" of {} is not in its lookup table').format(
        option, field
    )


def _option_statements(schema, options_table, option_column, key_names):
    """The two statements that write a row's options in its multi-select's
    table, where each option is a row keyed by the row's keys and the option:
    the DELETE of the options it has, and the INSERT of one, with the keys
    as :k0, :k1... and the option as :option. Names are quoted once known to
    be names, or ValueError."""
    where = " AND ".join(
        "{} = :k{}".format(_quoted(a_key), index)
        for index, a_key in enumerate(key_names)
    )
    delete_sql = sqlalchemy_text(
        "DELETE FROM {}.{} WHERE {}".format(
            _quoted(schema), _quoted(options_table), where
        )
    )
    insert_sql = sqlalchemy_text(
        "INSERT INTO {}.{} ({}) VALUES ({})".format(
            _quoted(schema),
            _quoted(options_table),
            ",".join(
                [_quoted(a_key) for a_key in key_names] + [_quoted(option_column)]
            ),
            ",".join(
                [":k{}".format(index) for index in range(len(key_names))] + [":option"]
            ),
        )
    )
    return delete_sql, insert_sql


def _write_options(session, statements, keys, options):
    """Replaces a row's options in its multi-select's table, in the
    caller's transaction. The table's key to the lookup refuses an option
    the lookup does not have: that option is returned, for the caller to
    roll everything back, and None when every option was written."""
    delete_sql, insert_sql = statements
    session.execute(delete_sql, keys)
    for an_option in options:
        try:
            session.execute(insert_sql, dict(keys, option=an_option))
        except exc.IntegrityError:
            return an_option
    return None


def _multiselects(request, project, form, table, fields):
    """The multi-selects among fields of a table, as the cleaning grid knows
    them: (the table's keys, {field: (options table, option column)}). The
    options of a multi-select are rows of a table of its own,
    <table>_msel_<field>, keyed by the row's keys and the option."""
    tables = _grid_tables(request, project, form)
    candidates = {
        a_field: "{}_msel_{}".format(table, a_field)
        for a_field in fields
        if "{}_msel_{}".format(table, a_field) in tables
    }
    if not candidates:
        return [], {}
    table_keys = get_primary_keys(request, project, form, table) or []
    found = {}
    for a_field, options_table in candidates.items():
        option_columns = [
            a_key
            for a_key in get_primary_keys(request, project, form, options_table) or []
            if a_key not in table_keys
        ]
        if len(option_columns) == 1:
            found[a_field] = (options_table, option_columns[0])
    return table_keys, found


def update_multiselect_data(
    request,
    user,
    project,
    form,
    row_uuid,
    parent_table,
    parent_field,
    multiselect_table,
    multiselect_field,
    primary_key_data,
    multiselect_values,
    reason=None,
):
    """Writes a multi-select's options: the space-separated answer in the
    parent table and one row per option in its _msel_ table, in one
    transaction, so that an option its lookup does not have leaves both as
    they were. Names go into the SQL quoted once known to be names, the
    values only as parameters. reason is why, for the audit log. Returns
    (True, "") or (False, what to tell the person)."""
    _ = request.translate
    sql_url = request.registry.settings.get("sqlalchemy.url")
    schema = get_form_schema(request, project, form)
    cannot = _("This multi-select cannot be changed")
    # Both tables come with the request: only the grid's own are written.
    if not {parent_table, multiselect_table} <= _grid_tables(request, project, form):
        return False, cannot
    if not primary_key_data:
        return False, _("This submission does not exist")

    # The answer lists the options; no option is NULL
    options = multiselect_options(multiselect_values)
    string_value = " ".join(options) or None
    key_names = list(primary_key_data.keys())
    try:
        parent_sql = sqlalchemy_text(
            "UPDATE {}.{} SET {} = :value WHERE rowuuid = :rowuuid".format(
                _quoted(schema), _quoted(parent_table), _quoted(parent_field)
            )
        )
        statements = _option_statements(
            schema, multiselect_table, multiselect_field, key_names
        )
    except ValueError as e:
        log.error(
            "Multiselect table {} of {} was not updated: {}".format(
                multiselect_table, schema, str(e)
            )
        )
        return False, cannot
    keys = {
        "k{}".format(index): primary_key_data[a_key]
        for index, a_key in enumerate(key_names)
    }

    engine = create_engine(sql_url, poolclass=NullPool)
    session = Session(bind=engine)
    try:
        session.execute(
            sqlalchemy_text("SET @odktools_current_user = :user"), {"user": user}
        )
        session.execute(
            sqlalchemy_text("SET @odktools_update_reason = :reason"),
            {"reason": reason},
        )
        session.execute(parent_sql, {"value": string_value, "rowuuid": row_uuid})
        refused = _write_options(session, statements, keys, options)
        if refused is not None:
            session.rollback()
            return False, option_refused_message(_, refused, parent_field)
        session.commit()
        return True, ""
    except Exception as e:
        refusal = _write_refusal(e, _)
        if refusal is not None:
            return False, refusal
        log.error(
            "Error while updating multiselect table {} schema {} parent table {} rowuuid {}. Error {}".format(
                multiselect_table, schema, parent_table, row_uuid, str(e)
            )
        )
        return False, _("The multi-select could not be updated")
    finally:
        # Closing rolls back what a failed statement left open, and with it
        # the lock MySQL holds on the table until then (see update_data).
        session.close()
        engine.dispose()


def update_data(
    request, user, project, form, table_name, row_uuid, field, value, reason=None
):
    """Writes one value of one row from the cleaning grid. Returns
    {"data": {field: value}}, or {"fieldErrors": [{"name", "status"}]} with
    what to tell the person: a lookup the value is not in, an answer in clear
    in an encrypted column (MySQL's 3819, field encryption), a column that
    cannot be changed. reason is why, for the audit log."""
    _ = request.translate
    sql_url = request.registry.settings.get("sqlalchemy.url")
    schema = get_form_schema(request, project, form)
    # The table and the column come with the request: only a column the
    # table has, that the grid offers to edit, and that MySQL does not derive
    # (CLAUDE.md, "never write a generated column") goes into the statement,
    # and the value only as a parameter.
    try:
        offered = schema and table_name in _grid_tables(request, project, form)
        columns = _table_columns(request, schema, table_name) if offered else {}
        known = (
            field in columns
            and not columns[field]
            and field_is_editable(field) == "true"
        )
        sql = sqlalchemy_text(
            "UPDATE {}.{} SET {} = :value WHERE rowuuid = :rowuuid".format(
                _quoted(schema), _quoted(table_name), _quoted(field)
            )
        )
    except ValueError:
        known = False
    if not known:
        return {
            "fieldErrors": [
                {"name": field, "status": _("This column cannot be changed")}
            ]
        }
    # An empty answer is stored as NULL, as it always was.
    if value == "":
        value = None
    log.info(
        "Updating {} of {}.{} for row {}".format(field, schema, table_name, row_uuid)
    )
    engine = create_engine(sql_url, poolclass=NullPool)
    session = Session(bind=engine)
    try:
        session.execute(
            sqlalchemy_text("SET @odktools_current_user = :user"), {"user": user}
        )
        session.execute(
            sqlalchemy_text("SET @odktools_update_reason = :reason"),
            {"reason": reason},
        )
        session.execute(sql, {"value": value, "rowuuid": row_uuid})
        session.commit()
        res = {"data": {field: value}}
        return res
    except exc.IntegrityError as e:
        p1 = re.compile(r"`(\w+)`")
        m1 = p1.findall(str(e))
        if m1:
            if len(m1) == 6:
                lookup = get_table_desc(request, project, form, m1[4])
                return {
                    "fieldErrors": [
                        {
                            "name": field,
                            "status": _(
                                "Cannot update value. Check the valid values in lookup table "
                            )
                            + '"'
                            + lookup
                            + '"',
                        }
                    ]
                }
        return {
            "fieldErrors": [
                {
                    "name": field,
                    "status": _(
                        "Cannot update value. Check the valid " "values in lookup table"
                    ),
                }
            ]
        }
    except Exception as ex:
        refusal = _write_refusal(ex, _)
        if refusal is not None:
            return {"fieldErrors": [{"name": field, "status": refusal}]}
        log.error(str(ex))
        return {"fieldErrors": [{"name": field, "status": "Unknown error"}]}
    finally:
        # A refused UPDATE leaves its transaction open, and with it the
        # metadata lock MySQL took on the table: an ALTER, a DROP TRIGGER or
        # a merge of that table then waits until the connection happens to be
        # collected. Closing the session rolls it back.
        session.close()
        engine.dispose()


def delete_submission(
    request,
    user,
    project,
    form,
    row_uuid,
    project_code,
    deleted_by,
    move_to_logs=False,
    assistant_uuid=None,
    reason=None,
):
    """Deletes a submission from its repository, or moves it to the logs.
    The audit log records deleted_by, who asked for it, and reason, why;
    IDeleteSubmission's plugins hear both, and whether it went to the logs.
    Returns (True, "") or (False, what to tell the person), which the
    view says: a refusal used to look like a deletion."""
    schema = get_form_schema(request, project, form)
    _ = request.translate

    # The row comes with the request: it goes into the SQL only as a
    # parameter.
    records = request.dbsession.execute(
        sqlalchemy_text(
            "SELECT surveyid FROM {}.maintable WHERE rowuuid = :rowuuid".format(
                _quoted(schema)
            )
        ),
        {"rowuuid": row_uuid},
    ).fetchone()
    if records is None:
        return False, _("This submission does not exist")
    submission_id = records.surveyid

    continue_processing = True
    message = ""
    for plugin in p.PluginImplementations(p.IDeleteSubmission):
        continue_processing, message = plugin.before_deleting_submission(
            request, user, project, form, submission_id
        )
        if not continue_processing:
            break

    if not continue_processing:
        return False, message

    # Remove the submission from the repository. The audit log names who
    # asked for it, and why: deleted_by is the person deleting, not the
    # project's owner (user), since 2026-11-01.
    # Both are cleared before the commit or the rollback (audited_as): the
    # request's connection goes back to the pool, and they would be recorded
    # with the next change made on it.
    try:
        with audited_as(
            request.dbsession,
            deleted_by,
            reason,
            "deleting submission {}".format(row_uuid),
        ):
            # What the form's actions wrote for this submission goes with it,
            # in the same transaction as the delete (formshare.md 8.4).
            take_back_runs(request, project, main_rowuuid=row_uuid)
            request.dbsession.execute(
                sqlalchemy_text(
                    "DELETE FROM {}.maintable WHERE rowuuid = :rowuuid".format(
                        _quoted(schema)
                    )
                ),
                {"rowuuid": row_uuid},
            )
        request.dbsession.commit()
    except IntegrityError:
        request.dbsession.rollback()
        log.error("Cannot delete submission {}".format(row_uuid))
        if move_to_logs:
            return False, _(
                "Cannot move submission {} to the logs. If this submission belongs to a case creator form, "
                "then you need to move the logs any related follow-up submissions before moving this "
                "submissions to the logs.".format(row_uuid)
            )
        else:
            return False, _(
                "Cannot delete submission {}. If this submission belongs to a case creator form, then you need to "
                "delete any related follow-up submissions before deleting this submission.".format(
                    row_uuid
                )
            )

    odk_dir = get_odk_path(request)
    form_directory = get_form_directory(request, project, form)

    paths = ["forms", form_directory, "submissions", submission_id]
    path = os.path.join(odk_dir, *paths)

    # Plugins hear which row went, who removed it, whether to the logs, and
    # why: user is the project's owner. The removal is committed, so one
    # that fails is logged, and the files, the indexes and the logs are
    # still dealt with; it used to stop the rest half way.
    for plugin in p.PluginImplementations(p.IDeleteSubmission):
        try:
            plugin.after_deleting_submission(
                request,
                user,
                project,
                form,
                submission_id,
                path,
                row_uuid,
                deleted_by,
                move_to_logs,
                reason,
            )
        except Exception as e:
            # What the plugin left half written is its own; FormShare's
            # record of the submission is still to be deleted on this session
            request.dbsession.rollback()
            log.error(
                "Plugin {} failed after submission {} of form {} in project {} "
                "was removed: {}".format(
                    type(plugin).__name__, submission_id, form, project, str(e)
                )
            )

    if not move_to_logs:
        log.info(
            "DeleteSubmission: Submission {} in form {} for project {} was deleted by {}".format(
                submission_id, form, project, deleted_by
            )
        )
        # Try to remove all associated files
        try:
            paths = ["forms", form_directory, "submissions", submission_id]
            submissions_dir = os.path.join(odk_dir, *paths)
            shutil.rmtree(submissions_dir)
        except Exception as e:
            log.error(
                "Error deleting submission directory for id {}. Error: {}".format(
                    submission_id, str(e)
                )
            )
        try:
            paths = ["forms", form_directory, "submissions", submission_id + ".xml"]
            xml_file = os.path.join(odk_dir, *paths)
            os.remove(xml_file)
        except Exception as e:
            log.error(
                "Error deleting submission xml file for id {}. Error: {}".format(
                    submission_id, str(e)
                )
            )
        try:
            paths = [
                "forms",
                form_directory,
                "submissions",
                submission_id + ".json",
            ]
            json_file = os.path.join(odk_dir, *paths)
            os.remove(json_file)
        except Exception as e:
            log.error(
                "Error deleting submission json file for id {}. Error: {}".format(
                    submission_id, str(e)
                )
            )
        try:
            paths = [
                "forms",
                form_directory,
                "submissions",
                submission_id + ".ordered.json",
            ]
            json_file = os.path.join(odk_dir, *paths)
            os.remove(json_file)
        except Exception as e:
            log.error(
                "Error deleting ordered submission json file for id {}. Error: {}".format(
                    submission_id, str(e)
                )
            )
        try:
            paths = [
                "forms",
                form_directory,
                "submissions",
                submission_id + ".original.json",
            ]
            json_file = os.path.join(odk_dir, *paths)
            os.remove(json_file)
        except Exception as e:
            log.error(
                "Error deleting ordered submission json file for id {}. Error: {}".format(
                    submission_id, str(e)
                )
            )

    # Final steps. Delete indexes and data
    # Delete the record indices

    paths = ["forms", form_directory, "submissions", submission_id + ".log"]
    log_file = os.path.join(odk_dir, *paths)
    if not os.path.exists(log_file):
        paths = ["forms", form_directory, "submissions", "logs", submission_id + ".log"]
        log_file = os.path.join(odk_dir, *paths)

    if os.path.exists(log_file):
        with open(log_file) as f:
            lines = f.readlines()
            for line in lines:
                parts = line.split(",")
                try:
                    delete_from_record_index(
                        request.registry.settings,
                        parts[1].replace("\n", ""),
                    )
                except Exception as e:
                    log.error(
                        "Error while deleting record index without carry return for id {}. User:{}. "
                        "Project: {}. Form: {}. Rowuuid: {}. Error: {}. Trying with carry return".format(
                            submission_id,
                            user,
                            project_code,
                            form,
                            parts[1].replace("\n", ""),
                            str(e),
                        )
                    )
                    try:
                        delete_from_record_index(
                            request.registry.settings,
                            parts[1],
                        )
                    except Exception as e:
                        log.error(
                            "Error while deleting record index for id {}. User:{}. "
                            "Project: {}. Form: {}. Rowuuid: {}. Error: {}.".format(
                                submission_id,
                                user,
                                project_code,
                                form,
                                parts[1].replace("\n", ""),
                                str(e),
                            )
                        )
        os.remove(log_file)
    else:
        log.error(
            "Log file not found while deleting submission {} of form {} in project {} by user {}. "
            "Record index will not be synchronized".format(
                submission_id, form, project, deleted_by
            )
        )

    # Delete the dataset index
    try:
        delete_from_dataset_index(
            request.registry.settings, project, form, submission_id
        )
    except Exception as e:
        log.error(
            "Error wile deleting dataset index. User: {}. Project: {}. "
            "Form: {}. Submission: {}. Error: {}".format(
                user, project_code, form, submission_id, str(e)
            )
        )

    if not move_to_logs:
        # Remove the submission from FormShare
        request.dbsession.query(Submission).filter(
            Submission.project_id == project
        ).filter(Submission.form_id == form).filter(
            Submission.submission_id == submission_id
        ).delete()
        request.dbsession.commit()

    # If the submission goes to longs then create a log file for it
    # and add it to the logs
    if move_to_logs:
        paths = [
            "forms",
            form_directory,
            "submissions",
            "logs",
            submission_id + ".xml",
        ]
        new_log_file = os.path.join(odk_dir, *paths)
        paths = [
            "forms",
            form_directory,
            "submissions",
            submission_id + ".json",
        ]
        submission_file = os.path.join(odk_dir, *paths)

        # Named by who moved it, as the audit log names them; it used to name
        # the project's owner. The logs page reads the words before the name
        root = etree.Element("XMLErrorLog")
        errors = etree.Element("errors")
        an_error = etree.Element(
            "error",
            FileUUID=submission_id,
            Error="Moved to logs by {}".format(deleted_by),
            Table="maintable",
            JSONVariable="",
            Notes="",
            RowInJSON="1",
        )
        an_error.text = "Moved to logs by {}".format(deleted_by)
        errors.append(an_error)
        root.append(errors)
        tree = etree.ElementTree(root)
        tree.write(
            new_log_file,
            pretty_print=True,
            xml_declaration=True,
            encoding="utf-8",
        )

        added, message = add_json_log(
            request,
            project,
            form,
            submission_id,
            submission_file,
            new_log_file,
            1,
            assistant_uuid,
            "",
        )

        if not added:
            log.error(message)
            return False, _(
                "The submission left the repository but could not be added to "
                "the logs"
            )
        return True, ""
    return True, ""


def delete_all_submission(request, user, project, form, deleted_by):
    schema = get_form_schema(request, project, form)
    try:
        request.dbsession.query(Submission).filter(
            Submission.project_id == project
        ).filter(Submission.form_id == form).delete()
        request.dbsession.commit()
        request.dbsession.query(Jsonlog).filter(Jsonlog.project_id == project).filter(
            Jsonlog.form_id == form
        ).delete()
        request.dbsession.commit()

        odk_dir = get_odk_path(request)
        form_directory = get_form_directory(request, project, form)
        paths = ["forms", form_directory, "submissions"]
        submissions_dir = os.path.join(odk_dir, *paths)
        string_date = datetime.datetime.now().strftime("%Y_%m_%d:%H_%M_%S")
        deleted_string = "_deleted_by_{}_on_{}".format(user, string_date)
        shutil.move(submissions_dir, submissions_dir + deleted_string)
        paths = ["forms", form_directory, "submissions"]
        os.makedirs(os.path.join(odk_dir, *paths))
        paths = ["forms", form_directory, "submissions", "logs"]
        os.makedirs(os.path.join(odk_dir, *paths))
        paths = ["forms", form_directory, "submissions", "maps"]
        os.makedirs(os.path.join(odk_dir, *paths))

        # What the form's actions wrote goes with its submissions (formshare.md
        # 8.4). Committed before the TRUNCATE, which commits on its own. It is
        # audited as the person deleting (deleted_by), as a single deletion is,
        # not as the project's owner (user); and cleared before the commit
        # (audited_as).
        with audited_as(
            request.dbsession,
            deleted_by,
            None,
            "taking back the actions of form {}".format(form),
        ):
            take_back_runs(request, project, schema=schema)
        request.dbsession.commit()

        # TRUNCATE is orders of magnitude faster than DELETE for large tables
        # because it deallocates pages directly instead of deleting row by row.
        # Child tables are handled automatically by truncating the whole schema.
        # FOREIGN_KEY_CHECKS is disabled so we can truncate in any order without
        # having to resolve the parent→child hierarchy. It is session-scoped so
        # it does not affect other connections, but the connection goes back to
        # the pool: it is turned on again whatever happens, before the
        # transaction ends, or later writes on that connection would skip
        # every foreign key.
        # Lookup tables (lkp*) are excluded — they hold form definition data
        # populated at deploy time and must not be cleared with submissions.
        request.dbsession.execute(sqlalchemy_text("SET FOREIGN_KEY_CHECKS = 0"))
        try:
            tables = request.dbsession.execute(
                sqlalchemy_text("SHOW TABLES FROM `{}`".format(schema))
            ).fetchall()
            for (table_name,) in tables:
                if not table_name.startswith("lkp"):
                    request.dbsession.execute(
                        sqlalchemy_text(
                            "TRUNCATE TABLE `{}`.`{}`".format(schema, table_name)
                        )
                    )
        finally:
            request.dbsession.execute(sqlalchemy_text("SET FOREIGN_KEY_CHECKS = 1"))
        request.dbsession.commit()

        log.info(
            "ZapSubmissions: User {} has deleted all submissions in form {} for project {} on {}".format(
                deleted_by, form, project, string_date
            )
        )
    except Exception as e:
        log.error("Unable to remove submissions. Error {}".format(str(e)))
        return False, str(e)

    # The submissions are gone by now, and the indexes only follow them. One
    # that cannot be cleared is said, but the deletion stands: it used to be
    # told as a failure, with the repository already empty
    try:
        delete_dataset_from_index(request.registry.settings, project, form)
        delete_form_records(request.registry.settings, project, form)
    except Exception as e:
        log.error(
            "All submissions of form {} in project {} were deleted, but the "
            "search index still lists them: {}".format(form, project, str(e))
        )
        _ = request.translate
        return True, _(
            "All submissions were deleted, but they could not be removed from "
            "the search index, which may still count them."
        )
    return True, ""


def update_record_with_id(
    request, user, project, form, schema, table, rowuuid, data, reason=None
):
    """Writes the values of one row for the API (/api_update). Returns (True,
    "") or (False, message). data is left with the values written. reason is
    why, for the audit log.

    A multi-select is written as the cleaning grid writes it: its answer,
    the options separated by spaces, and a row per option in its own table,
    whose key to the lookup refuses an option the lookup does not have. The
    row's values and the options are one transaction: one option refused,
    nothing is written. The API used to write the answer alone, and the
    option rows kept the options it replaced."""
    columns = _table_columns(request, schema, table)
    keys = {
        row[0]
        for row in request.dbsession.execute(
            sqlalchemy_text(
                "SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE "
                "TABLE_SCHEMA = :schema AND TABLE_NAME = :table AND COLUMN_KEY = 'PRI'"
            ),
            {"schema": schema, "table": table},
        ).fetchall()
    }
    data.pop("rowuuid", None)
    data.pop("rowindex", None)
    data.pop("apikey", None)
    # What is left out, to say so when nothing else remains
    left_out = sorted(a_key for a_key in data.keys() if a_key in keys)
    for a_key in keys:
        data.pop(a_key, None)

    # field_is_editable answers "true" or "false" for the grid, so it is
    # compared as such; and the dict cannot shrink while being iterated.
    # Nothing MySQL derives is written either (CLAUDE.md).
    for a_key in list(data.keys()):
        if field_is_editable(a_key) == "false" or columns.get(a_key):
            left_out.append(a_key)
            data.pop(a_key, None)

    # Nothing left to write: the UPDATE would have no SET, and MySQL would
    # answer with a syntax error (1064) where the client needs a refusal
    if not data:
        if left_out:
            return False, request.translate(
                "Nothing was updated: {} cannot be changed. A row's key, "
                "a column FormShare keeps and one MySQL derives are not edited"
            ).format(", ".join(sorted(left_out)))
        return False, request.translate(
            "Nothing was updated: the request names no field to change"
        )

    fields_not_found = [a_key for a_key in data.keys() if a_key not in columns]
    if len(fields_not_found) == 0:
        table_keys, multiselects = _multiselects(
            request, project, form, table, data.keys()
        )
        options = {}
        for a_field in multiselects:
            options[a_field] = multiselect_options(data[a_field])
            data[a_field] = " ".join(options[a_field]) or None
        # The names are the table's own, checked above; the values go in as
        # parameters, never into the statement.
        try:
            updates = [
                "{} = :v{}".format(_quoted(a_key), index)
                for index, a_key in enumerate(data.keys())
            ]
            sql = sqlalchemy_text(
                "UPDATE {}.{} SET {} WHERE rowuuid = :rowuuid".format(
                    _quoted(schema), _quoted(table), ",".join(updates)
                )
            )
            statements = {
                a_field: _option_statements(
                    schema, options_table, option_column, table_keys
                )
                for a_field, (options_table, option_column) in multiselects.items()
            }
            keys_sql = sqlalchemy_text(
                "SELECT {} FROM {}.{} WHERE rowuuid = :rowuuid".format(
                    ",".join(_quoted(a_key) for a_key in table_keys) or "rowuuid",
                    _quoted(schema),
                    _quoted(table),
                )
            )
        except ValueError as e:
            return False, str(e)
        values = {
            "v{}".format(index): data[a_key] for index, a_key in enumerate(data.keys())
        }
        values["rowuuid"] = rowuuid
        sql_url = request.registry.settings.get("sqlalchemy.url")
        engine = create_engine(sql_url, poolclass=NullPool)
        session = Session(bind=engine)
        try:
            session.execute(
                sqlalchemy_text("SET @odktools_current_user = :user"), {"user": user}
            )
            session.execute(
                sqlalchemy_text("SET @odktools_update_reason = :reason"),
                {"reason": reason},
            )
            session.execute(sql, values)
            if statements:
                row = session.execute(keys_sql, {"rowuuid": rowuuid}).fetchone()
                if row is None:
                    session.rollback()
                    return False, request.translate("This submission does not exist")
                key_values = {
                    "k{}".format(index): row[index] for index in range(len(table_keys))
                }
                for a_field, field_statements in statements.items():
                    refused = _write_options(
                        session, field_statements, key_values, options[a_field]
                    )
                    if refused is not None:
                        session.rollback()
                        return False, option_refused_message(
                            request.translate, refused, a_field
                        )
            session.commit()
            return True, ""
        except Exception as e:
            refusal = _write_refusal(e, request.translate, for_api=True)
            if refusal is not None:
                return False, refusal
            return False, str(e)
        finally:
            # Closing rolls back what a failed statement left open, and with
            # it the lock MySQL holds on the table until then (see
            # update_data).
            session.close()
            engine.dispose()
    else:
        return (
            False,
            request.translate(
                "The following fields where not found in table {}".format(table)
            )
            + ": "
            + ",".join(fields_not_found),
        )
