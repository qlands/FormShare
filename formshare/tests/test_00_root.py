import datetime
import json
import os
import time
import unittest
from types import SimpleNamespace

import importlib.metadata

from .steps.api import t_e_s_t_api
from .steps.assistant_access import t_e_s_t_assistant_access
from .steps.project_logo import t_e_s_t_project_logo
from .steps.assistant_groups import t_e_s_t_assistant_groups
from .steps.assistants import t_e_s_t_assistants
from .steps.audit import t_e_s_t_audit
from .steps.avatar_generator import t_e_s_t_avatar_generator
from .steps.case_management import t_e_s_t_case_management
from .steps.case_management_start import t_e_s_t_case_management_start
from .steps.clean_interface import t_e_s_t_clean_interface
from .steps.change_reasons import t_e_s_t_change_reasons
from .steps.clean_interface_unauthorized import t_e_s_t_clean_interface_unauthorized
from .steps.collaborator_access import t_e_s_t_collaborator_access
from .steps.collaborator_projects import t_e_s_t_collaborator_projects
from .steps.collaborator_projects_2 import t_e_s_t_collaborator_projects_2
from .steps.collaborator_projects_3 import t_e_s_t_collaborator_projects_3
from .steps.collaborator_projects_4 import t_e_s_t_collaborator_projects_4
from .steps.collaborators import t_e_s_t_collaborators
from .steps.color_hash_hex import t_e_s_t_color_hash_hex
from .steps.configure_alembic import t_e_s_t_configure_alembic
from .steps.configure_mysql import t_e_s_t_configure_mysql
from .steps.configure_t_e_s_t_s import t_e_s_t_configure_t_e_s_t_s
from .steps.create_super_user import t_e_s_t_create_super_user
from .steps.crowdsourcing import t_e_s_t_crowdsourcing
from .steps.dashboard import t_e_s_t_dashboard
from .steps.delete_active_project import t_e_s_t_delete_active_project
from .steps.delete_form_with_repository import t_e_s_t_delete_form_with_repository
from .steps.error_pages import t_e_s_t_error_pages
from .steps.external_select import t_e_s_t_external_select
from .steps.five_collaborators import t_e_s_t_five_collaborators
from .steps.form_access import t_e_s_t_form_access
from .steps.form_lock import t_e_s_t_form_lock
from .steps.form_merge import t_e_s_t_form_merge
from .steps.form_merge_check_errors import t_e_s_t_form_merge_check_errors
from .steps.form_merge_delete import t_e_s_t_form_merge_delete
from .steps.form_merge_language_control import t_e_s_t_form_merge_language_control
from .steps.form_merge_language_control_2 import t_e_s_t_form_merge_language_control_2
from .steps.form_merge_language_control_3 import t_e_s_t_form_merge_language_control_3
from .steps.form_merge_language_control_4 import t_e_s_t_form_merge_language_control_4
from .steps.form_merge_language_control_5 import t_e_s_t_form_merge_language_control_5
from .steps.form_merge_mimic import t_e_s_t_form_merge_mimic
from .steps.form_merge_mimic_2 import t_e_s_t_form_merge_mimic_2
from .steps.form_merge_mimic_3 import t_e_s_t_form_merge_mimic_3
from .steps.form_merge_start import t_e_s_t_form_merge_start
from .steps.forms import t_e_s_t_forms
from .steps.group_assistant import t_e_s_t_group_assistant
from .steps.helpers import t_e_s_t_helpers
from .steps.import_data import t_e_s_t_import_data
from .steps.json_logs import t_e_s_t_json_logs
from .steps.json_logs_2 import t_e_s_t_json_logs_2
from .steps.json_logs_3 import t_e_s_t_json_logs_3
from .steps.json_logs_4 import t_e_s_t_json_logs_4
from .steps.login import t_e_s_t_login
from .steps.modify_config import t_e_s_t_modify_config
from .steps.multilanguage_odk import t_e_s_t_multilanguage_odk
from .steps.odk import t_e_s_t_odk
from .steps.odk_audit import t_e_s_t_odk_audit
from .steps.time_answers import t_e_s_t_time_answers
from .steps.one_user_assistant import t_e_s_t_one_user_assistant
from .steps.partners import t_e_s_t_partners
from .steps.plugin_utility_functions import t_e_s_t_plugin_utility_functions
from .steps.profile import t_e_s_t_profile
from .steps.projects import t_e_s_t_projects, t_e_s_t_delete_projects
from .steps.repository import t_e_s_t_repository
from .steps.testing_data_handover import t_e_s_t_testing_data_handover
from .steps.form_deletion_task import t_e_s_t_form_deletion_task
from .steps.repository_downloads import t_e_s_t_repository_downloads
from .steps.case_lists import t_e_s_t_case_lists
from .steps.caselist_handshake import t_e_s_t_caselist_handshake
from .steps.per_assistant_lists import t_e_s_t_per_assistant_lists
from .steps.case_journey import t_e_s_t_case_journey
from .steps.actions_split import t_e_s_t_actions_split
from .steps.geo_clean import t_e_s_t_geo_clean
from .steps.geo_index import t_e_s_t_geo_index
from .steps.geo_lists import t_e_s_t_geo_lists
from .steps.central_entities import t_e_s_t_central_entities
from .steps.form_list_hook import t_e_s_t_form_list_hook
from .steps.reserved_names import t_e_s_t_reserved_names
from .steps.merge_manifest import t_e_s_t_merge_manifest
from .steps.properties_export import t_e_s_t_properties_export
from .steps.encryption_keys import t_e_s_t_encryption_keys
from .steps.encryption_forms import t_e_s_t_encryption_forms
from .steps.encryption_submissions import t_e_s_t_encryption_submissions
from .steps.encryption_writes import t_e_s_t_encryption_writes
from .steps.encryption_access import t_e_s_t_encryption_access
from .steps.list_transfer import t_e_s_t_list_transfer
from .steps.repository_tasks import t_e_s_t_repository_tasks
from .steps.root import t_e_s_t_root
from .steps.support_zip_file import t_e_s_t_support_zip_file
from .steps.unauthorized_access import t_e_s_t_unauthorized_access
from .steps.update_aes_key import t_e_s_t_update_aes_key
from .steps.update_form_missing_files import t_e_s_t_update_form_missing_files
from .steps.utility_functions import t_e_s_t_utility_functions
from .steps.geoJSON import t_e_s_t_geo_json, t_e_s_t_generated_geo_json
from .steps.data_columns import t_e_s_t_data_columns
from .steps.select_from_csv import t_e_s_t_select_from_csv
from .steps.cookie_consent import t_e_s_t_cookie_consent
from .steps.products import t_e_s_t_products
from .steps.users_management import t_e_s_t_users_management
from .steps.project_qr import t_e_s_t_project_qr
from .steps.config_switches import t_e_s_t_config_switches
from .steps.api_token import t_e_s_t_api_token_user, t_e_s_t_api_token_assistant
from .steps.htmx_partials import t_e_s_t_htmx_partials
from .steps.es_scripts import t_e_s_t_es_scripts
from .steps.exit_codes import t_e_s_t_exit_codes
from .steps.es_indexes import t_e_s_t_es_indexes
from .steps.settings_at_startup import t_e_s_t_settings_at_startup

"""
This testing module test all routes. It launch start the server and test all the routes and processes
We allocated all in one testing function because separating them in different test functions load 
the environment processes multiple times and crash FormShare.

Before running this test you need to do:
    'export FORMSHARE_PYTEST_RUNNING=true' before running PyTest
before running pytest or start_local_celery

"""


class FunctionalTests(unittest.TestCase):
    def setUp(self):
        if os.environ.get("FORMSHARE_PYTEST_RUNNING", "false") == "false":
            raise ValueError(
                "Environment variable FORMSHARE_PYTEST_RUNNING must be true. "
                "Do 'export FORMSHARE_PYTEST_RUNNING=true' before running PyTest"
            )
        config_file = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), *["test_config.json"]
        )
        with open(config_file) as json_file:
            server_config = json.load(json_file)

        from formshare import main

        from pathlib import Path

        home = str(Path.home())

        paths2 = ["formshare_pytest"]
        working_dir = os.path.join(home, *paths2)
        if not os.path.exists(working_dir):
            os.makedirs(working_dir)

        app = main(None, **server_config)
        from webtest import TestApp
        from a2wsgi import ASGIMiddleware

        # FastAPI is ASGI; wrap with ASGIMiddleware so webtest (WSGI) can drive it
        self.test_object = SimpleNamespace()
        self.test_object.testapp = TestApp(ASGIMiddleware(app))
        self.test_object.root = self
        self.test_object.randonLogin = ""
        self.test_object.randonLoginPartner = ""
        self.test_object.randonLoginKey = ""
        self.test_object.randonLoginSecret = ""
        self.test_object.server_config = server_config
        self.test_object.collaboratorLogin = ""
        self.test_object.project = ""
        self.test_object.projectID = ""
        self.test_object.assistantLogin = ""
        self.test_object.assistantLoginUUID = ""
        self.test_object.assistantLogin2UUID = ""
        self.test_object.caseassistantUUID = ""
        self.test_object.assistantLoginKey = ""
        self.test_object.caseassistantLoginKey = ""
        self.test_object.assistantGroupID = ""
        self.test_object.formID = ""
        self.test_object.formID2 = ""
        self.test_object.formMultiLanguageID = ""
        self.test_object.path = os.path.dirname(os.path.abspath(__file__))
        self.test_object.working_dir = working_dir
        self.test_object.partner = ""
        self.test_object.case_project_id = ""
        self.test_object.product_id = ""

    def test_all(self):
        importlib.metadata.distribution("formshare")

        def show_health():
            res = self.test_object.testapp.get("/health", status=200)
            print("*****************Final health")
            print(res.body)
            print("*****************Final health")

        start_time = datetime.datetime.now()

        print("Testing root")
        t_e_s_t_root(self.test_object)
        print("Testing cookie consent")
        t_e_s_t_cookie_consent(self.test_object)
        print("Testing login")
        t_e_s_t_login(self.test_object)
        print("Test dashboard")
        t_e_s_t_dashboard(self.test_object)
        print("Testing profile")
        t_e_s_t_profile(self.test_object)
        print("Testing projects")
        t_e_s_t_projects(self.test_object)

        # ---We can use this to test certain parts of the suite
        run_whole_suite = True
        if run_whole_suite:
            print("Testing project QR settings")
            t_e_s_t_project_qr(self.test_object)
            print("Testing configuration switches")
            t_e_s_t_config_switches(self.test_object)
            print("Testing settings read at startup")
            t_e_s_t_settings_at_startup(self.test_object)
            print("Testing the API with a user token")
            t_e_s_t_api_token_user(self.test_object)
            print("Testing collaborators")
            t_e_s_t_collaborators(self.test_object)
            print("Testing assistants")
            t_e_s_t_assistants(self.test_object)
            print("Testing assistants groups")
            t_e_s_t_assistant_groups(self.test_object)
            print("Testing forms")
            t_e_s_t_forms(self.test_object)
            print("Testing ODK")
            t_e_s_t_odk(self.test_object)
            print("Testing htmx partial updates")
            t_e_s_t_htmx_partials(self.test_object)
            print("Testing GeoJSON")
            t_e_s_t_geo_json(self.test_object)
            print("Testing GeoJSON generated by a plugin")
            t_e_s_t_generated_geo_json(self.test_object)
            print("Testing Multilanguage ODK")
            t_e_s_t_multilanguage_odk(self.test_object)

            print("Testing data columns")
            t_e_s_t_data_columns(self.test_object)
            print("Test selects from CSV")
            t_e_s_t_select_from_csv(self.test_object)
            print("Testing the form checker's exit codes")
            t_e_s_t_exit_codes(self.test_object)

            print("Testing Support for ZIP files")
            t_e_s_t_support_zip_file(self.test_object)
            print("Testing external selects")
            t_e_s_t_external_select(self.test_object)
            print("Testing missing files")
            t_e_s_t_update_form_missing_files(self.test_object)
            print("Testing repository")
            t_e_s_t_repository(self.test_object)
            print("Testing the testing data at the hand-over")
            t_e_s_t_testing_data_handover(self.test_object)
            print("Testing the deletion of forms in the background")
            t_e_s_t_form_deletion_task(self.test_object)
            print("Testing repository downloads")
            t_e_s_t_repository_downloads(self.test_object)
            print("Testing published case lists")
            t_e_s_t_case_lists(self.test_object)
            print("Testing that caselistgen writes a CSV list as FormShare did")
            t_e_s_t_caselist_handshake(self.test_object)
            print("Testing lists that serve each assistant their cases")
            t_e_s_t_per_assistant_lists(self.test_object)
            print("Testing the case-management journey")
            t_e_s_t_case_journey(self.test_object)
            print("Testing actions over a split form")
            t_e_s_t_actions_split(self.test_object)
            print("Testing the data grids on a form with geometry")
            t_e_s_t_geo_clean(self.test_object)
            print("Testing traces and shapes in the dataset index")
            t_e_s_t_geo_index(self.test_object)
            print("Testing published lists served as GeoJSON")
            t_e_s_t_geo_lists(self.test_object)
            print("Testing a form written for ODK Central's entities")
            t_e_s_t_central_entities(self.test_object)
            print("Testing a form list a plugin chooses by device")
            t_e_s_t_form_list_hook(self.test_object)
            print("Testing a form with reserved words as names")
            t_e_s_t_reserved_names(self.test_object)
            print("Testing a wide form's merge, and emoji in the audit log")
            t_e_s_t_merge_manifest(self.test_object)
            print("Testing a case's properties in the Go exports")
            t_e_s_t_properties_export(self.test_object)
            print("Testing the record of field encryption's keys")
            t_e_s_t_encryption_keys(self.test_object)
            print("Testing a form's encrypted questions through its life")
            t_e_s_t_encryption_forms(self.test_object)
            print("Testing encrypted answers from the device to the repository")
            t_e_s_t_encryption_submissions(self.test_object)
            print("Testing writes to a repository whose form encrypts answers")
            t_e_s_t_encryption_writes(self.test_object)
            print("Testing that losing access takes the key")
            t_e_s_t_encryption_access(self.test_object)
            print("Testing a submission's ODK audit")
            t_e_s_t_odk_audit(self.test_object)
            print("Testing the answers to a time question")
            t_e_s_t_time_answers(self.test_object)
            print("Testing the export and import of published lists")
            t_e_s_t_list_transfer(self.test_object)
            print("Testing partners")
            t_e_s_t_partners(self.test_object)
            time.sleep(60)
            print("Testing data import")
            t_e_s_t_import_data(self.test_object)
            print("Testing assistant access")
            t_e_s_t_assistant_access(self.test_object)
            print("Testing the API with an assistant token")
            t_e_s_t_api_token_assistant(self.test_object)
            print("Testing the project logo")
            t_e_s_t_project_logo(self.test_object)
            print("Testing logs 1")
            t_e_s_t_json_logs(self.test_object)
            print("Testing logs 2")
            t_e_s_t_json_logs_2(self.test_object)
            print("Testing logs 3")
            t_e_s_t_json_logs_3(self.test_object)
            print("Testing logs 4")
            t_e_s_t_json_logs_4(self.test_object)
            print("Testing cleaning interface")
            t_e_s_t_clean_interface(self.test_object)
            print("Testing the reason for a change, and the cleaning hook")
            t_e_s_t_change_reasons(self.test_object)
            print("Testing cleaning interface unauthorized")
            t_e_s_t_clean_interface_unauthorized(self.test_object)
            print("Testing audit")
            t_e_s_t_audit(self.test_object)
            print("Testing repository tasks")
            t_e_s_t_repository_tasks(self.test_object)
            print("Testing products publish/unpublish/delete")
            t_e_s_t_products(self.test_object)
            print("Testing collaborator access")
            t_e_s_t_collaborator_access(self.test_object)
            print("Testing helpers")
            t_e_s_t_helpers()
            print("Testing utility functions")
            t_e_s_t_utility_functions()
            print("Testing avatar generator")
            t_e_s_t_avatar_generator()
            print("Testing colo generator")
            t_e_s_t_color_hash_hex()
            print("Testing use assistant")
            t_e_s_t_one_user_assistant(self.test_object)
            print("Testing five collaborators")
            t_e_s_t_five_collaborators(self.test_object)
            print("Test form merge. Add head")
            t_e_s_t_form_merge_start(self.test_object)
            print("Test form merge erros")
            t_e_s_t_form_merge_check_errors(self.test_object)
            print("Testing merge then delete")
            t_e_s_t_form_merge_delete(self.test_object)
            print("Testing merge")
            t_e_s_t_form_merge(self.test_object)
            print("Testing merge code 1")
            t_e_s_t_form_merge_mimic(self.test_object)
            print("Testing merge code 2")
            t_e_s_t_form_merge_mimic_2(self.test_object)
            print("Testing merge code 3")
            t_e_s_t_form_merge_mimic_3(self.test_object)
            print("Print test merge multi-language")
            t_e_s_t_form_merge_language_control(self.test_object)
            print("Print test merge multi-language. Case 2")
            t_e_s_t_form_merge_language_control_2(self.test_object)
            print("Print test merge multi-language. Case 3")
            t_e_s_t_form_merge_language_control_3(self.test_object)
            print("Print test merge multi-language. Case 4")
            t_e_s_t_form_merge_language_control_4(self.test_object)
            print("Print test merge multi-language. Case 5")
            t_e_s_t_form_merge_language_control_5(self.test_object)
            print("Testing case management - head")
            t_e_s_t_case_management_start(self.test_object)
            print("Testing case management")
            t_e_s_t_case_management(self.test_object)

            print("Testing assistant group access")
            t_e_s_t_group_assistant(self.test_object)
            print("Testing Delete form with repository")
            t_e_s_t_delete_form_with_repository(self.test_object)
            print("Testing API")
            t_e_s_t_api(self.test_object)
            print("Testing plugin functions")
            t_e_s_t_plugin_utility_functions(self.test_object)
            print("Testing users management")
            t_e_s_t_users_management(self.test_object)
            print("Testing Collaborator access to project 1")
            t_e_s_t_collaborator_projects(self.test_object)
            print("Testing Collaborator access to project 2")
            t_e_s_t_collaborator_projects_2(self.test_object)
            print("Testing Collaborator access to project 3")
            t_e_s_t_collaborator_projects_3(self.test_object)
            print("Testing Collaborator access to project 3")
            t_e_s_t_collaborator_projects_4(self.test_object)
            print("Testing delete active project")
            t_e_s_t_delete_active_project(self.test_object)
            print("Testing access to form")
            t_e_s_t_form_access(self.test_object)
            print("Testing unauthorized access")
            t_e_s_t_unauthorized_access(self.test_object)

            print("Testing crowdsourcing")
            t_e_s_t_crowdsourcing(self.test_object)
            print("Testing a form locked on the phones, and one that requires a login")
            t_e_s_t_form_lock(self.test_object)
            print("Testing delete project with data")
            t_e_s_t_delete_projects(self.test_object)

            print("Testing create super user")
            t_e_s_t_create_super_user()
            print("Testing configure alembic")
            t_e_s_t_configure_alembic()
            print("Testing configure mysql")
            t_e_s_t_configure_mysql()
            print("Testing configure tests")
            t_e_s_t_configure_t_e_s_t_s()
            print("Testing modify config")
            t_e_s_t_modify_config()
            print("Testing update aes key")
            t_e_s_t_update_aes_key(self.test_object)
            print("Testing ElasticSearch export and import")
            t_e_s_t_es_scripts(self.test_object)
            print("Testing ElasticSearch index creation")
            t_e_s_t_es_indexes(self.test_object)
            print("Testing error pages")
            t_e_s_t_error_pages(self.test_object)

        show_health()
        end_time = datetime.datetime.now()
        time_delta = end_time - start_time
        total_seconds = time_delta.total_seconds()
        minutes = total_seconds / 60
        print("Finished in {} minutes".format(minutes))
