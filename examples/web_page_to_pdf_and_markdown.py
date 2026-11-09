# SPDX-FileCopyrightText: 2026-present UAB ConvertAPI <support@convertapi.com>
#
# SPDX-License-Identifier: Apache-2.0

# Renders a web page and a Word file to PDF with ConvertAPIFileConverter, saves the PDFs, and turns them into
# Markdown Documents with ConvertAPIDocumentConverter. Needs a ConvertAPI token in CONVERTAPI_TOKEN.
# Run: python examples/web_page_to_pdf_and_markdown.py

from pathlib import Path

from haystack import Pipeline

from haystack_integrations.components.converters.convertapi import (
    ConvertAPIDocumentConverter,
    ConvertAPIFileConverter,
)

files = Path(__file__).resolve().parent.parent / "tests" / "test_files"
output = Path("examples-output")
output.mkdir(exist_ok=True)

pipeline = Pipeline()
pipeline.add_component("to_pdf", ConvertAPIFileConverter("pdf", parameters={"PageSize": "a4"}))
pipeline.add_component("to_markdown", ConvertAPIDocumentConverter())
pipeline.connect("to_pdf.output", "to_markdown.sources")

result = pipeline.run(
    {"to_pdf": {"sources": ["https://example.com", files / "sample.docx"]}},
    include_outputs_from={"to_pdf"},
)

for index, pdf in enumerate(result["to_pdf"]["output"]):
    path = output / f"output-{index}.pdf"
    path.write_bytes(pdf.data)
    print(f"Saved {path} ({len(pdf.data)} bytes) from {pdf.meta}")
for document in result["to_markdown"]["documents"]:
    print(f"\n{document.meta}\n{document.content[:300]}")
