# SPDX-FileCopyrightText: 2026-present UAB ConvertAPI <support@convertapi.com>
#
# SPDX-License-Identifier: Apache-2.0

import base64
from email.parser import BytesParser
from email.policy import HTTP
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

import httpx
import pytest

from haystack_integrations.components.converters.convertapi import _api

TEST_FILES = Path(__file__).parent / "test_files"
UNIT_TOKEN = "unit-test-token-0123456789abcdef"


def files_response(*files: tuple[str, bytes], status_code: int = 200) -> httpx.Response:
    """A ConvertAPI success response with the given (file name, content) pairs."""
    return httpx.Response(
        status_code,
        json={
            "ConversionCost": 1,
            "Files": [
                {
                    "FileName": name,
                    "FileExt": name.rsplit(".", maxsplit=1)[-1],
                    "FileSize": len(data),
                    "FileData": base64.b64encode(data).decode(),
                }
                for name, data in files
            ],
        },
    )


def error_response(
    status_code: int,
    message: str,
    *,
    code: int | None = None,
    invalid: dict[str, list[str]] | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    body: dict[str, Any] = {"Message": message}
    if code is not None:
        body["Code"] = code
    if invalid is not None:
        body["InvalidParameters"] = invalid
    return httpx.Response(status_code, json=body, headers=headers)


def parse_form(request: httpx.Request) -> dict[str, Any]:
    """Decode a request body: text fields as str, uploaded files as (filename, bytes, content type)."""
    content_type = request.headers["content-type"]
    if content_type.startswith("application/x-www-form-urlencoded"):
        return dict(parse_qsl(request.content.decode()))
    message = BytesParser(policy=HTTP).parsebytes(
        b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + request.content
    )
    form: dict[str, Any] = {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        payload = part.get_payload(decode=True)
        filename = part.get_filename()
        form[name] = (filename, payload, part.get_content_type()) if filename else payload.decode()
    return form


class FakeConvertAPI:
    """Records requests and answers them with queued responses, or with a one-page PDF by default."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.queue: list[httpx.Response | Exception] = []
        self.default: httpx.Response = files_response(("output.pdf", b"%PDF-mock"))
        self.sleeps: list[float] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.queue:
            answer = self.queue.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        # A fresh response each time: httpx rebinds a response's stream to the client that reads it.
        return httpx.Response(self.default.status_code, headers=self.default.headers, content=self.default.content)

    @property
    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]

    def form(self, index: int = -1) -> dict[str, Any]:
        return parse_form(self.requests[index])


@pytest.fixture
def fake_api(monkeypatch: pytest.MonkeyPatch) -> FakeConvertAPI:
    """Route both components' HTTP calls to a FakeConvertAPI and set a fake token."""
    fake = FakeConvertAPI()
    transport = httpx.MockTransport(fake.handler)
    monkeypatch.setattr(_api, "create_client", partial(_api.create_client, transport=transport))
    monkeypatch.setattr(_api, "create_async_client", partial(_api.create_async_client, transport=transport))
    monkeypatch.setattr(_api, "_sleep", fake.sleeps.append)

    async def no_wait(delay: float) -> None:
        fake.sleeps.append(delay)

    monkeypatch.setattr(_api, "_sleep_async", no_wait)
    monkeypatch.setenv("CONVERTAPI_TOKEN", UNIT_TOKEN)
    return fake
