import os
import random
from collections.abc import Callable


def seeded_rng(seed_env_var: str) -> random.Random:
    """Seeded from the env var when set (conftest pins every chat case seed and prints them), so test ids reproduce."""
    seed = os.environ.get(seed_env_var)
    return random.Random(int(seed)) if seed else random.Random()


def generate_cases(seed_env_var: str, generators: list[Callable[[random.Random], dict]], count: int) -> list[dict]:
    """`count` cases, each from a generator picked at random — distinct generators while there are enough."""
    rng = seeded_rng(seed_env_var)
    if count <= len(generators):
        picked = rng.sample(generators, count)
    else:
        picked = [rng.choice(generators) for _ in range(count)]
    return [generate(rng) for generate in picked]
