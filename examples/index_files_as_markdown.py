# SPDX-FileCopyrightText: 2026-present UAB ConvertAPI <support@convertapi.com>
#
# SPDX-License-Identifier: Apache-2.0

# Converts Word, Excel, PowerPoint and PDF files to Markdown Documents, splits them and writes them to a
# document store. Needs a ConvertAPI token in CONVERTAPI_TOKEN. Run: python examples/index_files_as_markdown.py

from pathlib import Path

from haystack import Pipeline
from haystack.components.preprocessors import DocumentSplitter
from haystack.components.writers import DocumentWriter
from haystack.document_stores.in_memory import InMemoryDocumentStore

from haystack_integrations.components.converters.convertapi import ConvertAPIDocumentConverter

files = Path(__file__).resolve().parent.parent / "tests" / "test_files"
document_store = InMemoryDocumentStore()

pipeline = Pipeline()
pipeline.add_component("converter", ConvertAPIDocumentConverter())
pipeline.add_component("splitter", DocumentSplitter(split_by="passage", split_length=1))
pipeline.add_component("writer", DocumentWriter(document_store=document_store))
pipeline.connect("converter.documents", "splitter.documents")
pipeline.connect("splitter.documents", "writer.documents")

sources = [files / name for name in ("sample.docx", "sample.xlsx", "sample.pptx", "sample.pdf")]
result = pipeline.run({"converter": {"sources": sources}})

print(f"Wrote {result['writer']['documents_written']} chunks")
for document in document_store.filter_documents():
    print(f"{document.meta['file_path']:12} {document.content.strip()[:70]!r}")
