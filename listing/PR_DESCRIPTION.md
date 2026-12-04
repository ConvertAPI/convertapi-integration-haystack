Title: Add ConvertAPI integration page

---

This adds a page for [convertapi-haystack](https://github.com/ConvertAPI/convertapi-integration-haystack), the Haystack integration we build and maintain at [ConvertAPI](https://www.convertapi.com). It gives Haystack two converters backed by our file conversion API, so people can turn Office files, PDFs and web pages into Documents without running LibreOffice, a browser or an OCR engine themselves.

What's in it:

- `integrations/convertapi.md`, written from your draft template, type Data Ingestion.
- `logos/convertapi.svg`, our logo.

The package:

- `ConvertAPIDocumentConverter` turns PDF, Word, Excel, PowerPoint and HTML files into Markdown Documents that keep their headings and tables, or into plain text with OCR for scanned PDFs and images.
- `ConvertAPIFileConverter` converts files and web pages to other formats and returns ByteStreams, for example Office files and web pages to PDF, so its output plugs into `PyPDFToDocument` and other converters.
- Built from your [custom-component template](https://github.com/deepset-ai/custom-component) and published on [PyPI](https://pypi.org/project/convertapi-haystack/) under Apache-2.0. Both components have `run_async`, serialize with `to_dict`/`from_dict`, keep each source's metadata, and work with Haystack 2.23 and later, 3.x included.

Testing: the code examples on the page run as written against our live API. The package has 143 unit tests, which pass on Haystack 3.4.1, 2.31.1 and 2.23.0, and 18 integration tests against the live API, which pass on 3.4.1 and 2.31.1.

If something on the page should change, just let me know.
