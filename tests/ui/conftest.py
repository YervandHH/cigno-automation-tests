import re
from dataclasses import dataclass, field

import pytest
from playwright.sync_api import ConsoleMessage, Error, Page, Request, Response

from pages.chat_page import ChatPage

_SENSITIVE_KEYS = r"password|passwd|secret|token|api[_-]?key|client_secret|otp|pin"
_REDACT_FORM = re.compile(rf"(?i)\b({_SENSITIVE_KEYS})=[^&\s]+")
_REDACT_JSON = re.compile(rf'(?i)"({_SENSITIVE_KEYS})"\s*:\s*"[^"]*"')


def _redact(body: str) -> str:
    body = _REDACT_FORM.sub(r"\1=***REDACTED***", body)
    return _REDACT_JSON.sub(r'"\1": "***REDACTED***"', body)


def _response_body(response: Response) -> str:
    try:
        return _redact(response.text())
    except Error as e:
        return f"(could not read response body: {e})"


@dataclass
class Diagnostics:
    console_errors: list[str] = field(default_factory=list)
    network_errors: list[str] = field(default_factory=list)


@pytest.fixture(autouse=True)
def diagnostics(page: Page) -> Diagnostics:
    data = Diagnostics()

    def on_console(msg: ConsoleMessage) -> None:
        if msg.type == "error":
            data.console_errors.append(msg.text)

    def on_pageerror(error: str) -> None:
        data.console_errors.append(f"uncaught exception: {error}")

    def on_response(response: Response) -> None:
        if response.status >= 400:
            entry = [f"{response.status} {response.request.method} {response.url}"]
            if response.request.post_data:
                entry.append(f"request body: {_redact(response.request.post_data)}")
            entry.append(f"response body: {_response_body(response)}")
            data.network_errors.append("\n".join(entry))

    def on_request_failed(request: Request) -> None:
        entry = [f"FAILED {request.method} {request.url} — {request.failure}"]
        if request.post_data:
            entry.append(f"request body: {_redact(request.post_data)}")
        data.network_errors.append("\n".join(entry))

    page.on("console", on_console)
    page.on("pageerror", on_pageerror)
    page.on("response", on_response)
    page.on("requestfailed", on_request_failed)

    return data


@pytest.fixture
def chat_page(logged_in_page: Page) -> ChatPage:
    return ChatPage(logged_in_page).load()
