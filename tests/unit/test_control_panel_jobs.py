import importlib.util

import pytest

from utils import config
from utils.control_panel import job_builders
from utils.control_panel.jobs import OptionError
from utils.control_panel.settings import COLLECTOR, COLLECTOR_CHECKS, OPT_IN_CHECKS
from utils.deliverable_qa.common import CHECK_ORDER

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    """Keep job builders away from the real manifests and panel state."""
    monkeypatch.setattr(job_builders, "STATE_DIR", tmp_path)
    monkeypatch.setattr(job_builders, "manifest_path", lambda env: tmp_path / f"deliverable-manifest-{env}.json")


def _argvs(job) -> list[list[str]]:
    return [step.argv for step in job.steps if step.argv]


def test_panel_offers_the_collectors_checks():
    assert [(key, label) for label, key in CHECK_ORDER] == COLLECTOR_CHECKS
    assert {key for key, _ in COLLECTOR_CHECKS} >= OPT_IN_CHECKS


def test_generate_runs_pytest_on_the_chosen_runner():
    job = job_builders.build_job("generate", "dev", {"runner": "api"})
    (argv,) = _argvs(job)
    assert argv[1:3] == ["-m", "pytest"]
    assert "tests/api/deliverables/test_deliverable_generation_api.py" in argv[3]
    assert "--headed" not in argv


def test_collect_without_a_pending_manifest_is_refused():
    with pytest.raises(OptionError):
        job_builders.build_job("collect", "dev", {})


def test_collect_argv_parses_in_the_collector(tmp_path):
    (tmp_path / "deliverable-manifest-dev.json").write_text('{"cases": []}')
    job = job_builders.build_job("collect", "dev", {"dry_run": True, "skip_jira": True, "checks": ["content"]})
    (argv,) = _argvs(job)
    assert argv[1] == COLLECTOR
    spec = importlib.util.spec_from_file_location("collector", config.ROOT_DIR / COLLECTOR)
    collector = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(collector)
    args = collector.parse_args(argv[2:])
    assert args.dry_run and args.skip_jira and args.only_checks == {"content"}


@pytest.mark.parametrize(
    ("kind", "env", "options"),
    [("bogus", "dev", {}), ("generate", "qa", {}), ("generate", "dev", []), ("cleanup", "dev", {"days": 400})],
)
def test_invalid_requests_are_refused(kind, env, options):
    with pytest.raises(OptionError):
        job_builders.build_job(kind, env, options)


@pytest.mark.parametrize(
    ("account", "expected"),
    [
        (None, None),
        ({"email": " ", "password": ""}, None),
        ({"email": "qa@cignoai.com", "password": "pw"}, ("qa@cignoai.com", "pw")),
    ],
)
def test_parse_account(account, expected):
    assert job_builders.parse_account(account) == expected


@pytest.mark.parametrize("account", [{"email": "qa@cignoai.com"}, {"email": "not-an-email", "password": "pw"}, "x"])
def test_parse_account_rejects(account):
    with pytest.raises(OptionError):
        job_builders.parse_account(account)
