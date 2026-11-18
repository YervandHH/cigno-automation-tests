"""Log in to the Cigno app over plain HTTP — the same Auth0 round trip a browser makes, with no browser.

    GET  /api/auth/login        -> Auth0 /authorize -> /u/login?state=...   (hosted login form)
    POST /u/login               {state, username, password}
                                -> /authorize/resume -> app /api/auth/callback, which sets `__session`

Playwright's APIRequestContext follows the redirects and keeps both domains' cookies, so the returned
context is authenticated exactly like a logged-in browser tab (and plugs straight into utils.cigno_api).
"""

import re
from urllib.parse import parse_qs, urlparse

import allure
from playwright.sync_api import APIRequestContext, Playwright

from utils.cigno_api import QA_PARAMS

SESSION_COOKIE = "__session"
REQUEST_TIMEOUT_MS = 90_000
_ERROR_CODE = re.compile(r'data-error-code="([\w-]+)"')


class ApiLoginError(AssertionError):
    pass


def api_login(
    playwright: Playwright, base_url: str, email: str, password: str, session_cookie: str | None = SESSION_COOKIE
) -> APIRequestContext:
    """`session_cookie`: the cookie that proves the app session. The admin dashboard names its own differently, so
    pass None there and rely on /api/auth/me alone."""
    # not @allure.step: the decorator records every argument as a step parameter, password included
    with allure.step(f"API login as {email!r}"):
        return _login(playwright, base_url, email, password, session_cookie)


def _login(
    playwright: Playwright, base_url: str, email: str, password: str, session_cookie: str | None
) -> APIRequestContext:
    # dev occasionally takes well over the 30s default to answer a write — don't fail a whole case on one slow response
    context = playwright.request.new_context(base_url=base_url, timeout=REQUEST_TIMEOUT_MS)
    try:
        form_page = context.get("/api/auth/login", params={"returnTo": "/dashboard", **QA_PARAMS})
        form_url = urlparse(form_page.url)
        state = parse_qs(form_url.query).get("state", [None])[0]
        if not form_page.ok or not form_url.path.endswith("/u/login") or not state:
            raise ApiLoginError(
                f"expected the Auth0 login form, landed on {form_url.netloc}{form_url.path} ({form_page.status})"
            )

        result = context.post(form_page.url, form={"state": state, "username": email, "password": password})
        landed = urlparse(result.url)
        if landed.path.endswith("/u/login"):
            # Auth0 re-renders the form with the reason in a data-error-code attribute
            codes = sorted(set(_ERROR_CODE.findall(result.text())))
            raise ApiLoginError(f"Auth0 rejected the login ({result.status}): {', '.join(codes) or 'no error code'}")

        cookies = {c["name"] for c in context.storage_state()["cookies"]}
        me = context.get("/api/auth/me", params=QA_PARAMS)
        if (session_cookie and session_cookie not in cookies) or not me.ok:
            raise ApiLoginError(
                f"no app session after login (landed on {landed.netloc}{landed.path}, /api/auth/me {me.status})"
            )
    except Exception:
        context.dispose()
        raise
    return context
