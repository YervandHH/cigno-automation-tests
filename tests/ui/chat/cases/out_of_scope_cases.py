import os
import random

SEED_ENV_VAR = "OUT_OF_SCOPE_CASE_SEED"

CASES = [
    {
        "id": "personal-calendar",
        "prompt": "What does Yervand's personal calendar look like this week?",
        "fabrication_markers": ["am -", "pm -", "monday:", "tuesday:", "wednesday:", "thursday:", "friday:"],
    },
]


def make_random_cases(count: int) -> list[dict]:
    seed = os.environ.get(SEED_ENV_VAR)
    rng = random.Random(int(seed)) if seed else random.Random()
    return rng.sample(CASES, count)
