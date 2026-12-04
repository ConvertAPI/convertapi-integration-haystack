---
layout: integration
name: ConvertAPI
description: Convert PDF, Word, Excel, PowerPoint and HTML files to Markdown Documents, and Office files and web pages to PDF, with ConvertAPI in Haystack pipelines.
authors:
    - name: ConvertAPI
      socials:
        github: ConvertAPI
        twitter: ConvertAPI_
        linkedin: https://www.linkedin.com/company/convertapi/
pypi: https://pypi.org/project/convertapi-haystack/
repo: https://github.com/ConvertAPI/convertapi-integration-haystack
type: Data Ingestion
report_issue: https://github.com/ConvertAPI/convertapi-integration-haystack/issues
logo: /logos/convertapi.svg
version: Haystack 2.0
toc: true
---

**Table of Contents**

- [Overview](#overview)
- [Installation](#installation)
- [Usage](#usage)
  - [Index files as Markdown](#index-files-as-markdown)
  - [Convert Office files and web pages to PDF](#convert-office-files-and-web-pages-to-pdf)
  - [Async usage](#async-usage)
- [License](#license)

## Overview

[ConvertAPI](https://www.convertapi.com) is a file conversion API with 300+ conversions. `convertapi-haystack` brings it to Haystack with two components:

- **`ConvertAPIDocumentConverter`** turns PDF, Word, Excel, PowerPoint and HTML files into Markdown Documents that keep their headings and tables, so they split and embed well. With `output_format="txt"` it extracts plain text instead, with OCR for scanned PDFs and PNG, JPG and TIFF images.
- **`ConvertAPIFileConverter`** converts files and web pages to another format and returns `ByteStream`s: Word, Excel and PowerPoint files to pixel-perfect PDFs, HTML and web pages to PDF, PDF to Word or images, and [any other conversion](https://www.convertapi.com/conversions) ConvertAPI offers.

Conversion runs on ConvertAPI's servers, so there is no office suite, browser or OCR engine to install or scale next to your pipeline. Both components support `run` and `run_async`, accept local paths and `ByteStream`s, keep each source's metadata, and work with Haystack 2.23 or later, 3.x included.

## Installation

```bash
pip install convertapi-haystack
```

Sign up at [convertapi.com](https://www.convertapi.com/a/signup), copy your API token from the [Authentication page](https://www.convertapi.com/a/auth), and set it as the `CONVERTAPI_TOKEN` environment variable:

```bash
export CONVERTAPI_TOKEN="your-api-token"
```

## Usage

### Index files as Markdown

This pipeline converts Word, Excel, PowerPoint and PDF files to Markdown, splits them into passages and writes them to a Document Store:

```python
from pathlib import Path

from haystack import Pipeline
from haystack.components.preprocessors import DocumentSplitter
from haystack.components.writers import DocumentWriter
from haystack.document_stores.in_memory import InMemoryDocumentStore
from haystack_integrations.components.converters.convertapi import ConvertAPIDocumentConverter

document_store = InMemoryDocumentStore()

pipeline = Pipeline()
pipeline.add_component("converter", ConvertAPIDocumentConverter())
pipeline.add_component("splitter", DocumentSplitter(split_by="passage", split_length=3))
pipeline.add_component("writer", DocumentWriter(document_store=document_store))
pipeline.connect("converter.documents", "splitter.documents")
pipeline.connect("splitter.documents", "writer.documents")

pipeline.run(
    {"converter": {"sources": [Path("report.docx"), Path("figures.xlsx"), Path("slides.pptx"), Path("paper.pdf")]}}
)
print(document_store.count_documents())
```

Pass ConvertAPI's conversion options in `parameters`, for example `ConvertAPIDocumentConverter(parameters={"Images": "describe"})` to replace images with AI descriptions, or `ConvertAPIDocumentConverter("txt", parameters={"OcrLanguage": "de"})` for German OCR.

### Convert Office files and web pages to PDF

`ConvertAPIFileConverter` uploads local files and `ByteStream`s and has ConvertAPI render `http(s)://` URLs in a browser. Its output connects to any component that reads `ByteStream`s, such as `ConvertAPIDocumentConverter` or `PyPDFToDocument`:

```python
from pathlib import Path

from haystack import Pipeline
from haystack_integrations.components.converters.convertapi import (
    ConvertAPIDocumentConverter,
    ConvertAPIFileConverter,
)

pipeline = Pipeline()
pipeline.add_component("to_pdf", ConvertAPIFileConverter(to_format="pdf"))
pipeline.add_component("to_markdown", ConvertAPIDocumentConverter())
pipeline.connect("to_pdf.output", "to_markdown.sources")

result = pipeline.run(
    {"to_pdf": {"sources": [Path("contract.docx"), "https://haystack.deepset.ai"]}},
    include_outputs_from={"to_pdf"},
)
print(result["to_pdf"]["output"])  # PDF ByteStreams, with each source's file_path or url in meta
print(result["to_markdown"]["documents"])
```

### Async usage

`run_async` sends up to `concurrency_limit` requests at a time, and both components work in an `AsyncPipeline`:

```python
import asyncio
from pathlib import Path

from haystack_integrations.components.converters.convertapi import ConvertAPIDocumentConverter


async def main():
    converter = ConvertAPIDocumentConverter(concurrency_limit=10)
    result = await converter.run_async(sources=sorted(Path("docs").glob("*.pdf")))
    print(len(result["documents"]))


asyncio.run(main())
```

See the [README](https://github.com/ConvertAPI/convertapi-integration-haystack#readme) for regional endpoints, retries and error handling.

## License

`convertapi-haystack` is distributed under the [Apache-2.0 License](https://github.com/ConvertAPI/convertapi-integration-haystack/blob/main/LICENSE).
