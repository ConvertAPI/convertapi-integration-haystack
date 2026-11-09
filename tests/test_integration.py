# SPDX-FileCopyrightText: 2026-present UAB ConvertAPI <support@convertapi.com>
#
# SPDX-License-Identifier: Apache-2.0

# These tests call the live ConvertAPI service and use about 20 conversions per run. They need an API token in
# the CONVERTAPI_TOKEN environment variable; scripts/with-token.sh sets it from a file without printing it.

import os

import pytest
from haystack import Pipeline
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

from .conftest import TEST_FILES

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("CONVERTAPI_TOKEN"), reason="CONVERTAPI_TOKEN is not set"),
]

HTML = TEST_FILES / "sample.html"


def _assert_sample_text(text: str) -> None:
    assert "Quarterly report" in text
    assert "Widgets" in text
    assert "42" in text
    assert "Gadgets" in text


class TestFileConverter:
    def test_docx_to_pdf(self) -> None:
        source = TEST_FILES / "sample.docx"

        [pdf] = ConvertAPIFileConverter(raise_on_failure=True).run(sources=[source])["output"]

        assert pdf.data.startswith(b"%PDF-")
        assert pdf.mime_type == "application/pdf"
        assert pdf.meta == {"file_path": str(source)}

    def test_html_bytestream_to_pdf_with_parameters(self) -> None:
        source = ByteStream(data=HTML.read_bytes(), mime_type="text/html", meta={"origin": "test"})

        [pdf] = ConvertAPIFileConverter(parameters={"PageSize": "a4"}, raise_on_failure=True).run(sources=[source])[
            "output"
        ]

        assert pdf.data.startswith(b"%PDF-")
        assert pdf.meta == {"origin": "test"}

    def test_web_page_to_pdf(self) -> None:
        [pdf] = ConvertAPIFileConverter(raise_on_failure=True).run(sources=["https://example.com"])["output"]

        assert pdf.data.startswith(b"%PDF-")
        assert pdf.meta == {"url": "https://example.com"}

    def test_pdf_to_one_image_per_page(self) -> None:
        outputs = ConvertAPIFileConverter("png", raise_on_failure=True).run(sources=[TEST_FILES / "sample.pdf"])[
            "output"
        ]

        assert len(outputs) >= 1
        assert all(output.data.startswith(b"\x89PNG") and output.mime_type == "image/png" for output in outputs)

    def test_regional_endpoint(self) -> None:
        converter = ConvertAPIFileConverter(api_base_url="https://eu-v2.convertapi.com", raise_on_failure=True)

        [pdf] = converter.run(sources=[TEST_FILES / "sample.xlsx"])["output"]

        assert pdf.data.startswith(b"%PDF-")

    @pytest.mark.asyncio
    async def test_run_async_keeps_input_order(self) -> None:
        sources = [TEST_FILES / "sample.docx", TEST_FILES / "sample.pptx", TEST_FILES / "sample.xlsx"]

        result = await ConvertAPIFileConverter(concurrency_limit=3, raise_on_failure=True).run_async(sources=sources)

        assert [output.meta["file_path"] for output in result["output"]] == [str(source) for source in sources]
        assert all(output.data.startswith(b"%PDF-") for output in result["output"])

    def test_unsupported_conversion(self) -> None:
        with pytest.raises(ConvertAPIError, match="Unsupported conversion docx -> mp3") as error:
            ConvertAPIFileConverter("mp3", raise_on_failure=True).run(sources=[TEST_FILES / "sample.docx"])

        assert error.value.status_code == 400

    def test_invalid_token(self) -> None:
        converter = ConvertAPIFileConverter(api_key=Secret.from_token("not-a-real-token"), raise_on_failure=True)

        with pytest.raises(ConvertAPIError, match="HTTP 401") as error:
            converter.run(sources=[HTML])

        assert error.value.status_code == 401


class TestDocumentConverter:
    @pytest.mark.parametrize("name", ["sample.docx", "sample.xlsx", "sample.pptx", "sample.pdf", "sample.html"])
    def test_markdown(self, name: str) -> None:
        [document] = ConvertAPIDocumentConverter(raise_on_failure=True).run(sources=[TEST_FILES / name])["documents"]

        _assert_sample_text(document.content)
        assert "| Widgets" in document.content  # the table is a Markdown table
        assert "\r\n" not in document.content
        assert document.meta == {"file_path": name}

    def test_text_from_pdf(self) -> None:
        [document] = ConvertAPIDocumentConverter("txt", raise_on_failure=True).run(sources=[TEST_FILES / "sample.pdf"])[
            "documents"
        ]

        _assert_sample_text(document.content)

    def test_ocr_of_an_image(self) -> None:
        [image] = ConvertAPIFileConverter("png", raise_on_failure=True).run(sources=[HTML])["output"]

        [document] = ConvertAPIDocumentConverter("txt", raise_on_failure=True).run(sources=[image])["documents"]

        assert "Widgets" in document.content
        assert "Quarterly" in document.content

    def test_web_page_to_pdf_to_markdown(self) -> None:
        pipeline = Pipeline()
        pipeline.add_component("to_pdf", ConvertAPIFileConverter("pdf", raise_on_failure=True))
        pipeline.add_component("to_markdown", ConvertAPIDocumentConverter(raise_on_failure=True))
        pipeline.connect("to_pdf.output", "to_markdown.sources")

        result = pipeline.run({"to_pdf": {"sources": ["https://example.com", TEST_FILES / "sample.docx"]}})

        web, word = result["to_markdown"]["documents"]
        assert "documentation examples" in web.content
        assert web.meta == {"url": "https://example.com"}
        _assert_sample_text(word.content)
        assert word.meta == {"file_path": "sample.docx"}

    def test_indexing_pipeline(self) -> None:
        store = InMemoryDocumentStore()
        pipeline = Pipeline()
        pipeline.add_component("converter", ConvertAPIDocumentConverter(raise_on_failure=True))
        pipeline.add_component("splitter", DocumentSplitter(split_by="passage", split_length=1))
        pipeline.add_component("writer", DocumentWriter(document_store=store))
        pipeline.connect("converter.documents", "splitter.documents")
        pipeline.connect("splitter.documents", "writer.documents")

        result = pipeline.run(
            {"converter": {"sources": [TEST_FILES / "sample.docx", TEST_FILES / "sample.pdf"], "meta": {"team": "qa"}}}
        )

        assert result["writer"]["documents_written"] >= 4
        documents = store.filter_documents()
        assert {document.meta["file_path"] for document in documents} == {"sample.docx", "sample.pdf"}
        assert all(document.meta["team"] == "qa" for document in documents)
        assert any("Widgets" in document.content for document in documents)

    @pytest.mark.asyncio
    async def test_run_async(self) -> None:
        sources = [TEST_FILES / "sample.docx", TEST_FILES / "sample.html"]

        result = await ConvertAPIDocumentConverter(raise_on_failure=True).run_async(sources=sources)

        assert [document.meta["file_path"] for document in result["documents"]] == ["sample.docx", "sample.html"]
        for document in result["documents"]:
            _assert_sample_text(document.content)
