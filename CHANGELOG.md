# Changelog

## 0.1.0 (unreleased)

First release.

- `ConvertAPIDocumentConverter`: converts PDF, Word, Excel, PowerPoint and HTML files to Markdown Documents, or files and images to plain text with OCR. Images and HTML tags that Markdown cannot express are removed by default.
- `ConvertAPIFileConverter`: converts files and web pages to any format ConvertAPI supports and returns ByteStreams.
- Both: `run` and `run_async` with a concurrency limit, `to_dict`/`from_dict`, regional endpoints, conversion parameters, skip-or-raise failure handling, and retries only where ConvertAPI has not started the conversion.
- Works with Haystack 2.23 and later, 3.x included, on Python 3.11 to 3.15.
