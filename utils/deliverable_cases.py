"""Parametrized deliverable cases shared by the UI and API generation runs, so both cover the same types/briefs."""

import random
import time

import pytest

from utils import config
from utils.deliverable_prompts import briefs_for
from utils.deliverable_types import DELIVERABLE_TYPES
from utils.slug import param_id as slugify

FIXTURES_DIR = config.ROOT_DIR / "tests" / "ui" / "deliverables" / "fixtures"
SAMPLE_DOCUMENT = "sample_input_document.pdf"

DISABLED_TYPE_SLUGS = set()


def document_for_type(type_label: str):
    matches = list(FIXTURES_DIR.glob(f"{type_label}.*"))
    return matches[0] if matches else FIXTURES_DIR / SAMPLE_DOCUMENT


def scope_field_values(type_slug: str, extra_fields: dict) -> dict[str, str]:
    """The type's scope fields that have a value, as {field label: text} (a list joined with ", ")."""
    return {
        scope_field.label: ", ".join(value) if isinstance(value, list) else value
        for scope_field in DELIVERABLE_TYPES[type_slug].scope_fields
        if (value := extra_fields.get(scope_field.key)) is not None
    }


def compose_brief(type_slug: str, prompt: str | None, extra_fields: dict, client_label: str) -> str:
    """The brief-first flow has no type picker or scope form: the brief is all the app gets, so the type's scope
    fields go into it as "Label: value" lines, and a type without a stored brief gets a one-line one."""
    lines = [prompt or f"Build a {DELIVERABLE_TYPES[type_slug].label} deliverable for {client_label}."]
    lines += [f"{label}: {value}" for label, value in scope_field_values(type_slug, extra_fields).items() if value]
    return "\n".join(lines)


def qa_project_name(client_label: str) -> str:
    """A new project per case, so each run's deliverables are easy to find (and to clean up)."""
    return f"{client_label} QA Automation Project {int(time.time() * 1000)}"


class Manifest(list):
    """The cases a deliverable run started (or failed to start), as the results collector reads them. `entry` is the
    case's own fields (type_label, question, document_path, runner, output_format …)."""

    def started(self, entry: dict, deliverable_url: str, **extra) -> None:
        self.append({**entry, "deliverable_url": deliverable_url, "status": "started", **extra})

    def started_via_api(self, entry: dict, started: dict) -> None:
        """`started` is what the API runners' create_and_generate* return."""
        self.started(
            entry,
            f"{config.BASE_URL}/deliverable/{started['deliverable_id']}",
            run_id=started["run_id"],
            workflow_id=started["workflow_id"],
        )

    def failed(self, entry: dict, error: Exception) -> None:
        self.append({**entry, "deliverable_url": None, "status": "failed", "error": str(error)})


def _random_brief(type_slug: str):
    candidates = briefs_for(type_slug)
    return random.choice(candidates) if candidates else None


BASELINE_PARAMS = []
for dt in DELIVERABLE_TYPES.values():
    if dt.slug in DISABLED_TYPE_SLUGS:
        continue
    _chosen = _random_brief(dt.slug)
    _prompt = _chosen.brief if _chosen else None
    _extra_fields = _chosen.extra_fields if _chosen else {}
    _client_label = _chosen.client if _chosen else "QA Automation"
    BASELINE_PARAMS.append(
        pytest.param(
            dt.slug, dt.label, dt.requires_document, _prompt, _extra_fields, _client_label, id=slugify(dt.label)
        )
    )
