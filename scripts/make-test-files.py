# SPDX-FileCopyrightText: 2026-present UAB ConvertAPI <support@convertapi.com>
#
# SPDX-License-Identifier: Apache-2.0

"""
Regenerate the Office and PDF test files from tests/test_files/sample.html with ConvertAPI.

Run with scripts/with-token.sh .venv/bin/python scripts/make-test-files.py (costs a few conversions).
"""

from pathlib import Path

from haystack_integrations.components.converters.convertapi import ConvertAPIFileConverter

FILES = Path(__file__).resolve().parent.parent / "tests" / "test_files"
html = FILES / "sample.html"

for to_format in ("docx", "xlsx", "pdf"):
    [output] = ConvertAPIFileConverter(to_format, raise_on_failure=True).run(sources=[html])["output"]
    (FILES / f"sample.{to_format}").write_bytes(output.data)
    print(f"sample.{to_format}: {len(output.data)} bytes, {output.mime_type}")

[pptx] = ConvertAPIFileConverter("pptx", raise_on_failure=True).run(sources=[FILES / "sample.pdf"])["output"]
(FILES / "sample.pptx").write_bytes(pptx.data)
print(f"sample.pptx: {len(pptx.data)} bytes, {pptx.mime_type}")
