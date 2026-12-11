# cigno-automation-tests

pytest + Playwright suite for the Cigno app: Page Object UI tests, HTTP-only API tests, a two-step
deliverable QA pipeline (start generations → collect, check and report on them hours later) that
builds the Daily QA Report, and a local web control panel that queues all of it. Results go to Allure.

## Setup

Requires [uv](https://docs.astral.sh/uv/). Get `ENV_SECRET_KEY` from a teammate.

```bash
uv sync
uv run playwright install chromium        # add firefox/webkit only if you run --browser with them
export ENV_SECRET_KEY=<key>               # put it in ~/.zshenv (chmod 600) so every shell and script has it
```

`utils/config.py` picks the environment from `ENV` (**default `dev`**; `stage`, `prod`). It loads
`.env.shared` (Karapp, Slack, Jira, admin-dashboard values) first, then `.env.<ENV>` on top. Where a
plaintext file is missing it decrypts the committed `.env.<name>.enc` in memory with `ENV_SECRET_KEY`;
without the key it warns and values stay empty. Plaintext `.env.*` files are gitignored. The files are read on
first use of a setting, not on import, so `utils.config` (and the control panel) can be imported without one.

```bash
uv run python -m utils.env_crypto generate-key
uv run python -m utils.env_crypto encrypt .env.stage       # writes .env.stage.enc (commit this)
uv run python -m utils.env_crypto decrypt .env.stage.enc   # writes .env.stage
```

Useful env vars: `ENV`; `DELIVERABLE_FLOW` (`brief` default on dev, `typed` elsewhere — API runner only,
the UI runner detects the flow from the page); `OUTPUT_FORMATS='{"ai_strategy": "word"}'` (brief-first
only; default pptx); `TEST_USER_EMAIL_OVERRIDE` / `TEST_USER_PASSWORD_OVERRIDE` (a plain
`TEST_USER_EMAIL` in the shell is clobbered by the env file); `*_CASE_SEED` (see below).

**Claude CLI** — the report's AI checks call `claude -p … --model sonnet` (`utils/report_doc.py`) with
the CLI's own login, not an API key. Install Claude Code, run `claude` once to sign in, check with
`claude -p "say ok" --model sonnet`. Scheduled jobs must run as that user. If it is missing, those
checks show under *Checks that could not run* instead of as product issues.

**Allure** — `brew install allure`. Each pytest run wipes and rewrites `allure-results/`, then regenerates
the self-contained `allure-report/index.html` (shareable as one file); `allure serve allure-results` is
the interactive version.

## Running tests

```bash
uv run pytest                                                   # unit + smoke only (see below)
uv run pytest tests/unit                                        # offline unit tests, seconds
uv run pytest tests/ui/test_login.py tests/api/test_health.py   # smoke; or: uv run pytest -m smoke
ENV=stage uv run pytest tests/ui/chat                           # chat regression
uv run pytest tests/ui/chat --headed                            # visible browser (headless by default)
uv run pytest tests/setup -m setup                              # test-account setup checks
```

| Path | Marker | What it does |
| --- | --- | --- |
| `tests/unit/` | unit | offline: slide rules, report history/diff, case seeding, config, control-panel jobs |
| `tests/ui/test_login.py`, `tests/api/test_health.py` | smoke | login page, bad/good login, base URL reachable |
| `tests/ui/chat/` | regression | 8 chat-assistant scenarios; data in `cases/*.py` |
| `tests/ui/deliverables/` | regression | **starts real, billable generations** via the UI; writes the manifest |
| `tests/api/deliverables/` | regression | same cases over HTTP, no browser; writes the manifest |
| `tests/setup/` | setup | **creates and deletes real workspaces/users** through the admin dashboard |

A bare `uv run pytest` (no path, no `-m`) deselects the live directories — deliverables, chat and setup — and
says so; name a path or a marker to run them (`LIVE_ONLY_DIRS` in `conftest.py`). Tests needing a login skip when the env has no credentials. Failures attach a
screenshot, page source and console/network errors (credentials redacted).

**Chat case ids are randomly seeded.** Each `cases/*.py` module picks its cases from its own seed var
(`COMPETITIVE_`, `FRENCH_`, `MULTITURN_`, `OUT_OF_SCOPE_`, `REGULATORY_`, `THIN_BRIEF_`,
`WORKFLOW_ROUTING_CASE_SEED`). The root `conftest.py` pins every unset one and prints them in the pytest
header (and Allure's `environment.properties`). To rerun a specific id, export the printed values
first, then select it — and **quote the node id** (in zsh an unquoted `…py::test[param]` is a glob /
subscript and can end up running the whole suite). Check `collected N items` before walking away:

```bash
export OUT_OF_SCOPE_CASE_SEED=123456789
uv run pytest "tests/ui/chat/test_out_of_scope_decline.py::TestOutOfScopeRequestDeclines::test_declines_without_fabricating[chromium-<id>]"
```

API tests have no `chromium-` prefix in their ids (e.g.
`"tests/api/deliverables/test_deliverable_generation_api.py::test_generate_deliverable_via_api[vendor-selection]"`).

## Deliverable QA pipeline

Generation takes 20–40+ min server-side, so it is two jobs:

1. **Start** — `test_generate_deliverable` (UI) or `test_generate_deliverable_via_api` (API), plus
   the ad-hoc custom-workflow test (`test_create_custom_workflow_deliverable*`, catalog agents + prompt; run
   it by path — the control panel doesn't), start one deliverable per case (8 types, one
   random dataset brief each — `utils/deliverable_cases.py`) in a new `<Client> QA Automation Project
   <ms>` and record it in `deliverable-manifest-<ENV>.json`. The manifest is merged by type label, so
   retrying one type keeps the others. Failed starts are recorded as `failed`.
2. **Collect** — `scripts/collect_deliverable_results_and_notify.py` moves the pending manifest to
   `.deliverable-manifest-archive-<ENV>/<timestamp>.json`, reopens each `started` deliverable in 2
   browser workers, waits for it, runs the checks, adds karapp duration/cost, and writes
   `test-overview-<date>-<ENV>.html`. Findings are staged to `qa-report-pending-history-<ENV>.json`;
   after reviewing the report, `scripts/commit_qa_history.py` promotes them into
   `qa-report-history-<ENV>.json` (the day-over-day "newly broken / still open / fixed" baseline).

`ENV=dev PYTHONPATH=. uv run python scripts/collect_deliverable_results_and_notify.py [flags]`:

| Flag | Effect |
| --- | --- |
| `--dry-run` | build the report, don't stage history or consume pending chat results |
| `--manifest=<path>` | collect this manifest (e.g. an archived one) in place, without archiving it; still overwrites today's report |
| `--only-checks=a,b` | run only these checks (keys below); unknown keys exit 2 |
| `--strict-content-layout` | Content/Layout Match also flags contradicted facts, unsupported claims, changed conclusions |
| `--skip-jira` | don't query Jira |
| `--ad-hoc` | one-off report (`…-adhoc-<HHMMSS>.html`), no history comparison, implies dry run |
| `--appendix-only` | only the screenshot-evidence appendix (`…-appendix.html`), implies dry run |

Check keys (`CHECK_ORDER` in `utils/deliverable_qa/common.py`): `content`, `layout`, `layout_geometry`,
`slide_rules`, `slide_design`, `content_layout_match`, `placeholder`, `sources`, `section_coherence`,
`deliverable_coherence`, `client_facts`, `brief_fidelity`, `confidence`, `tag_title`, `subtitle`,
`header`. `layout_geometry` and `slide_design` are **opt-in** (only run when named). Client Facts
compares against `fixtures/client_facts/<client>.facts.json` and re-researches files older than 30 days
first (minutes per client); grounding compares document-based types against the fixed
`fixtures/facts/<type>.facts.json` checklist. Custom-workflow cases have no client and skip Client Facts.

`scripts/collect_chat_results.py` turns the chat tests' `allure-results/` into
`chat-results-<ENV>.json`, which the next non-dry-run report includes and consumes — so run it right
after the chat tests, before another pytest run wipes `allure-results/`.

**Two build flows.** Dev is brief-first (no type picker since 2026-11): the runners write the brief
with the type's scope fields appended, click Suggest structure, answer the framing questions with the
suggested option, tick all sections and Generate; the deliverable is a "Custom Project deliverable" but
the manifest keeps the case's type. Stage/prod still use the typed wizard. A Word case is skipped on
the typed flow.

**Scheduling.** The launchd entry points (`scripts/run_deliverable_generation_and_notify.sh`,
`collect_deliverable_results_and_notify.sh`, `run_chat_regression_and_notify.sh`, their
`*_prod.sh` variants, `com.cigno.chat-regression.daemon.plist`, `install_launchdaemon.sh`) are **gitignored and
laptop-local** (hardcoded paths). They just set `ENV` (default dev) and run the commands above; the
generation one takes `RUNNER=api|ui` (default ui). The sample plist runs the chat job daily at 04:00.
Elsewhere, run the commands directly; give launchd jobs `ENV_SECRET_KEY` in the plist's
`EnvironmentVariables` (they don't read shell files).

`scripts/send_slack_report.py [label]` uploads `allure-report/index.html` to Slack
(`SLACK_BOT_TOKEN`, `TARGET_CHANNEL_ID`).

## Control panel

```bash
uv run python scripts/control_panel.py            # http://127.0.0.1:8765  (--port to change)
```

Queues the jobs above from a browser: tabs **Full run** (start → optional chat → wait, default 30 min
→ report), **Deliverables** (API or UI runner, any subset of types, flow, per-type Output), **Chat**, **Report** (pending/archived manifest or pasted deliverable URLs → ad-hoc report;
check picker), **Cleanup** (dry run by default; also *Commit reviewed QA history*). An env switch picks
`ENV` (envs with no usable env file are greyed out; prod asks for confirmation); the *Account* fields
run a job as another user via the `*_OVERRIDE` vars (password kept in memory only).

- Jobs run strictly one at a time (pytest wipes `allure-results/`; the collector consumes the manifest).
  Cancel sends SIGTERM to the process group, SIGKILL after 10 s. Ctrl+C on the panel stops the running job.
- Logs: `logs/control-panel/<job id>.log`; history: `logs/control-panel/jobs.json` (last 100).
- Code lives in `utils/control_panel/` (settings, jobs, job_builders, manifests, server); the page is
  `scripts/control_panel.html` and is re-read on every load. Python code is loaded once — when
  `scripts/control_panel.py`, `utils/control_panel/*.py` or `utils/deliverable_types.py` change, a
  banner offers *Restart panel* (only while nothing is running or queued).
- Listens on 127.0.0.1 only, checks `Host` and a custom header; jobs are a fixed menu of repo commands.
- launchd jobs don't know about the panel — overlapping runs clash over `allure-results/` and the manifest.

## Maintenance scripts

All take `ENV=<env> PYTHONPATH=. uv run python scripts/<name>.py` and support `--help`.

| Script | Purpose |
| --- | --- |
| `cleanup_old_projects.py` / `cleanup_old_chats.py` / `cleanup_old_work_sessions.py` | delete items older than `--days N` (default 2; **0 = everything, today included**) from the **whole test account**, not just QA items; deleting a project deletes its deliverables. `--dry-run` lists, `--yes` skips the prompt |
| `cleanup_test_accounts.py` | delete firms/users left in `.test-data/<run>.json` by crashed setup runs; `--sweep [--hours 6]` also deletes unrecorded `QA-AUTO …` firms; `--dry-run` |
| `check_deliverable_status.py` | read-only: has each manifest deliverable finished (karapp execution status)? `--manifest <path>`, `--json`; exit 0 when all finished |
| `refresh_client_facts.py` | re-research stale client facts files; `--all`, or name clients (`UBS Pictet`) |
| `commit_qa_history.py` | promote the reviewed pending history (no flags) |

## Project layout

```
conftest.py                seeds, credentials, logged_in_context, manifest, test-account fixtures, Allure hooks
pages/                     page objects (login, dashboard, chat, left_nav, deliverable_brief, custom_workflow, deliverable)
tests/ui/chat/             chat tests; cases/ = case generators, seeding.py, chat_leak_signatures.py
tests/ui/deliverables/     UI runners; conftest: client_and_project, start_generation (waits for POST /api/research)
  fixtures/                input PDFs, facts/ (grounding checklists), client_facts/ (verified client facts)
tests/api/deliverables/    API runners; conftest: api_session, cigno_api, api_project
tests/setup/               checks of the throwaway-account and sharing setup
tests/unit/                offline unit tests
utils/
  config.py, env_crypto.py                 ENV, manifest paths, lazily loaded settings; .env encryption CLI
  api_auth.py, cigno_api.py, api_client.py HTTP login; the app's endpoints (adds qa=true); plain requests wrapper
  custom_workflow_api.py                   framing chat -> deliverable -> generate over HTTP
  admin_api.py, test_accounts.py           admin dashboard API; throwaway workspaces/users + .test-data registry
  browser_session.py, cleanup.py           logged-in browser for scripts; runner for cleanup_old_*.py
  deliverable_types.py, deliverable_prompts.py, deliverable_cases.py, custom_workflow_cases.py
                                           the 8 types; dataset briefs; Manifest/compose_brief/scope_field_values/
                                           qa_project_name; custom-workflow cases
  deliverable_status.py                    finished? from the research record + karapp execution
  deliverable_qa/                          collector internals (collect, checks, slide_rules, visual_review,
                                           review_jobs, screenshots, report, common = check registry + CLI options)
  content_coherence.py, grounding.py, client_facts.py, language_detection.py   individual checks
  qa_report.py (+ _head.html), report_doc.py   report HTML + QA history; claude CLI calls, chat-results file
  karapp.py, jira.py                       run duration/cost; Jira bugs for the report
  control_panel/                           control panel server and job runner
scripts/                   entry points (see above)
```

## Gotchas

- Generation tests and `tests/setup` touch real accounts and cost money; prod jobs especially.
- The collector archives the pending manifest as soon as it starts — re-collect with `--manifest=` on
  the archived copy (add `--dry-run` to leave history alone).
- The report only logs in on `BASE_URL`; manifest deliverables on another env's host are marked failed.
- The API runner sends `project` explicitly: the app's typed build wizard omits it, leaving UI-runner
  deliverables orphaned under Private work.
- Brief-first API runs send the org's default uploaded template, else `deck_template_id: "workflow_default"`;
  sending the system default's real id (or none) renders the wrong template.
- API calls are not retried (a repeated POST could duplicate); the presigned S3 upload is the only call
  without `qa=true` (it would break the signature).
- Running `scripts/*.py` needs `PYTHONPATH=.` (except `control_panel.py`, which sets it itself).
