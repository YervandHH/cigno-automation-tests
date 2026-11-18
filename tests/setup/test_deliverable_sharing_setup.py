"""Checks the sharing part of the test-account setup: a firm member invited to a generated deliverable as Viewer can
open it, an external recipient's public link opens without logging in, and both are undone with the test's data."""

import allure
import pytest


@allure.feature("Test setup")
@allure.story("Viewers and external recipients through deliverable sharing")
@pytest.mark.setup
def test_viewer_invite_and_external_link_and_cleanup(
    playwright, browser, test_accounts, test_data, env_workspace, generated_deliverable
):
    viewer = test_data.user(env_workspace, "member")
    test_data.invite_to_deliverable(env_workspace, generated_deliverable, viewer, role="viewer")
    # viewers reach it through "Shared with me" (/shared/<id>), not the project tree
    shared = viewer.api(playwright).get("/api/shared-deliverables").get("items") or []
    assert generated_deliverable in {item["id"] for item in shared}, f"Not shared with the viewer: {shared}"

    url = test_data.share_externally(env_workspace, generated_deliverable)
    anonymous = browser.new_context()
    try:
        page = anonymous.new_page()
        response = page.goto(url)
        assert response and response.ok, f"Public link {url} answered {response and response.status}"
        assert "auth0.com" not in page.url, "The public link asked for a login"
    finally:
        anonymous.close()

    with allure.step("Delete the test's data and check nothing is left"):
        failures = test_accounts.cleanup(test_data.scope)
        assert not failures, failures
        api = env_workspace.owner_api
        assert not api.get(f"/api/deliverables/{generated_deliverable}/share-links").get("links")
        for path in ("invites", "shares"):
            assert viewer.user_id not in set(
                api.get(f"/api/deliverables/{generated_deliverable}/{path}").get("userIds") or []
            )
        assert not test_accounts.admin.users_with_email(viewer.email)
