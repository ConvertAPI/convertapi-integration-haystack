# SPDX-FileCopyrightText: 2026-present UAB ConvertAPI <support@convertapi.com>
#
# SPDX-License-Identifier: Apache-2.0

import io
import logging
import zipfile
from pathlib import Path

import httpx
import pytest
from haystack import Document, Pipeline
from haystack.components.preprocessors import DocumentSplitter
from haystack.components.writers import DocumentWriter
from haystack.dataclasses import ByteStream
from haystack.document_stores.in_memory import InMemoryDocumentStore
from haystack.utils import Secret

from haystack_integrations.components.converters.convertapi import (
    ConvertAPIDocumentConverter,
    ConvertAPIError,
    ConvertAPIFileConverter,
)

from .conftest import TEST_FILES, UNIT_TOKEN, FakeConvertAPI, error_response, files_response

DOCX = TEST_FILES / "sample.docx"
PDF = TEST_FILES / "sample.pdf"
TYPE = "haystack_integrations.components.converters.convertapi.document_converter.ConvertAPIDocumentConverter"
MARKDOWN = b"# Quarterly report\r\n\r\n| Product | Units |\r\n| --- | --- |\r\n| Widgets | 42 |\r\n"


@pytest.fixture
def markdown_api(fake_api: FakeConvertAPI) -> FakeConvertAPI:
    fake_api.default = files_response(("sample.md", MARKDOWN))
    return fake_api


def _zip(*members: tuple[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in members:
            archive.writestr(name, data)
    return buffer.getvalue()


class TestInit:
    def test_defaults(self) -> None:
        converter = ConvertAPIDocumentConverter()

        assert converter.output_format == "md"
        assert converter.from_format is None
        assert converter.parameters == {}
        assert converter.api_key == Secret.from_env_var("CONVERTAPI_TOKEN")
        assert converter.store_full_path is False
        assert converter.raise_on_failure is False

    @pytest.mark.parametrize(("value", "expected"), [("md", "md"), ("Markdown", "md"), ("TXT", "txt"), ("text", "txt")])
    def test_output_format_aliases(self, value: str, expected: str) -> None:
        assert ConvertAPIDocumentConverter(value).output_format == expected  # type: ignore[arg-type]  # aliases

    @pytest.mark.parametrize("value", ["pdf", "html", "docx"])
    def test_invalid_output_format(self, value: str) -> None:
        with pytest.raises(ValueError, match="output_format must be 'md' or 'txt'"):
            ConvertAPIDocumentConverter(value)  # type: ignore[arg-type]  # checks the runtime guard

    def test_serialization_round_trip(self, monkeypatch: pytest.MonkeyPatch) -> None:
        converter = ConvertAPIDocumentConverter(
            "txt",
            from_format="pdf",
            parameters={"OcrLanguage": "de", "SplitPages": True},
            api_key=Secret.from_env_var("OTHER_TOKEN"),
            api_base_url="https://uk-v2.convertapi.com",
            timeout=300,
            max_retries=0,
            concurrency_limit=8,
            store_full_path=True,
            raise_on_failure=True,
        )

        data = converter.to_dict()

        assert data == {
            "type": TYPE,
            "init_parameters": {
                "output_format": "txt",
                "from_format": "pdf",
                "parameters": {"OcrLanguage": "de", "SplitPages": True},
                "api_key": {"type": "env_var", "env_vars": ["OTHER_TOKEN"], "strict": True},
                "api_base_url": "https://uk-v2.convertapi.com",
                "timeout": 300,
                "max_retries": 0,
                "concurrency_limit": 8,
                "store_full_path": True,
                "raise_on_failure": True,
            },
        }
        restored = ConvertAPIDocumentConverter.from_dict(data)
        assert restored.to_dict() == data
        monkeypatch.setenv("OTHER_TOKEN", "other")
        assert restored.api_key.resolve_value() == "other"

    def test_reserved_parameters_are_rejected(self) -> None:
        with pytest.raises(ValueError, match="set by the component"):
            ConvertAPIDocumentConverter(parameters={"StoreFile": True})

    def test_missing_token(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("CONVERTAPI_TOKEN", raising=False)

        with pytest.raises(ValueError, match="CONVERTAPI_TOKEN"):
            ConvertAPIDocumentConverter().warm_up()


class TestMarkdown:
    def test_markdown_document(self, markdown_api: FakeConvertAPI) -> None:
        result = ConvertAPIDocumentConverter().run(sources=[DOCX])

        assert str(markdown_api.requests[0].url) == "https://v2.convertapi.com/convert/docx/to/md"
        assert markdown_api.requests[0].headers["Authorization"] == f"Bearer {UNIT_TOKEN}"
        form = markdown_api.form()
        assert form["Images"] == "remove"
        assert form["UnsupportedTags"] == "Bypass"
        assert form["StoreFile"] == "false"
        assert form["File"][:2] == ("sample.docx", DOCX.read_bytes())
        assert result == {
            "documents": [
                Document(
                    content="# Quarterly report\n\n| Product | Units |\n| --- | --- |\n| Widgets | 42 |\n",
                    meta={"file_path": "sample.docx"},
                )
            ]
        }

    @pytest.mark.parametrize("name", ["Images", "images", " IMAGES "])
    def test_images_parameter_overrides_the_default(self, markdown_api: FakeConvertAPI, name: str) -> None:
        ConvertAPIDocumentConverter(parameters={name: "describe"}).run(sources=[DOCX])

        form = markdown_api.form()
        assert form[name.strip()] == "describe"
        assert [key for key in form if key.lower() == "images"] == [name.strip()]

    def test_unsupported_tags_default_can_be_overridden(self, markdown_api: FakeConvertAPI) -> None:
        ConvertAPIDocumentConverter(parameters={"unsupportedtags": "Drop"}).run(sources=[DOCX])

        form = markdown_api.form()
        assert form["unsupportedtags"] == "Drop"
        assert "UnsupportedTags" not in form
        assert form["Images"] == "remove"

    @pytest.mark.usefixtures("markdown_api")
    def test_full_path_is_kept_on_request(self) -> None:
        result = ConvertAPIDocumentConverter(store_full_path=True).run(sources=[str(DOCX)])

        assert result["documents"][0].meta == {"file_path": str(DOCX)}

    def test_metadata_merging(self, markdown_api: FakeConvertAPI) -> None:
        stream = ByteStream(
            data=b"<p>x</p>", meta={"file_path": "/site/page.html", "lang": "en"}, mime_type="text/html"
        )

        result = ConvertAPIDocumentConverter().run(
            sources=[stream, DOCX], meta=[{"lang": "de"}, {"file_path": "/archive/renamed.docx", "year": 2026}]
        )

        assert [document.meta for document in result["documents"]] == [
            {"file_path": "page.html", "lang": "de"},
            {"file_path": "/archive/renamed.docx", "year": 2026},
        ]
        assert markdown_api.paths == ["/convert/html/to/md", "/convert/docx/to/md"]

    def test_page_from_link_content_fetcher(self, markdown_api: FakeConvertAPI) -> None:
        page = ByteStream(
            data=b"<h1>Docs</h1>",
            meta={"url": "https://docs.example.com/guide", "content_type": "text/html"},
            mime_type="text/html",
        )

        result = ConvertAPIDocumentConverter().run(sources=[page])

        assert markdown_api.paths == ["/convert/html/to/md"]
        assert markdown_api.form()["File"][0] == "document.html"
        assert result["documents"][0].meta == {"url": "https://docs.example.com/guide", "content_type": "text/html"}

    def test_zip_result_is_searched_for_markdown(self, fake_api: FakeConvertAPI) -> None:
        archive = _zip(("images/image1.png", b"png"), ("demo.md", b"# Demo\r\n\r\n![](images/image1.png)"))
        fake_api.queue.append(files_response(("demo.zip", archive)))

        result = ConvertAPIDocumentConverter(parameters={"Images": "extract"}).run(sources=[DOCX])

        assert result["documents"][0].content == "# Demo\n\n![](images/image1.png)"

    def test_unreadable_zip(self, fake_api: FakeConvertAPI) -> None:
        fake_api.queue.append(files_response(("demo.zip", b"not a zip")))

        with pytest.raises(ConvertAPIError, match="ZIP file that cannot be read"):
            ConvertAPIDocumentConverter(raise_on_failure=True).run(sources=[DOCX])

    def test_result_without_text(self, fake_api: FakeConvertAPI, caplog: pytest.LogCaptureFixture) -> None:
        fake_api.queue.extend(
            [files_response(("sample.pdf", b"%PDF")), files_response(("a.zip", _zip(("a.png", b"x"))))]
        )

        with caplog.at_level(logging.WARNING):
            assert ConvertAPIDocumentConverter().run(sources=[DOCX]) == {"documents": []}
        assert "returned no md file" in caplog.text
        assert "(it returned: sample.pdf)" in caplog.text

        with pytest.raises(ConvertAPIError, match="returned no md file"):
            ConvertAPIDocumentConverter(raise_on_failure=True).run(sources=[DOCX])

    def test_empty_text_gives_an_empty_document(
        self, fake_api: FakeConvertAPI, caplog: pytest.LogCaptureFixture
    ) -> None:
        fake_api.queue.append(files_response(("blank.md", b"\xef\xbb\xbf \r\n")))

        with caplog.at_level(logging.WARNING):
            result = ConvertAPIDocumentConverter().run(sources=[DOCX])

        assert result["documents"][0].content == " \n"
        assert "found no text" in caplog.text

    def test_url_sources_are_not_supported(self, fake_api: FakeConvertAPI, caplog: pytest.LogCaptureFixture) -> None:
        with caplog.at_level(logging.WARNING):
            assert ConvertAPIDocumentConverter().run(sources=["https://example.com"]) == {"documents": []}

        assert "LinkContentFetcher" in caplog.text
        with pytest.raises(ValueError, match="is a URL, not a file"):
            ConvertAPIDocumentConverter(raise_on_failure=True).run(sources=["https://example.com"])
        assert fake_api.requests == []

    def test_error_response(self, fake_api: FakeConvertAPI) -> None:
        fake_api.queue.append(
            error_response(
                400,
                "Parameter validation error.",
                code=4000,
                invalid={"SourceFormat, DestinationFormat": ["Unsupported conversion odt -> md"]},
            )
        )

        with pytest.raises(ConvertAPIError, match="Unsupported conversion odt -> md") as error:
            ConvertAPIDocumentConverter(from_format="odt", raise_on_failure=True).run(sources=[DOCX])

        assert error.value.code == 4000
        assert fake_api.paths == ["/convert/odt/to/md"]


class TestText:
    def test_text_document_has_no_images_default(self, fake_api: FakeConvertAPI) -> None:
        fake_api.queue.append(files_response(("sample.txt", b"Quarterly report\r\nWidgets 42")))

        result = ConvertAPIDocumentConverter("txt", parameters={"OcrMode": "force"}).run(sources=[PDF])

        assert fake_api.paths == ["/convert/pdf/to/txt"]
        form = fake_api.form()
        assert "Images" not in form
        assert "UnsupportedTags" not in form
        assert form["OcrMode"] == "force"
        assert result["documents"][0].content == "Quarterly report\nWidgets 42"

    def test_pages_are_joined_with_form_feeds(self, fake_api: FakeConvertAPI) -> None:
        fake_api.queue.append(
            files_response(("demo-1.txt", b"Page one"), ("demo-2.txt", b"Page two"), ("demo-3.txt", b"Page three"))
        )

        result = ConvertAPIDocumentConverter("txt", parameters={"SplitPages": True}).run(sources=[PDF])

        [document] = result["documents"]
        assert document.content == "Page one\fPage two\fPage three"
        assert fake_api.form()["SplitPages"] == "true"

    def test_image_ocr(self, fake_api: FakeConvertAPI) -> None:
        fake_api.queue.append(files_response(("scan.txt", b"Widgets 42")))

        result = ConvertAPIDocumentConverter("txt").run(sources=[ByteStream(data=b"\x89PNG", mime_type="image/png")])

        assert fake_api.paths == ["/convert/png/to/txt"]
        assert result["documents"][0].content == "Widgets 42"


class TestAsync:
    @pytest.mark.asyncio
    @pytest.mark.usefixtures("markdown_api")
    async def test_run_async_matches_run(self) -> None:
        sources: list[str | Path | ByteStream] = [DOCX, PDF, ByteStream(data=b"<p>x</p>", mime_type="text/html")]
        converter = ConvertAPIDocumentConverter()

        async_result = await converter.run_async(sources=sources, meta={"run": 1})
        sync_result = converter.run(sources=sources, meta={"run": 1})

        assert async_result == sync_result
        assert len(async_result["documents"]) == 3

    @pytest.mark.asyncio
    async def test_failures(self, markdown_api: FakeConvertAPI, caplog: pytest.LogCaptureFixture) -> None:
        markdown_api.queue.append(files_response(("sample.pdf", b"%PDF")))
        converter = ConvertAPIDocumentConverter(concurrency_limit=1)

        with caplog.at_level(logging.WARNING):
            result = await converter.run_async(sources=[DOCX, "https://example.com", PDF])

        assert [document.meta["file_path"] for document in result["documents"]] == ["sample.pdf"]
        assert caplog.text.count("Skipping it") == 2

        converter = ConvertAPIDocumentConverter(raise_on_failure=True)
        with pytest.raises(ValueError, match="is a URL"):
            await converter.run_async(sources=[DOCX, "https://example.com"])

    @pytest.mark.asyncio
    async def test_no_sources(self, fake_api: FakeConvertAPI) -> None:
        assert await ConvertAPIDocumentConverter().run_async(sources=[]) == {"documents": []}
        assert fake_api.requests == []


class TestPipeline:
    @pytest.mark.usefixtures("markdown_api")
    def test_indexing_pipeline(self) -> None:
        store = InMemoryDocumentStore()
        pipeline = Pipeline()
        pipeline.add_component("converter", ConvertAPIDocumentConverter())
        pipeline.add_component("splitter", DocumentSplitter(split_by="passage", split_length=1))
        pipeline.add_component("writer", DocumentWriter(document_store=store))
        pipeline.connect("converter.documents", "splitter.documents")
        pipeline.connect("splitter.documents", "writer.documents")

        result = pipeline.run({"converter": {"sources": [DOCX]}})

        assert result["writer"]["documents_written"] == 2
        assert [document.content.strip() for document in store.filter_documents()] == [
            "# Quarterly report",
            "| Product | Units |\n| --- | --- |\n| Widgets | 42 |",
        ]

    def test_file_converter_output_is_routed_by_mime_type(self, fake_api: FakeConvertAPI) -> None:
        fake_api.queue.extend(
            [
                files_response(("sample.pdf", b"%PDF-docx")),
                files_response(("example_com.pdf", b"%PDF-web")),
                files_response(("sample.md", b"# From the Word file")),
                files_response(("example_com.md", b"# From the web page")),
            ]
        )
        pipeline = Pipeline()
        pipeline.add_component("to_pdf", ConvertAPIFileConverter("pdf"))
        pipeline.add_component("to_markdown", ConvertAPIDocumentConverter())
        pipeline.connect("to_pdf.output", "to_markdown.sources")

        result = pipeline.run({"to_pdf": {"sources": [DOCX, "https://example.com"]}})

        # The PDFs keep their sources' provenance (file_path, url) but are converted as PDFs.
        assert fake_api.paths == [
            "/convert/docx/to/pdf",
            "/convert/html/to/pdf",
            "/convert/pdf/to/md",
            "/convert/pdf/to/md",
        ]
        assert [part["File"][:2] for part in (fake_api.form(2), fake_api.form(3))] == [
            ("sample.pdf", b"%PDF-docx"),
            ("document.pdf", b"%PDF-web"),
        ]
        assert [(document.content, document.meta) for document in result["to_markdown"]["documents"]] == [
            ("# From the Word file", {"file_path": "sample.docx"}),
            ("# From the web page", {"url": "https://example.com"}),
        ]

    def test_pipeline_serialization(self) -> None:
        pipeline = Pipeline()
        pipeline.add_component("converter", ConvertAPIDocumentConverter("txt", parameters={"OcrLanguage": "lt"}))

        restored = Pipeline.loads(pipeline.dumps())

        converter = restored.get_component("converter")
        assert isinstance(converter, ConvertAPIDocumentConverter)
        assert converter.to_dict() == pipeline.get_component("converter").to_dict()

    def test_transport_errors_are_reported_per_source(
        self, fake_api: FakeConvertAPI, caplog: pytest.LogCaptureFixture
    ) -> None:
        fake_api.queue.append(httpx.ReadTimeout("timed out"))

        with caplog.at_level(logging.WARNING):
            assert ConvertAPIDocumentConverter().run(sources=[DOCX]) == {"documents": []}

        assert "Could not get a response from ConvertAPI" in caplog.text
