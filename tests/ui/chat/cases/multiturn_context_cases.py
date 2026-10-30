import os
import random

from tests.ui.chat.cases.competitive_landscape import PAIRS
from utils.slug import slug

BANKS = sorted({name for a, b, _, sector in PAIRS if "bank" in sector.lower() for name in (a, b)})

REGULATORY_CONTEXTS = [
    {"city": "Geneva", "regimes": ["GDPR", "nFADP"], "regulators": ["FINMA", "FDPIC"]},
    {"city": "Zurich", "regimes": ["GDPR", "nFADP"], "regulators": ["FINMA", "FDPIC"]},
    {"city": "Frankfurt", "regimes": ["GDPR", "BDSG"], "regulators": ["BaFin"]},
    {
        "city": "Dublin",
        "regimes": ["GDPR", "Data Protection Act 2018"],
        "regulators": ["Central Bank of Ireland", "DPC"],
    },
    {"city": "London", "regimes": ["UK GDPR", "Data Protection Act 2018"], "regulators": ["FCA", "ICO"]},
    {"city": "Luxembourg City", "regimes": ["GDPR"], "regulators": ["CSSF", "CNPD"]},
    {"city": "Milan", "regimes": ["GDPR"], "regulators": ["Banca d'Italia", "Garante Privacy"]},
    {"city": "Amsterdam", "regimes": ["GDPR"], "regulators": ["DNB", "AP"]},
    {"city": "Vienna", "regimes": ["GDPR"], "regulators": ["FMA"]},
]

SEED_ENV_VAR = "MULTITURN_CASE_SEED"


def _recall_scope_case(rng: random.Random) -> dict:
    company_a, company_b, country, sector = rng.choice(PAIRS)
    return {
        "id": f"recall-scope-{slug(company_a)}-vs-{slug(company_b)}",
        "transform_type": "recall",
        "turn1": f"Give me a competitive landscape: {company_a} vs {company_b} in {country}'s {sector} market.",
        "turn2": "What companies, in which country and sector was my previous question about?",
        "turn1_entities": [company_a.lower(), company_b.lower(), country.lower(), sector.lower()],
    }


CASE_GENERATORS = [_recall_scope_case]


def make_random_cases(count: int) -> list[dict]:
    seed = os.environ.get(SEED_ENV_VAR)
    rng = random.Random(int(seed)) if seed else random.Random()
    if count <= len(CASE_GENERATORS):
        generators = rng.sample(CASE_GENERATORS, count)
    else:
        generators = [rng.choice(CASE_GENERATORS) for _ in range(count)]
    return [gen(rng) for gen in generators]
