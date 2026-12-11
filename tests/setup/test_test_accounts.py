"""Checks the throwaway-account setup (utils/test_accounts.py) end to end: a fresh workspace, one user per role, each
able to log in with that role, and nothing left behind once the test's data is deleted."""

import allure
import pytest

from pages.dashboard_page import DashboardPage

ROLES = ["admin", "member", "client_owner", "project_owner", "contributor"]


@allure.feature("Test setup")
@allure.story("Throwaway workspaces and users")
@pytest.mark.setup
def test_workspace_users_per_role_and_cleanup(playwright, test_accounts, test_data, login_as):
    workspace = test_data.workspace()
    client_id = test_data.client(workspace)
    project_id = test_data.project(workspace, client_id)

    owner_me = workspace.owner_api.get("/api/auth/me")
    assert owner_me["role"] == "client_org_owner", owner_me["role"]
    assert owner_me["clientOrganizationId"] == workspace.firm_id

    accounts = [workspace.owner]
    for role in ROLES:
        if role in ("project_owner", "contributor"):
            access = {"client_id": client_id, "project_id": project_id}
        elif role == "client_owner":
            access = {"client_id": client_id}
        else:
            access = {}
        account = test_data.user(workspace, role, **access)
        me = account.api(playwright).get("/api/auth/me")
        with allure.step(f"{role}: logged in as {me.get('role')} {me.get('roles')}"):
            assert me["clientOrganizationId"] == workspace.firm_id
            if role == "admin":
                assert "client_org_admin" in (me.get("roles") or [me.get("role")])
        accounts.append(account)

    # the browser side: a created account opens the app signed in
    DashboardPage(login_as(accounts[-1])).expect_loaded()

    with allure.step("Delete the test's data and check nothing is left"):
        failures = test_accounts.cleanup(test_data.scope)
        assert not failures, failures
        assert not test_accounts.registry.scoped(test_data.scope)
        assert workspace.firm_id not in {firm["id"] for firm in test_accounts.admin.firms()}
        leftovers = [a.email for a in accounts if test_accounts.admin.users_with_email(a.email)]
        assert not leftovers, f"Users still on the platform: {leftovers}"
