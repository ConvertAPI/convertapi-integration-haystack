# SPDX-FileCopyrightText: 2026-present UAB ConvertAPI <support@convertapi.com>
#
# SPDX-License-Identifier: Apache-2.0

import io
import os
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Literal, Self

from haystack import Document, component, default_from_dict, default_to_dict, logging
from haystack.components.converters.utils import normalize_metadata
from haystack.dataclasses import ByteStream
from haystack.utils import Secret, deserialize_secrets_inplace

from haystack_integrations.components.converters.convertapi import _api
from haystack_integrations.components.converters.convertapi.errors import ConvertAPIError

logger = logging.getLogger(__name__)

_OUTPUT_FORMATS = {"md": "md", "markdown": "md", "txt": "txt", "text": "txt"}
# Conversion parameters for Markdown output that the user's `parameters` can override.
_MARKDOWN_DEFAULTS = {"Images": "remove", "UnsupportedTags": "Bypass"}


@component
class ConvertAPIDocumentConverter:
    """
    Converts files to Haystack Documents with ConvertAPI, as Markdown or plain text.

    [ConvertAPI](https://www.convertapi.com) turns files into text that keeps their structure:

    - Markdown (`output_format="md"`, the default) from PDF, Word, Excel, PowerPoint and HTML files, legacy `.doc`,
      `.xls` and `.ppt` included. Headings stay headings and tables become Markdown tables, so the text splits
      well, for example with `MarkdownHeaderSplitter`.
    - Plain text (`output_format="txt"`) from PDF, Word, PowerPoint, RTF, ODT, Pages and HTML files, and from images
      (PNG, JPG and TIFF) with OCR. Scanned PDFs are OCRed automatically.

    See the [list of conversions](https://www.convertapi.com/conversions) for every supported input.

    Each source becomes one request to ConvertAPI's `/convert/{from}/to/{md|txt}` endpoint and one Document. A
    `Path`, or a string, is a local file whose extension is the input format. A `ByteStream`'s input format is its
    MIME type, else the extension of `file_path` or `file_name` in its metadata, else the extension of a `url` in its
    metadata, so the output of another converter (a PDF that keeps the `file_path` of the original `.docx`) is read as
    what it is now. To convert web pages, fetch them with `LinkContentFetcher` first and pass on its ByteStreams, or
    render them with `ConvertAPIFileConverter` first.

    If a conversion returns several text files, for example one per page with the `SplitPages` parameter, the
    Document's content joins them with form feeds (`\\f`), which `DocumentSplitter` treats as page breaks. A ZIP
    result, as with `Images=extract`, is searched for the text file. Line endings are normalized to `\\n`.

    Two Markdown defaults keep Documents clean for retrieval, and `parameters` can override either:

    - Images are removed (`Images=remove`), because embedded base64 images bloat Documents. Set
      `parameters={"Images": "describe"}` to replace each image with an AI description of it instead.
    - HTML tags that Markdown cannot express, such as `<button>` or `<svg>`, are removed while their text is kept
      (`UnsupportedTags=Bypass`). Converters for other input formats ignore this parameter.

    Converted files are returned in the response and not stored by ConvertAPI (`StoreFile=false`).

    ### Usage example

    ```python
    from pathlib import Path

    from haystack_integrations.components.converters.convertapi import ConvertAPIDocumentConverter

    # Reads the API token from the CONVERTAPI_TOKEN environment variable.
    converter = ConvertAPIDocumentConverter()
    result = converter.run(sources=[Path("report.docx"), Path("figures.xlsx")])
    documents = result["documents"]
    print(documents[0].content)
    # # Quarterly report
    # ...
    ```
    """

    def __init__(
        self,
        output_format: Literal["md", "txt"] = "md",
        *,
        from_format: str | None = None,
        parameters: dict[str, Any] | None = None,
        api_key: Secret = Secret.from_env_var(_api.TOKEN_ENV_VAR),
        api_base_url: str = _api.DEFAULT_API_BASE_URL,
        timeout: float = _api.DEFAULT_TIMEOUT,
        max_retries: int = 3,
        concurrency_limit: int = 5,
        store_full_path: bool = False,
        raise_on_failure: bool = False,
    ) -> None:
        """
        Create a ConvertAPI document converter.

        :param output_format: `md` for Markdown or `txt` for plain text.
        :param from_format: The input format to use for every source instead of detecting it, for example `file` to
            use ConvertAPI's universal converter.
        :param parameters: Conversion parameters sent with every request, named as in ConvertAPI's documentation
            for the converter, for example `{"PageRange": "1-10"}`, `{"Images": "describe"}` for Markdown or
            `{"OcrLanguage": "de"}` for text. Values must be strings, numbers or booleans. `File`, `Files`, `Url`,
            `StoreFile`, `Secret` and `Token` are set by the component and cannot be passed here.
        :param api_key: The ConvertAPI API token. Read from the `CONVERTAPI_TOKEN` environment variable by
            default. Get a token at https://www.convertapi.com/a/auth.
        :param api_base_url: The ConvertAPI endpoint. Use a regional one, such as `https://eu-v2.convertapi.com`,
            to keep files in a region: https://www.convertapi.com/docs/servers-location.
        :param timeout: The timeout of each request in seconds. ConvertAPI stops most conversions after 900 seconds
            (the `Timeout` conversion parameter), so the default leaves a margin above that.
        :param max_retries: How many times a request is retried when ConvertAPI answers 408, 429 or 503, or cannot
            be reached. Other failures are not retried, so a file is never converted, and charged for, twice.
        :param concurrency_limit: The maximum number of requests in flight during `run_async`. Has no effect on
            `run`, which converts one source at a time.
        :param store_full_path: If `True`, a local source's full path is stored in the Document's `file_path`
            metadata. If `False`, only the file name is stored.
        :param raise_on_failure: If `True`, a source that cannot be converted raises an error. If `False`, it is
            logged as a warning and skipped, and the other sources are still converted.
        :raises TypeError: If `parameters` or one of its values has an unsupported type.
        :raises ValueError: If the output format, a parameter, the URL or a limit is invalid.
        """
        normalized = _api.normalize_format(output_format, "output_format")
        if normalized not in _OUTPUT_FORMATS:
            msg = f"output_format must be 'md' or 'txt', got {output_format!r}"
            raise ValueError(msg)
        self.output_format = _OUTPUT_FORMATS[normalized]
        self.from_format = _api.normalize_format(from_format, "from_format")
        self.parameters = _api.validate_parameters(parameters)
        self.api_key = api_key
        self.api_base_url = _api.validate_api_base_url(api_base_url)
        _api.validate_limits(timeout=timeout, max_retries=max_retries, concurrency_limit=concurrency_limit)
        self.timeout = timeout
        self.max_retries = max_retries
        self.concurrency_limit = concurrency_limit
        self.store_full_path = store_full_path
        self.raise_on_failure = raise_on_failure

        effective = dict(self.parameters)
        if self.output_format == "md":
            for name, value in _MARKDOWN_DEFAULTS.items():
                if not _api.has_parameter(effective, name):
                    effective[name] = value
        self._fields = _api.form_fields(effective)
        self._settings: _api.Settings | None = None

    def warm_up(self) -> None:
        """
        Resolve the API token.

        Called by pipelines before they run, and by `run` and `run_async` if it has not been called yet.

        :raises ValueError: If the API token is not set.
        """
        self._resolve_settings()

    def _resolve_settings(self) -> _api.Settings:
        if self._settings is None:
            self._settings = _api.resolve_settings(
                self.api_key, api_base_url=self.api_base_url, timeout=self.timeout, max_retries=self.max_retries
            )
        return self._settings

    def to_dict(self) -> dict[str, Any]:
        """
        Serialize this component to a dictionary.

        :returns: The serialized component.
        """
        return default_to_dict(
            self,
            output_format=self.output_format,
            from_format=self.from_format,
            parameters=self.parameters,
            api_key=self.api_key.to_dict(),
            api_base_url=self.api_base_url,
            timeout=self.timeout,
            max_retries=self.max_retries,
            concurrency_limit=self.concurrency_limit,
            store_full_path=self.store_full_path,
            raise_on_failure=self.raise_on_failure,
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        """
        Deserialize this component from a dictionary.

        :param data: The dictionary created by `to_dict`.
        :returns: The deserialized component.
        """
        # Haystack 2.x does not deserialize Secrets in default_from_dict, so do it here, on a copy of the input.
        init_parameters = dict(data.get("init_parameters", {}))
        deserialize_secrets_inplace(init_parameters, keys=["api_key"])
        return default_from_dict(cls, {**data, "init_parameters": init_parameters})

    @component.output_types(documents=list[Document])
    def run(
        self,
        sources: list[str | Path | ByteStream],
        meta: dict[str, Any] | list[dict[str, Any]] | None = None,
    ) -> dict[str, list[Document]]:
        """
        Convert files to Documents with ConvertAPI, one at a time.

        :param sources: Local file paths and `ByteStream` objects, as described in the class documentation.
        :param meta: Metadata to add to the Documents. A single dictionary is added to every Document; a list must
            have one dictionary per source. It takes precedence over the metadata taken from the sources.
        :returns: A dictionary with the following keys:
            - `documents`: One Document per converted source, in input order. A skipped source produces none.
        :raises TypeError: If a source has an unsupported type.
        :raises ValueError: If `meta` is a list whose length differs from `sources`, or, with
            `raise_on_failure=True`, if a source is a URL, has no detectable input format or is empty.
        :raises OSError: With `raise_on_failure=True`, if a local file cannot be read.
        :raises ConvertAPIError: With `raise_on_failure=True`, if ConvertAPI cannot convert a source, cannot be
            reached, or returns no text.
        """
        _api.check_sources(sources)
        meta_list = normalize_metadata(meta=meta, sources_count=len(sources))
        if not sources:
            return {"documents": []}
        documents = _api.run_batch(
            sources,
            meta_list,
            prepare=self._prepare,
            finish=self._finish,
            settings=self._resolve_settings(),
            raise_on_failure=self.raise_on_failure,
        )
        return {"documents": documents}

    @component.output_types(documents=list[Document])
    async def run_async(
        self,
        sources: list[str | Path | ByteStream],
        meta: dict[str, Any] | list[dict[str, Any]] | None = None,
    ) -> dict[str, list[Document]]:
        """
        Convert files to Documents with ConvertAPI, up to `concurrency_limit` at a time.

        This is the asynchronous version of `run`. With `raise_on_failure=True`, requests already in flight finish
        before the first error, in input order, is raised.

        :param sources: Local file paths and `ByteStream` objects, as described in the class documentation.
        :param meta: Metadata to add to the Documents. A single dictionary is added to every Document; a list must
            have one dictionary per source. It takes precedence over the metadata taken from the sources.
        :returns: A dictionary with the following keys:
            - `documents`: One Document per converted source, in input order. A skipped source produces none.
        :raises TypeError: If a source has an unsupported type.
        :raises ValueError: If `meta` is a list whose length differs from `sources`, or, with
            `raise_on_failure=True`, if a source is a URL, has no detectable input format or is empty.
        :raises OSError: With `raise_on_failure=True`, if a local file cannot be read.
        :raises ConvertAPIError: With `raise_on_failure=True`, if ConvertAPI cannot convert a source, cannot be
            reached, or returns no text.
        """
        _api.check_sources(sources)
        meta_list = normalize_metadata(meta=meta, sources_count=len(sources))
        if not sources:
            return {"documents": []}
        documents = await _api.run_batch_async(
            sources,
            meta_list,
            prepare=self._prepare,
            finish=self._finish,
            settings=self._resolve_settings(),
            raise_on_failure=self.raise_on_failure,
            concurrency_limit=self.concurrency_limit,
        )
        return {"documents": documents}

    def _prepare(self, source: str | Path | ByteStream) -> _api.ConversionRequest:
        if isinstance(source, str) and _api.is_url(source):
            msg = (
                f"{source!r} is a URL, not a file. Fetch web pages with LinkContentFetcher and pass its ByteStreams, "
                "or convert them to PDF with ConvertAPIFileConverter first."
            )
            raise ValueError(msg)
        return _api.prepare_file(source, self.output_format, self.from_format, self._fields)

    def _finish(
        self, request: _api.ConversionRequest, files: list[_api.ConvertedFile], user_meta: dict[str, Any]
    ) -> list[Document]:
        texts = self._texts(files, request)
        if not texts:
            names = ", ".join(file.name for file in files)
            msg = f"ConvertAPI returned no {self.output_format} file for {request.label} (it returned: {names})"
            raise ConvertAPIError(msg)
        content = "\f".join(texts)
        if not content.strip():
            logger.warning("ConvertAPI found no text in {source}; its Document is empty.", source=request.label)

        meta = {**request.meta, **user_meta}
        source_path = request.meta.get("file_path")
        if not self.store_full_path and isinstance(source_path, str) and "file_path" not in user_meta:
            meta["file_path"] = os.path.basename(source_path)
        return [Document(content=content, meta=meta)]

    def _texts(self, files: list[_api.ConvertedFile], request: _api.ConversionRequest) -> list[str]:
        """Decode the text files of a result; a ZIP result (for example `Images=extract`) is searched for them."""
        texts = [_decode(file.data) for file in files if file.extension == self.output_format]
        for file in files:
            if texts or file.extension != "zip":
                continue
            try:
                with zipfile.ZipFile(io.BytesIO(file.data)) as archive:
                    texts.extend(
                        _decode(archive.read(name))
                        for name in archive.namelist()
                        if PurePosixPath(name).suffix.lower() == f".{self.output_format}"
                    )
            except zipfile.BadZipFile as error:
                msg = f"ConvertAPI returned a ZIP file that cannot be read for {request.label}"
                raise ConvertAPIError(msg) from error
        return texts


def _decode(data: bytes) -> str:
    # ConvertAPI writes Windows line endings; splitters such as DocumentSplitter look for "\n\n" between paragraphs.
    return data.decode("utf-8-sig", errors="replace").replace("\r\n", "\n")
