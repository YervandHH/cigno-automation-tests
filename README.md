# cigno-automation-tests

Page Object Model test automation for `staging-app.cignoai.com` (Auth0-fronted login).

Stack: **Python + Playwright + pytest + Allure + Requests**.

## Structure

```
conftest.py              # shared fixtures: base_url, credentials, login_page, logged_in_page, api_client,
                          # logged_in_context (session-scoped browser login) and the deliverable `manifest`
                          # + Allure screenshot-on-failure hook and environment.properties writer
pages/                    # Page Object Model — one class per page/component
  base_page.py
  login_page.py
  dashboard_page.py
  chat_page.py
  left_nav_page.py        # sidebar: client / project / deliverable creation
  deliverable_brief_page.py  # "New deliverable" build card: brief-first framing (dev) or the typed wizard (stage/prod)
  custom_workflow_page.py # "Select analysis units from catalog": pick agents, prompt, framing questions, generate
  deliverable_page.py     # reopened deliverable: per-section Content/Layout tabs, confidence, tag/title
tests/
  ui/                     # browser tests, driven through pages/
    conftest.py           # diagnostics fixture: collects console/network errors for failure attachments
    test_login.py
    chat/                 # one test file + matching cases/*.py data module per scenario
      test_baseline_landscape_quality.py
      test_french_language_quality.py
      test_multiturn_context.py
      test_out_of_scope_decline.py
      test_project_creation.py
      test_regulatory_workstream_drafting.py
      test_thin_brief_clarification.py
      test_workflow_routing_advice.py
      cases/                # test-case-data generators, one per test file above, plus
                             # chat_leak_signatures.py (shared leak-detection assertions)
                             # and competitive_landscape.py (shared client/competitor pairs)
    deliverables/
      conftest.py          # client_and_project fixture (sidebar: create client if missing, then project)
      test_deliverable_generation.py  # UI runner: parametrized over all 8 deliverable types
      test_custom_workflow_generation.py  # UI: custom workflow — ad-hoc agents + 3 saved structures (created if missing)
      fixtures/
        sample_input_document.pdf     # upload for types with a required "Document" field
        facts/                        # per-type fact checklists used by utils/grounding.py
        client_facts/                 # web-verified facts per brief client, used by utils/client_facts.py
  api/                    # HTTP tests — no browser
    test_health.py        # driven through utils/api_client.py
    deliverables/
      conftest.py          # api_session (HTTP login), cigno_api, api_project fixtures
      test_deliverable_generation_api.py  # API runner: same cases as the UI runner, no browser
      test_custom_workflow_api.py  # API: same, incl. the karapp framing chat (utils/custom_workflow_api.py)
utils/
  config.py                    # picks .env.{ENV} (default "dev"); loads .env.shared first, see below
  env_crypto.py                # generate-key / encrypt / decrypt CLI for .env.* files (Fernet/AES)
  api_client.py                # requests.Session wrapper; attaches request/response to Allure
  api_auth.py                  # api_login(): Auth0 login over plain HTTP -> authenticated APIRequestContext
  custom_workflow_api.py       # framed deliverables over HTTP: (catalog picks or a brief) -> karapp framing chat -> deliverable -> generate
  custom_workflow_cases.py     # ad-hoc agents/prompt + the 3 saved-structure cases (name, brief, ordered agents) shared by UI and API
  cigno_api.py                 # CignoApi: the app's own endpoints (clients, projects, deliverables, generation)
  slug.py
  deliverable_types.py         # canonical metadata for the 8 deliverable types
  deliverable_prompts.py       # real-world briefs (Notion dataset) + CLIENT_WEBSITES for missing clients
  deliverable_cases.py         # pytest params shared by the UI and API runners (one random brief per type)
  language_detection.py
  grounding.py                  # source-document vs. generated-deliverable coverage check
  client_facts.py               # client facts check: deliverable vs. web-verified client facts file
  report_doc.py                 # shared HTML-report helpers (image embedding, `claude -p` calls)
  qa_report.py / qa_report_head.html  # builds the Daily QA Report HTML (see Deliverable QA below)
  karapp.py                     # karapp (Cigno's workflow-execution backend) client — generation
                                 # duration + per-block cost, keyed by a deliverable's own runId
scripts/
  run_deliverable_generation_and_notify.sh / collect_deliverable_results_and_notify.sh
                            # gitignored, laptop-local launchd entry points (see Deliverable QA below)
  collect_deliverable_results_and_notify.py  # revisits generated deliverables, builds the QA report
  commit_qa_history.py     # promotes a reviewed qa-report-pending-history.json into qa-report-history.json
  collect_chat_results.py / run_chat_regression_and_notify.sh  # chat-regression job, merged into the same report
  send_slack_report.py
  cleanup_old_projects.py / cleanup_old_chats.py / cleanup_old_work_sessions.py  # delete old test data (--dry-run)
  control_panel.py / control_panel.html  # local web UI for queueing all of the above (see Control panel below)
logs/control-panel/        # control panel job logs + jobs.json history — gitignored
.env.shared                # values identical across every ENV (Slack/Karapp creds) — gitignored
.env.stage.enc              # encrypted secrets, committed — decrypted at runtime with ENV_SECRET_KEY
Cigno_Daily_QA_Report_Template.docx  # section/table shape utils/qa_report.py's HTML mirrors
```

## Deliverable generation & the Daily QA Report

Generating a deliverable takes 20-40+ minutes server-side, so it's split into two separate,
separately-scheduled jobs instead of one long-running test:

1. Start one deliverable per type and record each case (type, brief, deliverable URL, status) to
   `deliverable-manifest-<ENV>.json` (gitignored) — see the `manifest` fixture in the root
   `conftest.py`. Either runner does this, with the same cases (`utils/deliverable_cases.py`):
   - **UI runner** — `pytest tests/ui/deliverables/test_deliverable_generation.py` drives the build
     card in a browser and clicks Generate.
   - **API runner** — `pytest tests/api/deliverables/test_deliverable_generation_api.py` makes the
     app's own HTTP calls with no browser at all; see
     [Starting deliverables through the API](#starting-deliverables-through-the-api).

   The manifest is merged by deliverable type, so re-running a subset (e.g. retrying one flaky type)
   keeps every other type's entry from the earlier run.
2. `scripts/collect_deliverable_results_and_notify.py`, run later, reopens each deliverable,
   waits for it to finish, runs the Content/Layout/confidence/tag/grounding checks
   (`utils/qa_report.py`'s section shape) plus `utils/karapp.py`'s generation-duration/cost lookup,
   and builds `test-overview-<date>-<ENV>.html` (gitignored). When it starts it moves the manifest
   into `.deliverable-manifest-archive-<ENV>/<timestamp>.json` — an untouched copy whose cases are
   still `started`, so it can be collected again later (see `--manifest` below).

Pass `--dry-run` to build the HTML without touching `qa-report-history.json`'s day-over-day
trend/open-issues baseline — otherwise today's findings are staged to
`qa-report-pending-history.json` for review; run `scripts/commit_qa_history.py` once reviewed to
promote it into `qa-report-history.json`.

Pass `--manifest=<path>` to collect a specific manifest instead of the pending
`deliverable-manifest-<ENV>.json` — e.g. one of the collector's archived copies in
`.deliverable-manifest-archive-<ENV>/`, to collect that run again. A manifest named this way is
read in place, not moved into the archive. The report is still written to today's
`test-overview-<today>-<ENV>.html`, so collecting an old manifest replaces today's report (use
`--dry-run` to leave the QA history alone).

Open issues are tracked in the history by journey and check name (e.g. `Deliverable::Layout Tab`), not
by their wording, so an issue that's still open stays "still open" when its issue count or example
changes. Older history files with wording-based keys are read the same way.

Checks the tooling itself couldn't run — the `claude` CLI failing or timing out on a visual review, a
Content/Layout Match or a grounding check — aren't counted as product issues. They're listed in the
report's *1.4 Checks that could not run* and kept out of the journey status and the issue history.

Pass `--only-checks=key1,key2` to run only some checks: `content`, `layout`, `layout_geometry`,
`slide_rules`, `content_layout_match`, `placeholder`, `sources`, `section_coherence`, `deliverable_coherence`,
`client_facts`, `brief_fidelity`, `confidence`, `tag_title`, `subtitle`, `header`.
**Layout Geometry** is opt-in: it runs only when named here (or ticked in the control panel). It
measures each slide in the browser and flags text running past the slide edge (cut off), two visible
text boxes or tables whose text overlaps, and charts with axes and labels but nothing plotted.

**Section Coherence** and **Cross-Section Coherence** run by default since 2026-11-03 (they were
opt-in before; still AI judges not calibrated against hand-labelled runs). Section Coherence reviews each section's Content and Layout text for
pipeline internals leaking into client-facing text (raw JSON, markdown/code syntax, template
variables, agent names, the agent talking about itself), illogical statements, self-contradictions,
cut-off sentences and MECE breaks within the section (overlapping items in a list, framework or
table, or a breakdown the section promises but only partly delivers), titles that are topic labels
rather than a statement of the point, and figures shown as "n/a" or left blank. Cross-Section Coherence reads all sections together for contradictions
between sections, inconsistently named entities, MECE breaks (sections or breakdown items that
overlap, or a scope the deliverable promises that its sections don't fully cover), references to
analyses that aren't there, a conclusion that doesn't follow from the earlier sections, a recommendation
that isn't stated up front, a plan that doesn't implement the recommended option (or changes its
parameters), and plans or "latest" periods already in the past. Every finding must
quote the offending text verbatim; findings whose quotes can't be found in the text are dropped.
Both count toward the workflow table's *Content quality*.

**Client Facts** runs by default. Each brief's client (UBS, Pictet, Euronext, …) has a facts file in
`tests/ui/deliverables/fixtures/client_facts/`: 12–20 current facts (ownership, leadership, structure,
latest reported figures, recent corporate events), each researched with web search from an official
source and stored with its URL and as-of period. The check reads all sections together and flags a
statement about the client that contradicts a listed fact, or an older value presented as the latest
one; statements the file doesn't cover aren't judged. A facts file older than 30 days is re-researched
before the review (a few minutes per client); `scripts/refresh_client_facts.py` does the same on demand
(`--all`, or name clients). Custom-workflow cases have no brief client and are skipped.

**Brief Fidelity** reads the whole deliverable against the brief it was generated from (plus the dataset
brief's scope fields) and flags anything the brief states that the deliverable alters or contradicts, and
load-bearing parts of the brief it never addresses.

**Sources** flags a section that states figures but cites nothing (no citation and an empty sources box), a
source listed twice or with no name, an empty sources box on a section that does cite sources, and — for
document-based types — an uploaded document that no section lists. Once per deliverable it also clicks the
first source and flags a link that answers 404, 410 or 5xx (bot walls like 403 aren't judged).

**Slide Rules** are DOM checks on the rendered slides: the slide title makes the same point as the section
title (most of its words come from the section title and subtitle, and it has no figure the section
doesn't — the HPO template shortens titles, so an exact match isn't required), page numbers count up by
one within a section, and slide titles and sources lines aren't shrunk below the deliverable's usual size
for them. Placeholder Text also catches designer
placeholders (`Column 1`, `[Series 2]`, `[Player]`), placeholder chart labels and figures left as "not
supplied in brief", "TBD" or "[insert …]"; Tag/Title flags titles of 40 words or more, and Subtitle flags a
subtitle that repeats the title.

Pass `--strict-content-layout` to make the Content/Layout Match check stricter. By default it only
flags a layout that's about a different topic than its Content tab. With the flag it also flags
contradicted facts or figures, claims with no basis in the content, and a changed main point or
conclusion, quoting the conflicting wording.

Pass `--skip-jira` to skip the Jira query; the report's Jira bugs section then says it wasn't fetched.
Pass `--ad-hoc` for a one-off report on hand-picked deliverables (the control panel's deliverable URLs):
it is saved as `test-overview-<date>-<env>-adhoc-<time>.html`, isn't compared against or staged into the QA
history, and leaves out pending chat results.
Pass `--appendix-only` to write just the screenshot-evidence appendix (saved with an `-appendix` suffix, so it never
replaces the day's full report). The checks run as usual, but like `--dry-run` it never stages history or
consumes the pending chat results.

`ENV=dev`/`ENV=stage`/`ENV=prod` LaunchAgent entry points for both jobs live in `scripts/` but are
gitignored (hardcoded to one laptop's paths); run them directly with `ENV=<env> uv run ...` instead.

### Two build flows: brief-first (dev) and typed (stage / prod)

Since 2026-11 dev has no "Standard project" type picker. A new deliverable opens on a brief box: the
runners write the case's brief — the type's scope fields appended as `Label: value` lines
(`compose_brief` in `utils/deliverable_cases.py`) — attach the type's document if it needs one, and
click **Suggest structure**. Cigno then frames the brief in the work-session chat (the same karapp
`/map-brief` framing as the custom-workflow flow): a round of scope questions, a pause while it picks the
sections, then a main idea + storyline round. The runners take each question's `(suggested)` option, or
the first ("Keep this …") where none is marked, wait for "Cigno mapped your brief: N sections" and click
**Generate document**. The deliverable is a `custom_project` named "Custom Project deliverable" whatever
the type; the manifest still records it under the case's type label, so the report is unchanged.

- **UI runner** picks the flow from the page (`DeliverableBriefPage.has_type_picker`).
- **API runner** goes by `DELIVERABLE_FLOW` (`brief` by default on dev, `typed` elsewhere; set it in the
  shell to override) and runs the brief-first flow through `CustomWorkflowApi.create_and_generate_from_brief`.
  That is the framing chat started inside the case's project with a "client and project" context
  attachment, any document sent inline (base64) as a chat attachment, the chat's own karapp `profile` /
  `clientId` echoed back, and the org's default deck template filled into every section.
- **Output document** — each case generates a presentation (PPTX) unless `OUTPUT_FORMATS` names its type
  with `"word"`, e.g. `OUTPUT_FORMATS='{"ai_strategy": "word"}'` (the control panel sets it from the per-type
  Output picker). Then the UI runner picks a Word template under "Word documents" in the framing's Output
  template picker, and the API runner sends that template as `word_template_id` and on every section, as the
  UI does (`CignoApi.word_template_id`: the org's uploaded default, else the system "Cigno default"). Brief-first
  only: a Word case is skipped on the typed flow. The manifest records each case's `output_format`.
- Generation time in the report is now read from the karapp execution by run id, since every brief-first
  run goes through the one custom-project workflow rather than a per-type one.

### Starting deliverables through the API

`tests/api/deliverables/test_deliverable_generation_api.py` covers the same cases as the UI runner
with no browser anywhere: it logs in over HTTP and then makes the same calls the web app makes
(recorded from the build wizard's network traffic). Each case takes well under a minute instead of
several, and the results collector (step 2) is unchanged.

```bash
ENV=dev uv run pytest tests/api/deliverables -v                       # all 8 types
ENV=dev uv run pytest "tests/api/deliverables/test_deliverable_generation_api.py::test_generate_deliverable_via_api[vendor-selection]"
```

Test ids have no `chromium-` prefix (pytest-playwright only adds one to tests that use a browser),
unlike the UI runner's `test_generate_deliverable[chromium-vendor-selection]`. Like every
deliverable run, this starts real, billable generations.

What one case does in the typed flow (stage / prod):

| Step | Call(s) | Where |
| --- | --- | --- |
| Log in | `GET /api/auth/login` → Auth0 `/u/login` form → `POST /u/login` (`state`, `username`, `password`) → app `/api/auth/callback` sets the `__session` cookie | `utils/api_auth.py` |
| Client, only if the brief's client is missing | `POST /api/clients` + `POST /api/menu` (sidebar entry) + `PATCH /api/clients/<id>` (website from `CLIENT_WEBSITES`) | `CignoApi.create_client` |
| Project | `POST /api/projects` — a new `<Client> QA Automation Project <timestamp>` per case | `CignoApi.create_project` |
| Work session | `POST /api/chat/custom/new` + `POST /api/private-work-sessions` — the side chat the UI attaches to every deliverable | `CignoApi.start_work_session` |
| Document, Data Maturity Assessment and Regulatory Change Management only | `POST /api/documents/presign` + `PUT` to the presigned S3 URL, referenced as `s3doc:<uploadId>` | `CignoApi.upload_document` |
| Draft deliverable | `POST /api/deliverables` with the brief, scope fields, document, the org's default deck template and **`project`** | `CignoApi.create_and_generate_deliverable` |
| Start generation | `POST /api/ai/generate-research-v3` → karapp `runId` | 〃 |
| Link deliverable ↔ run | `POST /api/research` (`status: in_progress`, `runId`, `sseEndpoint`) | `CignoApi.create_research_pointer` |

Details that aren't obvious from the code alone:

- **`qa=true`** is added to every call to the app (`QA_PARAMS` in `utils/cigno_api.py`), including
  the login's `/api/auth/login`. The only exception is the presigned S3 upload URL, where an extra
  query parameter breaks the signature.
- **Generation input** mirrors what the deliverable page builds: the form values plus the type's
  `frameworks` — the layout-tagged agent blocks of its karapp workflow, looked up from the brief form
  schema (`/api/brief-form-schema`) and the workflow (`/api/workflows/<id>`). Empty values are dropped.
- **The research record is required.** The deliverable page normally writes it right after starting
  the run. Without it the deliverable opens empty even after karapp finishes; with it, the first
  visit (normally the results collector's) loads the finished sections from the run and saves them.
- **`project` must be sent explicitly.** The build wizard's own request omits it (see
  [Known issues](#known-issues)), which leaves the deliverable as an orphan under Private work.
- **Deck template**: the org's current default, from `GET /api/organization/document-template/layout`.
  Changing the default in the app's settings changes it for both runners.
- **Timeouts, no retries**: the HTTP session waits up to 90 s per request (dev is occasionally slow
  to answer a write). Failed calls aren't retried, since repeating a POST could create duplicates.
- A failed case is still recorded in the manifest (`status: failed`, with the error) and the run
  continues with the next type.

`CignoApi` and `api_login` also work outside pytest:

```python
from playwright.sync_api import sync_playwright
from utils import config
from utils.api_auth import api_login
from utils.cigno_api import CignoApi

with sync_playwright() as p:
    api = CignoApi(api_login(p, config.BASE_URL, config.TEST_USER_EMAIL, config.TEST_USER_PASSWORD))
    project_id = api.create_project(api.client_id("BCGE"), "BCGE scratch project")
```

The UI runner and the browser-based helpers are unchanged: `LoginPage`, `LeftNavPage.add_client` /
`add_project` and the build-wizard page objects still drive the real UI. The results collector and
the `cleanup_old_*.py` scripts still log in through a browser — the collector has to, since it
inspects the rendered deliverables.

### Control panel

A local web page for running all of the above without the command line: queue runs, follow their
logs live, and open the reports.

```bash
uv run python scripts/control_panel.py                 # http://127.0.0.1:8765
uv run python scripts/control_panel.py --port 9000
```

**Environment** — the dev / stage / prod switch at the top picks the `ENV` every new job runs
against (an environment without a `.env.<ENV>` file, or an `.enc` file and `ENV_SECRET_KEY`, is
greyed out). Anything queued against prod asks for confirmation first.

**New run** tabs:

| Tab | What it queues |
| --- | --- |
| Full run | Start the deliverables → optionally run the chat tests while they generate → optionally wait (default 30 min after the deliverables started; *Skip wait* continues early) and build the report. Untick *Build the report after the deliverables finish* to stop after starting them and collect later from the Report tab. The report step always uses the pending manifest the run just wrote. |
| Deliverables | Start deliverables only. Runner **API** (default, no browser) or **UI** (build wizard, optionally *Show the browser*), and any subset of the 8 types. |
| Chat | Run any subset of the chat tests, then `collect_chat_results.py`, so the next report includes them. |
| Report | Run the collector on a chosen **manifest** — the pending one, or any archived one for the environment (the note under the picker lists what it will collect). Options: dry run, strict Content/Layout match, and which checks to run (Layout Geometry is opt-in, unticked by default). |
| Cleanup | `cleanup_old_projects/chats/work_sessions.py` for items older than N days — **0 means everything created up to now, today's included**. These scripts clean the whole test account, not only QA Automation items, and deleting a project deletes its deliverables. Dry run by default; a real delete asks for confirmation. Also *Commit reviewed QA history* (`commit_qa_history.py`). |

**Jobs and log** — jobs run strictly one at a time, in the order queued: every pytest run wipes
`allure-results/` (which the chat collector reads), and the collector consumes the manifest the
generation run writes. Each job shows its steps with status and timing, and the live log of the
selected job. *Cancel* removes a queued job or stops the running one (its process group gets
SIGTERM, then SIGKILL after 10 s). A step that has to succeed for the next one (e.g. collecting chat
results) stops the job when it fails; test steps don't, so failing test cases still get collected.

**Reports and manifest** — every `test-overview-*.html` (opens in a new tab), the Allure report if
one exists, and the deliverables in the manifest selected on the Report tab (or the latest one),
with links to each deliverable.

**Restarting after code changes** — Python loads `control_panel.py` (and
`utils/deliverable_types.py`) once at startup, so editing them does nothing until the panel restarts;
the page itself is re-read on every load. When either file changes, a banner offers *Restart panel*,
which re-execs the panel in place (same port and arguments) and reloads the page. It's only possible
while no job is running or queued. If only `control_panel.html` changed, the banner offers *Reload
page* instead.

Good to know:

- It only listens on `127.0.0.1`, rejects requests whose `Host` isn't localhost, and only accepts
  writes carrying its own header — so other sites can't drive it. Jobs are a fixed menu of the
  repo's own commands; nothing sent from the page is run as a command.
- Logs go to `logs/control-panel/<job id>.log`, the job list to `logs/control-panel/jobs.json`
  (last 100). Jobs that were queued or running when the panel stopped show as *interrupted*.
- Stopping the panel (Ctrl+C) stops the running job too.
- The laptop-local launchd jobs run independently of the panel — a scheduled run overlapping a panel
  job would clash over `allure-results/` and the manifest.

### Known issues

- **Build-wizard deliverables aren't attached to their project.** Starting a deliverable with
  *Add deliverable to &lt;project&gt;* creates it without a `project` field (the wizard loses the project
  id before `POST /api/deliverables`), so it lands under Private work as an orphan. The UI runner
  reproduces this on every run; the API runner sends `project` itself.

## Setup

Requires [uv](https://docs.astral.sh/uv/). This is a private repo — get `ENV_SECRET_KEY` from a
teammate and see [Encrypted secrets](#encrypted-secrets) below to decrypt `.env.dev.enc` (also works
for `.env.stage.enc` / `.env.prod.enc`).

```bash
uv sync
uv run playwright install chromium firefox webkit
export ENV_SECRET_KEY=<key provided to you>   # decrypts .env.{dev,stage,prod}.enc automatically at test-run time
```

Values identical across every environment (Slack webhook/token, `KARAPP_API_KEY`) live in
`.env.shared` instead of being repeated in every `.env.<ENV>` file — also gitignored; `config.py`
loads it first, so any `.env.<ENV>` file can still override a given key by redefining it.

**Keep `ENV_SECRET_KEY` set permanently** so you don't re-export it in every shell. On macOS/zsh add
`export ENV_SECRET_KEY="<key>"` to `~/.zshenv` (read by every zsh, including scripts and cron) or
`~/.zshrc` (interactive shells only), then `source` it. Use `chmod 600` on the file and never commit
it. Daemons started by launchd don't read shell files, so a scheduled job needs the key in its
plist's `EnvironmentVariables`. Without the key, `config.py` warns and the env values stay empty.

**Claude CLI (needed for the report's AI checks).** The daily report's visual, content-vs-layout and
coherence reviews run `claude -p ... --model sonnet` (`utils/report_doc.py`), using the CLI's own
login — there is no API key in the env files.

1. Install Claude Code so `claude` is on `PATH` (fallback: `/opt/homebrew/bin/claude`).
2. Run `claude` once interactively and sign in; the account needs access to the Sonnet model.
3. Check it: `claude -p "say ok" --model sonnet` should answer quickly.
4. Scheduled runs (launchd/cron) must run as that logged-in user and be able to find `claude`.

If the CLI is missing or logged out, those checks are skipped or show as "unavailable"/infra errors
in the report, and the log says why. The calls are read-only (`Bash`, `Edit`, `Write` and other
tools are disallowed), so no extra permissions are needed.

The collector prints timestamped progress to its log (a line per deliverable visit, per finished
review `[done/total]`, and a heartbeat every 60 seconds while it waits).

## Environments

Which environment a run targets is picked with the `ENV` variable, which selects `.env.{ENV}`.
Defaults to `dev` if unset.

```bash
uv run pytest                    # ENV=dev (default) → loads .env.dev
ENV=stage uv run pytest          # loads/decrypts .env.stage
ENV=prod uv run pytest           # loads .env.prod
```

To add another environment (e.g. `qa`), create `.env.qa` (or encrypt one with `env_crypto.py` and
commit `.env.qa.enc`), then run with `ENV=qa uv run pytest`. No code changes needed in `config.py`.

To view Allure reports locally, install the Allure commandline (e.g. `brew install allure`).

## Encrypted secrets

Plaintext `.env.*` files never leave your machine (gitignored). To share credentials through git
without exposing them, encrypt with a single symmetric key kept out of source control —
`ENV_SECRET_KEY` as a local env var, or a GitHub Actions secret in CI.

```bash
# one-time: generate a key and store it somewhere durable (password manager, CI secret)
uv run python -m utils.env_crypto generate-key

export ENV_SECRET_KEY=<the generated key>

# encrypt a plaintext file → commit the .enc, keep the plaintext gitignored
uv run python -m utils.env_crypto encrypt .env.stage      # writes .env.stage.enc

# decrypt back to plaintext, e.g. on a new machine
uv run python -m utils.env_crypto decrypt .env.stage.enc  # writes .env.stage
```

`config.py` also decrypts automatically at test-run time: if `.env.{ENV}` is absent but
`.env.{ENV}.enc` exists and `ENV_SECRET_KEY` is set, it's decrypted straight into the process
environment — no plaintext ever touches disk. This is what CI relies on:

```yaml
# .github/workflows/tests.yml
- run: uv sync
- run: uv run playwright install --with-deps chromium
- run: uv run pytest -m smoke
  env:
    ENV_SECRET_KEY: ${{ secrets.ENV_SECRET_KEY }}
```

As long as `.env.stage.enc` is committed and `ENV_SECRET_KEY` is set as a repo secret, no extra
decrypt step is needed in the workflow — `config.py` handles it on import.

## Running tests

```bash
uv run pytest                          # headless, chromium by default
uv run pytest --headed                  # browser visible, e.g. for local debugging
uv run pytest --browser firefox        # or webkit
uv run pytest -m smoke                 # only smoke-marked tests
uv run pytest tests/ui                 # only browser tests
uv run pytest tests/api                # only API tests — includes tests/api/deliverables, which
                                       # starts real deliverable generations (use -m smoke to skip)
uv run pytest --screenshot=only-on-failure --video=retain-on-failure
```

Tests that need a logged-in session (via the `credentials` or `logged_in_page` fixtures) are
skipped automatically if the active `.env.{ENV}` has no credentials set — CI/local runs without
secrets won't fail.

## Allure reporting

`--alluredir=allure-results --clean-alluredir` is baked into `addopts`, so every run — CLI,
PyCharm's run button, CI — writes fresh results to `allure-results/` with no extra flags needed.
A `pytest_sessionfinish` hook then regenerates `allure-report/index.html` (single-file mode)
automatically at the end of every run, so it's always up to date without a separate step.
Requires the Allure commandline (`brew install allure`) — if it's missing, a warning is printed
and the run otherwise proceeds normally.

```bash
uv run pytest                           # writes allure-results/ + allure-report/index.html
allure serve allure-results             # opens the interactive multi-file report in a browser
```

UI test failures automatically attach a screenshot, page source, console errors, and
network errors (with request/response bodies, credentials redacted); API calls made through
`api_client` attach their request/response as a step. `allure-results/` and `allure-report/`
are gitignored.

### Sharing a report (Slack / email)

`allure-report/index.html` (regenerated after every run, see above) is a single self-contained
file — everything (screenshots, page source, network dumps) is inlined, so it opens standalone in
any browser with no server needed. Attach it directly, or zip it first since some Slack/email
setups flag raw `.html` attachments.

(`allure serve`'s multi-file report is only for local interactive viewing — its `index.html`
doesn't render correctly if opened directly from disk, since the browser blocks it from loading
its own JSON data files over `file://`.)

## API layer

Two clients, for different jobs:

- `utils/api_client.py` wraps an unauthenticated `requests.Session` scoped to `BASE_URL`, exposing
  `get`/`post`/`put`/`patch`/`delete`, with each call attached to Allure. Use the `api_client`
  fixture for checks that don't need a login (e.g. `test_health.py`).
- `utils/cigno_api.py` (`CignoApi`) wraps a logged-in Playwright `APIRequestContext` and knows the
  app's endpoints — clients, projects, work sessions, documents, deliverables, generation. Get one
  from the `cigno_api` fixture (`tests/api/deliverables/conftest.py`), or build it from
  `utils.api_auth.api_login()` (no browser) or a logged-in browser context's `context.request`. It
  sends `qa=true` on every call and raises `CignoApiError` with the response body on any non-2xx.
  Use it to set up state faster than driving the browser (e.g. seeding a client and project before a
  UI test).

## PyCharm setup

1. Open this folder as a PyCharm project.
2. Settings → Project → Python Interpreter → Add Interpreter → point at
   `.venv/bin/python` (created by `uv sync`).
3. Mark the project root as **Sources Root** (right-click → Mark Directory as) so
   `from pages... import ...` resolves for autocomplete — pytest itself already
   resolves this via `pythonpath = ["."]` in `pyproject.toml`.
4. Right-click `tests/` → Run 'pytest in tests' to confirm the setup.

## Adding coverage

1. Map a new page/component → add a class under `pages/` (locators in `__init__`, actions as methods,
   wrap actions in `allure.step(...)` for readable reports).
2. Add fixtures to `conftest.py` (or a nested `tests/<area>/conftest.py`) for setup specific to that area.
3. Write UI tests under `tests/ui/`, API tests under `tests/api/`, tagging with `@pytest.mark.smoke` or
   `@pytest.mark.regression`, and annotating with `@allure.feature` / `@allure.story` / `@allure.severity`.

Prefer `get_by_role` / `get_by_label` locators (as in `pages/login_page.py`) over CSS/XPath —
they're resilient to markup changes and mirror how the app is actually used.
