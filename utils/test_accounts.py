"""Throwaway workspaces and users for UI tests, and deleting everything a test or run created.

A workspace is a consulting firm made through the admin dashboard (utils/admin_api.py), mapped to the
config.QA_AUTH0_ORGANIZATION Auth0 organization. Its Owner is imported there; every other user is added by that Owner
through the app's own POST /api/users (organization role and client / project roles in one call). Either way the user
gets an Auth0 organization invitation, and the dashboard hands out its sign-up link, so accounts are activated by
following that link — setting the password there also confirms the email; no inbox is read.

Emails are config.QA_ACCOUNT_EMAIL plus-addressed with the run id (local+qa<run>-<label>@domain), firms are named
"QA-AUTO <run>-<n>". Everything created is recorded in .test-data/<run>.json before the next step, so a run that dies
half-way can be cleaned up afterwards with scripts/cleanup_test_accounts.py.

Verified live on dev 2026-11-16: Owner and a project Contributor created, signed up, logged in to the app with the
expected role, then project, client and firm deleted — the firm deletion took both users with it, in Auth0 too.
"""

import json
import re
import secrets
import string
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import allure
from playwright.sync_api import Browser, Playwright

from utils import config
from utils.admin_api import OWNER, AdminApi, AdminApiError
from utils.api_auth import api_login
from utils.cigno_api import CignoApi, CignoApiError

FIRM_PREFIX = "QA-AUTO"
FIRM_DESCRIPTION = "Created by the QA automation run {run_id}; deleted when the run ends."

# role name -> how the app's Add member form expresses it
ORG_ROLES = {"admin": "client_org_admin", "member": None}
CLIENT_ROLES = {"client_owner"}
PROJECT_ROLES = {"project_owner", "contributor"}  # "contributor" shows as "Deliverable Contributor"

INVITATION_STEP_TIMEOUT_MS = 15_000


def new_run_id() -> str:
    return f"{datetime.now(UTC):%y%m%d%H%M%S}{secrets.token_hex(2)}"


def qa_email(tag: str) -> str:
    if "@" not in config.QA_ACCOUNT_EMAIL:
        raise AssertionError("QA_ACCOUNT_EMAIL is not set (.env.shared)")
    local, domain = config.QA_ACCOUNT_EMAIL.split("@", 1)
    return f"{local.split('+', 1)[0]}+{tag}@{domain}"


def new_password() -> str:
    # Auth0's policy wants lower, upper, digit and special characters
    body = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(18))
    return f"Qa!{body}7x"


@dataclass
class Account:
    email: str
    password: str = field(repr=False)
    user_id: str
    role: str
    firm_id: str

    def api(self, playwright: Playwright) -> CignoApi:
        return CignoApi(api_login(playwright, config.BASE_URL, self.email, self.password))


@dataclass
class Workspace:
    firm_id: str
    name: str
    owner: Account
    owner_api: CignoApi = field(repr=False)


class TestDataRegistry:
    """What a run created, in creation order, persisted after every change. Entries carry the scope that owns them
    (the run, or a test's node id), so a test's data can be deleted when it ends and the rest when the run does."""

    __test__ = False  # not a pytest test class

    def __init__(self, run_id: str, directory: Path = config.TEST_DATA_DIR):
        self.run_id = run_id
        self.path = directory / f"{run_id}.json"
        self.entries: list[dict] = json.loads(self.path.read_text())["entries"] if self.path.is_file() else []

    def _save(self) -> None:
        if not self.entries:
            self.path.unlink(missing_ok=True)
            return
        self.path.parent.mkdir(exist_ok=True)
        self.path.write_text(json.dumps({"run_id": self.run_id, "env": config.ENV, "entries": self.entries}, indent=2))

    def add(self, kind: str, entry_id: str, scope: str, label: str = "", **extra) -> None:
        self.entries.append({"kind": kind, "id": entry_id, "scope": scope, "label": label, **extra})
        self._save()

    def remove(self, entry: dict) -> None:
        self.entries.remove(entry)
        self._save()

    def scoped(self, scope: str | None) -> list[dict]:
        return [e for e in self.entries if scope is None or e["scope"] == scope]


class TestAccounts:
    """Creates workspaces, users, clients and projects, records each in the registry, and deletes them again."""

    __test__ = False

    def __init__(self, playwright: Playwright, browser: Browser, admin: AdminApi, registry: TestDataRegistry):
        self.playwright = playwright
        self.browser = browser
        self.admin = admin
        self.registry = registry
        self.run_id = registry.run_id
        self._owner_apis: dict[str, CignoApi] = {}  # firm id -> its Owner's session, for app-side deletes
        self._counter = 0

    def _next(self) -> int:
        self._counter += 1
        return self._counter

    # ---- creation -------------------------------------------------------------------------------------------------

    @allure.step("Create a test workspace")
    def create_workspace(self, scope: str) -> Workspace:
        n = self._next()
        name = f"{FIRM_PREFIX} {self.run_id}-{n}"
        firm_id = self.admin.create_firm(name, FIRM_DESCRIPTION.format(run_id=self.run_id))
        self.registry.add("firm", firm_id, scope, name)

        email, password = qa_email(f"qa{self.run_id}-owner{n}"), new_password()
        user_id, row_id = self.admin.import_user(email, "QA", f"Owner {self.run_id}-{n}", OWNER, firm_id)
        self.registry.add("import_row", row_id, scope, email)
        # no "user" entry for the Owner: the dashboard refuses to delete a firm's Owner on its own ("transfer
        # ownership first"), and deleting the firm deletes the Owner with it
        self._accept_invitation(self.admin.invitation_link(user_id, email), password)

        owner = Account(email, password, user_id, "owner", firm_id)
        owner_api = owner.api(self.playwright)
        self._owner_apis[firm_id] = owner_api
        return Workspace(firm_id, name, owner, owner_api)

    @allure.step("Add a {role} to the test workspace")
    def add_user(
        self,
        workspace: Workspace,
        role: str,
        scope: str,
        *,
        client_id: str | None = None,
        project_id: str | None = None,
    ) -> Account:
        """role: "admin", "member", "client_owner" (needs client_id), or "project_owner" / "contributor" (need
        project_id). Any other role name is passed to the app as a project role if project_id is given, else as a
        client role."""
        body: dict = {"clientRoleAssignments": [], "projectRoleAssignments": [], "clientIds": [], "projectIds": []}
        if role in ORG_ROLES:
            if ORG_ROLES[role]:
                body["organizationRole"] = ORG_ROLES[role]
        elif project_id and (role in PROJECT_ROLES or role not in CLIENT_ROLES):
            body["projectRoleAssignments"] = [{"projectId": project_id, "role": role}]
            body["projectIds"] = [project_id]
            if client_id:
                body["clientIds"] = [client_id]
        elif client_id:
            body["clientRoleAssignments"] = [{"clientId": client_id, "role": role}]
            body["clientIds"] = [client_id]
        else:
            raise ValueError(f"Role {role!r} needs a project_id or client_id")

        n = self._next()
        email, password = qa_email(f"qa{self.run_id}-{re.sub(r'[^a-z0-9]', '', role.lower())}{n}"), new_password()
        created = workspace.owner_api.post(
            "/api/users",
            {
                "email": email,
                "sendInvite": True,
                "profile": {
                    "firstName": "QA",
                    "lastName": f"{role} {self.run_id}-{n}",
                    "jobTitle": "",
                    "phone": "",
                    "location": "",
                },
                **body,
            },
        )
        user_id = created["id"]
        self.registry.add("user", user_id, scope, email, firm_id=workspace.firm_id)
        self._accept_invitation(self.admin.invitation_link(user_id, email), password)
        return Account(email, password, user_id, role, workspace.firm_id)

    def create_client(self, workspace: Workspace, scope: str, name: str | None = None) -> str:
        name = name or f"QA-{self.run_id}-{self._next()} Client"
        client_id = workspace.owner_api.create_client(name)
        self.registry.add("client", client_id, scope, name, firm_id=workspace.firm_id)
        return client_id

    def create_project(self, workspace: Workspace, client_id: str, scope: str, name: str | None = None) -> str:
        name = name or f"QA-{self.run_id}-{self._next()} Project"
        project_id = workspace.owner_api.create_project(client_id, name)
        self.registry.add("project", project_id, scope, name, firm_id=workspace.firm_id)
        return project_id

    def attach_workspace(self, owner_api: CignoApi) -> Workspace:
        """An existing workspace (e.g. the .env account's, which has generated deliverables) — nothing is created or
        deleted with it, but users, clients, projects and shares added to it are, through this session."""
        me = owner_api.get("/api/auth/me")
        firm_id = me["clientOrganizationId"]
        self._owner_apis[firm_id] = owner_api
        owner = Account(me.get("email", ""), "", me["_id"], me.get("role", ""), firm_id)
        return Workspace(firm_id, (me.get("auth0Organization") or {}).get("name", ""), owner, owner_api)

    # ---- deliverable sharing (the Share dialog's calls, verified live 2026-11-16) ---------------------------------
    # Guests and viewers come from sharing a deliverable. Firm members can be invited with a role ("viewer",
    # "editor", "contributor") or given a view-only share; anyone outside the firm only ever gets a public view link
    # (no account) — the dialog shows "Not in your firm — they'll get a public link".

    def invite_to_deliverable(
        self, workspace: Workspace, deliverable_id: str, account: Account, role: str, scope: str
    ) -> None:
        workspace.owner_api.post(
            f"/api/deliverables/{deliverable_id}/invites", {"userIds": [account.user_id], "role": role}
        )
        self.registry.add(
            "deliverable_invite",
            account.user_id,
            scope,
            f"{account.email} on {deliverable_id}",
            firm_id=workspace.firm_id,
            deliverable_id=deliverable_id,
        )

    def share_deliverable(
        self, workspace: Workspace, deliverable_id: str, account: Account, scope: str, version_major: int | None = None
    ) -> None:
        workspace.owner_api.post(
            f"/api/deliverables/{deliverable_id}/shares", {"userIds": [account.user_id], "versionMajor": version_major}
        )
        self.registry.add(
            "deliverable_share",
            account.user_id,
            scope,
            f"{account.email} on {deliverable_id}",
            firm_id=workspace.firm_id,
            deliverable_id=deliverable_id,
        )

    def share_externally(self, workspace: Workspace, deliverable_id: str, scope: str, label: str = "external") -> str:
        """Emails a public view link to a QA address and returns the link (open it directly — no inbox needed)."""
        email = qa_email(f"qa{self.run_id}-{label}{self._next()}")
        url = workspace.owner_api.post(f"/api/deliverables/{deliverable_id}/share-emails", {"emails": [email]})["url"]
        self._record_share_link(workspace, deliverable_id, url, scope)
        return url

    def public_link(self, workspace: Workspace, deliverable_id: str, scope: str) -> str:
        created = workspace.owner_api.post(f"/api/deliverables/{deliverable_id}/share-links", {})
        url = created.get("url") or (created.get("link") or {}).get("url")
        self._record_share_link(workspace, deliverable_id, url, scope)
        return url

    def _record_share_link(self, workspace: Workspace, deliverable_id: str, url: str, scope: str) -> None:
        # links look like {id, url, createdAt, expiresAt, status, sentTo}
        links = workspace.owner_api.get(f"/api/deliverables/{deliverable_id}/share-links").get("links") or []
        link = next((link for link in links if link.get("url") == url), None)
        if link is None:
            raise AssertionError(f"Public link {url} not listed for deliverable {deliverable_id}: {links}")
        self.registry.add(
            "share_link",
            link["id"],
            scope,
            url,
            firm_id=workspace.firm_id,
            deliverable_id=deliverable_id,
        )

    def _accept_invitation(self, url: str, password: str) -> None:
        """The Auth0 invitation sign-up: the email (pre-filled, read-only) -> Continue -> password -> Continue. It
        ends on the app's dashboard; the account is then a normal email + password login."""
        with allure.step("Accept the invitation (set the password)"):
            context = self.browser.new_context()
            try:
                page = context.new_page()
                page.goto(url)
                for _ in range(4):
                    page.wait_for_load_state()
                    if "auth0.com" not in page.url:
                        return
                    passwords = page.locator("input[type=password]")
                    for i in range(passwords.count()):
                        passwords.nth(i).fill(password)
                    before = page.url
                    # force: a decorative overlay on Auth0's page intercepts a normal click
                    page.get_by_role("button", name=re.compile(r"^(Continue|Sign up|Accept)", re.I)).first.click(
                        force=True
                    )
                    page.wait_for_url(lambda u, before=before: u != before, timeout=INVITATION_STEP_TIMEOUT_MS)
                raise AssertionError(f"Invitation sign-up did not finish (stuck on {page.url})")
            finally:
                context.close()

    # ---- deletion -------------------------------------------------------------------------------------------------

    def cleanup(self, scope: str | None = None) -> list[str]:
        """Deletes the scope's entries (all, for None), newest first. Returns what could not be deleted."""
        failures = []
        for entry in reversed(self.registry.scoped(scope)):
            try:
                with allure.step(f"Delete test {entry['kind']} {entry['label'] or entry['id']}"):
                    delete_entry(self.admin, entry, self._owner_apis.get(entry.get("firm_id", "")))
                self.registry.remove(entry)
            except Exception as e:
                failures.append(f"{entry['kind']} {entry['label'] or entry['id']}: {str(e).splitlines()[0][:200]}")
        return failures


def delete_entry(admin: AdminApi, entry: dict, owner_api: CignoApi | None) -> None:
    """Deletes one recorded item; already gone counts as done. Clients and projects need the firm Owner's session —
    without one (a crashed run) they're left to the firm deletion."""
    kind, entry_id = entry["kind"], entry["id"]
    try:
        if kind == "firm":
            admin.delete_firm(entry_id)
        elif kind == "user":
            admin.delete_user(entry_id)
        elif kind == "import_row":
            admin.delete_import_row(entry_id)
        elif kind in ("deliverable_invite", "deliverable_share", "share_link"):
            # Deleting a user does NOT remove their share records (seen 2026-11-16), so these must go before the user —
            # registry order guarantees that. A crashed run's public link still expires after 7 days on its own.
            if owner_api is not None:
                base = f"/api/deliverables/{entry['deliverable_id']}"
                if kind == "share_link":
                    owner_api.delete(f"{base}/share-links/{entry_id}")
                else:
                    # an invite with role "viewer" is stored as a view-only share, so an invite is undone in both
                    paths = ("invites", "shares") if kind == "deliverable_invite" else ("shares",)
                    for path in paths:
                        owner_api.delete(f"{base}/{path}", body={"userId": entry_id})
        elif kind in ("client", "project"):
            if owner_api is not None:
                owner_api.delete(f"/api/{kind}s", id=entry_id)
        else:
            raise ValueError(f"Unknown test data kind {kind!r}")
    except (AdminApiError, CignoApiError) as e:
        if e.status != 404:
            raise


def sweep_firms(admin: AdminApi, older_than_hours: float = 0) -> list[str]:
    """Deletes QA-AUTO firms left by runs whose registry is gone. Only firms with the QA-AUTO name prefix AND the
    automation description are touched."""
    deleted = []
    marker = FIRM_DESCRIPTION.split("{")[0]
    for firm in admin.firms():
        if not (
            firm.get("name", "").startswith(f"{FIRM_PREFIX} ") and (firm.get("description") or "").startswith(marker)
        ):
            continue
        if older_than_hours:
            created = None
            with suppress(ValueError, TypeError):
                created = datetime.fromisoformat(str(firm.get("createdAt")).replace("Z", "+00:00"))
            # unknown age counts as too young: a sweep never removes a firm it can't date
            if created is None or (datetime.now(UTC) - created).total_seconds() < older_than_hours * 3600:
                continue
        admin.delete_firm(firm["id"])
        deleted.append(firm["name"])
    return deleted
