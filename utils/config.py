import io
import json
import os
import warnings
from pathlib import Path

from dotenv import load_dotenv

from utils.env_crypto import KEY_ENV_VAR, decrypt_bytes

ROOT_DIR = Path(__file__).resolve().parent.parent

ENV = os.environ.get("ENV", "dev")
ENV_FILE = ROOT_DIR / f".env.{ENV}"
ENC_FILE = ROOT_DIR / f".env.{ENV}.enc"
SHARED_ENV_FILE = ROOT_DIR / ".env.shared"
SHARED_ENC_FILE = ROOT_DIR / ".env.shared.enc"

# Output documents the brief-first flow can produce (see OUTPUT_FORMATS in _load()).
OUTPUT_FORMATS = ("pptx", "word")

# where each run records what it created, so a crashed run can still be cleaned up (scripts/cleanup_test_accounts.py)
TEST_DATA_DIR = ROOT_DIR / ".test-data"


def manifest_path(env: str = ENV) -> Path:
    """The pending deliverable manifest: the generation runs add to it, the collector archives it as it reads it."""
    return ROOT_DIR / f"deliverable-manifest-{env}.json"


def manifest_archive_dir(env: str = ENV) -> Path:
    return ROOT_DIR / f".deliverable-manifest-archive-{env}"


MANIFEST_PATH = manifest_path()

# Everything below comes from the .env files, which are only read on first access (module __getattr__): importing
# config stays cheap and side-effect free for code that needs none of it — unit tests, and the control panel, which
# serves every ENV and hands its own environment to each job.
_settings: dict | None = None


def __getattr__(name: str):
    global _settings
    if name.startswith("__"):  # import machinery probes (__path__ on `from utils.config import x`) mustn't load
        raise AttributeError(name)
    if _settings is None:
        _settings = _load()
    try:
        return _settings[name]
    except KeyError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None


def output_format(type_slug: str) -> str:
    return __getattr__("_output_formats").get(type_slug, "pptx")


def _load() -> dict:
    """Load .env.shared, then .env.<ENV> on top, into os.environ and read the settings from it."""
    if SHARED_ENV_FILE.is_file():
        load_dotenv(SHARED_ENV_FILE)
    elif SHARED_ENC_FILE.is_file() and os.environ.get(KEY_ENV_VAR):
        # fresh clone / CI: only the committed .enc exists (Karapp, Slack, Jira keys). Never override: the
        # per-ENV file below wins, as with the plaintext file.
        try:
            load_dotenv(stream=io.StringIO(decrypt_bytes(SHARED_ENC_FILE, os.environ[KEY_ENV_VAR]).decode()))
        except SystemExit as e:
            warnings.warn(f"{SHARED_ENC_FILE.name}: {e} Karapp/Slack/Jira values will be empty.", stacklevel=2)

    if ENV_FILE.is_file():
        load_dotenv(ENV_FILE, override=True)
    elif ENC_FILE.is_file():
        key = os.environ.get(KEY_ENV_VAR)
        if key:
            load_dotenv(stream=io.StringIO(decrypt_bytes(ENC_FILE, key).decode()), override=True)
        else:
            warnings.warn(
                f"{ENC_FILE.name} found but {KEY_ENV_VAR} is not set — cannot decrypt. "
                f"Export {KEY_ENV_VAR}, or set BASE_URL/TEST_USER_EMAIL/TEST_USER_PASSWORD directly.",
                stacklevel=2,
            )
    else:
        warnings.warn(
            f"Neither {ENV_FILE.name} nor {ENC_FILE.name} found — copy .env.{ENV}.example to "
            f"{ENV_FILE.name} and fill in real values, or set BASE_URL/TEST_USER_EMAIL/"
            "TEST_USER_PASSWORD directly in the shell.",
            stacklevel=2,
        )

    BASE_URL = os.environ.get("BASE_URL", "https://staging-app.cignoai.com")
    # The per-ENV file above is loaded with override=True, so a plain TEST_USER_EMAIL in the shell would be clobbered —
    # the *_OVERRIDE pair (set by the control panel's Account fields) wins over it instead.
    TEST_USER_EMAIL = os.environ.get("TEST_USER_EMAIL_OVERRIDE") or os.environ.get("TEST_USER_EMAIL", "")
    TEST_USER_PASSWORD = os.environ.get("TEST_USER_PASSWORD_OVERRIDE") or os.environ.get("TEST_USER_PASSWORD", "")

    # How a deliverable is built. "brief": brief -> Suggest structure -> framing questions -> Generate document — the
    # only flow on dev since 2026-11 (no "Standard project" type picker). "typed": the type picker + fast-track wizard,
    # still what stage and prod show. The UI runner detects it from the page; the API runner goes by this.
    DELIVERABLE_FLOW = os.environ.get("DELIVERABLE_FLOW", "brief" if ENV == "dev" else "typed")

    # Output document per deliverable type, brief-first flow only: "pptx" (the Presentations template, the default) or
    # "word" (a Word template, picked under "Word documents" in the framing's Output template picker). JSON
    # {type_slug: format}, e.g. '{"ai_strategy": "word"}' — set by the control panel's per-type Output picker.
    _output_formats = json.loads(os.environ.get("OUTPUT_FORMATS") or "{}")
    if not isinstance(_output_formats, dict) or any(v not in OUTPUT_FORMATS for v in _output_formats.values()):
        raise ValueError(f"OUTPUT_FORMATS must map deliverable type slugs to one of {OUTPUT_FORMATS}")

    SLACK_BOT_TOKEN = os.environ.get("SLACK_BOT_TOKEN", "")
    TARGET_CHANNEL_ID = os.environ.get("TARGET_CHANNEL_ID", "")

    _KARAPP_ENV_PATH = {"dev": "ai-dev", "stage": "ai-stage", "prod": "ai"}.get(ENV, "ai-dev")
    KARAPP_BASE_URL = os.environ.get("KARAPP_BASE_URL", f"https://karapp.cignoai.com/{_KARAPP_ENV_PATH}/api")
    KARAPP_API_KEY = os.environ.get("KARAPP_API_KEY", "")

    JIRA_BASE_URL = os.environ.get("JIRA_BASE_URL", "https://cigno.atlassian.net")
    JIRA_EMAIL = os.environ.get("JIRA_EMAIL", "")
    JIRA_API_TOKEN = os.environ.get("JIRA_API_TOKEN", "")
    JIRA_PROJECT_KEYS = [k.strip() for k in os.environ.get("JIRA_PROJECT_KEYS", "").split(",") if k.strip()]

    # Admin dashboard (Super Admin): one dashboard manages both dev and staging. Test workspaces (consulting firms) and
    # their users are created and deleted through its API — see utils/admin_api.py and utils/test_accounts.py.
    ADMIN_DASHBOARD_URL = os.environ.get("ADMIN_DASHBOARD_URL", "https://staging-dashboard.cignoai.com").rstrip("/")
    ADMIN_DASHBOARD_EMAIL = os.environ.get("ADMIN_DASHBOARD_EMAIL", "")
    ADMIN_DASHBOARD_PASSWORD = os.environ.get("ADMIN_DASHBOARD_PASSWORD", "")
    # The Auth0 organization every test firm is mapped to (the dashboard lists it by name)
    QA_AUTH0_ORGANIZATION = os.environ.get("QA_AUTH0_ORGANIZATION", "Cigno Staging")
    # Test accounts are <local>+<tag>@<domain> of this mailbox, so every invite lands in one inbox and each run's
    # addresses are unique
    QA_ACCOUNT_EMAIL = os.environ.get("QA_ACCOUNT_EMAIL", "")

    # the UPPER_CASE locals above are the settings (config.BASE_URL etc.)
    return {k: v for k, v in locals().items() if k.isupper() or k == "_output_formats"}
