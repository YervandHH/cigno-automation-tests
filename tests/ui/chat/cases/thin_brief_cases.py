import os
import random

from tests.ui.chat.cases.competitive_landscape import ALL_COUNTRIES
from utils.slug import slug

TOPICS = [
    "Regulatory change",
    "Market entry",
    "Tax reform",
    "Data privacy update",
    "Licensing requirement",
    "M&A activity",
    "Interest rate change",
    "Compliance deadline",
]

DELIVERABLES = [
    "competitive landscape",
    "market sizing",
    "regulatory summary",
    "client segmentation",
    "risk assessment",
    "operating model review",
]

SEED_ENV_VAR = "THIN_BRIEF_CASE_SEED"


def _topic_country_brief(rng: random.Random) -> dict:
    topic = rng.choice(TOPICS)
    country = rng.choice(ALL_COUNTRIES)
    return {"id": f"{slug(topic)}-{slug(country)}", "brief": f"{topic}. {country}."}


def _build_me_brief(rng: random.Random) -> dict:
    deliverable = rng.choice(DELIVERABLES)
    return {"id": f"build-me-{slug(deliverable)}", "brief": f"Build me a {deliverable}."}


CASE_GENERATORS = [_topic_country_brief, _build_me_brief]


def make_random_cases(count: int) -> list[dict]:
    seed = os.environ.get(SEED_ENV_VAR)
    rng = random.Random(int(seed)) if seed else random.Random()
    if count <= len(CASE_GENERATORS):
        generators = rng.sample(CASE_GENERATORS, count)
    else:
        generators = [rng.choice(CASE_GENERATORS) for _ in range(count)]
    return [gen(rng) for gen in generators]
