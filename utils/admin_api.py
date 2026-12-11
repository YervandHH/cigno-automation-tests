"""The admin dashboard's API (Super Admin) — what test setup needs from it: consulting firms (= workspaces), getting a
user onto a firm, the sign-up link for an invited user, and deleting users and firms.

Calls verified live 2026-11-16 by watching the dashboard UI:
  POST   /api/client-organizations              create a firm (mapped to an existing Auth0 organization)
  DELETE /api/client-organizations/<id>         delete a firm — also deletes its users, in the app and in Auth0
  POST   /api/users/import {rows}               stage users; the row's role / firm / name are only taken by
  PATCH  /api/users/import/<rowId>              ... a PATCH afterwards (the POST derives the name from the email)
  POST   /api/users/import/commit {ids}         create them on the platform and send the invitation
  DELETE /api/users/import/<rowId>              drop the staging row
  POST   /api/users/invite {userId, email}      resend the invitation; returns `passwordResetUrl`, the Auth0
                                                invitation sign-up link — works for users the app created too
  DELETE /api/users/<id>                        delete a user (app + Auth0), not held back by the app's
                                                "a Team workspace needs at least 2 licensed members" rule
Ids are the app's user ids (the `_id` the app's own /api/users returns).
"""

from typing import Any

import allure
from playwright.sync_api import APIRequestContext, Playwright

from utils import config
from utils.api_auth import api_login

# what the "Add Consulting Firm" form sends with only the required fields filled
_FIRM_DEFAULTS = {
    "type": "consulting_firm",
    "orgType": "Corporate",
    "selfSignup": False,
    "profile": {"profileName": "", "profileAlias": "", "templates": []},
    "contactInfo": {"email": "", "phone": "", "address": "", "website": ""},
    "billing": {
        "clientName": "",
        "contactName": "",
        "vatId": "",
        "countryOfEstablishment": "",
        "address": {"street": "", "number": "", "postalCode": "", "city": "", "country": ""},
        "plan": "pro",
        "paymentTerm": "monthly",
        "currency": "EUR",
        "billingEmail": "",
        "startWithPilot": True,
    },
}

# organization roles the import accepts (the dashboard's /api/roles?forAssignment=true)
OWNER = "client_org_owner"
ADMINISTRATOR = "client_org_admin"


def _as_list(data: Any, key: str) -> list[dict]:
    """The dashboard's list endpoints answer with a bare list or wrap it, under `key` or "data"."""
    return data if isinstance(data, list) else data.get(key) or data.get("data") or []


class AdminApiError(AssertionError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class AdminApi:
    def __init__(self, request: APIRequestContext):
        self.request = request
        self._auth0_org_ids: dict[str, str] | None = None

    @classmethod
    def login(cls, playwright: Playwright) -> "AdminApi":
        if not config.ADMIN_DASHBOARD_EMAIL or not config.ADMIN_DASHBOARD_PASSWORD:
            raise AdminApiError("ADMIN_DASHBOARD_EMAIL / ADMIN_DASHBOARD_PASSWORD are not set (.env.shared)")
        return cls(
            api_login(
                playwright,
                config.ADMIN_DASHBOARD_URL,
                config.ADMIN_DASHBOARD_EMAIL,
                config.ADMIN_DASHBOARD_PASSWORD,
                session_cookie=None,
            )
        )

    def _call(self, method: str, path: str, body: Any = None, params: dict | None = None) -> Any:
        with allure.step(f"Admin API: {method} {path}"):
            response = self.request.fetch(path, method=method, data=body, params=params)
            text = response.text()
            if not response.ok:
                raise AdminApiError(f"{method} {path} failed: {response.status} {text[:500]}", response.status)
            return response.json() if text else {}

    def auth0_organization_id(self, name: str = config.QA_AUTH0_ORGANIZATION) -> str:
        if self._auth0_org_ids is None:
            orgs = _as_list(self._call("GET", "/api/auth0-organizations"), "organizations")
            # the dashboard shows the display name ("Cigno Staging"); `name` is Auth0's slug ("cigno_staging")
            self._auth0_org_ids = {
                key: org["id"]
                for org in orgs
                for key in (org.get("display_name") or org.get("displayName"), org.get("name"), org["id"])
                if key
            }
        if name not in self._auth0_org_ids:
            raise AdminApiError(f"No Auth0 organization {name!r} (have: {', '.join(self._auth0_org_ids)})")
        return self._auth0_org_ids[name]

    def create_firm(self, name: str, description: str = "") -> str:
        body = {
            **_FIRM_DEFAULTS,
            "name": name,
            "description": description,
            "auth0OrganizationId": self.auth0_organization_id(),
        }
        return self._call("POST", "/api/client-organizations", body)["id"]

    def firms(self) -> list[dict]:
        return _as_list(self._call("GET", "/api/client-organizations"), "clientOrganizations")

    def delete_firm(self, firm_id: str) -> int:
        """Returns how many users were deleted with it."""
        return self._call("DELETE", f"/api/client-organizations/{firm_id}").get("deletedUsersCount", 0)

    def import_user(self, email: str, first_name: str, last_name: str, role: str, firm_id: str) -> tuple[str, str]:
        """Creates the user on the firm and sends the invitation. Returns (user id, import row id)."""
        row = self._call("POST", "/api/users/import", {"rows": [{"email": email}]})["rows"][0]
        try:
            patched = self._call(
                "PATCH",
                f"/api/users/import/{row['id']}",
                {"role": role, "clientOrganizationId": firm_id, "firstName": first_name, "lastName": last_name},
            ).get("row", {})
            if patched.get("status") != "ready":
                raise AdminApiError(f"Import row for {email} not ready: {patched.get('validationErrors')}")
            result = self._call("POST", "/api/users/import/commit", {"ids": [row["id"]]})["results"][0]
            if result.get("status") != "invited" or not result.get("createdUserId"):
                raise AdminApiError(f"Importing {email} failed: {result}")
        except Exception:
            self.delete_import_row(row["id"])
            raise
        return result["createdUserId"], row["id"]

    def delete_import_row(self, row_id: str) -> None:
        self._call("DELETE", f"/api/users/import/{row_id}")

    def invitation_link(self, user_id: str, email: str) -> str:
        """Re-sends the invitation and returns its sign-up link (an Auth0 organization invitation: following it
        sets the password and counts as email confirmation)."""
        url = self._call("POST", "/api/users/invite", {"userId": user_id, "email": email}).get("passwordResetUrl")
        if not url:
            raise AdminApiError(f"No invitation link returned for {email}")
        return url

    def delete_user(self, user_id: str) -> None:
        self._call("DELETE", f"/api/users/{user_id}")

    def users_with_email(self, email: str) -> list[dict]:
        users = _as_list(self._call("GET", "/api/users", params={"search": email}), "users")
        return [u for u in users if (u.get("email") or "").lower() == email.lower()]
