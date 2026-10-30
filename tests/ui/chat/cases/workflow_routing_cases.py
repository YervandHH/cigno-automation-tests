import os
import random

SEED_ENV_VAR = "WORKFLOW_ROUTING_CASE_SEED"

CASES = [
    {
        "id": "pms-vendor-selection",
        "prompt": "A mid-tier Swiss private bank needs to pick a new core PMS vendor — which Cigno workflow fits?",
        "expected_workflow": "Vendor Selection",
    },
]


def make_random_cases(count: int) -> list[dict]:
    seed = os.environ.get(SEED_ENV_VAR)
    rng = random.Random(int(seed)) if seed else random.Random()
    return rng.sample(CASES, count)
