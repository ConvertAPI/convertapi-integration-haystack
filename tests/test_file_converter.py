# SPDX-FileCopyrightText: 2026-present UAB ConvertAPI <support@convertapi.com>
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
import logging
from functools import partial
from pathlib import Path

import httpx
import pytest
from haystack.dataclasses import ByteStream
from haystack.utils import Secret

from haystack_integrations.components.converters.convertapi import ConvertAPIError, ConvertAPIFileConverter, _api

from .conftest import TEST_FILES, UNIT_TOKEN, FakeConvertAPI, error_response, files_response

DOCX = TEST_FILES / "sample.docx"
TYPE = "haystack_integrations.components.converters.convertapi.file_converter.ConvertAPIFileConverter"


class TestInit:
    def test_defaults(self) -> None:
        converter = ConvertAPIFileConverter()

        assert converter.to_format == "pdf"
        assert converter.from_format is None
        assert converter.parameters == {}
        assert converter.api_key == Secret.from_env_var("CONVERTAPI_TOKEN")
        assert converter.api_base_url == "https://v2.convertapi.com"
        assert converter.timeout == 960.0
        assert converter.max_retries == 3
        assert converter.concurrency_limit == 5
        assert converter.raise_on_failure is False

    def test_serialization_round_trip(self, monkeypatch: pytest.MonkeyPatch) -> None:
        converter = ConvertAPIFileConverter(
            ".PNG",
            from_format="DOCX",
            parameters={"PageRange": "1-2", "Scale": 80},
            api_key=Secret.from_env_var(["MY_CONVERTAPI_TOKEN", "CONVERTAPI_TOKEN"], strict=False),
            api_base_url="https://eu-v2.convertapi.com/",
            timeout=120.5,
            max_retries=1,
            concurrency_limit=2,
            raise_on_failure=True,
        )

        data = converter.to_dict()

        assert data == {
            "type": TYPE,
            "init_parameters": {
                "to_format": "png",
                "from_format": "docx",
                "parameters": {"PageRange": "1-2", "Scale": 80},
                "api_key": {
                    "type": "env_var",
                    "env_vars": ["MY_CONVERTAPI_TOKEN", "CONVERTAPI_TOKEN"],
                    "strict": False,
                },
                "api_base_url": "https://eu-v2.convertapi.com",
                "timeout": 120.5,
                "max_retries": 1,
                "concurrency_limit": 2,
                "raise_on_failure": True,
            },
        }
        restored = ConvertAPIFileConverter.from_dict(data)
        assert restored.to_dict() == data
        monkeypatch.setenv("MY_CONVERTAPI_TOKEN", "restored-token")
        assert restored.api_key.resolve_value() == "restored-token"

    @pytest.mark.parametrize("to_format", ["", "  ", "p d f", "../pdf", "pdf/to/docx", "x" * 31, "-pdf"])
    def test_invalid_to_format(self, to_format: str) -> None:
        with pytest.raises(ValueError, match="ConvertAPI format name"):
            ConvertAPIFileConverter(to_format)

    def test_format_must_be_a_string(self) -> None:
        with pytest.raises(TypeError, match="must be a string"):
            ConvertAPIFileConverter(from_format=1)  # type: ignore[arg-type]  # checks the runtime guard

    @pytest.mark.parametrize(
        "url", ["", "v2.convertapi.com", "ftp://v2.convertapi.com", "https://", "http://host:port", "http:///x"]
    )
    def test_invalid_api_base_url(self, url: str) -> None:
        with pytest.raises(ValueError, match="api_base_url must be an HTTP"):
            ConvertAPIFileConverter(api_base_url=url)

    @pytest.mark.parametrize(
        ("limits", "error"),
        [
            ({"timeout": 0}, "timeout"),
            ({"timeout": -1.5}, "timeout"),
            ({"max_retries": -1}, "max_retries"),
            ({"concurrency_limit": 0}, "concurrency_limit"),
        ],
    )
    def test_invalid_limits(self, limits: dict, error: str) -> None:
        with pytest.raises(ValueError, match=error):
            ConvertAPIFileConverter(**limits)

    @pytest.mark.parametrize("name", ["File", "files", "Url", "StoreFile", "secret", " TOKEN "])
    def test_reserved_parameters_are_rejected(self, name: str) -> None:
        with pytest.raises(ValueError, match="set by the component"):
            ConvertAPIFileConverter(parameters={name: "x"})

    @pytest.mark.parametrize("parameters", [{"PageRange": [1, 2]}, {"Options": {"a": 1}}, {3: "x"}, {"": "x"}])
    def test_invalid_parameter_types(self, parameters: dict) -> None:
        with pytest.raises(TypeError):
            ConvertAPIFileConverter(parameters=parameters)

    def test_token_secret_is_not_serialized(self) -> None:
        converter = ConvertAPIFileConverter(api_key=Secret.from_token(UNIT_TOKEN))

        with pytest.raises(ValueError, match="Cannot serialize token-based secret"):
            converter.to_dict()

    def test_parameters_must_be_a_mapping(self) -> None:
        with pytest.raises(TypeError, match="dictionary"):
            ConvertAPIFileConverter(parameters=[("PageRange", "1")])  # type: ignore[arg-type]  # runtime guard


class TestWarmUp:
    def test_missing_token(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("CONVERTAPI_TOKEN", raising=False)
        converter = ConvertAPIFileConverter()

        with pytest.raises(ValueError, match="CONVERTAPI_TOKEN"):
            converter.warm_up()
        with pytest.raises(ValueError, match="CONVERTAPI_TOKEN"):
            converter.run(sources=[DOCX])

    def test_empty_token_with_non_strict_secret(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("CONVERTAPI_TOKEN", raising=False)
        converter = ConvertAPIFileConverter(api_key=Secret.from_env_var("CONVERTAPI_TOKEN", strict=False))

        with pytest.raises(ValueError, match="token is missing"):
            converter.warm_up()

    def test_token_is_resolved_once(self, fake_api: FakeConvertAPI, monkeypatch: pytest.MonkeyPatch) -> None:
        converter = ConvertAPIFileConverter()
        converter.warm_up()
        monkeypatch.setenv("CONVERTAPI_TOKEN", "changed-later")
        converter.warm_up()

        converter.run(sources=[DOCX])

        assert fake_api.requests[0].headers["Authorization"] == f"Bearer {UNIT_TOKEN}"

    @pytest.mark.usefixtures("fake_api")
    def test_run_warms_up_by_itself(self) -> None:
        result = ConvertAPIFileConverter().run(sources=[DOCX])

        assert len(result["output"]) == 1


class TestLocalFiles:
    @pytest.mark.parametrize("as_type", [str, Path])
    def test_local_file_is_uploaded(self, fake_api: FakeConvertAPI, as_type: type) -> None:
        source = as_type(DOCX)

        result = ConvertAPIFileConverter().run(sources=[source])

        request = fake_api.requests[0]
        assert request.method == "POST"
        assert str(request.url) == "https://v2.convertapi.com/convert/docx/to/pdf"
        assert request.headers["Authorization"] == f"Bearer {UNIT_TOKEN}"
        assert request.headers["Accept"] == "application/json"
        assert request.headers["User-Agent"].startswith("convertapi-haystack")
        form = fake_api.form()
        assert form["StoreFile"] == "false"
        assert form["File"] == (
            "sample.docx",
            DOCX.read_bytes(),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        assert result == {
            "output": [ByteStream(data=b"%PDF-mock", meta={"file_path": str(source)}, mime_type="application/pdf")]
        }

    def test_parameters_are_sent_as_form_fields(self, fake_api: FakeConvertAPI) -> None:
        parameters = {"PageRange": "1-2", "Pdfa": True, "Bookmarks": False, "Scale": 2.0, "Quality": 85, "Skip": None}

        ConvertAPIFileConverter(parameters=parameters).run(sources=[DOCX])

        form = fake_api.form()
        assert {key: form[key] for key in ("PageRange", "Pdfa", "Bookmarks", "Scale", "Quality")} == {
            "PageRange": "1-2",
            "Pdfa": "true",
            "Bookmarks": "false",
            "Scale": "2",
            "Quality": "85",
        }
        assert "Skip" not in form

    def test_from_format_overrides_the_extension(self, fake_api: FakeConvertAPI) -> None:
        ConvertAPIFileConverter(from_format="file").run(sources=[DOCX])

        assert fake_api.paths == ["/convert/file/to/pdf"]
        assert fake_api.form()["File"][0] == "sample.docx"

    def test_extension_is_lowercased_and_aliases_are_left_to_convertapi(
        self, fake_api: FakeConvertAPI, tmp_path: Path
    ) -> None:
        source = tmp_path / "Old Report.DOC"
        source.write_bytes(b"legacy word")

        ConvertAPIFileConverter().run(sources=[source])

        assert fake_api.paths == ["/convert/doc/to/pdf"]
        assert fake_api.form()["File"][:2] == ("Old Report.doc", b"legacy word")

    def test_custom_base_url(self, fake_api: FakeConvertAPI) -> None:
        ConvertAPIFileConverter("png", api_base_url="https://eu-v2.convertapi.com").run(sources=[DOCX])

        assert str(fake_api.requests[0].url) == "https://eu-v2.convertapi.com/convert/docx/to/png"

    @pytest.mark.parametrize(
        ("filename", "content", "error"),
        [("README", b"text", "Could not tell the input format"), ("empty.docx", b"", "is empty")],
    )
    def test_invalid_local_files(
        self,
        fake_api: FakeConvertAPI,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
        filename: str,
        content: bytes,
        error: str,
    ) -> None:
        source = tmp_path / filename
        source.write_bytes(content)

        with caplog.at_level(logging.WARNING):
            result = ConvertAPIFileConverter().run(sources=[source, DOCX])

        assert len(result["output"]) == 1
        assert fake_api.paths == ["/convert/docx/to/pdf"]
        assert error in caplog.text
        with pytest.raises(ValueError, match=error):
            ConvertAPIFileConverter(raise_on_failure=True).run(sources=[source])

    def test_missing_file(self, fake_api: FakeConvertAPI, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        missing = tmp_path / "missing.docx"

        with caplog.at_level(logging.WARNING):
            assert ConvertAPIFileConverter().run(sources=[missing]) == {"output": []}

        assert "missing.docx" in caplog.text
        assert fake_api.requests == []
        with pytest.raises(FileNotFoundError):
            ConvertAPIFileConverter(raise_on_failure=True).run(sources=[missing])


class TestByteStreams:
    @pytest.mark.parametrize(
        ("meta", "mime_type", "path", "upload_name"),
        [
            ({"file_path": "/uploads/Report.DOCX"}, None, "/convert/docx/to/pdf", "Report.docx"),
            # Another converter's output keeps its source's file_path; the MIME type says what the data is now.
            ({"file_path": "/docs/report.docx"}, "application/pdf", "/convert/pdf/to/pdf", "report.pdf"),
            ({"file_path": "/docs/page.html"}, "image/png", "/convert/png/to/pdf", "page.png"),
            # Broad MIME types give way to the file name's extension.
            ({"file_name": "notes.md"}, "text/plain", "/convert/md/to/pdf", "notes.md"),
            ({"file_name": "deck.pptx"}, "application/zip", "/convert/pptx/to/pdf", "deck.pptx"),
            ({}, "text/plain", "/convert/txt/to/pdf", "document.txt"),
            (
                {},
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "/convert/xlsx/to/pdf",
                "document.xlsx",
            ),
            ({}, "TEXT/HTML; charset=utf-8", "/convert/html/to/pdf", "document.html"),
            ({}, "image/jpeg", "/convert/jpg/to/pdf", "document.jpg"),
            ({}, "application/pdf", "/convert/pdf/to/pdf", "document.pdf"),
            (
                {"url": "https://example.com/files/data.xlsx?download=1"},
                "application/octet-stream",
                "/convert/xlsx/to/pdf",
                "document.xlsx",
            ),
            ({"url": "https://example.com/blog/post.php"}, "text/html", "/convert/html/to/pdf", "document.html"),
        ],
    )
    def test_input_format_detection(
        self, fake_api: FakeConvertAPI, meta: dict, mime_type: str | None, path: str, upload_name: str
    ) -> None:
        source = ByteStream(data=b"content", meta=meta, mime_type=mime_type)

        result = ConvertAPIFileConverter().run(sources=[source])

        assert fake_api.paths == [path]
        assert fake_api.form()["File"][:2] == (upload_name, b"content")
        assert result["output"][0].meta == meta

    @pytest.mark.parametrize("mime_type", [None, "application/octet-stream", " ; charset=utf-8"])
    def test_undetectable_format(
        self, fake_api: FakeConvertAPI, caplog: pytest.LogCaptureFixture, mime_type: str | None
    ) -> None:
        source = ByteStream(data=b"content", mime_type=mime_type)

        with caplog.at_level(logging.WARNING):
            assert ConvertAPIFileConverter().run(sources=[source]) == {"output": []}

        assert "Could not tell the input format" in caplog.text
        assert fake_api.requests == []

    def test_from_format_for_bytestream_without_type(self, fake_api: FakeConvertAPI) -> None:
        ConvertAPIFileConverter(from_format="pptx").run(sources=[ByteStream(data=b"slides")])

        assert fake_api.paths == ["/convert/pptx/to/pdf"]
        assert fake_api.form()["File"][0] == "document.pptx"

    def test_unsafe_file_names_are_cleaned(self, fake_api: FakeConvertAPI) -> None:
        source = ByteStream(data=b"x", meta={"file_path": 'C:\\docs\\a"b<c>.docx'})

        ConvertAPIFileConverter().run(sources=[source])

        assert fake_api.form()["File"][0] == "a_b_c_.docx"


class TestWebPages:
    def test_url_is_rendered_by_the_html_converter(self, fake_api: FakeConvertAPI) -> None:
        url = "https://haystack.deepset.ai/overview?ref=docs"

        result = ConvertAPIFileConverter(parameters={"PageSize": "a4"}).run(sources=[url])

        assert fake_api.paths == ["/convert/html/to/pdf"]
        assert fake_api.requests[0].headers["content-type"] == "application/x-www-form-urlencoded"
        assert fake_api.form() == {"Url": url, "PageSize": "a4", "StoreFile": "false"}
        assert result["output"][0].meta == {"url": url}

    def test_from_format_does_not_apply_to_urls(self, fake_api: FakeConvertAPI) -> None:
        ConvertAPIFileConverter("png", from_format="docx").run(sources=["http://example.com"])

        assert fake_api.paths == ["/convert/html/to/png"]

    @pytest.mark.parametrize("url", ["ftp://example.com/file.pdf", "https://", "file:///tmp/report.pdf"])
    def test_unsupported_urls(self, fake_api: FakeConvertAPI, caplog: pytest.LogCaptureFixture, url: str) -> None:
        with caplog.at_level(logging.WARNING):
            assert ConvertAPIFileConverter().run(sources=[url]) == {"output": []}

        assert "only HTTP(S) web page URLs" in caplog.text
        with pytest.raises(ValueError, match="only HTTP"):
            ConvertAPIFileConverter(raise_on_failure=True).run(sources=[url])
        assert fake_api.requests == []


class TestOutputs:
    def test_several_files_per_source_keep_their_order(self, fake_api: FakeConvertAPI) -> None:
        fake_api.queue.append(files_response(("sample-1.png", b"page one"), ("sample-2.png", b"page two")))

        result = ConvertAPIFileConverter("png").run(sources=[DOCX], meta={"batch": 7})

        assert [(stream.data, stream.mime_type) for stream in result["output"]] == [
            (b"page one", "image/png"),
            (b"page two", "image/png"),
        ]
        first, second = result["output"]
        assert first.meta == second.meta == {"file_path": str(DOCX), "batch": 7}
        assert first.meta is not second.meta

    @pytest.mark.parametrize(
        ("extension", "mime_type"),
        [
            ("md", "text/markdown"),
            ("txt", "text/plain"),
            ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
            ("zip", "application/zip"),
        ],
    )
    def test_output_mime_types(self, fake_api: FakeConvertAPI, extension: str, mime_type: str) -> None:
        fake_api.queue.append(files_response((f"sample.{extension}", b"data")))

        [output] = ConvertAPIFileConverter(extension).run(sources=[TEST_FILES / "sample.pdf"])["output"]

        assert output.mime_type == mime_type

    @pytest.mark.usefixtures("fake_api")
    def test_metadata_merging(self) -> None:
        stream = ByteStream(data=b"x", meta={"file_path": "a.docx", "owner": "source", "keep": 1}, mime_type=None)

        result = ConvertAPIFileConverter().run(
            sources=[stream, DOCX], meta=[{"owner": "explicit"}, {"file_path": "renamed.docx"}]
        )

        assert [output.meta for output in result["output"]] == [
            {"file_path": "a.docx", "owner": "explicit", "keep": 1},
            {"file_path": "renamed.docx"},
        ]
        assert stream.meta == {"file_path": "a.docx", "owner": "source", "keep": 1}

    def test_metadata_list_must_match_sources(self, fake_api: FakeConvertAPI) -> None:
        with pytest.raises(ValueError, match="length of the metadata list"):
            ConvertAPIFileConverter().run(sources=[DOCX, DOCX], meta=[{}])
        assert fake_api.requests == []

    def test_no_sources(self, fake_api: FakeConvertAPI) -> None:
        assert ConvertAPIFileConverter().run(sources=[]) == {"output": []}
        assert fake_api.requests == []

    def test_unsupported_source_type_fails_before_any_request(self, fake_api: FakeConvertAPI) -> None:
        with pytest.raises(TypeError, match="Unsupported source type int"):
            ConvertAPIFileConverter().run(sources=[DOCX, 42])  # type: ignore[list-item]  # checks the runtime guard
        assert fake_api.requests == []


class TestErrors:
    def test_failed_source_is_skipped(self, fake_api: FakeConvertAPI, caplog: pytest.LogCaptureFixture) -> None:
        fake_api.queue.append(
            error_response(
                400,
                "Parameter validation error.",
                code=4000,
                invalid={"PageRange": ["The page range is invalid."]},
            )
        )

        with caplog.at_level(logging.WARNING):
            result = ConvertAPIFileConverter().run(sources=[DOCX, TEST_FILES / "sample.xlsx"])

        assert [output.meta["file_path"] for output in result["output"]] == [str(TEST_FILES / "sample.xlsx")]
        assert "Skipping it" in caplog.text
        assert "PageRange: The page range is invalid." in caplog.text
        assert UNIT_TOKEN not in caplog.text

    def test_failed_source_raises(self, fake_api: FakeConvertAPI) -> None:
        fake_api.queue.append(
            error_response(
                400,
                "Parameter validation error.",
                code=4000,
                invalid={"SourceFormat, DestinationFormat": ["Unsupported conversion docx -> mp3"]},
            )
        )

        with pytest.raises(ConvertAPIError) as error:
            ConvertAPIFileConverter("mp3", raise_on_failure=True).run(sources=[DOCX, DOCX])

        assert error.value.status_code == 400
        assert error.value.code == 4000
        message = str(error.value)
        assert "sample.docx (docx to mp3): HTTP 400 Parameter validation error." in message
        assert "Unsupported conversion docx -> mp3." in message
        assert "https://www.convertapi.com/conversions" in message
        assert UNIT_TOKEN not in message
        assert len(fake_api.requests) == 1

    @pytest.mark.parametrize(
        ("status_code", "hint"),
        [
            (401, "https://www.convertapi.com/a/auth"),
            (402, "no conversions left"),
            (413, "too large"),
            (429, "lower concurrency_limit"),
        ],
    )
    def test_error_hints(self, fake_api: FakeConvertAPI, status_code: int, hint: str) -> None:
        fake_api.queue.append(error_response(status_code, "Request failed"))

        with pytest.raises(ConvertAPIError, match=hint) as error:
            ConvertAPIFileConverter(max_retries=0, raise_on_failure=True).run(sources=[DOCX])

        assert error.value.status_code == status_code

    @pytest.mark.parametrize("status_code", [500, 502, 504])
    def test_server_errors_are_not_retried(self, fake_api: FakeConvertAPI, status_code: int) -> None:
        fake_api.queue.append(error_response(status_code, "Conversion failed.", code=5001))

        with pytest.raises(ConvertAPIError, match=f"HTTP {status_code} Conversion failed."):
            ConvertAPIFileConverter(raise_on_failure=True).run(sources=[DOCX])

        assert len(fake_api.requests) == 1
        assert fake_api.sleeps == []

    def test_error_without_json_body(self, fake_api: FakeConvertAPI) -> None:
        fake_api.queue.append(httpx.Response(500, text="<html>Internal error</html>"))

        with pytest.raises(ConvertAPIError, match=r"\(docx to pdf\): HTTP 500$") as error:
            ConvertAPIFileConverter(raise_on_failure=True).run(sources=[DOCX])

        assert error.value.code is None

    @pytest.mark.parametrize(
        ("response", "error"),
        [
            (httpx.Response(200, text="not json"), "not JSON"),
            (httpx.Response(200, json=[]), "no files"),
            (httpx.Response(200, json={"Files": []}), "no files"),
            (httpx.Response(200, json={"Files": [{"FileName": "a.pdf", "Url": "https://x"}]}), "without content"),
            (httpx.Response(200, json={"Files": [{"FileName": "a.pdf", "FileData": "%%%"}]}), "not valid base64"),
        ],
    )
    def test_invalid_success_responses(self, fake_api: FakeConvertAPI, response: httpx.Response, error: str) -> None:
        fake_api.queue.append(response)

        with pytest.raises(ConvertAPIError, match=error):
            ConvertAPIFileConverter(raise_on_failure=True).run(sources=[DOCX])


class TestRetries:
    def test_rate_limit_is_retried_after_the_given_delay(self, fake_api: FakeConvertAPI) -> None:
        fake_api.queue.append(error_response(429, "Too many requests", headers={"Retry-After": "2"}))

        result = ConvertAPIFileConverter().run(sources=[DOCX])

        assert len(result["output"]) == 1
        assert len(fake_api.requests) == 2
        assert fake_api.sleeps == [2.0]

    def test_retries_stop_after_max_retries(self, fake_api: FakeConvertAPI) -> None:
        fake_api.queue.extend(error_response(503, "Service unavailable") for _ in range(3))

        with pytest.raises(ConvertAPIError, match="HTTP 503") as error:
            ConvertAPIFileConverter(max_retries=2, raise_on_failure=True).run(sources=[DOCX])

        assert error.value.status_code == 503
        assert len(fake_api.requests) == 3
        assert fake_api.sleeps == [1.0, 2.0]

    @pytest.mark.parametrize(
        "exception",
        [httpx.ConnectError("refused"), httpx.ConnectTimeout("slow"), httpx.WriteError("broken pipe")],
    )
    def test_errors_before_the_request_arrives_are_retried(
        self, fake_api: FakeConvertAPI, exception: httpx.HTTPError
    ) -> None:
        fake_api.queue.append(exception)

        result = ConvertAPIFileConverter().run(sources=[DOCX])

        assert len(result["output"]) == 1
        assert len(fake_api.requests) == 2

    @pytest.mark.parametrize("exception", [httpx.ReadTimeout("slow"), httpx.RemoteProtocolError("disconnected")])
    def test_errors_after_the_request_arrived_are_not_retried(
        self, fake_api: FakeConvertAPI, exception: httpx.HTTPError
    ) -> None:
        fake_api.queue.append(exception)

        with pytest.raises(
            ConvertAPIError, match=f"Could not get a response from ConvertAPI .*{type(exception).__name__}"
        ):
            ConvertAPIFileConverter(raise_on_failure=True).run(sources=[DOCX])

        assert len(fake_api.requests) == 1

    def test_connection_errors_exhaust_retries(self, fake_api: FakeConvertAPI) -> None:
        fake_api.queue.extend([httpx.ConnectError("refused"), httpx.ConnectError("refused")])

        with pytest.raises(ConvertAPIError, match="ConnectError: refused") as error:
            ConvertAPIFileConverter(max_retries=1, raise_on_failure=True).run(sources=[DOCX])

        assert error.value.status_code is None
        assert fake_api.sleeps == [1.0]

    @pytest.mark.parametrize(
        ("retry_after", "delay"), [("999", 60.0), ("-3", 0.0), ("Wed, 21 Oct 2026 07:28:00 GMT", 1.0)]
    )
    def test_retry_after_values(self, fake_api: FakeConvertAPI, retry_after: str, delay: float) -> None:
        fake_api.queue.append(error_response(429, "Too many requests", headers={"Retry-After": retry_after}))

        ConvertAPIFileConverter().run(sources=[DOCX])

        assert fake_api.sleeps == [delay]


class TestAsync:
    @pytest.mark.asyncio
    async def test_run_async_matches_run(self, fake_api: FakeConvertAPI) -> None:
        sources = [DOCX, "https://example.com", ByteStream(data=b"<p>x</p>", mime_type="text/html")]
        converter = ConvertAPIFileConverter(parameters={"PageSize": "a4"})

        async_result = await converter.run_async(sources=sources, meta={"run": 1})
        async_paths = sorted(fake_api.paths)
        fake_api.requests.clear()
        sync_result = converter.run(sources=sources, meta={"run": 1})

        assert async_result == sync_result
        assert async_paths == sorted(fake_api.paths)

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("fake_api")
    async def test_concurrency_limit_and_order(self, monkeypatch: pytest.MonkeyPatch) -> None:
        in_flight = 0
        peak = 0

        async def slow_handler(request: httpx.Request) -> httpx.Response:
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1
            name = request.content.split(b'filename="')[1].split(b'"')[0].decode()
            return files_response((f"{name}.pdf", name.encode()))

        transport = httpx.MockTransport(slow_handler)
        monkeypatch.setattr(_api, "create_async_client", partial(_api.create_async_client.func, transport=transport))
        sources = [ByteStream(data=b"x", meta={"file_name": f"f{index}.docx"}) for index in range(7)]

        result = await ConvertAPIFileConverter(concurrency_limit=3).run_async(sources=sources)

        assert peak == 3
        assert [output.data for output in result["output"]] == [f"f{index}.docx".encode() for index in range(7)]

    @pytest.mark.asyncio
    async def test_failures_are_skipped(self, fake_api: FakeConvertAPI, caplog: pytest.LogCaptureFixture) -> None:
        fake_api.queue.append(error_response(400, "Invalid file", code=4000))

        with caplog.at_level(logging.WARNING):
            result = await ConvertAPIFileConverter(concurrency_limit=1).run_async(
                sources=[DOCX, Path("missing.docx"), TEST_FILES / "sample.xlsx"]
            )

        assert [output.meta["file_path"] for output in result["output"]] == [str(TEST_FILES / "sample.xlsx")]
        assert caplog.text.count("Skipping it") == 2

    @pytest.mark.asyncio
    async def test_raise_on_failure_raises_the_first_error_in_input_order(self, fake_api: FakeConvertAPI) -> None:
        converter = ConvertAPIFileConverter(raise_on_failure=True, concurrency_limit=1)
        fake_api.queue.append(error_response(400, "First is broken", code=4000))

        with pytest.raises(ConvertAPIError, match="First is broken"):
            await converter.run_async(sources=[DOCX, Path("missing.docx")])

        assert len(fake_api.requests) == 1

    @pytest.mark.asyncio
    async def test_retry(self, fake_api: FakeConvertAPI) -> None:
        fake_api.queue.append(error_response(429, "Too many requests", headers={"Retry-After": "1"}))

        result = await ConvertAPIFileConverter().run_async(sources=[DOCX])

        assert len(result["output"]) == 1
        assert fake_api.sleeps == [1.0]

    @pytest.mark.asyncio
    async def test_no_sources_and_type_check(self, fake_api: FakeConvertAPI) -> None:
        assert await ConvertAPIFileConverter().run_async(sources=[]) == {"output": []}
        with pytest.raises(TypeError):
            await ConvertAPIFileConverter().run_async(sources=[b"bytes"])  # type: ignore[list-item]  # runtime guard
        assert fake_api.requests == []
