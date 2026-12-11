"""Create and start deliverables through the Cigno app's own API instead of clicking through the build UI.

These are the same calls the web app makes (captured from a UI run): create project -> open a work session ->
upload documents -> POST /api/deliverables (a draft) -> POST /api/ai/generate-research-v3 (starts the karapp
workflow). Auth is the app's `__session` cookie: pass the APIRequestContext from utils.api_auth.api_login()
(plain HTTP, no browser), or a logged-in browser context's `context.request` / `page.request`.

A client that doesn't exist yet is created the same way (POST /api/clients + /api/menu).

Every call to the app carries qa=true (QA_PARAMS) — the backend uses it to tell automation runs apart.
"""

import json
import mimetypes
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import allure
from playwright.sync_api import APIRequestContext

from utils.deliverable_types import DELIVERABLE_TYPES

QA_PARAMS = {"qa": "true"}

DELIVERABLE_TYPE = "recommendation"
DELIVERABLE_LANGUAGE = "english"

# Top-level list fields of POST /api/deliverables that the generation input also reads directly.
TOP_LEVEL_LIST_FIELDS = {"geographical_scope", "product_or_service_scope", "target_market", "business_scope"}


# /api/menu pages its items; ask for more than an account will realistically hold so lookups don't miss any
MENU_LIMIT = 500


class CignoApiError(AssertionError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class CignoApi:
    def __init__(self, request: APIRequestContext):
        self.request = request
        self._user_id: str | None = None
        self._deck_template: tuple[str | None] | None = None  # cached as a 1-tuple, since None is a valid answer

    def _call(
        self, method: str, path: str, *, params: dict | None = None, body: Any = None, require_data: bool = True
    ) -> Any:
        """The app wraps responses as {"success": ..., "data": ...}; returns `data`. Writes that answer with an
        empty body or no `data` (deletes, updates) pass require_data=False."""
        with allure.step(f"{method} {path}"):
            response = self.request.fetch(path, method=method, params={**(params or {}), **QA_PARAMS}, data=body)
            text = response.text()
            if not response.ok:
                raise CignoApiError(f"{method} {path} failed: {response.status} {text[:1000]}", response.status)
            if not text:
                payload = {}
            else:
                try:
                    payload = json.loads(text)
                except json.JSONDecodeError:
                    content_type = response.headers.get("content-type", "?")
                    raise CignoApiError(
                        f"{method} {path}: {response.status} but not JSON ({content_type}): {text[:300]}",
                        response.status,
                    ) from None
            data = payload.get("data") if isinstance(payload, dict) else None
            if require_data and data is None:
                raise CignoApiError(f"{method} {path}: response has no data: {text[:300]}", response.status)
            return data

    def get(self, path: str, **params) -> Any:
        return self._call("GET", path, params=params)

    def post(self, path: str, body: Any) -> Any:
        return self._call("POST", path, body=body)

    def post_ignoring_response(self, path: str, body: Any) -> None:
        """For writes whose answer isn't used (sidebar entries, links) — tolerates a response without data."""
        self._call("POST", path, body=body, require_data=False)

    def delete(self, path: str, body: Any = None, **params) -> None:
        self._call("DELETE", path, params=params, body=body, require_data=False)

    def current_user_id(self) -> str:
        if self._user_id is None:
            self._user_id = self.get("/api/auth/me")["_id"]
        return self._user_id

    def menu(self) -> dict:
        return self.get("/api/menu", limit=MENU_LIMIT)

    def client_id(self, name: str) -> str | None:
        for item in self.menu()["rootItems"]:
            if item["type"] == "client" and item["title"] == name:
                return item["id"]
        return None

    @allure.step("API: create client {name}")
    def create_client(self, name: str, website: str = "") -> str:
        """Same three calls as the sidebar's "Add client" (create, add to the sidebar, save the form), except the
        real name goes in from the start — the UI creates a "New client" and renames it on save, so a run that
        dies in between leaves a stray "New client" behind."""
        user_id = self.current_user_id()
        client_id = self.post(
            "/api/clients",
            {
                "name": name,
                "industry": "",
                "location": "",
                "website": "",
                "description": "",
                "status": "active",
                "priority": "medium",
                "owner": user_id,
                "organisation": None,
                "company_size": "medium",
                "tags": [],
            },
        )["client"]["_id"]
        self.post_ignoring_response(
            "/api/menu",
            {
                "type": "client",
                "title": name,
                "owner": user_id,
                "metadata": {"client_id": client_id, "business_entity_id": client_id},
            },
        )
        if website:
            if not website.startswith(("http://", "https://")):
                website = f"https://{website}"
            self._call(
                "PATCH",
                f"/api/clients/{client_id}",
                body={"name": name, "website": website, "industry": "", "description": ""},
                require_data=False,
            )
        return client_id

    @allure.step("API: create project {name}")
    def create_project(self, client_id: str, name: str) -> str:
        body = {
            "name": name,
            "description": "",
            "status": "Planning",
            "start_date": "",
            "end_date": "",
            "client": client_id,
        }
        return self.post("/api/projects", body)["id"]

    def start_work_session(self, project_id: str) -> str:
        """The deliverable's side chat — the UI opens one before the brief and links the deliverable to it."""
        chat_id = self.post("/api/chat/custom/new", {"projectId": project_id})["chatId"]
        self.post_ignoring_response(
            "/api/private-work-sessions", {"chatId": chat_id, "title": "New work session", "projectId": project_id}
        )
        return chat_id

    def deck_template_id(self) -> str | None:
        """The org's default deck template — fetched once per session. Without a layout set, the "Org default"
        the build card preselects: the org's own (`defaultKind: "profile"`) template, else the first listed."""
        if self._deck_template is None:
            data = self.get("/api/organization/document-template/layout")
            template_id = (data.get("layout") or {}).get("templateId")
            if not template_id:
                templates = data.get("templates") or []
                preferred = next((t for t in templates if t.get("defaultKind") == "profile"), None)
                template_id = (preferred or (templates[0] if templates else {})).get("templateId")
            self._deck_template = (template_id,)
        return self._deck_template[0]

    def default_output_layout(self) -> str | None:
        """The org's uploaded template marked default ("Custom" in the brief panel's Output template picker, which
        preselects it) — None when there is none, and the picker then preselects the system default."""
        layouts = self.get("/api/organization/document-template/layout").get("layouts") or []
        return next((layout["templateId"] for layout in layouts if layout.get("isDefault")), None)

    def word_template_id(self) -> str:
        """The Word template a run picks under "Word documents" in the Output template picker: the org's uploaded
        Word template marked default, else its first, else the system one ("Cigno default" — "VM Dense template" on
        dev, 2026-12-06)."""
        data = self.get("/api/organization/document-template/layout")
        uploaded = data.get("wordLayouts") or []
        template = next((t for t in uploaded if t.get("isDefault")), None) or next(
            iter(uploaded + (data.get("wordTemplates") or [])), None
        )
        if not template:
            raise CignoApiError("The organization has no Word template to generate a Word document with")
        return template["templateId"]

    def workplan_frameworks(self, project_type: str, deliverable_type: str = DELIVERABLE_TYPE) -> list[str]:
        """Mirror of the frontend's getSchemaWorkplanOptions: the brief schema maps the deliverable type to a
        karapp workflow, and every layout-tagged agent block in it is one framework (= one section)."""
        schema = self.get("/api/brief-form-schema", projectType=project_type)["jsonSchema"]
        workflows = schema["properties"]["ambition"]["properties"]["deliverable_type"]["x-deliverable-type-workflows"]
        workflow = self.get(f"/api/workflows/{workflows[deliverable_type]['workflowId']}")["workflow"]
        blocks = workflow["workflowData"]["blocks"]

        def is_layout(block: dict) -> bool:
            return any(str(tag.get("name", "")).strip().lower() == "layout" for tag in block.get("tags") or [])

        layout_groups = {str(b.get("groupId")) for b in blocks if b.get("type") == "agent" and is_layout(b)}
        frameworks = []
        for block in blocks:
            if not is_layout(block):
                continue
            if block.get("type") == "dynamic_node" and str(block.get("groupId")) in layout_groups:
                continue
            if block.get("type") in ("agent", "dynamic_node") and str(block["id"]) not in frameworks:
                frameworks.append(str(block["id"]))
        if not frameworks:
            raise CignoApiError(f"No workplan frameworks found for {project_type}/{deliverable_type}")
        return frameworks

    @allure.step("API: upload document {path}")
    def upload_document(self, path: Path) -> str:
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        content = path.read_bytes()
        presign = self.post(
            "/api/documents/presign", {"fileName": path.name, "contentType": content_type, "size": len(content)}
        )
        # presigned S3 URL — no qa param here, any extra query param breaks the signature
        response = self.request.put(presign["uploadUrl"], data=content, headers={"Content-Type": content_type})
        if not response.ok:
            raise CignoApiError(f"S3 upload of {path.name} failed: {response.status} {response.text()[:500]}")
        return f"s3doc:{presign['uploadId']}"

    @allure.step("API: create and start {type_slug} deliverable")
    def create_and_generate_deliverable(
        self,
        *,
        project_id: str,
        type_slug: str,
        brief: str,
        extra_fields: dict | None = None,
        document_path: Path | None = None,
        client_name: str = "",
        project_name: str = "",
    ) -> dict:
        """Returns {"deliverable_id", "run_id", "workflow_id"} once the generation workflow has been started."""
        user_id = self.current_user_id()
        chat_id = self.start_work_session(project_id)
        name = f"{DELIVERABLE_TYPES[type_slug].label} {datetime.now(UTC):%Y-%m-%d}"

        scope_values = {}
        for scope_field in DELIVERABLE_TYPES[type_slug].scope_fields:
            value = (extra_fields or {}).get(scope_field.key)
            if value is None:
                continue
            if scope_field.widget == "tags":
                value = value if isinstance(value, list) else [value]
            elif isinstance(value, list):
                value = ", ".join(value)
            scope_values[scope_field.key] = value

        form_values: dict[str, Any] = {
            "deliverable_type": DELIVERABLE_TYPE,
            "project_type": type_slug,
            "goals": brief,
            **scope_values,
            "document": None,
            "deliverable_language": DELIVERABLE_LANGUAGE,
            "deliverable_name": "",
        }
        if document_path:
            form_values["document"] = [self.upload_document(document_path)]
            form_values["document_file_name"] = document_path.name
            form_values["document_file_names"] = [document_path.name]
        if deck_template_id := self.deck_template_id():
            form_values["deck_template_id"] = deck_template_id

        draft = {
            "name": name,
            # the frontend's buildDeliverableCreateBody sets this too; the build wizard loses the id and leaves the
            # deliverable as an orphan under Private work, so don't copy that part of its request
            "project": project_id,
            "type": "Strategy",
            "deliverable_language": DELIVERABLE_LANGUAGE,
            "deliverable_type": DELIVERABLE_TYPE,
            "project_type": type_slug,
            "brief": brief,
            "status": "draft",
            "goals": brief,
            **{key: value for key, value in scope_values.items() if key in TOP_LEVEL_LIST_FIELDS},
            "frameworks": [],
            "chatId": chat_id,
            "created_by": user_id,
            "updated_by": user_id,
            "deliverable_form_values": form_values,
        }
        deliverable_id = self.post("/api/deliverables", draft)["deliverable"]["_id"]

        generation_input = self._generation_input(form_values, draft, type_slug, name, client_name, project_name)
        started = self.start_generation(deliverable_id, type_slug, generation_input)
        self.create_research_pointer(deliverable_id, started)
        return {"deliverable_id": deliverable_id, "run_id": started["runId"], "workflow_id": started["workflowId"]}

    def start_generation(self, deliverable_id: str, project_type: str, generation_input: dict) -> dict:
        """POST /api/ai/generate-research-v3 — starts the deliverable's karapp run. Returns the response (runId,
        workflowId, parallelWorkflow, SSE endpoints), which create_research_pointer() then records."""
        started = self.post(
            "/api/ai/generate-research-v3",
            {
                "input": json.dumps(generation_input, ensure_ascii=False),
                "project_type": project_type,
                "deliverableId": deliverable_id,
            },
        )
        if not started.get("runId") or not started.get("workflowId"):
            raise CignoApiError(
                f"generate-research-v3 for deliverable {deliverable_id} returned no runId/workflowId: {started}"
            )
        return started

    def create_research_pointer(self, deliverable_id: str, started: dict, title: str | None = None) -> None:
        """Link the deliverable to its karapp run. The deliverable page writes this right after starting the run;
        without it the page has nothing to load — it pulls the finished sections from this run the next time the
        deliverable is opened (which is what the results collector's visit does)."""
        parallel = started.get("parallelWorkflow") or {}
        cp_run_id = parallel.get("runId") or parallel.get("id") or parallel.get("run_id") or parallel.get("executionId")
        pointer = {
            "deliverable": deliverable_id,
            "workflowId": started["workflowId"],
            "runId": started["runId"],
            # the page titles it after a `name` it never has, so every UI-made record is "Market Entry Research" —
            # except brief-first deliverables, titled "<project name> Research"
            "title": title or "Market Entry Research",
            "sections": [],
            "status": "in_progress",
            "sseEndpoint": started.get("sseEndpoint"),
        }
        if cp_run_id:
            pointer["cpRunId"] = cp_run_id
        if parallel.get("workflowId"):
            pointer["cpWorkflowId"] = parallel["workflowId"]
        if started.get("cpSseEndpoint"):
            pointer["cpSseEndpoint"] = started["cpSseEndpoint"]
        self.post_ignoring_response("/api/research", pointer)

    def _generation_input(
        self, form_values: dict, draft: dict, type_slug: str, name: str, client_name: str, project_name: str
    ) -> dict:
        """Same shape the deliverable page builds before calling generate-research-v3 (empty values dropped)."""
        file_name_keys = {"document_file_name", "document_file_names"}
        payload = {
            **{k: v for k, v in form_values.items() if k != "document" and k not in file_name_keys},
            "projectType": type_slug,
            "project_type": type_slug,
            "clientName": client_name,
            "projectName": project_name,
            "deliverableName": name,
            "goals": draft["goals"],
            **{key: draft.get(key, []) for key in TOP_LEVEL_LIST_FIELDS},
            "frameworks": self.workplan_frameworks(type_slug),
            "deliverable_type": DELIVERABLE_TYPE,
            "deliverableType": DELIVERABLE_TYPE,
            "deliverable_form_values": {k: v for k, v in form_values.items() if k not in file_name_keys},
        }
        return _drop_empty(payload) or {}


def _drop_empty(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned = {k: v for k, v in ((k, _drop_empty(v)) for k, v in value.items()) if v is not None}
        return cleaned or None
    if isinstance(value, list):
        return value or None
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return value
