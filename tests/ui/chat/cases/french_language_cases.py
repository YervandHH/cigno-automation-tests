import os
import random

from tests.ui.chat.cases.competitive_landscape import PAIRS
from utils.slug import slug

SEED_ENV_VAR = "FRENCH_CASE_SEED"


def _shortlist_case(rng: random.Random) -> dict:
    company_a, company_b, country, sector = rng.choice(PAIRS)
    return {
        "id": f"french-shortlist-{slug(company_a)}-vs-{slug(company_b)}",
        "prompt": (
            f"Donne-moi une liste de cibles M&A dans le secteur {sector} pour {company_a}, "
            f"en concurrence avec {company_b} sur le marché {country}."
        ),
        "turn1_entities": [company_a.lower(), company_b.lower()],
    }


CASE_GENERATORS = [_shortlist_case]


def make_random_cases(count: int) -> list[dict]:
    seed = os.environ.get(SEED_ENV_VAR)
    rng = random.Random(int(seed)) if seed else random.Random()
    return [rng.choice(CASE_GENERATORS)(rng) for _ in range(count)]
