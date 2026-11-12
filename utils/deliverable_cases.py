"""Parametrized deliverable cases shared by the UI and API generation runs, so both cover the same types/briefs."""

import random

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


def compose_brief(type_slug: str, prompt: str | None, extra_fields: dict, client_label: str) -> str:
    """The brief-first flow has no type picker or scope form: the brief is all the app gets, so the type's scope
    fields go into it as "Label: value" lines, and a type without a stored brief gets a one-line one."""
    deliverable_type = DELIVERABLE_TYPES[type_slug]
    lines = [prompt or f"Build a {deliverable_type.label} deliverable for {client_label}."]
    for scope_field in deliverable_type.scope_fields:
        value = extra_fields.get(scope_field.key)
        if value:
            lines.append(f"{scope_field.label}: {', '.join(value) if isinstance(value, list) else value}")
    return "\n".join(lines)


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
