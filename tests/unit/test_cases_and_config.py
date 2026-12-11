import subprocess
import sys

import pytest

from tests.ui.chat.cases.seeding import generate_cases
from utils import config
from utils.deliverable_cases import Manifest, compose_brief, scope_field_values

pytestmark = pytest.mark.unit


def test_seeded_cases_reproduce(monkeypatch):
    generators = [lambda rng, n=n: {"gen": n, "pick": rng.randrange(1000)} for n in range(5)]
    monkeypatch.setenv("UNIT_CASE_SEED", "42")
    first = generate_cases("UNIT_CASE_SEED", generators, 3)
    assert generate_cases("UNIT_CASE_SEED", generators, 3) == first
    assert len({case["gen"] for case in first}) == 3  # distinct generators while there are enough


def test_scope_fields_fold_into_the_brief():
    extra = {"target_market": ["Switzerland", "Austria"], "product_or_service": "Robo-advice"}
    assert scope_field_values("market_entry_strategy", extra) == {
        "Target Market": "Switzerland, Austria",
        "Product or Service to launch": "Robo-advice",
    }
    assert compose_brief("market_entry_strategy", None, {"target_market": []}, "UBS") == (
        "Build a Market Entry Strategy deliverable for UBS."
    )


def test_manifest_entries():
    manifest = Manifest()
    manifest.started({"type_label": "AI Strategy"}, "https://x/deliverable/1")
    manifest.failed({"type_label": "Product Strategy"}, RuntimeError("boom"))
    assert manifest == [
        {"type_label": "AI Strategy", "deliverable_url": "https://x/deliverable/1", "status": "started"},
        {"type_label": "Product Strategy", "deliverable_url": None, "status": "failed", "error": "boom"},
    ]


def test_manifest_paths():
    assert config.manifest_path("stage").name == "deliverable-manifest-stage.json"
    assert config.manifest_archive_dir("prod").name == ".deliverable-manifest-archive-prod"


def test_importing_config_and_the_control_panel_loads_no_env_file():
    # a fresh interpreter: this one has long since loaded the env files through conftest
    code = (
        "from utils import config\n"
        "import utils.control_panel.server as server\n"
        "server.panel_config()\n"
        "assert config._settings is None, 'env files were loaded'\n"
    )
    result = subprocess.run([sys.executable, "-c", code], cwd=config.ROOT_DIR, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
