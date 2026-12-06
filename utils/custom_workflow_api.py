"""Create and start a framed deliverable through the app's own API, without the browser. Two entry points:

  * custom workflow — the "Select analysis units from catalog" flow: agents (or a saved structure) + a prompt.
  * brief-first — dev's only build flow since 2026-11: a brief (+ documents) in a project, nothing picked; the
    framing chooses the sections itself (create_and_generate_from_brief).

Same calls the web app makes (captured from UI runs):

  1. GET  /api/custom-projects/eligible-agents        the catalog (agents + output templates) — custom workflow only
  2. POST /api/chat/custom/new + /api/private-work-sessions   a work session (in the project, for brief-first)
  3. POST <karapp>/custom-chats/<id>/send-streaming   "/map-brief <prompt>" + context attachments (the selected
     agents, or the client and project) + documents inline; the framing runs
     as a resumable karapp workflow that stops to ask questions (metadata.pendingInput on the last message)
  4. POST <karapp>/.../send-streaming again           the answers (feedbackAnswer), until the plan comes back
  5. the plan (last message's contentJson) is turned into POST /api/deliverables + POST /api/ai/generate-research-v3
     + POST /api/research, exactly as the deliverable page does.

Karapp is called with the short-lived token from GET /api/ai/karapp-token; the chat state is read back through
GET /api/chat/custom/load/<chatId>.
"""

import base64
import json
import re
import secrets
import time
from pathlib import Path
from typing import Any

import allure
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from utils.cigno_api import DELIVERABLE_LANGUAGE, DELIVERABLE_TYPE, CignoApi, CignoApiError, _drop_empty

PROJECT_TYPE = "custom_project"
FRAMING_TIMEOUT_S = 300
MAX_QUESTION_ROUNDS = 6
POLL_INTERVAL_S = 3
# the "Output template" value meaning "the workflow's default template" — what the brief-first UI sends
WORKFLOW_DEFAULT_TEMPLATE = "workflow_default"
# the storyline round's second question: which of the storyline's sections to keep
STORYLINE_SECTIONS_QUESTION = "storyline_sections"
# the empty form fields the dev UI's brief-first build stores on every deliverable (captured 2026-11-12)
BRIEF_FIRST_FORM_DEFAULTS = {
    "client_name": "",
    "project_name": "",
    "audience": [],
    "business_line": [],
    "core_banking_system": [],
    "client_relationship_distribution_system": [],
    "portfolio_management_system": [],
    "other_systems_used": [],
    "technical_considerations": "",
    "organisational_considerations": "",
}


class CustomWorkflowApi:
    def __init__(self, api: CignoApi):
        self.api = api

    # --- catalog -----------------------------------------------------------------------------------------------

    def _catalog(self) -> dict:
        return self.api.get("/api/custom-projects/eligible-agents")

    @staticmethod
    def _resolve_agents(catalog: dict, agent_names: list[str] | tuple[str, ...]) -> list[dict]:
        """The catalog agents for the names, in the order given (matched case-insensitively)."""
        agents = []
        for name in agent_names:
            matches = [a for a in catalog["agents"] if a["name"].strip().lower() == name.strip().lower()]
            if not matches:
                raise CignoApiError(f"Catalog has no agent named {name!r}")
            # a firm's own agent can share a name with a catalog one; the UI's "Available analyses" are not user agents
            agents.append(next((a for a in matches if not a.get("isUserAgent")), matches[0]))
        return agents

    def selection_nodes(self, agent_names: list[str]) -> list[dict]:
        """The "user selection" nodes the UI sends for agents picked one by one, in the order given. The first
        output template is the one the UI preselects."""
        catalog = self._catalog()
        template = catalog["templates"][0]
        return [
            {
                "key": f"module:{agent['agentId']}",
                "order": order,
                "agent_id": agent["agentId"],
                "parent_agent_id": agent.get("parentAgentId", ""),
                "name": agent["name"],
                "description": agent.get("description", ""),
                "template_id": template["templateId"],
                "layout_name": template["title"],
            }
            for order, agent in enumerate(self._resolve_agents(catalog, agent_names), start=1)
        ]

    def module_selection(self, agent_names: list[str]) -> dict:
        return {
            "selected_type_id": PROJECT_TYPE,
            "deliverable_type": DELIVERABLE_TYPE,
            "custom_project_type": "Custom structure",
            "selection_kind": "modules",
            "nodes": self.selection_nodes(agent_names),
        }

    # --- saved custom structures ("deliverable templates") -----------------------------------------------------

    def find_saved(self, name: str) -> dict | None:
        """The account's saved custom structure with this exact name, if any."""
        projects = self.api.get("/api/custom-projects")["customProjects"]
        return next((p for p in projects if p["name"] == name and p.get("is_active", True)), None)

    @allure.step("API: save custom structure {name}")
    def create_saved(self, name: str, brief: str, agent_names: list[str] | tuple[str, ...]) -> dict:
        catalog = self._catalog()
        template = catalog["templates"][0]
        agents = [
            {
                "agentId": agent["agentId"],
                "name": agent["name"],
                "description": agent.get("description", ""),
                "templateId": template["templateId"],
                "templateTitle": template["title"],
            }
            for agent in self._resolve_agents(catalog, agent_names)
        ]
        return self.api.post("/api/custom-projects", {"name": name, "prompt": brief, "agents": agents})["customProject"]

    def ensure_saved(self, name: str, brief: str, agent_names: list[str] | tuple[str, ...]) -> tuple[dict, bool]:
        """The saved structure called `name`, created first (from the agents + brief) if the account lacks it.
        An existing one is used as it is. Returns (structure, created)."""
        existing = self.find_saved(name)
        if existing:
            return existing, False
        return self.create_saved(name, brief, agent_names), True

    def delete_saved(self, saved_id: str) -> None:
        self.api.delete(f"/api/custom-projects/{saved_id}")

    @staticmethod
    def template_selection(saved: dict) -> dict:
        """The "user selection" the UI sends when a saved structure is picked as a whole."""
        return {
            "selected_type_id": PROJECT_TYPE,
            "deliverable_type": DELIVERABLE_TYPE,
            "custom_project_type": saved["name"],
            "custom_project_id": saved["_id"],
            "selection_kind": "template",
            "nodes": [
                {
                    "key": f"template:{saved['_id']}/agent:{agent['agentId']}",
                    "order": order,
                    "agent_id": agent["agentId"],
                    "name": agent["name"],
                    "description": agent.get("description", ""),
                    "template_id": agent["templateId"],
                    "layout_name": agent["templateTitle"],
                }
                for order, agent in enumerate(saved["agents"], start=1)
            ],
        }

    # --- framing (karapp chat) ---------------------------------------------------------------------------------

    def start_session(self, project_id: str | None = None) -> str:
        if project_id is None:
            chat_id = self.api.post("/api/chat/custom/new", {})["chatId"]
            self.api.post_ignoring_response(
                "/api/private-work-sessions", {"chatId": chat_id, "title": "New work session"}
            )
            return chat_id
        chat_id = self.api.post("/api/chat/custom/new", {"projectId": project_id})["chatId"]
        self.api.post_ignoring_response(
            "/api/private-work-sessions", {"chatId": chat_id, "title": "New session", "projectId": project_id}
        )
        return chat_id

    @staticmethod
    def client_and_project_context(project: dict) -> dict:
        """What the UI attaches when the brief is written inside a project."""
        return {
            "type": "context",
            "title": "client and project",
            "body": {
                "client_id": project["client_id"],
                "client_name": project["client_name"],
                "project_id": project["id"],
                "project_name": project["name"],
            },
        }

    @staticmethod
    def document_attachment(path: Path) -> dict:
        """A document attached to the brief goes to karapp inline (base64); karapp stores it and the plan refers to
        it by file name."""
        content = path.read_bytes()
        return {
            "id": f"{path.name}-{len(content)}-{int(time.time() * 1000)}-{secrets.token_hex(3)}",
            "type": path.suffix.lstrip(".").lower() or "file",
            "title": path.name,
            "description": "",
            "body": {"data": base64.b64encode(content).decode()},
        }

    def _load_chat(self, chat_id: str) -> dict:
        return self.api.get(f"/api/chat/custom/load/{chat_id}")

    def _send(self, chat_id: str, payload: dict) -> None:
        """One karapp send-streaming call. The answer is an SSE stream, so the call returns when the stream ends — or
        after FRAMING_TIMEOUT_S if karapp keeps it open: the chat state, polled afterwards, is what decides."""
        token = self.api.get("/api/ai/karapp-token")
        chat = self._load_chat(chat_id)
        streaming_url = chat.get("streamingUrl")
        if not streaming_url:
            raise CignoApiError(f"Chat {chat_id} has no streamingUrl to send the brief to")
        # the chat says which karapp profile it runs under (an org's own, e.g. "HPO", on dev since 2026-11) and,
        # inside a project, the org/client/project/user path karapp files it under — the UI sends both back as is
        body = {"chatId": chat_id, "debugMode": False, "profile": chat.get("profile") or "old_cigno", **payload}
        if chat.get("xClientId"):
            body["clientId"] = chat["xClientId"]
        with allure.step("POST karapp send-streaming"):
            try:
                response = self.api.request.post(
                    streaming_url,
                    data=body,
                    headers={
                        "Authorization": f"Bearer {token['accessToken']}",
                        "x-client-user-id": self.api.current_user_id(),
                        "Accept": "text/event-stream",
                    },
                    timeout=FRAMING_TIMEOUT_S * 1000,
                )
            except PlaywrightTimeoutError:
                # seen on dev 2026-11-12: karapp answered 200 but held the stream open past the timeout after the
                # question answers; the message was accepted, so let the chat polling find the plan (or fail)
                allure.attach(
                    f"send-streaming stream still open after {FRAMING_TIMEOUT_S}s; polling the chat instead",
                    name="send-streaming timeout",
                    attachment_type=allure.attachment_type.TEXT,
                )
                return
            if not response.ok:
                raise CignoApiError(
                    f"send-streaming failed: {response.status} {response.text()[:500]}", response.status
                )

    @staticmethod
    def _last_assistant(chat: dict) -> dict | None:
        assistant = [m for m in chat.get("messages", []) if m.get("role") == "assistant"]
        return assistant[-1] if assistant else None

    def _wait_for_framing_step(self, chat_id: str, after_messages: int) -> dict:
        """Until the chat has a new assistant message that is either a question (pendingInput) or the plan."""
        deadline = time.monotonic() + FRAMING_TIMEOUT_S
        while time.monotonic() < deadline:
            chat = self._load_chat(chat_id)
            last = self._last_assistant(chat)
            if last and len(chat["messages"]) > after_messages:
                if (last.get("metadata") or {}).get("pendingInput"):
                    return last
                plan = last.get("contentJson") or {}
                if plan.get("kind") == "plan" and plan.get("status") == "success":
                    return last
                if plan.get("status") == "error":
                    raise CignoApiError(f"Framing failed: {json.dumps(plan)[:500]}")
            time.sleep(POLL_INTERVAL_S)
        raise CignoApiError(f"Framing did not produce a question or a plan within {FRAMING_TIMEOUT_S}s")

    @staticmethod
    def _suggested_answers(pending: dict) -> tuple[str, dict]:
        """The suggested option of every question — what the UI's one-click path picks — and, for the storyline's
        "Sections to keep" (dev since 2026-11-23; nothing preselected), every section: one would keep just that one.
        Returns the chat message text and the feedbackAnswer payload, as the UI words them."""
        lines, answers = [], {}
        for question in pending["question"]["questions"]:
            options = question["options"]
            if question["id"] == STORYLINE_SECTIONS_QUESTION:
                picked = options[: question.get("maxSelections") or len(options)]
            else:
                picked = [next((o for o in options if "suggested" in o["label"].lower()), options[0])]
            answers[question["id"]] = {"selected": [o["id"] for o in picked]}
            labels = ", ".join(re.sub(r"\s*\(suggested\)$", "", o["label"], flags=re.I) for o in picked)
            lines.append(f"{question['header']}: {labels}")
        return "\n".join(lines), {"answers": answers}

    @staticmethod
    def selection_context(selection: dict) -> dict:
        """`selection` is module_selection(...) or template_selection(...)."""
        return {"type": "context", "title": "user selection", "body": selection}

    @allure.step("API: frame the brief")
    def frame_brief(self, prompt: str, attachments: list[dict], project_id: str | None = None) -> tuple[str, dict]:
        """Returns (chat_id, plan) — the plan is the framing's contentJson."""
        chat_id = self.start_session(project_id)
        self._send(chat_id, {"message": f"/map-brief {prompt}", "attachments": attachments})
        last = self._wait_for_framing_step(chat_id, after_messages=1)
        for _ in range(MAX_QUESTION_ROUNDS):
            pending = (last.get("metadata") or {}).get("pendingInput")
            if not pending:
                return chat_id, last["contentJson"]
            message, feedback = self._suggested_answers(pending)
            seen = len(self._load_chat(chat_id)["messages"])
            self._send(chat_id, {"message": message, "feedbackAnswer": feedback})
            last = self._wait_for_framing_step(chat_id, after_messages=seen + 1)
        raise CignoApiError(f"Still being asked questions after {MAX_QUESTION_ROUNDS} rounds")

    # --- deliverable -------------------------------------------------------------------------------------------

    def create_and_generate(self, agent_names: list[str], prompt: str) -> dict:
        """Agents picked one by one. Returns {"deliverable_id", "run_id", "workflow_id", "chat_id", "plan"} once
        generation has started."""
        return self._generate(prompt, [self.selection_context(self.module_selection(agent_names))])

    def create_and_generate_from_saved(self, saved: dict, prompt: str | None = None) -> dict:
        """A saved structure picked as a whole; its saved brief is the prompt unless one is given."""
        return self._generate(prompt or saved["prompt"], [self.selection_context(self.template_selection(saved))])

    def create_and_generate_from_brief(
        self, brief: str, project: dict, document_path: Path | None = None, output_format: str = "pptx"
    ) -> dict:
        """The brief-first flow: a brief written in a project, nothing picked — the framing picks the sections.
        `project` is {"id", "name", "client_id", "client_name"}; `output_format` "word" picks a Word template instead
        of the presentation one. Same return value as create_and_generate."""
        attachments = [self.client_and_project_context(project)]
        if document_path:
            attachments.append(self.document_attachment(document_path))
        return self._generate(brief, attachments, project, word=output_format == "word")

    @allure.step("API: create and start framed deliverable")
    def _generate(self, prompt: str, attachments: list[dict], project: dict | None = None, word: bool = False) -> dict:
        chat_id, plan = self.frame_brief(prompt, attachments, project and project["id"])
        user_id = self.api.current_user_id()
        extracted = plan["extracted_data"]
        agents = plan["tracks"]
        if project:
            # brief-first, as the dev UI sends it: the Output template picker preselects the org's default uploaded
            # template (captured 2026-11-23), sent as deck_template_id and on every section. With none, it sends
            # "workflow_default" and no per-section ids (captured 2026-11-12), so the run takes the system default
            # (Backerskeie Dense) — sending that default's actual id, or no deck_template_id, rendered Dense Teal.
            node_template_id = self.api.default_output_layout()
            deck_template_id = node_template_id or WORKFLOW_DEFAULT_TEMPLATE
        else:
            # catalog picks carry their output template
            deck_template_id = (agents[0].get("templateId") if agents else None) or self.api.deck_template_id()
            node_template_id = deck_template_id
        # a Word template picked under "Word documents" (captured 2026-12-06): deck_template_id stays as above, the
        # Word one goes out as word_template_id and replaces every section's template
        word_template_id = self.api.word_template_id() if word else None
        if word_template_id:
            node_template_id = word_template_id
        timeline = extracted.get("timeline")
        form_values = {**(BRIEF_FIRST_FORM_DEFAULTS if project else {}), **extracted, "is_independent_type": True}
        if deck_template_id:
            form_values["deck_template_id"] = deck_template_id
        if word_template_id:
            form_values["word_template_id"] = word_template_id

        draft = {
            "name": plan["document_title"],
            "type": "Strategy",
            "deliverable_language": extracted.get("deliverable_language", DELIVERABLE_LANGUAGE),
            "deliverable_type": extracted.get("deliverable_type", DELIVERABLE_TYPE),
            "project_type": PROJECT_TYPE,
            "brief": plan["brief"],
            "status": "draft",
            "goals": extracted["goals"],
            **({"timeline": timeline} if timeline else {}),
            **({"project": project["id"]} if project else {}),
            "frameworks": [],
            "chatId": chat_id,
            "created_by": user_id,
            "updated_by": user_id,
            "custom_project_agents": [
                {
                    "agentId": track["candidateRefId"],
                    "parentAgentId": "",
                    "name": track["title"],
                    "templateId": word_template_id or track["templateId"] or node_template_id or "",
                    "payload": track["payload"],
                }
                for track in agents
            ],
            "deliverable_form_values": form_values,
        }
        deliverable_id = self.api.post("/api/deliverables", draft)["deliverable"]["_id"]

        generation_input = {
            "project_type": PROJECT_TYPE,
            "deliverable_name": draft["name"],
            "deliverable_type": draft["deliverable_type"],
            "deliverable_language": draft["deliverable_language"],
            "goals": draft["goals"],
            "is_independent_type": True,
            "deck_template_id": deck_template_id,
            "word_template_id": word_template_id,
            "dynamicNodes": [
                _drop_empty({**node, "templateId": word_template_id or node.get("templateId") or node_template_id})
                for node in plan["dynamicNodes"]
            ],
        }
        if project:
            # brief-first, as the dev UI sends it (2026-11): the client and project names, no legacy aliases
            generation_input |= {
                "timeline": timeline,
                "clientName": project["client_name"],
                "projectName": project["name"],
            }
        else:
            generation_input |= {
                "projectType": PROJECT_TYPE,
                "deliverableName": draft["name"],
                "frameworks": [track["candidateRefId"] for track in agents],
                "deliverableType": draft["deliverable_type"],
                "deliverable_form_values": form_values,
            }
        generation_input = _drop_empty(generation_input)
        started: dict[str, Any] = self.api.post(
            "/api/ai/generate-research-v3",
            {
                "input": json.dumps(generation_input, ensure_ascii=False),
                "project_type": PROJECT_TYPE,
                "deliverableId": deliverable_id,
            },
        )
        if not started.get("runId") or not started.get("workflowId"):
            raise CignoApiError(
                f"generate-research-v3 for deliverable {deliverable_id} returned no runId/workflowId: {started}"
            )
        self.api.create_research_pointer(
            deliverable_id, started, title=f"{project['name']} Research" if project else None
        )
        return {
            "deliverable_id": deliverable_id,
            "run_id": started["runId"],
            "workflow_id": started["workflowId"],
            "chat_id": chat_id,
            "plan": plan,
        }


def compare_plan_to_selection(plan: dict, selected_names: list[str]) -> dict:
    """What the framing did with the picked agents. The framing reviews the selection against the brief and may
    propose changes — drop an off-intent agent, add one for a missing must-have — which the runners accept by taking
    each question's suggested answer. A picked agent can also come back "adjusted" (reworked to fit the brief's
    client, segment and geography; its title may change), so those are reported but not matched by name.
    Returns {"kept", "adjusted", "added", "dropped"} (agent names); raises when the plan breaks what the framing is
    not meant to do: keep an agent that wasn't picked, or reorder the ones it kept as picked.
    """
    wanted = [name.strip().lower() for name in selected_names]
    kept, adjusted, added = [], [], []
    for track in plan["tracks"]:
        origin = track["payload"].get("origin")
        if origin == "selected":
            kept.append(track["title"])
        elif origin == "adjusted":
            adjusted.append(track["title"])
        elif origin == "added":
            added.append(track["title"])
        else:
            raise CignoApiError(f"Track {track['title']!r} has an unexpected origin {origin!r}")
    kept_lower = [name.strip().lower() for name in kept]
    unknown = [name for name in kept if name.strip().lower() not in wanted]
    if unknown:
        raise CignoApiError(f"The plan keeps agents that were not picked: {unknown}")
    if kept_lower != [name for name in wanted if name in kept_lower]:
        raise CignoApiError(f"The plan reordered the picked agents: {kept} vs {selected_names}")
    if not kept and not adjusted:
        raise CignoApiError("The plan dropped every picked agent")
    adjusted_lower = [name.strip().lower() for name in adjusted]
    dropped = [name for name in selected_names if name.strip().lower() not in kept_lower + adjusted_lower]
    return {"kept": kept, "adjusted": adjusted, "added": added, "dropped": dropped}
