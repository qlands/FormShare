import datetime
import glob
import json
import logging
from formshare.processes.logging.loggerclass import SecretLogger
import mimetypes
import os
import re
import shutil
import uuid
from hashlib import md5
import traceback
import formshare.plugins as p
import formshare.plugins as plugins
import pandas as pd
import time
from formshare.processes.db import (
    case_creator_being_deleted,
    deletion_refusal,
    forms_of_deletion,
    mark_for_deletion,
    record_deletion_error,
    get_project_id_from_name,
    get_form_details,
    get_form_data,
    update_form,
    add_file_to_form,
    get_form_files,
    get_project_published_lists,
    remove_file_from_form,
    form_file_exists,
    get_all_assistants,
    add_assistant_to_form,
    count_form_assistants,
    count_form_groups,
    get_form_assistants,
    get_form_assistants_through_groups,
    update_assistant_privileges,
    remove_assistant_from_form,
    get_project_groups,
    add_group_to_form,
    get_form_groups,
    update_group_privileges,
    remove_group_from_form,
    get_form_xls_file,
    set_form_status,
    get_assigned_assistants,
    get_form_processing_products,
    get_task_status,
    get_output_by_task,
    copy_assistants,
    get_form_directories_for_schema,
    get_forms_for_schema,
    get_media_files,
    get_maintable_information,
    update_dictionary_tables,
    get_case_lookup_fields,
    add_case_lookup_field,
    remove_case_lookup_field,
    update_case_lookup_field_alias,
    get_field_details,
    invalid_aliases,
    alias_exists,
    field_exists,
    get_form_partners,
    add_partner_to_form,
    update_partner_form_options,
    remove_partner_from_form,
    get_form_survey_file,
    get_form_xml_create_file,
    get_form_xml_insert_file,
    get_project_access_type,
    get_project_details,
    get_extended_project_details,
    get_number_of_case_creators,
    get_number_of_case_creators_with_repository,
    get_case_form,
    get_forms_number,
    is_file_a_lookup,
    get_name_and_label_from_file,
    update_lookup_from_csv,
    get_case_creator_forms,
)
from formshare.processes.db.actions import get_form_actions
from formshare.processes.db.case_management import (
    get_case_link_consumer,
    get_published_list_by_filename,
    inherit_consumers,
)
from formshare.processes.elasticsearch.repository_index import (
    delete_dataset_from_index,
    get_number_of_datasets_with_gps,
)
from formshare.processes.email.send_email import send_error_to_technical_team
from formshare.processes.odk.api import (
    get_odk_path,
    upload_odk_form,
    retrieve_form_file,
    update_odk_form,
    get_missing_support_files,
    import_external_data,
    create_repository,
    merge_versions,
    link_merge_child,
    check_jxform_file,
    describe_ambiguous_selects,
    invalid_option_values_heading,
    describe_invalid_option_values,
    ambiguous_selects_heading,
    store_file_in_directory,
    retrieve_form_file_stream,
    output_file_errors,
    output_file_error_heading,
    output_file_error_report,
    describe_output_file_errors,
    geojson_without_features,
    machine_xml,
)
from formshare.processes.db.encryption import (
    KEY_NEEDED,
    describe_invalid_encrypted_fields,
    encryption_change_message,
    invalid_encrypted_fields_heading,
    key_needed_message,
    marked_columns,
)
from formshare.processes.odk.processes import get_form_primary_key, get_form_case_params
from formshare.processes.odk.foreign_entities import (
    declared_entity,
    entity_notice,
    list_file_name,
)
from formshare.plugins.helpers import feature_exists
from formshare.processes.storage import (
    store_file,
    delete_stream,
    get_temporary_file,
)
from formshare.processes.submission.api import (
    get_submission_media_files,
    get_submission_json_files,
    json_to_csv,
    get_gps_points_from_form,
    get_tables_from_form,
    get_dataset_info_from_file,
    get_fields_from_table,
    list_submission_media_files,
    get_submission_media_file,
    get_tables_from_original_form,
)
from formshare.products import get_form_products
from formshare.products.deletion import queue_form_deletion
from formshare.products import stop_task
from formshare.products.export.kml import generate_kml_file
from formshare.products.export.media import generate_media_zip_file
from formshare.products.export.xlsx import (
    generate_public_xlsx_file,
    generate_private_xlsx_file,
)
from formshare.products.export.zip_csv import (
    generate_private_zip_csv_file,
    generate_public_zip_csv_file,
)
from formshare.products.export.zip_json import (
    generate_private_zip_json_file,
    generate_public_zip_json_file,
)
from formshare.processes.project_logo import LOGO_FILE_NAME
from formshare.views.classes import PrivateView
from lxml import etree
from formshare.middleware.httpexceptions import HTTPFound, HTTPNotFound
from formshare.middleware.response import FileResponse
from formshare.processes.odk.geojson import check_geojson, update_lookup_from_geo_json

logging.setLoggerClass(SecretLogger)
log = logging.getLogger("formshare")


def remove_column_from_array(column, array):
    idx = -1
    pos = 0
    for clm in array:
        if column.upper() == clm.upper():
            idx = pos
        pos = pos + 1
    if idx >= 0:
        array.pop(idx)


# What the merge check may report and still let the merge go ahead: a field that
# is new, a table that is new, and a description that changed, which the user is
# asked to confirm separately. Everything else stops it, including a code added
# to RSTools after this list was written.
MERGE_ERRORS_THAT_ALLOW_A_MERGE = ["FNF", "TNF", "VNS"]


class FormDetails(PrivateView):
    def report_critical_error(
        self, user, project, form, error_code, message
    ):  # pragma: no cover
        send_error_to_technical_team(
            self.request,
            "Error while creating the repository for form {} in "
            "project {}. \nAccount: {}\nError: {}\nMessage: {}\n".format(
                form, project, user, error_code, message
            ),
        )
        log.error(
            "Error while creating the repository for form {} in "
            "project {}. \nAccount: {}\nError: {}\nMessage: {}\n".format(
                form, project, user, error_code, message
            )
        )

    def check_repository(
        self,
        c_user_id,
        c_project_id,
        c_form_id,
        survey_file,
        primary_key,
        external_files,
    ):
        odk_dir = get_odk_path(self.request)
        uid = str(uuid.uuid4())
        paths = ["tmp", uid]
        os.makedirs(os.path.join(odk_dir, *paths))

        paths = ["tmp", uid, "create.xml"]
        create_file = os.path.join(odk_dir, *paths)

        paths = ["tmp", uid, "insert.xml"]
        insert_file = os.path.join(odk_dir, *paths)

        return check_jxform_file(
            self.request,
            c_user_id,
            c_project_id,
            c_form_id,
            survey_file,
            create_file,
            insert_file,
            primary_key,
            external_files,
        )

    def check_merge(
        self,
        user_id,
        project_id,
        new_form_id,
        new_form_directory,
        old_form_id,
        old_create_file,
        old_insert_file,
        old_form_pkey,
        old_form_deflang,
        old_form_othlangs,
    ):
        errors = []
        odk_path = get_odk_path(self.request)
        created, message = create_repository(
            self.request,
            user_id,
            project_id,
            new_form_id,
            odk_path,
            new_form_directory,
            old_form_pkey,
            False,
            "",
            "",
            old_form_deflang,
            old_form_othlangs,
            True,
        )
        if created == 0:
            new_create_file = os.path.join(
                odk_path, *["forms", new_form_directory, "repository", "create.xml"]
            )
            new_insert_file = os.path.join(
                odk_path, *["forms", new_form_directory, "repository", "insert.xml"]
            )

            form_data = get_form_data(self.request, project_id, new_form_id)

            # If it is a case form and its follow up, activate or deactivate then
            # we modify the create XML file to:
            # - Link the form_caseselector of the form with the form_pkey of the creator form.
            # This will allow a proper merge between Forms
            if form_data["form_case"] == 1 and form_data["form_casetype"] > 1:
                form_creator = get_case_form(self.request, project_id)
                form_creator_data = get_form_data(
                    self.request, project_id, form_creator
                )
                creator_pkey_data = get_field_details(
                    self.request,
                    project_id,
                    form_creator,
                    "maintable",
                    form_creator_data["form_pkey"],
                )
                tree = etree.parse(new_create_file)
                root = tree.getroot()
                table = root.find(".//table[@name='maintable']")
                if table is not None:
                    field = table.find(
                        ".//field[@name='" + form_data["form_caseselector"] + "']"
                    )
                    if field is not None:
                        field.set("type", creator_pkey_data["field_type"])
                        field.set("size", str(creator_pkey_data["field_size"]))
                        field.set(
                            "rtable",
                            form_creator_data["form_schema"] + ".maintable",
                        )
                        field.set("rfield", form_creator_data["form_pkey"])
                        field.set("rname", "fk_" + str(uuid.uuid4()).replace("-", "_"))
                        field.set("rlookup", "false")
                        # Save the changes in the XML Create file
                        if not os.path.exists(new_create_file + ".case.bk"):
                            shutil.copy(new_create_file, new_create_file + ".case.bk")
                        tree.write(
                            new_create_file,
                            pretty_print=True,
                            xml_declaration=True,
                            encoding="utf-8",
                        )
                    else:  # pragma: no cover
                        #  This might not be possible to happen. Left here just in case
                        log.error(
                            "The selector field {} was not found in {}".format(
                                form_data["form_caseselector"], new_create_file
                            )
                        )
                        return (
                            1,
                            "The case selector field {} was not found in the ODK form".format(
                                form_data["form_caseselector"]
                            ),
                        )
                else:  # pragma: no cover
                    #  This might not be possible to happen. Left here just in case
                    log.error("Main table was not found in {}".format(new_create_file))
                    return (
                        1,
                        "Main table was not found in {}".format(new_create_file),
                    )

            else:
                # A registry follow-up. The parent's create.xml carries the
                # links applied when its repository was built -- the selectors
                # retyped to the source's rowuuid, their foreign keys, the
                # membership trigger on the case link -- and the fresh file
                # jxformtomysql just wrote knows none of it, so mergeversions
                # would refuse every selector as a type change. Give the new
                # file the same links first (link_merge_child explains); a
                # version that dropped or changed its case link is refused
                # here, with the reason, like any other merge error.
                new_create_sql = os.path.join(
                    odk_path, *["forms", new_form_directory, "repository", "create.sql"]
                )
                link_code, link_message = link_merge_child(
                    self.request,
                    project_id,
                    old_form_id,
                    new_form_id,
                    new_create_file,
                    new_create_sql,
                )
                if link_code != 0:
                    return 1, json.dumps({"errors": [link_message]})

            merged, output = merge_versions(
                self.request,
                odk_path,
                new_form_directory,
                new_create_file,
                new_insert_file,
                old_create_file,
                old_insert_file,
                "formshare_sensitive|formshare_encrypted|formshare_ontological_term",
            )
            if merged == 0:
                form_data = {"form_abletomerge": 1}
                update_form(self.request, project_id, new_form_id, form_data)
                return 0, ""
            else:
                try:
                    root = etree.fromstring(output)
                    xml_errors = root.findall(".//error")
                    if xml_errors:
                        fatal_error = False
                        for a_error in xml_errors:
                            error_code = a_error.get("code")
                            # Anything not named here stops the merge. The list
                            # is of codes that describe a change a merge can
                            # carry, not of codes that refuse one, because the
                            # other way round a code this version has not heard
                            # of left the form marked mergeable and said
                            # nothing -- so a version RSTools had refused was
                            # published as ready to merge.
                            if error_code in MERGE_ERRORS_THAT_ALLOW_A_MERGE:
                                continue
                            fatal_error = True
                            if error_code == "TNS":
                                table_name = a_error.get("table")
                                c_from = a_error.get("from")
                                c_to = a_error.get("to")
                                errors.append(
                                    self._(
                                        'The repeat "{}" changed parent from "{}" to "{}". '
                                        "You must rename the repeat before merging".format(
                                            table_name, c_from, c_to
                                        )
                                    )
                                )
                            elif error_code == "TWP":  # pragma: no cover
                                #  We leave it here just in case.. TWP might not be possible.
                                table_name = a_error.get("table")
                                c_from = a_error.get("from")
                                errors.append(
                                    self._(
                                        'The parent repeat "{}" of repeat "{}" does not exist anymore.'
                                        ' You must rename the repeat "{}" before merging'.format(
                                            c_from, table_name, table_name
                                        )
                                    )
                                )
                            elif error_code == "FNS":
                                table_name = a_error.get("table")
                                field_name = a_error.get("field")
                                errors.append(
                                    self._(
                                        'The variable "{}" in repeat "{}" changed type. '
                                        "You must rename the variable before merging.".format(
                                            field_name, table_name
                                        )
                                    )
                                )
                            elif error_code == "RNS":
                                table_name = a_error.get("table")
                                field_code = a_error.get("field")
                                errors.append(
                                    self._(
                                        'The variable "{}" in repeat "{}" has a different choice list name. '
                                        "You must rename the variable before merging. ".format(
                                            field_code, table_name
                                        )
                                    )
                                )
                            elif error_code == "ENC":
                                # A version marks a column the repository
                                # holds in clear, or unmarks a sealed one
                                # (field encryption): the answers already
                                # there would have to be sealed or opened.
                                table_name = a_error.get("table")
                                field_name = a_error.get("field")
                                errors.append(
                                    encryption_change_message(
                                        self._,
                                        table_name,
                                        field_name,
                                        (table_name, field_name)
                                        in marked_columns(old_create_file),
                                    )
                                )
                            elif error_code == "ACD":
                                errors.append(
                                    self._(
                                        'The form changed "allow_choice_duplicates" from "{}" to "{}". '
                                        "It decides how the lookup tables are keyed and cannot change "
                                        "once the repository exists. You must fix it in the Excel "
                                        "file before merging.".format(
                                            a_error.get("from"), a_error.get("to")
                                        )
                                    )
                                )
                            else:  # pragma: no cover
                                errors.append(
                                    self._(
                                        "The new version cannot be merged into the existing "
                                        'repository. The check reported "{}".'.format(
                                            error_code
                                        )
                                    )
                                )
                        if not fatal_error:
                            form_data = {"form_abletomerge": 1}
                            update_form(
                                self.request, project_id, new_form_id, form_data
                            )
                            return 0, ""
                        else:
                            error_string = json.dumps({"errors": errors})
                            return 1, error_string
                except Exception as e:
                    send_error_to_technical_team(
                        self.request,
                        "Error while parsing the result of a merge. "
                        "Merging form {} into {} in project {}. \nAccount: {}\nError: \n{}".format(
                            new_form_id, old_form_id, project_id, user_id, str(e)
                        ),
                    )
                    errors.append(
                        self._(
                            "Unknown error while merging. A message has been sent to the support team and "
                            "they will contact you ASAP."
                        )
                    )
        else:  # pragma: no cover
            # This might not happen. Left here just in case. Don't cover it in tests
            if created == 1:
                # Internal error: Report issue
                self.report_critical_error(
                    user_id, project_id, new_form_id, created, message
                )
                errors.append(
                    self._(
                        "An unexpected error occurred while processing the merge. "
                        "An email has been sent to the technical team and they will contact you ASAP."
                    )
                )
            if created == 2:
                # 64 or more relationships. Report issue because this was checked before
                self.report_critical_error(
                    user_id, project_id, new_form_id, created, message
                )
                errors.append(
                    self._(
                        "An unexpected error occurred while processing the merge. "
                        "An email has been sent to the technical team and they will contact you ASAP."
                    )
                )
            if created == 34:
                # Too many fields. Report issue because this was checked before
                self.report_critical_error(
                    user_id, project_id, new_form_id, created, message
                )
                errors.append(
                    self._(
                        "An unexpected error occurred while processing the merge. "
                        "An email has been sent to the technical team and they will contact you ASAP."
                    )
                )
            if created == 35:
                # Or other was used. Report issue because this was checked before
                self.report_critical_error(
                    user_id, project_id, new_form_id, created, message
                )
                msg = self._(
                    'Your ODK form uses select or multi-select variables with "or other." '
                    'Using "or other" is a bad practice because FormShare would need to assume the code '
                    'for "other" and the variable\'s name to store "other." '
                    'Using "or other" was allowed before, but not anymore. '
                    'Manually add an option for "other" in your select and multi-select variables and '
                    'a text variable to store "other."'
                )
                errors.append(msg)
            if created == 7:
                # Malformed language in the ODK Form. Report issue because this was checked before
                self.report_critical_error(
                    user_id, project_id, new_form_id, created, message
                )
                errors.append(
                    self._(
                        "An unexpected error occurred while processing the merge. "
                        "An email has been sent to the technical team and they will contact you ASAP."
                    )
                )
            if created == 8:
                # Options without labels. Report issue because this was checked before
                self.report_critical_error(
                    user_id, project_id, new_form_id, created, message
                )
                errors.append(
                    self._(
                        "An unexpected error occurred while processing the merge. "
                        "An email has been sent to the technical team and they will contact you ASAP."
                    )
                )
            if 3 <= created <= 6:
                if created == 3:
                    errors.append(
                        self._(
                            "This new version of the form has multiple languages when the previous one did not."
                            '\n\nUse the "Fix language" button to set the languages in '
                            "this version of the ODK Form."
                        )
                    )
                if created == 4:
                    root = etree.fromstring(message)
                    language_array = root.findall(".//language")
                    error_message = self._(
                        "This version of the ODK Form differs in the languages used. "
                        "The following languages are undefined:\n\n"
                    )
                    for a_language in language_array:
                        error_message = (
                            error_message + "\t" + a_language.get("name", "") + "\n"
                        )
                    error_message = (
                        error_message
                        + '\nUse the "Fix language" button to set the languages in this '
                        "version of the ODK Form."
                    )
                    errors.append(error_message)
                if created != 3 and created != 4:
                    self.report_critical_error(
                        user_id, project_id, new_form_id, created, message
                    )
                    errors.append(
                        self._(
                            "An unexpected error occurred while processing the merge. "
                            "An email has been sent to the technical team and they will contact you ASAP."
                        )
                    )

            if created == 14:
                txt_message = (
                    'The following files have invalid characters like : in the column heads". '
                    "Only _ is allowed. \n"
                )
                root = etree.fromstring(message)
                files_with_problems = root.findall(".//file")
                if files_with_problems:
                    for a_file in files_with_problems:
                        txt_message = (
                            txt_message
                            + "\t"
                            + os.path.basename(a_file.get("name", ""))
                            + "\n"
                        )
                errors.append(txt_message)
            if created == 15:
                txt_message = "The following files have an invalid structure: \n"
                root = etree.fromstring(message)
                files_with_problems = root.findall(".//file")
                if files_with_problems:
                    for a_file in files_with_problems:
                        txt_message = txt_message + "\t" + a_file.get("name", "") + "\n"
                errors.append(txt_message)
            if created == 26:
                txt_message = "The following GeoJSON file cannot be opened: \n"
                root = etree.fromstring(message)
                files_with_problems = root.findall(".//file")
                if files_with_problems:
                    for a_file in files_with_problems:
                        txt_message = txt_message + "\t" + a_file.get("name", "") + "\n"
                errors.append(txt_message)
            if created == 27:
                txt_message = (
                    "The following GeoJSON file is not a FeatureCollection: \n"
                )
                root = etree.fromstring(message)
                files_with_problems = root.findall(".//file")
                if files_with_problems:
                    for a_file in files_with_problems:
                        txt_message = txt_message + "\t" + a_file.get("name", "") + "\n"
                errors.append(txt_message)
            if created == 28:  # pragma: no cover
                # The copy of a published GeoJSON list is emptied for the
                # build, which an RSTools before rstools.md 27 (2026-10-07)
                # refuses; nothing ends with 28 since.
                errors.append(
                    geojson_without_features(
                        message,
                        {
                            a_list["list_filename"]
                            for a_list in get_project_published_lists(
                                self.request, project_id
                            )
                        },
                        self._,
                    )
                )
            if created == 29:
                txt_message = "The following GeoJSON file does not have properties: \n"
                root = etree.fromstring(message)
                files_with_problems = root.findall(".//file")
                if files_with_problems:
                    for a_file in files_with_problems:
                        txt_message = txt_message + "\t" + a_file.get("name", "") + "\n"
                errors.append(txt_message)
            if created == 30:
                txt_message = "The following GeoJSON file does not have the id or title columns: \n"
                root = etree.fromstring(message)
                files_with_problems = root.findall(".//file")
                if files_with_problems:
                    for a_file in files_with_problems:
                        txt_message = txt_message + "\t" + a_file.get("name", "") + "\n"
                errors.append(txt_message)
            if created == 31:
                txt_message = (
                    "The following GeoJSON file has features without geometry: \n"
                )
                root = etree.fromstring(message)
                files_with_problems = root.findall(".//file")
                if files_with_problems:
                    for a_file in files_with_problems:
                        txt_message = txt_message + "\t" + a_file.get("name", "") + "\n"
                errors.append(txt_message)
            if created == 32:
                txt_message = (
                    "The following GeoJSON file has features that are not point: \n"
                )
                root = etree.fromstring(message)
                files_with_problems = root.findall(".//file")
                if files_with_problems:
                    for a_file in files_with_problems:
                        txt_message = txt_message + "\t" + a_file.get("name", "") + "\n"
                errors.append(txt_message)
            if created == 9:
                # Duplicated options
                root = etree.fromstring(message)
                txt_message = (
                    self._("FormShare thoroughly checks your ODK for inconsistencies.")
                    + "\n"
                )
                txt_message = (
                    txt_message + ambiguous_selects_heading(root, self._) + "\n"
                )
                for a_message in describe_ambiguous_selects(root, self._):
                    txt_message = txt_message + "\t" + a_message + "\n"
                errors.append(txt_message)

            if created == 37:
                # An option value the repository cannot keep as written
                # (rstools.md 8.9). The upload check refuses such a form
                # first, so a merge check meets it only for a version that
                # was uploaded before the check existed.
                root = etree.fromstring(message)
                txt_message = (
                    self._("FormShare thoroughly checks your ODK for inconsistencies.")
                    + "\n"
                )
                txt_message = txt_message + invalid_option_values_heading(self._) + "\n"
                for a_line in describe_invalid_option_values(root, self._):
                    txt_message = txt_message + "\t" + a_line + "\n"
                errors.append(txt_message)

            if created == 39:  # pragma: no cover
                # A question marked fs_encrypted that cannot be. The upload
                # check refuses such a version first, so only one uploaded
                # before the mark existed gets here.
                root = etree.fromstring(machine_xml(message))
                txt_message = invalid_encrypted_fields_heading(self._) + "\n"
                for a_line in describe_invalid_encrypted_fields(root, self._):
                    txt_message = txt_message + "\t" + a_line + "\n"
                errors.append(txt_message)

            if created == KEY_NEEDED:
                # The version encrypts answers and the project has no key
                # to seal them with (formshare.md 6.6).
                errors.append(key_needed_message(self._, message))

            if created == 38:
                # A file of the new version could not be written (rstools.md
                # 17.2): the server's fault, not the form's. Nothing records
                # the verdict, so the next visit checks the version again.
                files = output_file_errors(message)
                self.report_critical_error(
                    user_id,
                    project_id,
                    new_form_id,
                    created,
                    output_file_error_report(files) or message,
                )
                txt_message = output_file_error_heading(self._) + "\n"
                for a_line in describe_output_file_errors(files, self._):
                    txt_message = txt_message + "\t" + a_line + "\n"
                errors.append(txt_message)

            if created == 36:
                # Options with spaces used in multi-selects
                root = etree.fromstring(message)
                invalid_items = root.findall(".//invalidItem")
                txt_message = (
                    self._("FormShare thoroughly checks your ODK for inconsistencies.")
                    + "\n"
                )
                txt_message = (
                    txt_message
                    + self._(
                        "The ODK you just submitted have multi-select variables with spaces in their options. "
                        "See details below:"
                    )
                    + "\n"
                )
                if invalid_items:
                    for a_item in invalid_items:
                        variable_name = a_item.get("variableName")
                        duplicated_option = a_item.get("invalidValue")
                        txt_message = (
                            txt_message
                            + "\t"
                            + self._("Option {} in variable {}").format(
                                duplicated_option, variable_name
                            )
                            + "\n"
                        )
                errors.append(txt_message)

            if created == 10:
                # Primary key not found
                errors.append(
                    self._(
                        "The primary key was not found in the ODK form or is inside a repeat"
                    )
                )
            if created == 11 or created == 12:
                # Parsing XML error
                if created == 11:
                    txt_message = (
                        self._(
                            "The following files are missing and you need to attach them:"
                        )
                        + "\n"
                    )
                else:
                    txt_message = (
                        self._(
                            "There was an error while processing some of the XML resource files:"
                        )
                        + "\n"
                    )
                root = etree.fromstring(message)
                file_list = root.findall(".//file")
                if file_list:
                    for a_file in file_list:
                        txt_message = txt_message + "\t" + a_file.get("name") + "\n"
                errors.append(txt_message)
            if 13 <= created <= 15:
                # Parsing CSV error
                if created == 13:
                    txt_message = (
                        self._(
                            "The following files are missing and you need to attach them:"
                        )
                        + "\n"
                    )
                else:
                    if created == 14:
                        txt_message = (
                            self._(
                                "The following CSV resource files have invalid characters:"
                            )
                            + "\n"
                        )
                    else:
                        txt_message = (
                            self._(
                                "There was an error while processing some of the CSV resource files:"
                            )
                            + "\n"
                        )
                root = etree.fromstring(message)
                file_list = root.findall(".//file")
                if file_list:
                    for a_file in file_list:
                        txt_message = txt_message + "\t" + a_file.get("name") + "\n"
                errors.append(txt_message)
            if created == 16:
                # Search error. Report issue
                self.report_critical_error(
                    user_id, project_id, new_form_id, created, message
                )
                errors.append(
                    self._(
                        "An unexpected error occurred while processing the search expression. "
                        "An email has been sent to the technical team and they will contact you ASAP."
                    )
                )
            if created == 17:
                # Primary key is invalid
                errors.append(
                    self._(
                        "The variable to control duplicate submissions has an invalid type. "
                        "E.g., the variable cannot be note, picture, video, sound, select_multiple, "
                        "or geo-spacial. It cannot be instanceID. The most appropriate types are text, datetime, "
                        "barcode, calculate, select_one, or integer."
                    )
                )
            if created == 18:
                # Duplicate tables. Report issue because this was checked before
                self.report_critical_error(
                    user_id, project_id, new_form_id, created, message
                )
                errors.append(
                    self._(
                        "An unexpected error occurred while processing the merge. "
                        "An email has been sent to the technical team and they will contact you ASAP."
                    )
                )
            if created == 19:
                # Duplicate fields. Report issue because this was checked before
                self.report_critical_error(
                    user_id, project_id, new_form_id, created, message
                )
                errors.append(
                    self._(
                        "An unexpected error occurred while processing the merge. "
                        "An email has been sent to the technical team and they will contact you ASAP."
                    )
                )
            if created == 20:
                # Invalid fields. Report issue because this was checked before
                self.report_critical_error(
                    user_id, project_id, new_form_id, created, message
                )
                errors.append(
                    self._(
                        "An unexpected error occurred while processing the merge. "
                        "An email has been sent to the technical team and they will contact you ASAP."
                    )
                )
            # jxformtomysql stopped returning 21 with schema format 3.0, when
            # identical choice lists began to share one lookup table
            if created == 21:  # pragma: no cover
                # Duplicated lookups
                txt_message = (
                    self._("The following choices are duplicated in your ODK:") + "\n"
                )
                root = etree.fromstring(message)
                duplicated_tables = root.findall(".//table")
                if duplicated_tables:
                    for a_table in duplicated_tables:
                        txt_message = (
                            txt_message
                            + "- "
                            + a_table.get("name")
                            + " "
                            + self._("with the following duplicates:")
                            + "\n"
                        )
                        duplicated_names = a_table.findall(".//duplicate")
                        if duplicated_names:
                            for a_name in duplicated_names:
                                txt_message = (
                                    txt_message + "\t" + a_name.get("name") + "\n"
                                )
                        txt_message = txt_message + "\t"
                errors.append(txt_message)
            if created == 25:
                txt_message = self._(
                    "This ODK form mixes coded and not coded languages. "
                    "For example label::English (en) and label::Español. "
                    "You need to code all the labels that are marked for translation."
                )
                errors.append(txt_message)
            if created == 24:
                # Table names with more than 64 characters
                txt_message = (
                    self._(
                        "FormShare needs you to shorten the name of some of your tables."
                    )
                    + "\n"
                )
                txt_message = (
                    txt_message
                    + self._(
                        "The following tables have a name longer than 64 characters:"
                    )
                    + "\n"
                )
                root = etree.fromstring(message)
                tables_with_name_error = root.findall(".//table")
                if tables_with_name_error:
                    for a_table in tables_with_name_error:
                        table_name = a_table.get("name")
                        table_msel = a_table.get("msel")
                        if table_msel == "false":
                            txt_message = txt_message + "\t" + table_name + "\n"
                        else:
                            parts = table_name.split("_msel_")
                            txt_message = (
                                txt_message
                                + "\t"
                                + parts[0]
                                + " with select "
                                + parts[1]
                                + "\n"
                            )
                    txt_message = (
                        txt_message
                        + "\n"
                        + self._(
                            "Please shorten the name of the tables and/or the selects and try again."
                        )
                    )
                errors.append(txt_message)
            if created == 22:
                errors.append(message)
            if created == 23:
                errors.append(message)
            if not errors:
                # No branch above knows this code: one RSTools adds, a tool
                # killed by a signal. The version is refused either way; this
                # says why rather than showing an empty list of reasons.
                self.report_critical_error(
                    user_id, project_id, new_form_id, created, message
                )
                errors.append(
                    self._(
                        "An unexpected error occurred while processing the merge. "
                        "An email has been sent to the technical team and they will contact you ASAP."
                    )
                )

        merge_errors = {"errors": errors}
        if created == KEY_NEEDED:
            # The form's page offers the Encryption plugin's set-up link beside
            # these errors (merge_errors.jinja2, block merge_key_needed_extra).
            merge_errors["key_needed"] = True
        error_string = json.dumps(merge_errors)
        # form_data = {"form_abletomerge": 0, "form_mergerrors": error_string}
        # update_form(self.request, project_id, new_form_id, form_data)
        return created, error_string

    def process_view(self):
        start_time = time.perf_counter()
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            access_type = get_project_access_type(
                self.request, project_id, user_id, self.user.login
            )
            if access_type > 4:
                raise HTTPNotFound
            project_details = get_extended_project_details(
                self.request, user_id, project_id
            )
            project_details["access_type"] = access_type
        else:
            raise HTTPNotFound

        form_data = get_form_details(self.request, user_id, project_id, form_id)
        if form_data is not None:
            if form_data["form_schema"] is not None:
                if form_data["form_hasdictionary"] == 0:  # pragma: no cover
                    updated = update_dictionary_tables(
                        self.request, project_id, form_id
                    )
                    if updated:
                        form_dict_data = {"form_hasdictionary": 1}
                        update_form(self.request, project_id, form_id, form_dict_data)

            form_files = get_form_files(self.request, project_id, form_id)

            assistants = get_all_assistants(
                self.request, user_id, project_id, self.user.tenant
            )

            form_assistants = get_form_assistants(
                self.request,
                project_id,
                form_id,
                True,
                self.user.login,
                self.user.tenant,
            )
            form_assistants_through_groups = get_form_assistants_through_groups(
                self.request, project_id, form_id
            )
            groups = get_project_groups(self.request, project_id)
            form_groups = get_form_groups(self.request, project_id, form_id)
            if form_data["form_reqfiles"] is not None:
                required_files = form_data["form_reqfiles"].split(",")
                missing_files = get_missing_support_files(
                    self.request, project_id, form_id, required_files, form_files
                )
            else:
                missing_files = []

            if (
                len(missing_files) == 0
                and form_data["form_reqfiles"] is not None
                and form_data["form_schema"] is None
                and form_data["form_pkey"] is not None
                and form_data["form_repositorypossible"] == -1
            ):
                odk_dir = get_odk_path(self.request)
                media_files = get_media_files(self.request, project_id, form_id)
                tmp_uid = str(uuid.uuid4())
                target_dir = os.path.join(odk_dir, *["tmp", tmp_uid])
                os.makedirs(target_dir)
                for media_file in media_files:
                    store_file_in_directory(
                        self.request,
                        project_id,
                        form_id,
                        media_file.file_name,
                        target_dir,
                    )
                path = os.path.join(odk_dir, *["tmp", tmp_uid, "*.*"])
                files = glob.glob(path)
                media_files = []
                if files:
                    for aFile in files:
                        media_files.append(aFile)
                error, message = self.check_repository(
                    user_id,
                    project_id,
                    form_id,
                    form_data["form_jsonfile"],
                    form_data["form_pkey"],
                    media_files,
                )
                if error == 0:
                    if message == "":
                        form_data["form_repositorypossible"] = 1
                        form_update_data = {"form_repositorypossible": 1}
                        update_form(self.request, project_id, form_id, form_update_data)
                else:
                    form_data["form_repoErrors"] = message
                    form_data["form_repositorypossible"] = 0
            else:
                if (
                    form_data["form_reqfiles"] is None
                    or form_data["form_pkey"] is None
                    or form_data["form_schema"] is not None
                ):
                    if form_data["form_repositorypossible"] != 1:
                        form_data["form_repositorypossible"] = 1
                        form_update_data = {"form_repositorypossible": 1}
                        update_form(self.request, project_id, form_id, form_update_data)
            merge_language_problem = False
            if (
                len(missing_files) == 0
                and form_data["form_abletomerge"] == -1
                and form_data["parent_form"] is not None
            ):
                if form_data["form_mergelngerror"] != 2:
                    def_language_to_use = form_data["parent_form_data"]["form_deflang"]
                    other_languages_to_use = form_data["parent_form_data"][
                        "form_othlangs"
                    ]
                else:
                    def_language_to_use = form_data["form_deflang"]
                    other_languages_to_use = form_data["form_othlangs"]
                able_to_merge, errors = self.check_merge(
                    user_id,
                    project_id,
                    form_id,
                    form_data["form_directory"],
                    form_data["parent_form_data"]["form_id"],
                    form_data["parent_form_data"]["form_createxmlfile"],
                    form_data["parent_form_data"]["form_insertxmlfile"],
                    form_data["parent_form_data"]["form_pkey"],
                    def_language_to_use,
                    other_languages_to_use,
                )
                if able_to_merge == 0:
                    form_data["form_abletomerge"] = 1
                else:
                    if (
                        able_to_merge == 22
                        or able_to_merge == 23
                        or (3 <= able_to_merge <= 6)
                    ):
                        merge_language_problem = True
                        update_form(
                            self.request,
                            project_id,
                            form_id,
                            {"form_mergelngerror": 1},
                        )
                        form_data["form_mergelngerror"] = 1
                        form_data["form_abletomerge"] = 0
                        form_data["form_mergerrors"] = errors
                    else:
                        form_data["form_abletomerge"] = 0
                        form_data["form_mergerrors"] = errors
            merging_errors = {"errors": []}
            if form_data["form_abletomerge"] == 0:
                merging_errors = json.loads(form_data["form_mergerrors"])
            if form_data["form_reptask"] is not None:
                res_code, error = get_task_status(
                    self.request, form_data["form_reptask"]
                )
                task_data = {"rescode": res_code, "error": error}
            else:
                task_data = {"rescode": None, "error": None}

            if form_data["form_mergetask"] is not None:
                res_code, error = get_task_status(
                    self.request, form_data["form_mergetask"]
                )
                merge_task_data = {"rescode": res_code, "error": error}
            else:
                merge_task_data = {"rescode": None, "error": None}

            dictionary_data = get_tables_from_form(self.request, project_id, form_id)
            num_sensitive = 0
            num_tables = 0
            for a_table in dictionary_data:
                num_tables = num_tables + 1
                num_sensitive = num_sensitive + a_table.get("numsensitive", 0)
            if form_data["form_schema"] is None:
                forms = [form_id]
            else:
                forms = get_forms_for_schema(self.request, form_data["form_schema"])
            number_with_gps = get_number_of_datasets_with_gps(
                self.request.registry.settings, project_id, forms
            )
            products = get_form_products(self.request, project_id, form_id)

            form_survey_columns = []
            if form_data["form_surveycolumns"] is not None:
                if form_data["form_surveycolumns"].find(",") >= 0:
                    form_survey_columns = form_data["form_surveycolumns"].split(",")
                else:
                    form_survey_columns = form_data["form_surveycolumns"].split("|")

            form_choices_columns = []
            if form_data["form_choicescolumns"] is not None:
                if form_data["form_choicescolumns"].find(",") >= 0:
                    form_choices_columns = form_data["form_choicescolumns"].split(",")
                else:
                    form_choices_columns = form_data["form_choicescolumns"].split("|")

            form_invalid_columns = []
            if form_data["form_invalidcolumns"] is not None:
                if form_data["form_invalidcolumns"].find(",") >= 0:
                    form_invalid_columns = form_data["form_invalidcolumns"].split(",")
                else:
                    form_invalid_columns = form_data["form_invalidcolumns"].split("|")

            remove_column_from_array("formshare_sensitive", form_survey_columns)
            remove_column_from_array("formshare_encrypted", form_survey_columns)
            remove_column_from_array("fs_encrypted", form_survey_columns)
            remove_column_from_array("formshare_unique", form_survey_columns)
            remove_column_from_array("formshare_ontological_term", form_survey_columns)
            remove_column_from_array("formshare_ontological_term", form_choices_columns)

            for a_plugin in p.PluginImplementations(p.IFormDataColumns):
                a_plugin.filter_form_survey_columns(
                    self.request, user_id, project_id, form_id, form_survey_columns
                )
                a_plugin.filter_form_choices_columns(
                    self.request, user_id, project_id, form_id, form_choices_columns
                )

            # A form written for ODK Central's entities uploads like any
            # other, and nothing of its entities happens (formshare.md 3.6).
            # Its page says what to set up instead, to those who can
            entity = declared_entity(form_data["form_jsonfile"])
            form_entity_notice = None
            if entity is not None and access_type < 4:
                form_entity_notice = entity_notice(
                    self._,
                    entity,
                    project_details["project_case"] != 1
                    and feature_exists("workflows"),
                    get_published_list_by_filename(
                        self.request, project_id, list_file_name(entity)
                    )
                    is not None,
                    get_case_link_consumer(self.request, project_id, form_id)
                    is not None,
                    len(get_form_actions(self.request, project_id, form_id)) > 0,
                )

            res = {
                "projectDetails": project_details,
                "formid": form_id,
                "formDetails": form_data,
                "userid": user_id,
                "formFiles": form_files,
                "assistants": assistants,
                "formassistants": form_assistants,
                "form_assistants_through_groups": form_assistants_through_groups,
                "groups": groups,
                "formgroups": form_groups,
                "withgps": number_with_gps,
                "missingFiles": ", ".join(missing_files),
                "taskdata": task_data,
                "mergetaskdata": merge_task_data,
                "numsensitive": num_sensitive,
                "numtables": num_tables,
                "products": products,
                "form_partners": get_form_partners(self.request, project_id, form_id),
                "processing": get_form_processing_products(
                    self.request, project_id, form_id, form_data["form_reptask"]
                ),
                "merging_errors": merging_errors,
                "merge_language_problem": merge_language_problem,
                "form_survey_columns": form_survey_columns,
                "form_choices_columns": form_choices_columns,
                "form_invalid_columns": form_invalid_columns,
                "entity_notice": form_entity_notice,
            }
            end_time = time.perf_counter()
            elapsed_time = end_time - start_time
            log.info(
                f'Form Details for form "{form_id}" in project {project_id} elapsed: {elapsed_time:.6f} seconds'
            )
            return res
        else:
            raise HTTPNotFound


class AddNewForm(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                >= 4
            ):
                raise HTTPNotFound
            if "can_forms" not in self.user.roles:
                raise HTTPNotFound
            project_details = get_project_details(self.request, project_id)
            project_details["total_forms"] = get_forms_number(self.request, project_id)
        else:
            raise HTTPNotFound

        if self.request.method == "POST":
            self.returnRawViewResult = True
            odk_path = get_odk_path(self.request)
            for_merging = False
            form_data = self.get_post_dict()
            if "form_target" not in form_data.keys():
                form_data["form_target"] = 0

            if "for_merging" in form_data.keys():
                form_data.pop("for_merging")
                for_merging = True

            form_data.pop("xlsx")

            if form_data["form_target"] == "":
                form_data["form_target"] = 0

            if "keep_assistants" in form_data.keys():
                keep_assistants = True
            else:
                keep_assistants = False

            if "keep_files" in form_data.keys():
                keep_files = True
            else:
                keep_files = False

            if not for_merging:
                if "form_pkey" not in form_data.keys():
                    next_page = self.request.params.get(
                        "next"
                    ) or self.request.route_url(
                        "project_details",
                        userid=project_details["owner"],
                        projcode=project_code,
                    )
                    self.add_error(self._("You need to indicate a primary key"))
                    return HTTPFound(next_page, headers={"FS_error": "true"})
            form_casetype = None
            form_caselabel = None
            form_caseselector = None
            form_casedatetime = None
            if for_merging:
                form_id = self.request.matchdict["formid"]
                # The phones get the new version in place of this one, so it
                # keeps what they do with it (owner, 2026-12-08): a locked
                # form, or one that only its assistants send, would otherwise
                # open to anyone in its new version. Its Edit page changes them
                parent_data = get_form_data(self.request, project_id, form_id) or {}
                form_data["form_lock"] = parent_data.get("form_lock") or 0
                form_data["form_requireslogin"] = (
                    parent_data.get("form_requireslogin") or 0
                )
                primary_key = get_form_primary_key(self.request, project_id, form_id)
                if project_details["project_case"] == 1:
                    (
                        form_casetype,
                        form_caselabel,
                        form_caseselector,
                        form_casedatetime,
                    ) = get_form_case_params(self.request, project_id, form_id)
                    if form_casedatetime is None:
                        form_casedatetime = form_data.get("form_casedatetime", None)
            else:
                primary_key = form_data.get("form_pkey", None)
                if project_details["project_case"] == 1:
                    if project_details["total_forms"] == 0:
                        form_casetype = 1
                        form_caselabel = form_data.get("form_caselabel", "")
                        form_casedatetime = form_data.get("form_casedatetime", "")
                        if form_caselabel == "":
                            next_page = self.request.params.get(
                                "next"
                            ) or self.request.route_url(
                                "project_details",
                                userid=project_details["owner"],
                                projcode=project_code,
                            )
                            self.add_error(
                                self._(
                                    "You need to indicate a variable for labeling the cases"
                                )
                            )
                            return HTTPFound(next_page, headers={"FS_error": "true"})
                        if form_casedatetime == "":
                            next_page = self.request.params.get(
                                "next"
                            ) or self.request.route_url(
                                "project_details",
                                userid=project_details["owner"],
                                projcode=project_code,
                            )
                            self.add_error(
                                self._(
                                    "You need to indicate a variable for recording the date of each case"
                                )
                            )
                            return HTTPFound(next_page, headers={"FS_error": "true"})
                        if form_caselabel.upper() == primary_key.upper():
                            next_page = self.request.params.get(
                                "next"
                            ) or self.request.route_url(
                                "project_details",
                                userid=project_details["owner"],
                                projcode=project_code,
                            )
                            self.add_error(
                                self._(
                                    "The labeling variable and the variable to identify each case cannot be the same"
                                )
                            )
                            return HTTPFound(next_page, headers={"FS_error": "true"})

                        if (
                            form_casedatetime.upper() == primary_key.upper()
                            or form_casedatetime.upper() == form_caselabel.upper()
                        ):
                            next_page = self.request.params.get(
                                "next"
                            ) or self.request.route_url(
                                "project_details",
                                userid=project_details["owner"],
                                projcode=project_code,
                            )
                            self.add_error(
                                self._(
                                    "The datetime variable cannot be the same as the variable to identify each case "
                                    "or the variable to label each case"
                                )
                            )
                            return HTTPFound(next_page, headers={"FS_error": "true"})

                    else:
                        # A follow-up reads its cases from the creator's
                        # repository, which a deletion is dropping: the form
                        # would serve cases that are going away
                        if case_creator_being_deleted(
                            self.request.dbsession, project_id
                        ):
                            next_page = self.request.params.get(
                                "next"
                            ) or self.request.route_url(
                                "project_details",
                                userid=project_details["owner"],
                                projcode=project_code,
                            )
                            self.add_error(
                                self._(
                                    "The form that creates the cases of this project "
                                    "is being deleted. Add case forms when it is gone."
                                )
                            )
                            return HTTPFound(next_page, headers={"FS_error": "true"})
                        form_casetype = int(form_data.get("form_casetype", "0"))
                        if form_casetype == 0:
                            next_page = self.request.params.get(
                                "next"
                            ) or self.request.route_url(
                                "project_details",
                                userid=project_details["owner"],
                                projcode=project_code,
                            )
                            self.add_error(
                                self._("You need to indicate a type of case form")
                            )
                            return HTTPFound(next_page, headers={"FS_error": "true"})
                        else:
                            form_caseselector = form_data.get("form_caseselector", "")
                            if form_caseselector == "":
                                next_page = self.request.params.get(
                                    "next"
                                ) or self.request.route_url(
                                    "project_details",
                                    userid=project_details["owner"],
                                    projcode=project_code,
                                )
                                self.add_error(
                                    self._(
                                        "You need to indicate a variable for searching and "
                                        "selecting cases"
                                    )
                                )
                                return HTTPFound(
                                    next_page, headers={"FS_error": "true"}
                                )
                            if form_caseselector.upper() == primary_key.upper():
                                next_page = self.request.params.get(
                                    "next"
                                ) or self.request.route_url(
                                    "project_details",
                                    userid=project_details["owner"],
                                    projcode=project_code,
                                )
                                self.add_error(
                                    self._(
                                        "The variable for searching and selecting cases cannot "
                                        "be the same as the primary key"
                                    )
                                )
                                return HTTPFound(
                                    next_page, headers={"FS_error": "true"}
                                )
                            form_casedatetime = form_data.get("form_casedatetime", "")
                            if form_casedatetime == "":
                                next_page = self.request.params.get(
                                    "next"
                                ) or self.request.route_url(
                                    "project_details",
                                    userid=project_details["owner"],
                                    projcode=project_code,
                                )
                                self.add_error(
                                    self._(
                                        "You need to indicate a variable that records date or date and time"
                                    )
                                )
                                return HTTPFound(
                                    next_page, headers={"FS_error": "true"}
                                )
                            if (
                                form_casedatetime.upper() == primary_key.upper()
                                or form_casedatetime.upper() == form_caseselector
                            ):
                                next_page = self.request.params.get(
                                    "next"
                                ) or self.request.route_url(
                                    "project_details",
                                    userid=project_details["owner"],
                                    projcode=project_code,
                                )
                                self.add_error(
                                    self._(
                                        "The variable for recording a date or a date and time cannot "
                                        "be the same as the primary key or the case selector variable"
                                    )
                                )
                                return HTTPFound(
                                    next_page, headers={"FS_error": "true"}
                                )

            uploaded, message = upload_odk_form(
                self.request,
                project_id,
                user_id,
                odk_path,
                form_data,
                primary_key,
                for_merging,
                project_details["project_case"],
                form_casetype,
                form_caselabel,
                form_caseselector,
                form_casedatetime,
            )

            if uploaded:
                new_form_id = message
                if for_merging:
                    # A new version keeps the list links of the version it
                    # replaces: the repository it will merge into was built on
                    # them. Inherited here so the case-links page shows them
                    # from the first visit; the merge refuses a version that
                    # changed the case link.
                    inherit_consumers(
                        self.request, project_id, form_data["parent_form"], new_form_id
                    )
                if keep_assistants:
                    copied, copied_message = copy_assistants(
                        self.request, project_id, form_data["parent_form"], new_form_id
                    )
                    if not copied:
                        self.add_warning_message(
                            self._(
                                "FormShare uploaded your form but it was not able to move the assistants. Please move them manually. "
                                "The technical team has been informed."
                            )
                        )
                        log.error(
                            "Unable to move assistants. Error {}".format(copied_message)
                        )
                        send_error_to_technical_team(self.request, copied_message)

                if keep_files:
                    form_files = get_form_files(
                        self.request, project_id, form_data["parent_form"]
                    )
                    add_file_error = False
                    for a_file in form_files:
                        file_stream = retrieve_form_file_stream(
                            self.request,
                            project_id,
                            form_data["parent_form"],
                            a_file["file_name"],
                        )
                        md5sum = md5(file_stream.read()).hexdigest()
                        if a_file["file_realtimecsv"] == 1:
                            file_realtimecsv = True
                        else:
                            file_realtimecsv = False

                        try:
                            bucket_id = project_id + new_form_id
                            bucket_id = md5(bucket_id.encode("utf-8")).hexdigest()
                            store_file(
                                self.request,
                                bucket_id,
                                a_file["file_name"],
                                file_stream,
                            )
                            added, message = add_file_to_form(
                                self.request,
                                project_id,
                                new_form_id,
                                a_file["file_name"],
                                False,
                                md5sum,
                                file_realtimecsv,
                            )
                            if not added:
                                add_file_error = True
                                log.error(
                                    "Unable to move File: {} Project: {} Form: {} Error: {}".format(
                                        a_file["file_name"],
                                        project_id,
                                        new_form_id,
                                        message,
                                    )
                                )
                                break
                        except Exception as e:
                            log.error(
                                "Unable to move stream for File: {} Project: {} Form: {} Error: {} Traceback: {}".format(
                                    a_file["file_name"],
                                    project_id,
                                    new_form_id,
                                    str(e),
                                    traceback.format_exc(),
                                )
                            )
                            send_error_to_technical_team(
                                self.request, str(e) + traceback.format_exc()
                            )
                            add_file_error = True
                            break

                    if add_file_error:
                        self.add_warning_message(
                            "FormShare uploaded your form but was not able to move all the files. "
                            "Please move them manually. The technical team has been informed."
                        )

                next_page = self.request.route_url(
                    "form_details",
                    userid=project_details["owner"],
                    projcode=project_code,
                    formid=new_form_id,
                )
                self.request.session.flash(self._("The form was added successfully"))
                return HTTPFound(next_page)
            else:
                if not for_merging:
                    next_page = self.request.params.get(
                        "next"
                    ) or self.request.route_url(
                        "project_details",
                        userid=project_details["owner"],
                        projcode=project_code,
                    )
                else:
                    next_page = self.request.route_url(
                        "form_details",
                        userid=project_details["owner"],
                        projcode=project_code,
                        formid=form_data["parent_form"],
                    )
                self.add_error(self._("Unable to upload the form: ") + message)
                return HTTPFound(next_page, headers={"FS_error": "true"})

        else:
            raise HTTPNotFound


class UploadNewVersion(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                >= 4
            ):
                raise HTTPNotFound

            if "can_forms" not in self.user.roles:
                raise HTTPNotFound

            project_details = get_project_details(self.request, project_id)
            project_details["total_forms"] = get_forms_number(self.request, project_id)
        else:
            raise HTTPNotFound

        if self.request.method == "POST":
            self.returnRawViewResult = True
            odk_path = get_odk_path(self.request)
            form_data = self.get_post_dict()
            form_data.pop("xlsx")

            if "form_pkey" not in form_data.keys():
                next_page = self.request.route_url(
                    "form_details",
                    userid=project_details["owner"],
                    projcode=project_code,
                    formid=form_id,
                )
                self.add_error(self._("You need to specify a primary key"))
                return HTTPFound(next_page, headers={"FS_error": "true"})

            primary_key = form_data.get("form_pkey", None)
            form_casetype = None
            form_caselabel = None
            form_caseselector = None
            form_casedatetime = None
            if project_details["project_case"] == 1:
                if project_details["total_forms"] <= 1:
                    form_casetype = int(form_data.get("form_casetype", 1))
                else:
                    form_casetype = int(form_data.get("form_casetype", 0))
                if form_casetype == 1:
                    form_caselabel = form_data.get("form_caselabel", "")
                    form_casedatetime = form_data.get("form_casedatetime", "")
                    if form_caselabel == "":
                        next_page = self.request.route_url(
                            "form_details",
                            userid=project_details["owner"],
                            projcode=project_code,
                            formid=form_id,
                        )
                        self.add_error(
                            self._(
                                "You need to indicate a variable for labeling the cases"
                            )
                        )
                        return HTTPFound(next_page, headers={"FS_error": "true"})
                    if form_casedatetime == "":
                        next_page = self.request.route_url(
                            "form_details",
                            userid=project_details["owner"],
                            projcode=project_code,
                            formid=form_id,
                        )
                        self.add_error(
                            self._(
                                "You need to indicate a variable for recording the date of each case"
                            )
                        )
                        return HTTPFound(next_page, headers={"FS_error": "true"})
                    if form_caselabel.upper() == primary_key.upper():
                        next_page = self.request.route_url(
                            "form_details",
                            userid=project_details["owner"],
                            projcode=project_code,
                            formid=form_id,
                        )
                        self.add_error(
                            self._(
                                "The labeling variable and the variable to identify each case cannot be the same"
                            )
                        )
                        return HTTPFound(next_page, headers={"FS_error": "true"})
                    if (
                        form_casedatetime.upper() == primary_key.upper()
                        or form_casedatetime.upper() == form_caselabel.upper()
                    ):
                        next_page = self.request.route_url(
                            "form_details",
                            userid=project_details["owner"],
                            projcode=project_code,
                            formid=form_id,
                        )
                        self.add_error(
                            self._(
                                "The datetime variable cannot be the same as the variable to identify each case "
                                "or the variable to label each case"
                            )
                        )
                        return HTTPFound(next_page, headers={"FS_error": "true"})
                else:
                    if form_casetype == 0:
                        next_page = self.request.route_url(
                            "form_details",
                            userid=project_details["owner"],
                            projcode=project_code,
                            formid=form_id,
                        )
                        self.add_error(
                            self._("You need to indicate a type of case form")
                        )
                        return HTTPFound(next_page, headers={"FS_error": "true"})
                    if form_casetype > 1:
                        form_caseselector = form_data.get("form_caseselector", "")
                        if form_caseselector == "":
                            next_page = self.request.route_url(
                                "form_details",
                                userid=project_details["owner"],
                                projcode=project_code,
                                formid=form_id,
                            )
                            self.add_error(
                                self._(
                                    "You need to indicate a variable for searching and "
                                    "selecting cases"
                                )
                            )
                            return HTTPFound(next_page, headers={"FS_error": "true"})
                        if form_caseselector.upper() == primary_key.upper():
                            next_page = self.request.route_url(
                                "form_details",
                                userid=project_details["owner"],
                                projcode=project_code,
                                formid=form_id,
                            )
                            self.add_error(
                                self._(
                                    "The variable for searching and selecting cases cannot "
                                    "be the same as the primary key"
                                )
                            )
                            return HTTPFound(next_page, headers={"FS_error": "true"})
                        form_casedatetime = form_data.get("form_casedatetime", "")
                        if form_casedatetime == "":
                            next_page = self.request.params.get(
                                "next"
                            ) or self.request.route_url(
                                "project_details",
                                userid=project_details["owner"],
                                projcode=project_code,
                            )
                            self.add_error(
                                self._(
                                    "You need to indicate a variable that records date or date and time"
                                )
                            )
                            return HTTPFound(next_page, headers={"FS_error": "true"})
                        if (
                            form_casedatetime.upper() == primary_key.upper()
                            or form_casedatetime.upper() == form_caseselector
                        ):
                            next_page = self.request.params.get(
                                "next"
                            ) or self.request.route_url(
                                "project_details",
                                userid=project_details["owner"],
                                projcode=project_code,
                            )
                            self.add_error(
                                self._(
                                    "The variable for recording a date or a date and time cannot "
                                    "be the same as the primary key or the case selector variable"
                                )
                            )
                            return HTTPFound(next_page, headers={"FS_error": "true"})

            updated, message = update_odk_form(
                self.request,
                user_id,
                project_id,
                form_id,
                odk_path,
                form_data,
                primary_key,
                project_details["project_case"],
                form_casetype,
                form_caselabel,
                form_caseselector,
                form_casedatetime,
            )

            if updated:
                delete_dataset_from_index(
                    self.request.registry.settings, project_id, form_id
                )
                next_page = self.request.route_url(
                    "form_details",
                    userid=project_details["owner"],
                    projcode=project_code,
                    formid=form_id,
                )
                self.request.session.flash(
                    self._("The ODK form was successfully updated")
                )
                return HTTPFound(next_page)
            else:
                next_page = self.request.route_url(
                    "form_details",
                    userid=project_details["owner"],
                    projcode=project_code,
                    formid=form_id,
                )
                self.add_error(self._("Unable to upload the form: ") + message)
                return HTTPFound(next_page, headers={"FS_error": "true"})

        else:
            raise HTTPNotFound


class EditForm(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)
        if self.activeProject.get("project_id", None) == project_id:
            self.set_active_menu("assistants")
        else:
            self.set_active_menu("projects")

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                >= 4
            ):
                raise HTTPNotFound
            project_details = get_project_details(self.request, project_id)
        else:
            raise HTTPNotFound

        if self.request.method == "POST":
            form_data = self.get_post_dict()
            if "form_accsub" in form_data.keys():
                form_data["form_accsub"] = 1
            else:
                form_data["form_accsub"] = 0

            if form_data["form_target"] == "":
                form_data["form_target"] = 0

            # What the phones do with the form (owner, 2026-12-08), read at
            # their next form-list fetch. A form requires a login only in a
            # crowdsourcing project, the only one whose page offers it:
            # elsewhere the stored choice is kept, for a project turned to
            # crowdsourcing later
            form_data["form_lock"] = 1 if "form_lock" in form_data.keys() else 0
            if project_details["project_formlist_auth"] == 0:
                form_data["form_requireslogin"] = (
                    1 if "form_requireslogin" in form_data.keys() else 0
                )
            else:
                form_data.pop("form_requireslogin", None)

            next_page = self.request.params.get("next") or self.request.route_url(
                "form_details", userid=user_id, projcode=project_code, formid=form_id
            )
            edited, message = update_form(self.request, project_id, form_id, form_data)
            if edited:
                self.request.session.flash(self._("The form was edited successfully"))
                self.returnRawViewResult = True
                return HTTPFound(next_page)
            else:
                self.append_to_errors(message)
        else:
            form_data = get_form_data(self.request, project_id, form_id)
            if form_data is None:
                raise HTTPNotFound
        return {
            "formData": form_data,
            "projectDetails": project_details,
            "userid": user_id,
            "formid": form_id,
        }


class DeleteForm(PrivateView):
    """Deletes a form and its versions. Its ID must be typed, and the deletion
    runs in the background, in a task users cannot cancel: this marks the
    forms inactive, blocked and being deleted, and queues it
    (processes/db/form_deletion.py, products/deletion)."""

    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False

    def refuse(self, next_page, message):
        self.add_error(message)
        return HTTPFound(location=next_page, headers={"FS_error": "true"})

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)
        if self.activeProject.get("project_id", None) == project_id:
            self.set_active_menu("assistants")
        else:
            self.set_active_menu("projects")

        if project_id is None:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound
        if not (
            get_project_access_type(self.request, project_id, user_id, self.user.login)
            <= 2
            or form_data["form_pubby"] == self.user.id
        ):
            raise HTTPNotFound
        if self.request.method != "POST":
            raise HTTPNotFound
        next_page = self.request.params.get("next") or self.request.route_url(
            "project_details", userid=user_id, projcode=project_code
        )
        self.returnRawViewResult = True
        # Typing the form's ID shows the person is paying attention
        typed = self.get_post_dict().get("confirm_form_id") or ""
        if typed.strip() != form_id:
            return self.refuse(
                next_page,
                self._("Type the ID of the form, {}, to delete it").format(form_id),
            )
        forms = forms_of_deletion(self.request.dbsession, project_id, form_id)
        if not forms:  # pragma: no cover  # Deleted since get_form_data read it
            raise HTTPNotFound
        keys = [(a_row.project_id, a_row.form_id) for a_row in forms]
        refusal = deletion_refusal(self.request, project_id, form_id, forms)
        if refusal is not None:
            return self.refuse(next_page, refusal)
        for a_plugin in plugins.PluginImplementations(plugins.IForm):
            continue_delete, message = a_plugin.before_deleting_form(
                self.request, "ODK", user_id, project_id, form_id
            )
            if not continue_delete:
                return self.refuse(next_page, message)
        # Who asked: the person signed in, not the project's owner. The task's
        # ID is stored with the mark, so the page this goes back to listens to
        # the task and refreshes when it ends (2026-11-11)
        task_id = str(uuid.uuid4())
        marked = mark_for_deletion(
            self.request, project_id, forms, self.user.id, task_id
        )
        if not marked:  # pragma: no cover  # Blocked or marked since it was read
            return self.refuse(
                next_page,
                self._("This form is blocked and cannot be changed at the moment."),
            )
        try:
            queue_form_deletion(self.request, project_id, form_id, task_id)
        except Exception as e:
            # The forms stay marked: the technical team resumes the deletion
            # on the server (resume_form_deletion)
            reason = "The deletion could not be queued: {}".format(str(e))
            log.error("Form {} of project {}. {}".format(form_id, project_id, reason))
            record_deletion_error(self.request.dbsession, keys, reason)
            send_error_to_technical_team(
                self.request,
                "Form {} of project {}. {}".format(form_id, project_id, reason),
            )
        self.request.session.flash(
            self._("The form is being deleted. It leaves the project when it is done.")
        )
        return HTTPFound(next_page)


class ActivateForm(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)
        if self.activeProject.get("project_id", None) == project_id:
            self.set_active_menu("assistants")
        else:
            self.set_active_menu("projects")

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                >= 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        if self.request.method == "POST":
            next_page = self.request.params.get("next") or self.request.route_url(
                "project_details", userid=user_id, projcode=project_code
            )
            changed, message = set_form_status(self.request, project_id, form_id, 1)
            if changed:
                self.request.session.flash(
                    self._("The form was activated successfully")
                )
                self.returnRawViewResult = True
                return HTTPFound(next_page)
            else:
                self.returnRawViewResult = True
                self.add_error(message)
                return HTTPFound(next_page, headers={"FS_error": "true"})
        else:
            raise HTTPNotFound


class DeActivateForm(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)
        if self.activeProject.get("project_id", None) == project_id:
            self.set_active_menu("assistants")
        else:
            self.set_active_menu("projects")

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                >= 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        if self.request.method == "POST":
            next_page = self.request.params.get("next") or self.request.route_url(
                "project_details", userid=user_id, projcode=project_code
            )
            changed, message = set_form_status(self.request, project_id, form_id, 0)
            if changed:
                self.request.session.flash(
                    self._("The form was deactivated successfully")
                )
                self.returnRawViewResult = True
                return HTTPFound(next_page)
            else:
                self.returnRawViewResult = True
                self.add_error(message)
                return HTTPFound(next_page, headers={"FS_error": "true"})
        else:
            raise HTTPNotFound


class AddFileToForm(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.checkCrossPost = False
        self.privateOnly = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                >= 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        current_form_data = get_form_data(self.request, project_id, form_id)
        if current_form_data is None:
            raise HTTPNotFound

        if self.request.method == "POST":
            files = self.request.POST.getall("filetoupload")
            # A file input submitted with nothing chosen still arrives as a
            # part of the request, carrying an empty file name. Stored, it
            # becomes a form file called "", and from then on every read of the
            # form's files asks the storage for a name that resolves to the
            # bucket's own directory rather than to a file in it.
            files = [
                a_file
                for a_file in files
                if str(getattr(a_file, "filename", "") or "").strip() != ""
            ]
            form_data = self.get_post_dict()
            self.returnRawViewResult = True

            next_page = self.request.route_url(
                "form_details", userid=user_id, projcode=project_code, formid=form_id
            )

            if not files:
                self.add_error(self._("No files were attached"))
                return HTTPFound(location=next_page, headers={"FS_error": "true"})

            error = False
            messages = []
            if "overwrite" in form_data.keys():
                overwrite = True
            else:
                overwrite = False
            if "realtime" in form_data.keys():
                file_is_realtime_csv = True
            else:
                file_is_realtime_csv = False
            for file in files:
                try:
                    file_name = file.filename
                    if os.path.isabs(file_name):
                        file_name = os.path.basename(file_name)
                    slash_index = file_name.find("\\")
                    if slash_index >= 0:
                        file_name = file_name[slash_index + 1 :]
                    if file_name == LOGO_FILE_NAME:
                        # Every form's manifest carries the project's logo
                        # under this name (processes/project_logo.py).
                        messages.append(
                            self._(
                                "{} is the name FormShare gives the project's "
                                "logo in every form. Rename the file."
                            ).format(file_name)
                        )
                        error = True
                        break
                    md5sum = md5(file.file.read()).hexdigest()
                    csv_is_lookup = False
                    geo_json_is_lookup = False
                    csv_data = None
                    lookup_type = is_file_a_lookup(
                        self.request, project_id, form_id, file_name
                    )
                    if file_name.upper().find(".CSV") > 0:
                        tmp_file = get_temporary_file(self.request, "csv")
                        file.file.seek(0)
                        with open(tmp_file, "wb") as output_file:
                            shutil.copyfileobj(file.file, output_file)
                        try:
                            pd.read_csv(
                                tmp_file, header=None
                            )  # Read first without headers to check structure
                            csv_data = pd.read_csv(tmp_file, keep_default_na=False)
                            if current_form_data["form_schema"] is not None:
                                if lookup_type != 0:
                                    name, label = get_name_and_label_from_file(
                                        self.request, project_id, form_id, file_name
                                    )
                                    if (
                                        name not in csv_data.columns
                                        or label not in csv_data.columns
                                    ):
                                        message = "The CSV file does not have the columns '{}' or '{}'".format(
                                            name, label
                                        )
                                        messages.append(message)
                                        error = True
                                        break
                                    csv_is_lookup = True
                        except Exception as e:
                            log.error(
                                "Unable to read {}. Error {}".format(file_name, str(e))
                            )
                            message = (
                                "Unable to read {}. The CSV may have errors".format(
                                    file_name
                                )
                            )
                            messages.append(message)
                            error = True
                            break
                    tmp_file = ""
                    if file_name.upper().find(".GEOJSON") > 0:
                        tmp_file = get_temporary_file(self.request, "json")
                        file.file.seek(0)
                        with open(tmp_file, "wb") as output_file:
                            shutil.copyfileobj(file.file, output_file)
                        try:
                            if current_form_data["form_schema"] is not None:
                                if lookup_type != 0:
                                    name, label = get_name_and_label_from_file(
                                        self.request, project_id, form_id, file_name
                                    )
                                    file_ok, error_message = check_geojson(
                                        self.request, tmp_file, name, label
                                    )
                                    if not file_ok:
                                        log.error(
                                            "Unable to read {}. Error {}".format(
                                                file_name, error_message
                                            )
                                        )
                                        message = error_message
                                        messages.append(message)
                                        error = True
                                        break
                                    geo_json_is_lookup = True

                        except Exception as e:
                            log.error(
                                "Unable to read {}. Error {}".format(file_name, str(e))
                            )
                            message = (
                                "Unable to read {}. The GeoJSON may have errors".format(
                                    file_name
                                )
                            )
                            messages.append(message)
                            error = True
                            break

                    added, message = add_file_to_form(
                        self.request,
                        project_id,
                        form_id,
                        file_name,
                        overwrite,
                        md5sum,
                        file_is_realtime_csv,
                    )
                    if added:
                        file.file.seek(0)
                        bucket_id = project_id + form_id
                        bucket_id = md5(bucket_id.encode("utf-8")).hexdigest()
                        store_file(self.request, bucket_id, file_name, file.file)
                        if (
                            current_form_data["form_caseselectorfilename"] == file_name
                            and current_form_data["form_case"] == 1
                            and current_form_data["form_casetype"] > 1
                        ):
                            form_update_data = {"form_caseselectorlastgen": None}
                            update_form(
                                self.request, project_id, form_id, form_update_data
                            )
                        if current_form_data["form_reqfiles"] is not None:
                            required_files = current_form_data["form_reqfiles"].split(
                                ","
                            )
                            if (
                                file_name in required_files
                                and current_form_data["form_schema"] is None
                            ):
                                form_update_data = {
                                    "form_repositorypossible": -1,
                                    "form_reptask": None,
                                }
                                if current_form_data["parent_form"] is not None:
                                    form_update_data["form_abletomerge"] = -1
                                    form_update_data["form_mergetask"] = None
                                update_form(
                                    self.request, project_id, form_id, form_update_data
                                )
                            if file_name in required_files and csv_is_lookup:
                                result, message = update_lookup_from_csv(
                                    self.request,
                                    user_id,
                                    project_id,
                                    form_id,
                                    current_form_data["form_schema"],
                                    current_form_data["form_insertxmlfile"],
                                    file_name,
                                    csv_data,
                                    lookup_type,
                                )
                                if not error:
                                    error = not result
                                if error:
                                    messages.append(message)
                            if file_name in required_files and geo_json_is_lookup:
                                result, message = update_lookup_from_geo_json(
                                    self.request,
                                    user_id,
                                    project_id,
                                    form_id,
                                    current_form_data["form_schema"],
                                    current_form_data["form_insertxmlfile"],
                                    file_name,
                                    tmp_file,
                                )
                                if not error:
                                    error = not result
                                if error:
                                    messages.append(message)
                    else:
                        error = True
                        break
                except Exception as e:
                    log.error(
                        "Error while uploading files into form {} of project {}. Error: {}".format(
                            form_id, project_id, str(e)
                        )
                    )
                    error = True
                    # An upload with nothing attached is turned away before the
                    # loop now, so the only thing left to report here is the
                    # exception itself.
                    messages.append(
                        self._(
                            "Error {} encountered. A log entry has been produced".format(
                                type(e).__name__
                            )
                        )
                    )
            if not error:
                if len(files) == 1:
                    self.request.session.flash(
                        self._("The file was uploaded successfully")
                    )
                else:
                    self.request.session.flash(
                        self._("The files were uploaded successfully")
                    )
                return HTTPFound(location=next_page)
            else:
                for a_message in messages:
                    self.add_error(a_message)
                next_page = self.request.route_url(
                    "form_details",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                )
                return HTTPFound(location=next_page, headers={"FS_error": "true"})

        else:
            raise HTTPNotFound


class RemoveFileFromForm(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.checkCrossPost = False
        self.privateOnly = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        file_name = self.request.matchdict["filename"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                >= 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        if not form_file_exists(self.request, project_id, form_id, file_name):
            raise HTTPNotFound

        if self.request.method == "POST":
            self.returnRawViewResult = True

            if form_data["form_reqfiles"] is not None:
                if form_data["form_schema"] is not None:
                    required_files = form_data["form_reqfiles"].split(",")
                    if file_name in required_files:
                        self.add_error(
                            self._(
                                "You cannot remove this file because it is required by the repository"
                            )
                        )
                        next_page = self.request.route_url(
                            "form_details",
                            userid=user_id,
                            projcode=project_code,
                            formid=form_id,
                        )
                        return HTTPFound(
                            location=next_page, headers={"FS_error": "true"}
                        )

            next_page = self.request.route_url(
                "form_details", userid=user_id, projcode=project_code, formid=form_id
            )
            removed, message = remove_file_from_form(
                self.request, project_id, form_id, file_name
            )
            if removed:
                bucket_id = project_id + form_id
                bucket_id = md5(bucket_id.encode("utf-8")).hexdigest()
                delete_stream(self.request, bucket_id, file_name)
                if form_data["form_reqfiles"] is not None:
                    required_files = form_data["form_reqfiles"].split(",")
                    if file_name in required_files and form_data["form_schema"] is None:
                        form_update_data = {
                            "form_repositorypossible": -1,
                            "form_reptask": None,
                        }
                        if form_data["parent_form"] is not None:
                            form_update_data["form_abletomerge"] = -1
                            form_update_data["form_mergetask"] = None
                        update_form(self.request, project_id, form_id, form_update_data)

                self.request.session.flash(self._("The file was removed successfully"))
                return HTTPFound(location=next_page)
            else:
                self.add_error(message)
                next_page = self.request.route_url(
                    "form_details",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                )
                return HTTPFound(location=next_page, headers={"FS_error": "true"})
        else:
            raise HTTPNotFound


class FormStoredFile(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        file_name = self.request.matchdict["filename"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        if form_file_exists(self.request, project_id, form_id, file_name):
            self.returnRawViewResult = True
            return retrieve_form_file(self.request, project_id, form_id, file_name)
        else:
            raise HTTPNotFound


class AddAssistant(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                >= 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        if self.request.method == "POST":
            is_htmx = self.request.headers.get("HX-Request") == "true"
            assistant_data = self.get_post_dict()
            if assistant_data.get("coll_id", "") != "":
                parts = assistant_data["coll_id"].split("|")
                assistant_data["coll_uuid"] = parts[2]
                assistant_data.pop("coll_id")
                if "coll_can_submit" in assistant_data.keys():
                    assistant_data["coll_can_submit"] = 1
                else:
                    assistant_data["coll_can_submit"] = 0

                if "coll_can_clean" in assistant_data.keys():
                    assistant_data["coll_can_clean"] = 1
                else:
                    assistant_data["coll_can_clean"] = 0

                if (
                    assistant_data["coll_can_submit"] == 0
                    and assistant_data["coll_can_clean"] == 0
                ):
                    msg = self._("An assistant needs to have a privilege")
                    if is_htmx:
                        self.trigger_client_event(
                            "formshare:notify", {"type": "error", "message": msg}
                        )
                        return self.request.response
                    self.add_error(msg)
                    next_page = self.request.route_url(
                        "form_details",
                        userid=user_id,
                        projcode=project_code,
                        formid=form_id,
                    )
                    return HTTPFound(location=next_page, headers={"FS_error": "true"})

                if len(parts) == 3:
                    continue_creation = True
                    for plugin in p.PluginImplementations(p.IFormAccess):
                        (
                            data,
                            continue_creation,
                            error_message,
                        ) = plugin.before_giving_access_to_assistant(
                            self.request,
                            user_id,
                            project_id,
                            form_id,
                            assistant_data["coll_uuid"],
                            assistant_data,
                        )
                        if not continue_creation:
                            self.add_error(error_message)
                        else:
                            assistant_data = data
                        break  # Only one plugging will be called to extend before_giving_access
                    if continue_creation:
                        added, message = add_assistant_to_form(
                            self.request, project_id, form_id, assistant_data
                        )
                        if added:
                            for plugin in p.PluginImplementations(p.IFormAccess):
                                plugin.after_giving_access_to_assistant(
                                    self.request,
                                    user_id,
                                    project_id,
                                    form_id,
                                    assistant_data["coll_uuid"],
                                    assistant_data,
                                )
                            if is_htmx:
                                assistant_count = count_form_assistants(
                                    self.request, project_id, form_id
                                )
                                if assistant_count == 1:
                                    self.trigger_client_event("formshare:full-reload")
                                else:
                                    self.trigger_client_event(
                                        "formshare:assistants-updated"
                                    )
                                return self.request.response
                            self.request.session.flash(
                                self._("The assistant was added successfully")
                            )
                            next_page = self.request.route_url(
                                "form_details",
                                userid=user_id,
                                projcode=project_code,
                                formid=form_id,
                            )
                            return HTTPFound(location=next_page)
                        else:
                            if is_htmx:
                                self.trigger_client_event(
                                    "formshare:notify",
                                    {"type": "error", "message": message},
                                )
                                return self.request.response
                            self.add_error(message)
                            next_page = self.request.route_url(
                                "form_details",
                                userid=user_id,
                                projcode=project_code,
                                formid=form_id,
                            )
                            return HTTPFound(
                                location=next_page, headers={"FS_error": "true"}
                            )
                    else:
                        if is_htmx:
                            self.trigger_client_event(
                                "formshare:notify",
                                {"type": "error", "message": error_message},
                            )
                            return self.request.response
                        next_page = self.request.route_url(
                            "form_details",
                            userid=user_id,
                            projcode=project_code,
                            formid=form_id,
                        )
                        return HTTPFound(
                            location=next_page, headers={"FS_error": "true"}
                        )

                else:
                    msg = self._("Error in submitted assistant")
                    if is_htmx:
                        self.trigger_client_event(
                            "formshare:notify", {"type": "error", "message": msg}
                        )
                        return self.request.response
                    self.add_error(msg)
                    next_page = self.request.route_url(
                        "form_details",
                        userid=user_id,
                        projcode=project_code,
                        formid=form_id,
                    )
                    return HTTPFound(location=next_page, headers={"FS_error": "true"})
            else:
                msg = self._("The assistant cannot be empty")
                if is_htmx:
                    self.trigger_client_event(
                        "formshare:notify", {"type": "error", "message": msg}
                    )
                    return self.request.response
                self.add_error(msg)
                next_page = self.request.route_url(
                    "form_details",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                )
                return HTTPFound(location=next_page, headers={"FS_error": "true"})

        else:
            raise HTTPNotFound


class EditAssistant(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        assistant_uuid = self.request.matchdict["assistant_uuid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                >= 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        is_htmx = self.request.headers.get("HX-Request") == "true"

        if self.request.method == "POST":
            assistant_data = self.get_post_dict()

            if "coll_can_submit" in assistant_data.keys():
                assistant_data["coll_can_submit"] = 1
            else:
                assistant_data["coll_can_submit"] = 0

            if "coll_can_clean" in assistant_data.keys():
                assistant_data["coll_can_clean"] = 1
            else:
                assistant_data["coll_can_clean"] = 0

            if (
                assistant_data["coll_can_submit"] == 0
                and assistant_data["coll_can_clean"] == 0
            ):
                if is_htmx:
                    self.trigger_client_event(
                        "formshare:notify",
                        {
                            "type": "error",
                            "message": self._("An assistant needs to have a privilege"),
                        },
                    )
                    return {}
                self.add_error("An assistant needs to have a privilege")
                next_page = self.request.route_url(
                    "form_details",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                )
                return HTTPFound(location=next_page, headers={"FS_error": "true"})

            continue_editing = True
            for plugin in p.PluginImplementations(p.IFormAccess):
                (
                    data,
                    continue_editing,
                    error_message,
                ) = plugin.before_editing_assistant_access(
                    self.request,
                    user_id,
                    project_id,
                    form_id,
                    assistant_uuid,
                    assistant_data,
                )
                if not continue_editing:
                    self.add_error(error_message)
                else:
                    assistant_data = data
                break  # Only one plugging will be called to extend before_editing_access
            if continue_editing:
                updated, message = update_assistant_privileges(
                    self.request,
                    project_id,
                    form_id,
                    assistant_uuid,
                    assistant_data,
                )
                if updated:
                    for plugin in p.PluginImplementations(p.IFormAccess):
                        plugin.after_editing_assistant_access(
                            self.request,
                            user_id,
                            project_id,
                            form_id,
                            assistant_uuid,
                            assistant_data,
                        )

                    if is_htmx:
                        self.trigger_client_event("formshare:assistants-updated")
                        return {}
                    self.request.session.flash(
                        self._("The information was changed successfully")
                    )
                    next_page = self.request.route_url(
                        "form_details",
                        userid=user_id,
                        projcode=project_code,
                        formid=form_id,
                    )
                    return HTTPFound(location=next_page)
                else:
                    if is_htmx:
                        self.trigger_client_event(
                            "formshare:notify",
                            {"type": "error", "message": message},
                        )
                        return {}
                    self.add_error(message)
                    next_page = self.request.route_url(
                        "form_details",
                        userid=user_id,
                        projcode=project_code,
                        formid=form_id,
                    )
                    return HTTPFound(location=next_page, headers={"FS_error": "true"})
            else:
                if is_htmx:
                    self.trigger_client_event(
                        "formshare:notify",
                        {"type": "error", "message": error_message},
                    )
                    return {}
                next_page = self.request.route_url(
                    "form_details",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                )
                return HTTPFound(location=next_page, headers={"FS_error": "true"})
        else:
            raise HTTPNotFound


class RemoveAssistant(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        assistant_uuid = self.request.matchdict["assistant_uuid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                >= 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        if self.request.method == "POST":
            is_htmx = self.request.headers.get("HX-Request") == "true"
            continue_remove = True
            for plugin in p.PluginImplementations(p.IFormAccess):
                (
                    continue_remove,
                    error_message,
                ) = plugin.before_revoking_assistant_access(
                    self.request,
                    user_id,
                    project_id,
                    form_id,
                    assistant_uuid,
                )
                if not continue_remove:
                    if is_htmx:
                        self.trigger_client_event(
                            "formshare:notify",
                            {"type": "error", "message": error_message},
                        )
                        return self.request.response
                    self.add_error(error_message)
                break  # Only one plugging will be called to extend before_revoking_access
            if continue_remove:
                removed, message = remove_assistant_from_form(
                    self.request,
                    project_id,
                    form_id,
                    assistant_uuid,
                )
                if removed:
                    for plugin in p.PluginImplementations(p.IFormAccess):
                        plugin.after_revoking_assistant_access(
                            self.request,
                            user_id,
                            project_id,
                            form_id,
                            assistant_uuid,
                        )
                    if is_htmx:
                        assistant_count = count_form_assistants(
                            self.request, project_id, form_id
                        )
                        if assistant_count == 0:
                            self.trigger_client_event("formshare:full-reload")
                        else:
                            self.trigger_client_event("formshare:assistants-updated")
                        return self.request.response
                    self.request.session.flash(
                        self._("The assistant was removed successfully")
                    )
                    next_page = self.request.route_url(
                        "form_details",
                        userid=user_id,
                        projcode=project_code,
                        formid=form_id,
                    )
                    return HTTPFound(location=next_page)
                else:
                    if is_htmx:
                        self.trigger_client_event(
                            "formshare:notify", {"type": "error", "message": message}
                        )
                        return self.request.response
                    self.add_error(message)
                    next_page = self.request.route_url(
                        "form_details",
                        userid=user_id,
                        projcode=project_code,
                        formid=form_id,
                    )
                    return HTTPFound(location=next_page, headers={"FS_error": "true"})
            else:
                next_page = self.request.route_url(
                    "form_details",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                )
                return HTTPFound(location=next_page, headers={"FS_error": "true"})
        else:
            raise HTTPNotFound


class AddGroupToForm(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                >= 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        is_htmx = self.request.headers.get("HX-Request") == "true"

        if self.request.method == "POST":
            assistant_data = self.get_post_dict()
            if "group_id" in assistant_data.keys():
                if assistant_data["group_id"] != "":
                    if "group_can_submit" in assistant_data.keys():
                        can_submit = 1
                    else:
                        can_submit = 0

                    if "group_can_clean" in assistant_data.keys():
                        can_clean = 1
                    else:
                        can_clean = 0

                    if can_clean == 0 and can_submit == 0:
                        if is_htmx:
                            self.trigger_client_event(
                                "formshare:notify",
                                {
                                    "type": "error",
                                    "message": self._(
                                        "A group cannot have empty privileges"
                                    ),
                                },
                            )
                            return {}
                        self.add_error("A group cannot have empty privileges")
                        next_page = self.request.route_url(
                            "form_details",
                            userid=user_id,
                            projcode=project_code,
                            formid=form_id,
                        )
                        return HTTPFound(
                            location=next_page, headers={"FS_error": "true"}
                        )

                    added, message = add_group_to_form(
                        self.request,
                        project_id,
                        form_id,
                        assistant_data["group_id"],
                        can_submit,
                        can_clean,
                    )
                    if added:
                        if is_htmx:
                            group_count = count_form_groups(
                                self.request, project_id, form_id
                            )
                            if group_count == 1:
                                self.trigger_client_event("formshare:full-reload")
                            else:
                                self.trigger_client_event("formshare:groups-updated")
                            return {}
                        self.request.session.flash(
                            self._("The group was added successfully")
                        )
                        next_page = self.request.route_url(
                            "form_details",
                            userid=user_id,
                            projcode=project_code,
                            formid=form_id,
                        )
                        return HTTPFound(location=next_page)
                    else:
                        if is_htmx:
                            self.trigger_client_event(
                                "formshare:notify",
                                {"type": "error", "message": message},
                            )
                            return {}
                        self.add_error(message)
                        next_page = self.request.route_url(
                            "form_details",
                            userid=user_id,
                            projcode=project_code,
                            formid=form_id,
                        )
                        return HTTPFound(
                            location=next_page, headers={"FS_error": "true"}
                        )
                else:
                    if is_htmx:
                        self.trigger_client_event(
                            "formshare:notify",
                            {
                                "type": "error",
                                "message": self._("The group cannot be empty"),
                            },
                        )
                        return {}
                    self.add_error("The group cannot be empty")
                    next_page = self.request.route_url(
                        "form_details",
                        userid=user_id,
                        projcode=project_code,
                        formid=form_id,
                    )
                    return HTTPFound(location=next_page, headers={"FS_error": "true"})
            else:
                if is_htmx:
                    self.trigger_client_event(
                        "formshare:notify",
                        {
                            "type": "error",
                            "message": self._("The group cannot be empty"),
                        },
                    )
                    return {}
                self.add_error("The group cannot be empty")
                next_page = self.request.route_url(
                    "form_details",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                )
                return HTTPFound(location=next_page, headers={"FS_error": "true"})

        else:
            raise HTTPNotFound


class EditFormGroup(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        group_id = self.request.matchdict["groupid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                >= 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        is_htmx = self.request.headers.get("HX-Request") == "true"

        if self.request.method == "POST":
            assistant_data = self.get_post_dict()
            if "group_can_submit" in assistant_data.keys():
                can_submit = 1
            else:
                can_submit = 0

            if "group_can_clean" in assistant_data.keys():
                can_clean = 1
            else:
                can_clean = 0

            if can_clean == 0 and can_submit == 0:
                if is_htmx:
                    self.trigger_client_event(
                        "formshare:notify",
                        {
                            "type": "error",
                            "message": self._("A group cannot have empty privileges"),
                        },
                    )
                    return {}
                self.add_error("A group cannot have empty privileges")
                next_page = self.request.route_url(
                    "form_details",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                )
                return HTTPFound(location=next_page, headers={"FS_error": "true"})

            updated, message = update_group_privileges(
                self.request, project_id, form_id, group_id, can_submit, can_clean
            )
            if updated:
                if is_htmx:
                    self.trigger_client_event("formshare:groups-updated")
                    return {}
                self.request.session.flash(self._("The role was changed successfully"))
                next_page = self.request.route_url(
                    "form_details",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                )
                return HTTPFound(location=next_page)
            else:
                if is_htmx:
                    self.trigger_client_event(
                        "formshare:notify",
                        {"type": "error", "message": message},
                    )
                    return {}
                self.add_error(message)
                next_page = self.request.route_url(
                    "form_details",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                )
                return HTTPFound(location=next_page, headers={"FS_error": "true"})
        else:
            raise HTTPNotFound


class RemoveGroupForm(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        group_id = self.request.matchdict["groupid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                >= 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        if self.request.method == "POST":
            is_htmx = self.request.headers.get("HX-Request") == "true"
            removed, message = remove_group_from_form(
                self.request, project_id, form_id, group_id
            )
            if removed:
                if is_htmx:
                    group_count = count_form_groups(self.request, project_id, form_id)
                    if group_count == 0:
                        self.trigger_client_event("formshare:full-reload")
                    else:
                        self.trigger_client_event("formshare:groups-updated")
                    return self.request.response
                self.request.session.flash(self._("The group was removed successfully"))
                next_page = self.request.route_url(
                    "form_details",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                )
                return HTTPFound(location=next_page)
            else:
                if is_htmx:
                    self.trigger_client_event(
                        "formshare:notify", {"type": "error", "message": message}
                    )
                    return self.request.response
                self.add_error(message)
                next_page = self.request.route_url(
                    "form_details",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                )
                return HTTPFound(location=next_page, headers={"FS_error": "true"})
        else:
            raise HTTPNotFound


class DownloadCSVData(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        created, file = json_to_csv(self.request, project_id, form_id)
        if created:
            response = FileResponse(
                file,
                request=self.request,
                content_type="application/csv",
                cache_max_age=0,
            )
            response.content_disposition = 'attachment; filename="' + form_id + '.csv"'
            return response
        else:
            self.add_error(file)
            next_page = self.request.params.get("next") or self.request.route_url(
                "form_details", userid=user_id, projcode=project_code, formid=form_id
            )
            return HTTPFound(location=next_page, headers={"FS_error": "true"})


class DownloadJSONSubmissions(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        created, file = get_submission_json_files(self.request, project_id, form_id)
        if created:
            response = FileResponse(
                file,
                request=self.request,
                content_type="application/zip",
                cache_max_age=0,
            )
            response.content_disposition = 'attachment; filename="' + form_id + '.zip"'
            return response
        else:
            self.add_error(file)
            next_page = self.request.params.get("next") or self.request.route_url(
                "form_details", userid=user_id, projcode=project_code, formid=form_id
            )
            return HTTPFound(location=next_page, headers={"FS_error": "true"})


class DownloadPublicXLSData(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        options = int(self.request.params.get("options", "1"))

        if "multiselects" in self.request.params.keys():
            include_multiselect = True
        else:
            include_multiselect = False
        if "lookups" in self.request.params.keys():
            include_lookups = True
        else:
            include_lookups = False

        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        odk_dir = get_odk_path(self.request)
        created = generate_public_xlsx_file(
            self.request,
            self.user.id,
            project_id,
            form_id,
            odk_dir,
            form_data["form_schema"],
            options,
            include_multiselect,
            include_lookups,
        )
        if created:
            next_page = self.request.route_url(
                "form_details",
                userid=user_id,
                projcode=project_code,
                formid=form_id,
                _query={"tab": "task", "product": "xlsx_public_export"},
                _anchor="products_and_tasks",
            )
            self.returnRawViewResult = True
            return HTTPFound(location=next_page)
        else:
            max_products = int(self.request.registry.settings.get("max_products", "2"))
            self.add_error(
                self._(
                    "You have too many publishable Excel exports in this form. "
                    "The platform only allows {} per form to ensure fairness for all users. "
                    "Save the old ones on your local computer and delete them from the platform.".format(
                        max_products
                    )
                ),
                True,
            )
            next_page = self.request.route_url(
                "form_details",
                userid=user_id,
                projcode=project_code,
                formid=form_id,
                _query={"tab": "task", "product": "xlsx_public_export"},
                _anchor="products_and_tasks",
            )
            self.returnRawViewResult = True
            return HTTPFound(location=next_page, headers={"FS_error": "true"})


class DownloadPublicZIPCSVData(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        options = int(self.request.params.get("options", "1"))
        if "multiselects" in self.request.params.keys():
            include_multiselect = True
        else:
            include_multiselect = False
        if "lookups" in self.request.params.keys():
            include_lookups = True
        else:
            include_lookups = False
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        odk_dir = get_odk_path(self.request)
        generated = generate_public_zip_csv_file(
            self.request,
            self.user.id,
            project_id,
            form_id,
            odk_dir,
            form_data["form_schema"],
            options,
            include_multiselect,
            include_lookups,
        )
        if generated:
            next_page = self.request.route_url(
                "form_details",
                userid=user_id,
                projcode=project_code,
                formid=form_id,
                _query={"tab": "task", "product": "zip_csv_public_export"},
                _anchor="products_and_tasks",
            )
            self.returnRawViewResult = True
            return HTTPFound(location=next_page)
        else:
            max_products = int(self.request.registry.settings.get("max_products", "2"))
            self.add_error(
                self._(
                    "You have too many publishable CSV exports in this form. "
                    "The platform only allows {} per form to ensure fairness for all users. "
                    "Save the old ones on your local computer and delete them from the platform.".format(
                        max_products
                    )
                ),
                True,
            )
            next_page = self.request.route_url(
                "form_details",
                userid=user_id,
                projcode=project_code,
                formid=form_id,
                _query={"tab": "task", "product": "zip_csv_public_export"},
                _anchor="products_and_tasks",
            )
            self.returnRawViewResult = True
            return HTTPFound(location=next_page, headers={"FS_error": "true"})


class DownloadPublicZIPJSONData(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        options = int(self.request.params.get("options", "1"))
        if "multiselects" in self.request.params.keys():
            include_multiselects = True
        else:
            include_multiselects = False
        if "lookups" in self.request.params.keys():
            include_lookups = True
        else:
            include_lookups = False
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        odk_dir = get_odk_path(self.request)
        generated = generate_public_zip_json_file(
            self.request,
            self.user.id,
            project_id,
            form_id,
            odk_dir,
            form_data["form_schema"],
            options,
            include_multiselects,
            include_lookups,
        )
        if generated:
            next_page = self.request.route_url(
                "form_details",
                userid=user_id,
                projcode=project_code,
                formid=form_id,
                _query={"tab": "task", "product": "zip_json_public_export"},
                _anchor="products_and_tasks",
            )
            self.returnRawViewResult = True
            return HTTPFound(location=next_page)
        else:
            max_products = int(self.request.registry.settings.get("max_products", "2"))
            self.add_error(
                self._(
                    "You have too many publishable JSON exports in this form. "
                    "The platform only allows {} per form to ensure fairness for all users. "
                    "Save the old ones on your local computer and delete them from the platform.".format(
                        max_products
                    )
                ),
                True,
            )
            next_page = self.request.route_url(
                "form_details",
                userid=user_id,
                projcode=project_code,
                formid=form_id,
                _query={"tab": "task", "product": "zip_json_public_export"},
                _anchor="products_and_tasks",
            )
            self.returnRawViewResult = True
            return HTTPFound(location=next_page, headers={"FS_error": "true"})


class DownloadPrivateXLSData(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)
        options = int(self.request.params.get("options", "1"))

        if "multiselects" in self.request.params.keys():
            include_multiselect = True
        else:
            include_multiselect = False
        if "lookups" in self.request.params.keys():
            include_lookups = True
        else:
            include_lookups = False

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        odk_dir = get_odk_path(self.request)
        generated = generate_private_xlsx_file(
            self.request,
            self.user.id,
            project_id,
            form_id,
            odk_dir,
            form_data["form_schema"],
            options,
            include_multiselect,
            include_lookups,
        )
        if generated:
            next_page = self.request.route_url(
                "form_details",
                userid=user_id,
                projcode=project_code,
                formid=form_id,
                _query={"tab": "task", "product": "xlsx_private_export"},
                _anchor="products_and_tasks",
            )
            self.returnRawViewResult = True
            return HTTPFound(location=next_page)
        else:
            max_products = int(self.request.registry.settings.get("max_products", "2"))
            self.add_error(
                self._(
                    "You have too many not publishable Excel exports in this form. "
                    "The platform only allows {} per form to ensure fairness for all users. "
                    "Save the old ones on your local computer and delete them from the platform.".format(
                        max_products
                    )
                ),
                True,
            )
            next_page = self.request.route_url(
                "form_details",
                userid=user_id,
                projcode=project_code,
                formid=form_id,
                _query={"tab": "task", "product": "xlsx_private_export"},
                _anchor="products_and_tasks",
            )
            self.returnRawViewResult = True
            return HTTPFound(location=next_page, headers={"FS_error": "true"})


class DownloadPrivateZIPCSVData(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)
        options = int(self.request.params.get("options", "1"))
        if "multiselects" in self.request.params.keys():
            include_multiselect = True
        else:
            include_multiselect = False
        if "lookups" in self.request.params.keys():
            include_lookups = True
        else:
            include_lookups = False

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        odk_dir = get_odk_path(self.request)
        generated = generate_private_zip_csv_file(
            self.request,
            self.user.id,
            project_id,
            form_id,
            odk_dir,
            form_data["form_schema"],
            options,
            include_multiselect,
            include_lookups,
        )
        if generated:
            next_page = self.request.route_url(
                "form_details",
                userid=user_id,
                projcode=project_code,
                formid=form_id,
                _query={"tab": "task", "product": "zip_csv_private_export"},
                _anchor="products_and_tasks",
            )
            self.returnRawViewResult = True
            return HTTPFound(location=next_page)
        else:
            max_products = int(self.request.registry.settings.get("max_products", "2"))
            self.add_error(
                self._(
                    "You have too many not publishable CSV exports in this form. "
                    "The platform only allows {} per form to ensure fairness for all users. "
                    "Save the old ones on your local computer and delete them from the platform.".format(
                        max_products
                    )
                ),
                True,
            )
            next_page = self.request.route_url(
                "form_details",
                userid=user_id,
                projcode=project_code,
                formid=form_id,
                _query={"tab": "task", "product": "zip_csv_private_export"},
                _anchor="products_and_tasks",
            )
            self.returnRawViewResult = True
            return HTTPFound(location=next_page, headers={"FS_error": "true"})


class DownloadPrivateZIPJSONData(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)
        options = int(self.request.params.get("options", "1"))
        if "multiselects" in self.request.params.keys():
            include_multiselects = True
        else:
            include_multiselects = False
        if "lookups" in self.request.params.keys():
            include_lookups = True
        else:
            include_lookups = False

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        odk_dir = get_odk_path(self.request)
        generated = generate_private_zip_json_file(
            self.request,
            self.user.id,
            project_id,
            form_id,
            odk_dir,
            form_data["form_schema"],
            options,
            include_multiselects,
            include_lookups,
        )
        if generated:
            next_page = self.request.route_url(
                "form_details",
                userid=user_id,
                projcode=project_code,
                formid=form_id,
                _query={"tab": "task", "product": "zip_json_private_export"},
                _anchor="products_and_tasks",
            )
            self.returnRawViewResult = True
            return HTTPFound(location=next_page)
        else:
            max_products = int(self.request.registry.settings.get("max_products", "2"))
            self.add_error(
                self._(
                    "You have too many not publishable JSON exports in this form. "
                    "The platform only allows {} per form to ensure fairness for all users. "
                    "Save the old ones on your local computer and delete them from the platform.".format(
                        max_products
                    )
                ),
                True,
            )
            next_page = self.request.route_url(
                "form_details",
                userid=user_id,
                projcode=project_code,
                formid=form_id,
                _query={"tab": "task", "product": "zip_json_private_export"},
                _anchor="products_and_tasks",
            )
            self.returnRawViewResult = True
            return HTTPFound(location=next_page, headers={"FS_error": "true"})


class DownloadXLSX(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        xlsx_file = get_form_xls_file(self.request, project_id, form_id)
        response = FileResponse(
            xlsx_file,
            request=self.request,
            content_type="application/csv",
            cache_max_age=0,
        )
        response.content_disposition = (
            'attachment; filename="' + os.path.basename(xlsx_file) + '"'
        )
        return response


class DownloadSubmissionFiles(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is None:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound
        if form_data["form_schema"] is None:
            created, file = get_submission_media_files(
                self.request, project_id, form_id
            )
            if created:
                response = FileResponse(
                    file,
                    request=self.request,
                    content_type="application/zip",
                    cache_max_age=0,
                )
                response.content_disposition = (
                    'attachment; filename="' + form_id + '.zip"'
                )
                return response
            else:
                self.add_error(file)
                next_page = self.request.params.get("next") or self.request.route_url(
                    "form_details",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                )
                return HTTPFound(location=next_page, headers={"FS_error": "true"})
        else:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound

            get_form_directories = get_form_directories_for_schema(
                self.request, form_data["form_schema"]
            )
            odk_dir = get_odk_path(self.request)
            generate_media_zip_file(
                self.request,
                self.user.id,
                project_id,
                form_id,
                odk_dir,
                get_form_directories,
                form_data["form_schema"],
                form_data["form_pkey"],
            )
            next_page = self.request.params.get("next") or self.request.route_url(
                "form_details",
                userid=user_id,
                projcode=project_code,
                formid=form_id,
                _query={"tab": "task", "product": "media_export"},
                _anchor="products_and_tasks",
            )
            return HTTPFound(location=next_page)


class DownloadGPSPoints(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        created, data = get_gps_points_from_form(self.request, project_id, form_id)
        return data


class ImportData(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                >= 4
            ):
                raise HTTPNotFound
            project_details = get_project_details(self.request, project_id)
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is not None:
            if self.request.method == "POST":
                odk_path = get_odk_path(self.request)

                form_post_data = self.get_post_dict()
                if "file" in form_post_data.keys():
                    form_post_data.pop("file")
                assistant_uuid = form_post_data["assistant"]
                import_type = int(form_post_data["import_type"])
                if "ignore_xform" in form_post_data:
                    ignore_xform = True
                else:
                    ignore_xform = False

                imported, message, next_page = import_external_data(
                    self.request,
                    user_id,
                    project_id,
                    form_id,
                    odk_path,
                    form_data["form_directory"],
                    form_data["form_schema"],
                    assistant_uuid,
                    import_type,
                    ignore_xform,
                    form_post_data,
                )
                if imported:
                    self.returnRawViewResult = True
                    return HTTPFound(location=next_page)
                else:
                    self.append_to_errors(message)

            return {
                "projectDetails": project_details,
                "formid": form_id,
                "formDetails": form_data,
                "userid": user_id,
                "assistants": get_assigned_assistants(
                    self.request, project_id, form_id
                ),
            }
        else:
            raise HTTPNotFound


class StopTask(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        task_id = self.request.matchdict["taskid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)
        if self.activeProject.get("project_id", None) == project_id:
            self.set_active_menu("assistants")
        else:
            self.set_active_menu("projects")

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        if self.request.method == "POST":
            product_id, output_id = get_output_by_task(
                self.request, project_id, form_id, task_id
            )
            if product_id is not None:
                next_page = self.request.params.get("next") or self.request.route_url(
                    "form_details",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                    _query={"tab": "task", "product": product_id},
                )
                stopped, message = stop_task(
                    self.request, self.user.id, project_id, form_id, task_id
                )
                if stopped:
                    self.request.session.flash(
                        self._("The process was stopped successfully")
                    )
                    self.returnRawViewResult = True
                    return HTTPFound(next_page)
                else:
                    self.request.session.flash(
                        self._("FormShare was not able to stop the process") + "|error"
                    )
                    self.returnRawViewResult = True
                    return HTTPFound(next_page, headers={"FS_error": "true"})
            else:
                raise HTTPNotFound
        else:
            raise HTTPNotFound


class GetSubMissionInfo(PrivateView):
    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        submission_id = self.request.matchdict["submissionid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound
            project_details = get_project_details(self.request, project_id)
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        fields, checked = get_fields_from_table(
            self.request, project_id, form_id, "maintable", [], False
        )
        if form_data["form_schema"] is None:
            submission_info = get_dataset_info_from_file(
                self.request, project_id, form_id, submission_id
            )
        else:
            submission_info = get_maintable_information(
                self.request, project_id, form_id, submission_id
            )

        if submission_info is None:
            raise HTTPNotFound

        submission_data = []
        for key, value in submission_info.items():
            field_desc = None
            primary_key = False
            encrypted = False
            for a_field in fields:
                if form_data["form_schema"] is None:
                    matches = a_field["xmlcode"] == key
                else:
                    matches = a_field["name"] == key
                if matches:
                    field_desc = a_field["desc"]
                    if a_field["key"] == "true":
                        primary_key = True
                    # Its value is an envelope (field encryption): a plugin
                    # opens it on the page.
                    encrypted = a_field.get("encrypted") in (True, "true")
                    break
            if field_desc is not None:
                submission_data.append(
                    {
                        "key": key,
                        "desc": field_desc,
                        "value": value,
                        "pkey": primary_key,
                        "encrypted": encrypted,
                    }
                )

        media_files = list_submission_media_files(
            self.request, project_id, form_id, submission_id
        )
        has_other_media = False
        for a_file in media_files:
            if not a_file["image"]:
                has_other_media = True
                break

        has_images = False
        for a_file in media_files:
            if a_file["image"]:
                has_images = True
                break

        return {
            "projectDetails": project_details,
            "formData": form_data,
            "submissionData": submission_data,
            "submissionID": submission_id,
            "mediaFiles": media_files,
            "userid": user_id,
            "projcode": project_code,
            "formid": form_id,
            "submissionid": submission_id,
            "hasOtherMedia": has_other_media,
            "hasImages": has_images,
        }


class GetMediaFile(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        submission_id = self.request.matchdict["submissionid"]
        file_name = self.request.matchdict["filename"]
        thumbnail = self.request.params.get("thumbnail", None)
        if thumbnail is None:
            thumbnail = False
        else:
            thumbnail = True
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        for plugin in plugins.PluginImplementations(plugins.IMediaStorage):
            resp = plugin.open_submission_media(
                self.request, project_id, form_id, submission_id, file_name, thumbnail
            )
            if resp is not None:
                return resp

        file = get_submission_media_file(
            self.request, project_id, form_id, submission_id, file_name, thumbnail
        )
        if file is None:
            raise HTTPNotFound
        file_type = mimetypes.guess_type(file)[0]
        if file_type is None:
            file_type = "application/octet-stream"
        response = FileResponse(
            file, request=self.request, content_type=file_type, cache_max_age=0
        )
        response.content_disposition = 'attachment; filename="' + os.path.basename(file)
        return response


class CaseLookUpCSV(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)
        if self.activeProject.get("project_id", None) == project_id:
            self.set_active_menu("assistants")
        else:
            self.set_active_menu("projects")

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                >= 4
            ):
                raise HTTPNotFound
            project_details = get_project_details(self.request, project_id)
        else:
            raise HTTPNotFound

        if project_details["project_case"] == 0:
            raise HTTPNotFound

        if get_number_of_case_creators(self.request, project_id) == 0:
            raise HTTPNotFound

        if (
            get_number_of_case_creators(self.request, project_id) > 0
            and get_number_of_case_creators_with_repository(self.request, project_id)
            == 0
        ):
            raise HTTPNotFound

        form_id = get_case_form(self.request, project_id)
        fields, checked = get_fields_from_table(
            self.request, project_id, form_id, "maintable", [], False
        )

        form_data = get_form_data(self.request, project_id, form_id)
        case_fields, created = get_case_lookup_fields(
            self.request,
            project_id,
            form_data["form_pkey"],
            form_data["form_caselabel"],
        )
        for a_field in fields:
            a_field["checked"] = False
            a_field["editable"] = 1
            a_field["as"] = ""
            for a_case_field in case_fields:
                if a_field["name"] == a_case_field["field_name"]:
                    a_field["checked"] = True
                    a_field["editable"] = a_case_field["field_editable"]
                    a_field["field_as"] = a_case_field["field_as"]
                    break
        csv_keys = ["list_name", "name", "label"]
        for a_field in fields:
            if a_field["editable"] == 1 and a_field["checked"]:
                csv_keys.append(a_field["field_as"])
        csv_array = []
        for row in range(6):
            data = {}
            for a_key in csv_keys:
                added = False
                if a_key == "list_name":
                    data["list_name"] = "list_of_cases"
                    added = True
                if a_key == "name":
                    data["name"] = "Case id for row {}".format(row + 2)
                    added = True
                if a_key == "label":
                    data["label"] = "Case label for row {}".format(row + 2)
                    added = True
                if not added:
                    data[a_key] = "{} for row {}".format(a_key, row + 2)
            csv_array.append(data)
        df = pd.DataFrame.from_dict(csv_array)

        repository_path = self.request.registry.settings["repository.path"]
        if not os.path.exists(repository_path):
            os.makedirs(repository_path)
        unique_id = str(uuid.uuid4())
        csv_file = os.path.join(repository_path, *["tmp", unique_id + ".csv"])
        df.to_csv(csv_file, index=False, header=True)

        response = FileResponse(
            csv_file, request=self.request, content_type="text/csv", cache_max_age=0
        )
        response.content_disposition = (
            'attachment; filename="cases_of_' + project_code + '.csv"'
        )
        self.returnRawViewResult = True
        return response


class CaseLookUpTable(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)
        if self.activeProject.get("project_id", None) == project_id:
            self.set_active_menu("assistants")
        else:
            self.set_active_menu("projects")

        if project_id is not None:
            access_type = get_project_access_type(
                self.request, project_id, user_id, self.user.login
            )
            if access_type >= 4:
                raise HTTPNotFound
            project_details = get_project_details(self.request, project_id)
            project_details["access_type"] = access_type
        else:
            raise HTTPNotFound

        if project_details["project_case"] == 0:
            raise HTTPNotFound

        if get_number_of_case_creators(self.request, project_id) == 0:
            raise HTTPNotFound

        if (
            get_number_of_case_creators(self.request, project_id) > 0
            and get_number_of_case_creators_with_repository(self.request, project_id)
            == 0
        ):
            raise HTTPNotFound

        if self.request.method == "POST":
            field_data = self.get_post_dict()
            if "add_field" in field_data.keys():
                add_case_lookup_field(
                    self.request, project_id, field_data["field_name"]
                )
                self.returnRawViewResult = True
                return HTTPFound(self.request.url)
            if "remove_field" in field_data.keys():
                remove_case_lookup_field(
                    self.request, project_id, field_data["field_name"]
                )
                self.returnRawViewResult = True
                return HTTPFound(self.request.url)
            if "change_alias" in field_data.keys():
                field_alias = field_data.get("field_alias", "")
                if field_alias == "":
                    field_alias = field_data["field_name"]
                field_alias = field_alias.lower()
                if re.match(r"^[A-Za-z0-9_]+$", field_alias):
                    if field_alias.upper() not in invalid_aliases:
                        if not field_alias.isnumeric():
                            if field_exists(
                                self.request, project_id, field_data["field_name"]
                            ):
                                if not alias_exists(
                                    self.request,
                                    project_id,
                                    field_data["field_name"],
                                    field_alias,
                                ):
                                    update_case_lookup_field_alias(
                                        self.request,
                                        project_id,
                                        field_data["field_name"],
                                        field_alias,
                                    )
                                    self.returnRawViewResult = True
                                    return HTTPFound(self.request.url)
                                else:
                                    self.append_to_errors(
                                        self._("Such alias already exist")
                                    )
                            else:
                                self.append_to_errors(
                                    self._("Such field does not exist")
                                )
                        else:
                            self.append_to_errors(
                                self._("The alias cannot be a number")
                            )
                    else:
                        self.append_to_errors(self._("The alias is invalid"))
                else:
                    self.append_to_errors(
                        self._(
                            "The alias has invalid characters. Only underscore (_) is allowed"
                        )
                    )

        form_ids = get_case_creator_forms(self.request, project_id)
        total_fields = []
        for a_form_id in form_ids:
            fields, checked = get_fields_from_table(
                self.request, project_id, a_form_id, "maintable", [], False
            )
            for a_field in fields:
                field_found = False
                for t_field in total_fields:
                    if a_field["name"] == t_field["name"]:
                        field_found = True
                if not field_found:
                    total_fields.append(a_field)

        form_id = get_case_form(self.request, project_id)
        form_data = get_form_data(self.request, project_id, form_id)
        case_fields, created = get_case_lookup_fields(
            self.request,
            project_id,
            form_data["form_pkey"],
            form_data["form_caselabel"],
        )
        for a_field in total_fields:
            a_field["checked"] = False
            a_field["editable"] = 1
            a_field["as"] = ""
            for a_case_field in case_fields:
                if a_field["name"] == a_case_field["field_name"]:
                    a_field["checked"] = True
                    a_field["editable"] = a_case_field["field_editable"]
                    a_field["field_as"] = a_case_field["field_as"]
                    break

        return {
            "projectDetails": project_details,
            "userid": user_id,
            "fields": total_fields,
            "created": created,
        }


class AddPartnerToForm(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                >= 4
            ):
                raise HTTPNotFound
            project_details = get_project_details(self.request, project_id)
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        if self.request.method == "POST":
            partner_data = self.get_post_dict()
            if "partner_id" in partner_data.keys():
                if partner_data["partner_id"] != "":
                    if "time_bound" in partner_data.keys():
                        partner_data["time_bound"] = True
                    else:
                        partner_data["time_bound"] = False

                    access_from = None
                    access_to = None
                    if partner_data["time_bound"]:
                        try:
                            access_from = datetime.datetime.strptime(
                                partner_data["access_from"], "%Y-%m-%d"
                            )
                            access_to = datetime.datetime.strptime(
                                partner_data["access_to"], "%Y-%m-%d"
                            )
                        except ValueError:
                            self.add_error(self._("Invalid dates"))
                            next_page = self.request.route_url(
                                "form_details",
                                userid=user_id,
                                projcode=project_code,
                                formid=form_id,
                            )
                            return HTTPFound(
                                location=next_page, headers={"FS_error": "true"}
                            )
                    if access_from is not None:
                        if access_to < access_from:
                            self.add_error(self._("Invalid dates"))
                            next_page = self.request.route_url(
                                "form_details",
                                userid=user_id,
                                projcode=project_code,
                                formid=form_id,
                            )
                            return HTTPFound(
                                location=next_page, headers={"FS_error": "true"}
                            )

                    partner_data["access_from"] = access_from
                    partner_data["access_to"] = access_to
                    partner_data["project_id"] = project_id
                    partner_data["form_id"] = form_id
                    partner_data["access_date"] = datetime.datetime.now()
                    partner_data["granted_by"] = project_details["owner"]
                    added, message = add_partner_to_form(self.request, partner_data)
                    if added:
                        self.request.session.flash(
                            self._("The partner was added successfully to this form")
                        )
                        next_page = self.request.route_url(
                            "form_details",
                            userid=user_id,
                            projcode=project_code,
                            formid=form_id,
                        )
                        return HTTPFound(location=next_page)
                    else:
                        self.add_error(message)
                        next_page = self.request.route_url(
                            "form_details",
                            userid=user_id,
                            projcode=project_code,
                            formid=form_id,
                        )
                        return HTTPFound(
                            location=next_page, headers={"FS_error": "true"}
                        )
                else:
                    self.add_error("The partner cannot be empty")
                    next_page = self.request.route_url(
                        "form_details",
                        userid=user_id,
                        projcode=project_code,
                        formid=form_id,
                    )
                    return HTTPFound(location=next_page, headers={"FS_error": "true"})
            else:
                self.add_error("The partner cannot be empty")
                next_page = self.request.route_url(
                    "form_details",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                )
                return HTTPFound(location=next_page, headers={"FS_error": "true"})

        else:
            raise HTTPNotFound


class EditPartnerFormOptions(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        partner_id = self.request.matchdict["partnerid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                >= 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        if self.request.method == "POST":
            partner_data = self.get_post_dict()
            if "time_bound" in partner_data.keys():
                partner_data["time_bound"] = True
            else:
                partner_data["time_bound"] = False

            access_from = None
            access_to = None
            if partner_data["time_bound"]:
                try:
                    access_from = datetime.datetime.strptime(
                        partner_data["access_from"], "%Y-%m-%d"
                    )
                    access_to = datetime.datetime.strptime(
                        partner_data["access_to"], "%Y-%m-%d"
                    )
                except ValueError:
                    self.add_error(self._("Invalid dates"))
                    next_page = self.request.route_url(
                        "form_details",
                        userid=user_id,
                        projcode=project_code,
                        formid=form_id,
                    )
                    return HTTPFound(location=next_page, headers={"FS_error": "true"})
            if access_from is not None:
                if access_to < access_from:
                    self.add_error(self._("Invalid dates"))
                    next_page = self.request.route_url(
                        "form_details",
                        userid=user_id,
                        projcode=project_code,
                        formid=form_id,
                    )
                    return HTTPFound(location=next_page, headers={"FS_error": "true"})

            updated, message = update_partner_form_options(
                self.request, project_id, form_id, partner_id, partner_data
            )
            if updated:
                self.request.session.flash(
                    self._("The partner was successfully updated")
                )
                next_page = self.request.route_url(
                    "form_details",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                )
                return HTTPFound(location=next_page)
            else:
                self.add_error(message)
                next_page = self.request.route_url(
                    "form_details",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                )
                return HTTPFound(location=next_page, headers={"FS_error": "true"})
        else:
            raise HTTPNotFound


class RemovePartnerFromForm(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        partner_id = self.request.matchdict["partnerid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                >= 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        if self.request.method == "POST":
            removed, message = remove_partner_from_form(
                self.request, project_id, form_id, partner_id
            )
            if removed:
                self.request.session.flash(
                    self._("The partner was successfully removed from this form")
                )
                next_page = self.request.route_url(
                    "form_details",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                )
                return HTTPFound(location=next_page)
            else:
                self.add_error(message)
                next_page = self.request.route_url(
                    "form_details",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                )
                return HTTPFound(location=next_page, headers={"FS_error": "true"})
        else:
            raise HTTPNotFound


class FixMergeLanguage(PrivateView):
    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                >= 4
            ):
                raise HTTPNotFound
            project_details = get_project_details(self.request, project_id)
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        if form_data["parent_form"] is not None and form_data["form_abletomerge"] == -1:
            parent_form_data = get_form_data(
                self.request, project_id, form_data["parent_form"]
            )

            odk_dir = get_odk_path(self.request)
            media_files = get_media_files(self.request, project_id, form_id)
            tmp_uid = str(uuid.uuid4())
            target_dir = os.path.join(odk_dir, *["tmp", tmp_uid])
            os.makedirs(target_dir)
            for media_file in media_files:
                store_file_in_directory(
                    self.request, project_id, form_id, media_file.file_name, target_dir
                )
            path = os.path.join(odk_dir, *["tmp", tmp_uid, "*.*"])
            files = glob.glob(path)
            odk_media_files = []
            if files:
                for aFile in files:
                    odk_media_files.append(aFile)
            survey_file = get_form_survey_file(self.request, project_id, form_id)
            create_file = get_form_xml_create_file(self.request, project_id, form_id)
            insert_file = get_form_xml_insert_file(self.request, project_id, form_id)
            form_languages = []
            error, message = check_jxform_file(
                self.request,
                user_id,
                project_id,
                form_id,
                survey_file,
                create_file,
                insert_file,
                parent_form_data["form_pkey"],
                odk_media_files,
                True,
                None,
                form_languages,
            )
            if error != 0:
                # The version passed the check when it was uploaded, so what
                # fails now is a file attached since, which this check reads
                # and that one did not, or the server: 38, a file that could
                # not be written (rstools.md 17.2). Either way the languages
                # are unknown, and going on would record that it has none.
                self.add_error(message)
                self.returnRawViewResult = True
                return HTTPFound(
                    location=self.request.route_url(
                        "form_details",
                        userid=user_id,
                        projcode=project_code,
                        formid=form_id,
                    ),
                    headers={"FS_error": "true"},
                )

            default = False
            idx = 0
            for language in form_languages:
                if language["name"] == "default":
                    default = True
                    form_languages.insert(0, form_languages.pop(idx))
                idx = idx + 1

            parent_has_no_language = False
            if parent_form_data["form_deflang"] is not None:
                if parent_form_data["form_deflang"].find("default") >= 0:
                    default = True
            else:
                parent_has_no_language = True
            if self.request.method == "POST":
                if form_languages:
                    run_process = True
                    postdata = self.get_post_dict()
                    default_language_string = "("
                    default_language = ""
                    if postdata.get("form_deflang", "") != "":
                        default_language = postdata.get("form_deflang")
                    else:
                        run_process = False
                        self.append_to_errors(
                            self._("You need to indicate the primary language")
                        )
                    other_languages = []
                    empty_code_found = False
                    language_codes = []
                    duplicated_code = False
                    for language in form_languages:
                        if language["name"] == "default":
                            default = True
                        if postdata.get("LNG-" + language["name"], "") != "":
                            found = False
                            for a_code in language_codes:
                                if a_code == postdata.get(
                                    "LNG-" + language["name"], ""
                                ):
                                    found = True
                            if not found:
                                language_codes.append(
                                    postdata.get("LNG-" + language["name"], "")
                                )
                            else:
                                duplicated_code = True
                                break

                            if language["name"] == default_language:
                                default_language_string = (
                                    default_language_string
                                    + postdata.get("LNG-" + language["name"])
                                    + ")"
                                    + language["name"]
                                )
                                language["code"] = postdata.get(
                                    "LNG-" + language["name"]
                                )
                            else:
                                other_languages.append(
                                    "("
                                    + postdata.get("LNG-" + language["name"])
                                    + ")"
                                    + language["name"]
                                )
                                language["code"] = postdata.get(
                                    "LNG-" + language["name"]
                                )
                        else:
                            empty_code_found = True
                            break
                    if duplicated_code:
                        self.append_to_errors(
                            self._(
                                "Each language needs to have an unique ISO 639-1 code"
                            )
                        )
                        run_process = False
                    if empty_code_found:
                        self.append_to_errors(
                            self._(
                                "You need to indicate a ISO 639-1 code for each language"
                            )
                        )
                        run_process = False

                    if run_process:
                        update_form(
                            self.request,
                            project_id,
                            form_id,
                            {
                                "form_deflang": default_language_string,
                                "form_othlangs": ",".join(other_languages),
                                "form_mergelngerror": 2,
                            },
                        )
                        next_page = self.request.route_url(
                            "form_details",
                            userid=user_id,
                            projcode=project_code,
                            formid=form_id,
                        )
                        self.returnRawViewResult = True
                        return HTTPFound(location=next_page)
                    else:
                        return {
                            "languages": form_languages,
                            "default": default,
                            "userid": user_id,
                            "formData": form_data,
                            "projectDetails": project_details,
                            "projcode": project_code,
                            "formid": form_id,
                            "old_language": parent_form_data["form_deflang"],
                        }
                else:
                    update_form(
                        self.request,
                        project_id,
                        form_id,
                        {
                            "form_deflang": None,
                            "form_othlangs": None,
                            "form_mergelngerror": 2,
                        },
                    )
                    next_page = self.request.route_url(
                        "form_details",
                        userid=user_id,
                        projcode=project_code,
                        formid=form_id,
                    )
                    self.returnRawViewResult = True
                    return HTTPFound(location=next_page)

            return {
                "languages": form_languages,
                "default": default,
                "userid": user_id,
                "formData": form_data,
                "projectDetails": project_details,
                "projcode": project_code,
                "formid": form_id,
                "old_language": parent_form_data["form_deflang"],
                "parent_has_no_language": parent_has_no_language,
            }
        else:
            raise HTTPNotFound


class ExportData(PrivateView):
    def __init__(self, request):
        PrivateView.__init__(self, request)
        self.privateOnly = True
        self.checkCrossPost = False
        self.returnRawViewResult = True

    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound
        if self.request.method == "POST":
            export_data = self.get_post_dict()
            if "export_type" in export_data:
                if export_data["export_type"] == "XLSX":
                    return HTTPFound(
                        location=self.request.route_url(
                            "form_export_xlsx",
                            userid=user_id,
                            projcode=project_code,
                            formid=form_id,
                        )
                    )
                if export_data["export_type"] == "ZIP_CSV":
                    return HTTPFound(
                        location=self.request.route_url(
                            "form_export_zip_csv",
                            userid=user_id,
                            projcode=project_code,
                            formid=form_id,
                        )
                    )
                if export_data["export_type"] == "ZIP_JSON":
                    return HTTPFound(
                        location=self.request.route_url(
                            "form_export_zip_json",
                            userid=user_id,
                            projcode=project_code,
                            formid=form_id,
                        )
                    )
                if export_data["export_type"] == "KML":
                    return HTTPFound(
                        location=self.request.route_url(
                            "form_export_kml",
                            userid=user_id,
                            projcode=project_code,
                            formid=form_id,
                        )
                    )
                if export_data["export_type"] == "MEDIA":
                    return HTTPFound(
                        location=self.request.route_url(
                            "form_download_media",
                            userid=user_id,
                            projcode=project_code,
                            formid=form_id,
                        )
                    )
                for a_plugin in plugins.PluginImplementations(plugins.IExport):
                    if a_plugin.has_export_for(
                        self.request, export_data["export_type"]
                    ):
                        return a_plugin.do_export(
                            self.request, export_data["export_type"]
                        )
                raise HTTPNotFound
            else:
                raise HTTPNotFound
        else:
            raise HTTPNotFound


class ExportDataToXLSX(PrivateView):
    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound
            project_details = get_project_details(self.request, project_id)
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        if self.request.method == "POST":
            export_data = self.get_post_dict()
            options_type = int(export_data["labels"])
            self.returnRawViewResult = True
            query_dict = {"options": options_type}
            if "multiselects" in export_data.keys():
                query_dict["multiselects"] = 1
            if "lookups" in export_data.keys():
                query_dict["lookups"] = 1
            if export_data["publishable"] == "yes":
                location = self.request.route_url(
                    "form_download_public_xlsx_data",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                    _query=query_dict,
                )
                return HTTPFound(location=location)
            if export_data["publishable"] == "no":
                location = self.request.route_url(
                    "form_download_private_xlsx_data",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                    _query=query_dict,
                )
                return HTTPFound(location=location)

        return {
            "projectDetails": project_details,
            "formid": form_id,
            "formDetails": form_data,
            "userid": user_id,
        }


class ExportDataToZIPCSV(PrivateView):
    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound
            project_details = get_project_details(self.request, project_id)
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        if self.request.method == "POST":
            export_data = self.get_post_dict()
            options_type = int(export_data["labels"])
            self.returnRawViewResult = True
            query_dict = {"options": options_type}
            if "multiselects" in export_data.keys():
                query_dict["multiselects"] = 1
            if "lookups" in export_data.keys():
                query_dict["lookups"] = 1
            if export_data["publishable"] == "yes":
                location = self.request.route_url(
                    "form_download_public_zip_csv_data",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                    _query=query_dict,
                )
                return HTTPFound(location=location)
            if export_data["publishable"] == "no":
                location = self.request.route_url(
                    "form_download_private_zip_csv_data",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                    _query=query_dict,
                )
                return HTTPFound(location=location)

        return {
            "projectDetails": project_details,
            "formid": form_id,
            "formDetails": form_data,
            "userid": user_id,
        }


class ExportDataToZIPJSON(PrivateView):
    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound
            project_details = get_project_details(self.request, project_id)
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        if self.request.method == "POST":
            export_data = self.get_post_dict()
            options_type = int(export_data["labels"])
            self.returnRawViewResult = True
            options_dict = {"options": options_type}
            if "multiselects" in export_data.keys():
                options_dict["multiselects"] = 1
            if "lookups" in export_data.keys():
                options_dict["lookups"] = 1

            if export_data["publishable"] == "yes":
                location = self.request.route_url(
                    "form_download_public_zip_json_data",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                    _query=options_dict,
                )
                return HTTPFound(location=location)
            if export_data["publishable"] == "no":
                location = self.request.route_url(
                    "form_download_private_zip_json_data",
                    userid=user_id,
                    projcode=project_code,
                    formid=form_id,
                    _query=options_dict,
                )
                return HTTPFound(location=location)

        return {
            "projectDetails": project_details,
            "formid": form_id,
            "formDetails": form_data,
            "userid": user_id,
        }


class DownloadKML(PrivateView):
    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        form_id = self.request.matchdict["formid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound
            project_details = get_project_details(self.request, project_id)
        else:
            raise HTTPNotFound

        form_data = get_form_data(self.request, project_id, form_id)
        if form_data is None:
            raise HTTPNotFound

        fields, checked = get_fields_from_table(
            self.request, project_id, form_id, "maintable", [], False
        )

        if self.request.method == "POST":
            export_data = self.get_post_dict()
            selected_fields = export_data["fields"]
            for a_field in fields:
                if a_field["key"] == "true":
                    selected_fields.insert(0, a_field["name"])
            selected_fields.append("_geopoint")
            selected_fields.append("rowuuid")
            selected_fields.append("_latitude")
            selected_fields.append("_longitude")

            options = int(export_data["labels"])
            generate_kml_file(
                self.request,
                self.user.id,
                project_id,
                form_id,
                form_data["form_schema"],
                form_data["form_createxmlfile"],
                selected_fields,
                options,
            )
            next_page = self.request.params.get("next") or self.request.route_url(
                "form_details",
                userid=user_id,
                projcode=project_code,
                formid=form_id,
                _query={"tab": "task", "product": "kml_export"},
                _anchor="products_and_tasks",
            )
            self.returnRawViewResult = True
            return HTTPFound(location=next_page)
        return {
            "projectDetails": project_details,
            "formid": form_id,
            "formDetails": form_data,
            "userid": user_id,
            "fields": fields,
        }


def add_field_to_table(tables, table, field, field_type="added"):
    table_found = False
    for a_table in tables:
        if a_table["name"] == table["name"]:
            table_found = True
            a_table["fields"].append(
                {"name": field["name"], "desc": field["desc"], "type": field_type}
            )
            break
    if not table_found:
        tables.append(
            {
                "name": table["name"],
                "desc": table["name"],
                "fields": [
                    {"name": field["name"], "desc": field["desc"], "type": field_type}
                ],
            }
        )


class CompareForms(PrivateView):
    def process_view(self):
        user_id = self.request.matchdict["userid"]
        project_code = self.request.matchdict["projcode"]
        from_form_id = self.request.matchdict["fromformid"]
        to_form_id = self.request.matchdict["toformid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)

        if project_id is not None:
            if (
                get_project_access_type(
                    self.request, project_id, user_id, self.user.login
                )
                > 4
            ):
                raise HTTPNotFound
            project_details = get_project_details(self.request, project_id)
        else:
            raise HTTPNotFound

        from_form_data = get_form_data(self.request, project_id, from_form_id)
        to_form_data = get_form_data(self.request, project_id, to_form_id)
        if from_form_data is None or to_form_data is None:
            raise HTTPNotFound

        old_tables = get_tables_from_original_form(
            self.request, project_id, from_form_id
        )
        new_tables = get_tables_from_original_form(self.request, project_id, to_form_id)

        tables_added = []
        for a_new_table in new_tables:
            table_found = False
            for a_old_table in old_tables:
                if a_new_table["name"] == a_old_table["name"]:
                    table_found = True
            if not table_found:
                tables_added.append(a_new_table)

        tables_removed = []
        for a_old_table in old_tables:
            table_found = False
            for a_new_table in new_tables:
                if a_new_table["name"] == a_old_table["name"]:
                    table_found = True
            if not table_found:
                tables_removed.append(a_old_table)

        tables_modified = []

        for a_new_table in new_tables:
            for a_old_table in old_tables:
                if a_new_table["name"] == a_old_table["name"]:
                    for a_new_field in a_new_table["fields"]:
                        field_found = False
                        for an_old_field in a_old_table["fields"]:
                            if a_new_field["name"] == an_old_field["name"]:
                                field_found = True
                        if not field_found:
                            add_field_to_table(
                                tables_modified, a_new_table, a_new_field
                            )

        for a_old_table in old_tables:
            for a_new_table in new_tables:
                if a_new_table["name"] == a_old_table["name"]:
                    for an_old_field in a_old_table["fields"]:
                        field_found = False
                        for a_new_field in a_new_table["fields"]:
                            if a_new_field["name"] == an_old_field["name"]:
                                field_found = True
                        if not field_found:
                            add_field_to_table(
                                tables_modified, a_old_table, an_old_field, "removed"
                            )

        return {
            "projectDetails": project_details,
            "fromformid": from_form_id,
            "toformid": from_form_id,
            "fromFormDetails": from_form_data,
            "toFormDetails": to_form_data,
            "userid": user_id,
            "TablesAdded": tables_added,
            "TablesRemoved": tables_removed,
            "TablesModified": tables_modified,
        }
