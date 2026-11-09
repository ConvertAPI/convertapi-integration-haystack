# SPDX-FileCopyrightText: 2026-present UAB ConvertAPI <support@convertapi.com>
#
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path
from typing import Any, Self

from haystack import component, default_from_dict, default_to_dict
from haystack.components.converters.utils import normalize_metadata
from haystack.dataclasses import ByteStream
from haystack.utils import Secret, deserialize_secrets_inplace

from haystack_integrations.components.converters.convertapi import _api


@component
class ConvertAPIFileConverter:
    """
    Converts files and web pages to another file format with ConvertAPI and returns them as ByteStreams.

    [ConvertAPI](https://www.convertapi.com) is a file conversion API with 300+ conversions: Word, Excel and
    PowerPoint files to pixel-perfect PDFs, HTML and web pages to PDF, PDF to Word or images, OCR and more. See the
    [list of conversions](https://www.convertapi.com/conversions).

    Each source becomes one request to ConvertAPI's `/convert/{from}/to/{to}` endpoint:

    - A `Path`, or a string without `://`, is a local file. Its extension is the input format.
    - A `ByteStream` is uploaded as a file. Its input format is its MIME type, else the extension of `file_path` or
      `file_name` in its metadata, else the extension of a `url` in its metadata. The broad `text/plain` and
      `application/zip` types give way to a file name's extension.
    - A string with `http://` or `https://` is a web page. ConvertAPI opens it in a browser and converts the page,
      for example to PDF, PNG, JPG or plain text.

    Most conversions return one file, so one ByteStream per source. Some return several, for example one image per
    page; their ByteStreams follow each other in page order. Every output keeps the metadata of its source: the
    local path under `file_path`, a `ByteStream`'s own metadata, or the web page under `url`.

    Converted files are returned in the response and not stored by ConvertAPI (`StoreFile=false`).

    ### Usage example

    ```python
    from pathlib import Path

    from haystack_integrations.components.converters.convertapi import ConvertAPIFileConverter

    # Reads the API token from the CONVERTAPI_TOKEN environment variable.
    converter = ConvertAPIFileConverter(to_format="pdf")
    result = converter.run(sources=[Path("report.docx"), "https://haystack.deepset.ai"])
    pdfs = result["output"]
    # [ByteStream(data=b'%PDF-1.7...', meta={'file_path': 'report.docx'}, mime_type='application/pdf'), ...]
    ```
    """

    def __init__(
        self,
        to_format: str = "pdf",
        *,
        from_format: str | None = None,
        parameters: dict[str, Any] | None = None,
        api_key: Secret = Secret.from_env_var(_api.TOKEN_ENV_VAR),
        api_base_url: str = _api.DEFAULT_API_BASE_URL,
        timeout: float = _api.DEFAULT_TIMEOUT,
        max_retries: int = 3,
        concurrency_limit: int = 5,
        raise_on_failure: bool = False,
    ) -> None:
        """
        Create a ConvertAPI file converter.

        :param to_format: The output format, as ConvertAPI names it: a file extension such as `pdf`, `docx`, `png`
            or `txt`, or a PDF tool such as `ocr`, `compress` or `pdfa` (for PDF input).
        :param from_format: The input format to use for every file source instead of detecting it, for example
            `file` to use ConvertAPI's universal converter. Web page URLs always use the `html` converter.
        :param parameters: Conversion parameters sent with every request, named as in ConvertAPI's documentation
            for the converter, for example `{"PageRange": "1-3"}` or `{"Pdfa": True}`. Values must be
            strings, numbers or booleans. `File`, `Files`, `Url`, `StoreFile`, `Secret` and `Token` are set by the
            component and cannot be passed here.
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
        :param raise_on_failure: If `True`, a source that cannot be converted raises an error. If `False`, it is
            logged as a warning and skipped, and the other sources are still converted.
        :raises TypeError: If `parameters` or one of its values has an unsupported type.
        :raises ValueError: If a format, parameter, URL or limit is invalid.
        """
        self.to_format = _api.normalize_format(to_format, "to_format")
        self.from_format = _api.normalize_format(from_format, "from_format")
        self.parameters = _api.validate_parameters(parameters)
        self.api_key = api_key
        self.api_base_url = _api.validate_api_base_url(api_base_url)
        _api.validate_limits(timeout=timeout, max_retries=max_retries, concurrency_limit=concurrency_limit)
        self.timeout = timeout
        self.max_retries = max_retries
        self.concurrency_limit = concurrency_limit
        self.raise_on_failure = raise_on_failure
        self._fields = _api.form_fields(self.parameters)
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
            to_format=self.to_format,
            from_format=self.from_format,
            parameters=self.parameters,
            api_key=self.api_key.to_dict(),
            api_base_url=self.api_base_url,
            timeout=self.timeout,
            max_retries=self.max_retries,
            concurrency_limit=self.concurrency_limit,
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

    @component.output_types(output=list[ByteStream])
    def run(
        self,
        sources: list[str | Path | ByteStream],
        meta: dict[str, Any] | list[dict[str, Any]] | None = None,
    ) -> dict[str, list[ByteStream]]:
        """
        Convert files and web pages with ConvertAPI, one at a time.

        :param sources: Local file paths, `ByteStream` objects and web page URLs, as described in the class
            documentation.
        :param meta: Metadata to add to the outputs. A single dictionary is added to every output; a list must have
            one dictionary per source. It takes precedence over the metadata taken from the sources.
        :returns: A dictionary with the following keys:
            - `output`: The converted files as `ByteStream` objects, in input order. A source can produce several
              files, and a skipped source produces none.
        :raises TypeError: If a source has an unsupported type.
        :raises ValueError: If `meta` is a list whose length differs from `sources`, or, with
            `raise_on_failure=True`, if a source has no detectable input format, is empty, or is not an HTTP(S) URL.
        :raises OSError: With `raise_on_failure=True`, if a local file cannot be read.
        :raises ConvertAPIError: With `raise_on_failure=True`, if ConvertAPI cannot convert a source or cannot be
            reached.
        """
        _api.check_sources(sources)
        meta_list = normalize_metadata(meta=meta, sources_count=len(sources))
        if not sources:
            return {"output": []}
        output = _api.run_batch(
            sources,
            meta_list,
            prepare=self._prepare,
            finish=self._finish,
            settings=self._resolve_settings(),
            raise_on_failure=self.raise_on_failure,
        )
        return {"output": output}

    @component.output_types(output=list[ByteStream])
    async def run_async(
        self,
        sources: list[str | Path | ByteStream],
        meta: dict[str, Any] | list[dict[str, Any]] | None = None,
    ) -> dict[str, list[ByteStream]]:
        """
        Convert files and web pages with ConvertAPI, up to `concurrency_limit` at a time.

        This is the asynchronous version of `run`. With `raise_on_failure=True`, requests already in flight finish
        before the first error, in input order, is raised.

        :param sources: Local file paths, `ByteStream` objects and web page URLs, as described in the class
            documentation.
        :param meta: Metadata to add to the outputs. A single dictionary is added to every output; a list must have
            one dictionary per source. It takes precedence over the metadata taken from the sources.
        :returns: A dictionary with the following keys:
            - `output`: The converted files as `ByteStream` objects, in input order. A source can produce several
              files, and a skipped source produces none.
        :raises TypeError: If a source has an unsupported type.
        :raises ValueError: If `meta` is a list whose length differs from `sources`, or, with
            `raise_on_failure=True`, if a source has no detectable input format, is empty, or is not an HTTP(S) URL.
        :raises OSError: With `raise_on_failure=True`, if a local file cannot be read.
        :raises ConvertAPIError: With `raise_on_failure=True`, if ConvertAPI cannot convert a source or cannot be
            reached.
        """
        _api.check_sources(sources)
        meta_list = normalize_metadata(meta=meta, sources_count=len(sources))
        if not sources:
            return {"output": []}
        output = await _api.run_batch_async(
            sources,
            meta_list,
            prepare=self._prepare,
            finish=self._finish,
            settings=self._resolve_settings(),
            raise_on_failure=self.raise_on_failure,
            concurrency_limit=self.concurrency_limit,
        )
        return {"output": output}

    def _prepare(self, source: str | Path | ByteStream) -> _api.ConversionRequest:
        if isinstance(source, str) and _api.is_url(source):
            return _api.prepare_url(source, self.to_format, self._fields)
        return _api.prepare_file(source, self.to_format, self.from_format, self._fields)

    @staticmethod
    def _finish(
        request: _api.ConversionRequest, files: list[_api.ConvertedFile], user_meta: dict[str, Any]
    ) -> list[ByteStream]:
        return [
            ByteStream(data=file.data, meta={**request.meta, **user_meta}, mime_type=_api.mime_type_for(file.extension))
            for file in files
        ]
