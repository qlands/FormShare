import logging
from xml.sax.saxutils import escape

from sqlalchemy.exc import OperationalError as SAOperationalError
from webob.exc import HTTPNotFound

from formshare.processes.db import (
    get_project_id_from_name,
    is_assistant_active,
    get_assistant_password,
    assistant_has_form,
    project_has_crowdsourcing,
    form_requires_login,
)
from formshare.processes.odk.api import (
    DEVICE_HEADER,
    device_of,
    form_list_varies,
    get_manifest,
    get_media_file,
    get_repository_file,
    get_form_list,
    get_xml_form,
    store_submission,
    store_json_submission,
    submitted_form_id,
)
from formshare.processes.db.assistant import get_odk_assistant_uuid
from formshare.views.classes import ODKView
from formshare.middleware.response import Response

log = logging.getLogger("formshare")


def submission_response(status, message=""):
    """Builds the reply to a submission.

    OpenRosa lets the server say something back, and Collect shows it to the
    enumerator. A submission that was accepted but did not reach the repository
    is the case that needs it: without a message the enumerator sees a plain
    success and walks away believing the record was stored.

    Without a message this is the bare status the caller used to build by hand.
    """
    if not message:
        return Response(status=status)
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<OpenRosaResponse xmlns="http://openrosa.org/http/response">\n'
        "<message>{}</message>\n"
        "</OpenRosaResponse>"
    ).format(escape(str(message)))
    headers = [
        ("Content-Type", "text/xml; charset=utf-8"),
        ("X-OpenRosa-Version", "1.0"),
        ("X-OpenRosa-Accept-Content-Length", "10000000"),
    ]
    response = Response(headerlist=headers, status=status)
    response.body = body.encode("utf-8")
    return response


class ODKFormList(ODKView):
    def form_list_response(self, user_id, project_code, assistant_uuid, api=False):
        """The list for the device asking, which a plugin may choose by it
        (IFormList): then the answer varies with the device's header."""
        return self.create_xmll_response(
            get_form_list(
                self.request,
                user_id,
                project_code,
                assistant_uuid,
                api,
                device_uuid=device_of(self.request),
            ),
            vary=(DEVICE_HEADER,) if form_list_varies() else (),
        )

    def process_view(self):
        project_code = self.request.matchdict["projcode"]
        user_id = self.request.matchdict["userid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)
        if project_id is not None:
            if not project_has_crowdsourcing(self.request, project_id):
                if not self.api:
                    assistant_uuid = self.signed_in_assistant(project_id)
                    if assistant_uuid is None:
                        return self.ask_for_credentials()
                    return self.form_list_response(
                        user_id, project_code, assistant_uuid
                    )
                else:  # pragma: no cover - an API token signs in only
                    # through ODKView's Bearer branch, which the suite does
                    # not reach (it signs in with FS_for_testing)
                    assistant_uuid = get_odk_assistant_uuid(
                        self.request, user_id, project_id, self.user
                    )
                    return self.form_list_response(
                        user_id, project_code, assistant_uuid, True
                    )
            else:
                return self.form_list_response(user_id, project_code, "NA")
        else:
            response = Response(status=404)
            return response


class ODKSubmissionView(ODKView):
    """A view that takes submissions. Its assistant signs in, in a project
    without crowdsourcing; in a crowdsourcing project anyone sends a form, as
    "public", unless the form requires a login (form_requireslogin, owner
    2026-12-08): then the form's assistants sign in and send it as in a
    project without crowdsourcing."""

    def signs_in(self, project_id, json_part=False):
        """Whether the sender of this submission signs in: always in a
        project without crowdsourcing; in a crowdsourcing project, when the
        form it names requires a login, read before anything of it is
        kept."""
        if not project_has_crowdsourcing(self.request, project_id):
            return True
        return form_requires_login(
            self.request, project_id, submitted_form_id(self.request, json_part)
        )

    def refuse_the_unsigned(self):
        """The answer to a sender who has not signed in with Digest, None to
        one who has. A device of a crowdsourcing project sends no credentials
        until it is asked for them, and ODKView lets it through with no user:
        a form that requires a login asks it for them, with the challenge a
        project without crowdsourcing answers at once, before anything is
        kept. An API token sends nothing (refuse_a_token)."""
        if not self.user and not self.api:
            return self.ask_for_credentials()
        return self.refuse_a_token()


class ODKPushData(ODKSubmissionView):
    def process_view(self):
        project_code = self.request.matchdict["projcode"]
        user_id = self.request.matchdict["userid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)
        if project_id is not None:
            if self.request.method == "POST":
                if self.signs_in(project_id):
                    refused = self.refuse_the_unsigned()
                    if refused is not None:
                        return refused
                    assistant_uuid = get_odk_assistant_uuid(
                        self.request, user_id, project_id, self.user
                    )
                    if is_assistant_active(self.request, assistant_uuid):
                        if self.authorize(
                            get_assistant_password(self.request, assistant_uuid)
                        ):
                            stored, error, message = store_submission(
                                self.request, user_id, project_id, assistant_uuid
                            )
                            if stored:
                                return submission_response(201, message)
                            else:
                                return submission_response(error, message)
                        else:
                            return self.ask_for_credentials()
                    else:
                        response = Response(status=401)
                        return response
                else:
                    stored, error, message = store_submission(
                        self.request, user_id, project_id, "public"
                    )
                    if stored:
                        return submission_response(201, message)
                    else:
                        return submission_response(error, message)
            else:
                response = Response(status=404)
                return response
        else:
            response = Response(status=404)
            return response


class ODKPushJSONData(ODKSubmissionView):
    def process_view(self):
        try:
            return self._process_view_impl()
        except SAOperationalError:
            log.error("Database connection error in ODKPushJSONData — returning 503")
            return Response(status=503)

    def _process_view_impl(self):
        project_code = self.request.matchdict["projcode"]
        user_id = self.request.matchdict["userid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)
        if project_id is not None:
            if self.request.method == "POST":
                if self.signs_in(project_id, json_part=True):
                    refused = self.refuse_the_unsigned()
                    if refused is not None:
                        return refused
                    assistant_uuid = get_odk_assistant_uuid(
                        self.request, user_id, project_id, self.user
                    )
                    if is_assistant_active(self.request, assistant_uuid):
                        if self.authorize(
                            get_assistant_password(self.request, assistant_uuid)
                        ):
                            stored, error, message = store_json_submission(
                                self.request, user_id, project_id, assistant_uuid
                            )
                            if stored:
                                return submission_response(201, message)
                            else:
                                return submission_response(error, message)
                        else:
                            return self.ask_for_credentials()
                    else:
                        response = Response(status=401)
                        return response
                else:
                    stored, error, message = store_json_submission(
                        self.request, user_id, project_id, "public"
                    )
                    if stored:
                        return submission_response(201, message)
                    else:
                        return submission_response(error, message)
            else:
                response = Response(status=404)
                return response
        else:
            response = Response(status=404)
            return response


class ODKSubmission(ODKSubmissionView):
    def process_view(self):
        project_code = self.request.matchdict["projcode"]
        user_id = self.request.matchdict["userid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)
        if project_id is not None:
            if self.request.method == "HEAD":
                if not project_has_crowdsourcing(self.request, project_id):
                    refused = self.refuse_a_token()
                    if refused is not None:
                        return refused
                    assistant_uuid = get_odk_assistant_uuid(
                        self.request, user_id, project_id, self.user
                    )
                    if is_assistant_active(self.request, assistant_uuid):
                        headers = [
                            (
                                "Location",
                                self.request.route_url(
                                    "odkpush", userid=user_id, projcode=project_code
                                ),
                            ),
                            ("x-openrosa-accept-content-length", "10000000"),
                        ]
                        response = Response(headerlist=headers, status=204)
                        return response
                    else:
                        return self.ask_for_credentials()
                else:
                    headers = [
                        (
                            "Location",
                            self.request.route_url(
                                "odkpush", userid=user_id, projcode=project_code
                            ),
                        ),
                        ("x-openrosa-accept-content-length", "10000000"),
                    ]
                    response = Response(headerlist=headers, status=204)
                    return response
            else:
                if self.request.method == "POST":
                    if self.signs_in(project_id):
                        refused = self.refuse_the_unsigned()
                        if refused is not None:
                            return refused
                        assistant_uuid = get_odk_assistant_uuid(
                            self.request, user_id, project_id, self.user
                        )
                        if is_assistant_active(self.request, assistant_uuid):
                            if self.authorize(
                                get_assistant_password(self.request, assistant_uuid)
                            ):
                                stored, error, message = store_submission(
                                    self.request, user_id, project_id, assistant_uuid
                                )
                                if stored:
                                    return submission_response(201, message)
                                else:
                                    return submission_response(error, message)
                            else:
                                return self.ask_for_credentials()
                        else:
                            return self.ask_for_credentials()
                    else:
                        stored, error, message = store_submission(
                            self.request, user_id, project_id, "public"
                        )
                        if stored:
                            return submission_response(201, message)
                        else:
                            return submission_response(error, message)
                else:
                    response = Response(status=404)
                    return response
        else:
            response = Response(status=404)
            return response


class ODKXMLForm(ODKView):
    def process_view(self):
        form_id = self.request.matchdict["formid"]
        project_code = self.request.matchdict["projcode"]
        user_id = self.request.matchdict["userid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)
        if project_id is not None:
            if not project_has_crowdsourcing(self.request, project_id):
                assistant_uuid = get_odk_assistant_uuid(
                    self.request, user_id, project_id, self.user
                )
                if not self.api:
                    if is_assistant_active(self.request, assistant_uuid):
                        if assistant_has_form(
                            self.request, user_id, project_id, form_id, assistant_uuid
                        ):
                            if self.authorize(
                                get_assistant_password(self.request, assistant_uuid)
                            ):
                                res = get_xml_form(self.request, project_id, form_id)
                                if res is not None:
                                    return res
                                else:
                                    return self.ask_for_credentials()
                            else:
                                return self.ask_for_credentials()
                        else:
                            return self.ask_for_credentials()
                    else:
                        return self.ask_for_credentials()
                else:
                    res = get_xml_form(self.request, project_id, form_id)
                    if res is not None:
                        return res
                    else:
                        return self.ask_for_credentials()
            else:
                res = get_xml_form(self.request, project_id, form_id)
                if res is not None:
                    return res
                else:
                    raise HTTPNotFound
        else:
            response = Response(status=404)
            return response


class ODKManifest(ODKView):
    def process_view(self):
        form_id = self.request.matchdict["formid"]
        project_code = self.request.matchdict["projcode"]
        user_id = self.request.matchdict["userid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)
        if project_id is not None:
            if not project_has_crowdsourcing(self.request, project_id):
                assistant_uuid = get_odk_assistant_uuid(
                    self.request, user_id, project_id, self.user
                )
                if not self.api:
                    if is_assistant_active(self.request, assistant_uuid):
                        if assistant_has_form(
                            self.request, user_id, project_id, form_id, assistant_uuid
                        ):
                            if self.authorize(
                                get_assistant_password(self.request, assistant_uuid)
                            ):
                                return self.create_xmll_response(
                                    get_manifest(
                                        self.request,
                                        user_id,
                                        project_code,
                                        project_id,
                                        form_id,
                                        assistant_uuid,
                                    )
                                )
                            else:
                                return self.ask_for_credentials()
                        else:
                            return self.ask_for_credentials()
                    else:
                        return self.ask_for_credentials()
                else:
                    return self.create_xmll_response(
                        get_manifest(
                            self.request,
                            user_id,
                            project_code,
                            project_id,
                            form_id,
                            assistant_uuid,
                        )
                    )
            else:
                return self.create_xmll_response(
                    get_manifest(
                        self.request, user_id, project_code, project_id, form_id
                    )
                )
        else:
            response = Response(status=404)
            return response


class ODKRepositoryFile(ODKView):
    """A file a device mirrors the repository from -- create.xml, insert.xml,
    manifest.xml or properties.xml -- under the same access rules as a media
    file (docs/formshare_case_management/formshare.md 3.10)."""

    def process_view(self):
        file_name = self.request.matchdict["filename"]
        form_id = self.request.matchdict["formid"]
        project_code = self.request.matchdict["projcode"]
        user_id = self.request.matchdict["userid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)
        if project_id is not None:
            if not project_has_crowdsourcing(self.request, project_id):
                assistant_uuid = get_odk_assistant_uuid(
                    self.request, user_id, project_id, self.user
                )
                if not self.api:
                    if is_assistant_active(self.request, assistant_uuid):
                        if assistant_has_form(
                            self.request, user_id, project_id, form_id, assistant_uuid
                        ):
                            if self.authorize(
                                get_assistant_password(self.request, assistant_uuid)
                            ):
                                return get_repository_file(
                                    self.request, project_id, form_id, file_name
                                )
                            else:
                                return self.ask_for_credentials()
                        else:
                            return self.ask_for_credentials()
                    else:
                        return self.ask_for_credentials()
                else:
                    return get_repository_file(
                        self.request, project_id, form_id, file_name
                    )
            else:
                return get_repository_file(self.request, project_id, form_id, file_name)
        else:
            response = Response(status=404)
            return response


class ODKMediaFile(ODKView):
    def process_view(self):
        file_id = self.request.matchdict["fileid"]
        form_id = self.request.matchdict["formid"]
        project_code = self.request.matchdict["projcode"]
        user_id = self.request.matchdict["userid"]
        project_id = get_project_id_from_name(self.request, user_id, project_code)
        if project_id is not None:
            if not project_has_crowdsourcing(self.request, project_id):
                assistant_uuid = get_odk_assistant_uuid(
                    self.request, user_id, project_id, self.user
                )
                if not self.api:
                    if is_assistant_active(self.request, assistant_uuid):
                        if assistant_has_form(
                            self.request, user_id, project_id, form_id, assistant_uuid
                        ):
                            if self.authorize(
                                get_assistant_password(self.request, assistant_uuid)
                            ):
                                return get_media_file(
                                    self.request,
                                    project_id,
                                    form_id,
                                    file_id,
                                    assistant_uuid,
                                )
                            else:
                                return self.ask_for_credentials()
                        else:
                            return self.ask_for_credentials()
                    else:
                        return self.ask_for_credentials()
                else:
                    return get_media_file(
                        self.request, project_id, form_id, file_id, assistant_uuid
                    )
            else:
                return get_media_file(self.request, project_id, form_id, file_id)
        else:
            response = Response(status=404)
            return response
