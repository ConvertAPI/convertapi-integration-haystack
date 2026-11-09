# SPDX-FileCopyrightText: 2026-present UAB ConvertAPI <support@convertapi.com>
#
# SPDX-License-Identifier: Apache-2.0

"""Request building, sending and response parsing shared by the ConvertAPI components."""

import asyncio
import base64
import binascii
import mimetypes
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path, PurePath, PurePosixPath
from typing import Any, TypeVar, overload
from urllib.parse import urlparse

import httpx
from haystack import logging
from haystack.dataclasses import ByteStream
from haystack.utils import Secret

from haystack_integrations.components.converters.convertapi.errors import ConvertAPIError

logger = logging.getLogger(__name__)

T = TypeVar("T")
Source = str | Path | ByteStream

DEFAULT_API_BASE_URL = "https://v2.convertapi.com"
TOKEN_ENV_VAR = "CONVERTAPI_TOKEN"
DEFAULT_TIMEOUT = 960.0

# ConvertAPI names formats by file extension (`docx`, `pdf`) or by tool (`ocr`, `delete-pages`).
_FORMAT_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_MAX_FORMAT_LENGTH = 30
# The components set these themselves.
_RESERVED_PARAMETERS = frozenset({"file", "files", "url", "storefile", "secret", "token"})
# Only failures where ConvertAPI has not started the conversion are retried, so a file is never converted, and
# charged for, twice. Read errors, read timeouts and 5xx responses other than 503 are not retried for that reason.
_RETRY_STATUS_CODES = frozenset({408, 429, 503})
_RETRY_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.WriteError, httpx.WriteTimeout)
_MAX_RETRY_DELAY = 60.0
_CONNECT_TIMEOUT = 15.0
_GENERIC_MIME_TYPES = frozenset({"application/octet-stream", "binary/octet-stream", "application/unknown"})
# Broad types that a file name's extension can make more specific (a `.md` file sent as text/plain, a `.docx`
# file sent as application/zip).
_BROAD_MIME_TYPES = frozenset({"text/plain", "application/zip", "application/x-zip-compressed"})
# MIME types that `mimetypes` does not map, or maps to an extension ConvertAPI does not use.
_MIME_TYPE_EXTENSIONS = {
    "application/msword": "doc",
    "application/vnd.ms-excel": "xls",
    "application/vnd.ms-outlook": "msg",
    "application/vnd.ms-powerpoint": "ppt",
    "application/vnd.oasis.opendocument.presentation": "odp",
    "application/vnd.oasis.opendocument.spreadsheet": "ods",
    "application/vnd.oasis.opendocument.text": "odt",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.openxmlformats-officedocument.presentationml.slideshow": "ppsx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.template": "dotx",
    "application/vnd.visio": "vsd",
    "application/xhtml+xml": "html",
    "image/jpeg": "jpg",
    "image/tiff": "tiff",
    "message/rfc822": "eml",
    "text/html": "html",
    "text/markdown": "md",
    "text/plain": "txt",
    "text/x-markdown": "md",
}
_EXTENSION_MIME_TYPES = {"md": "text/markdown", "msg": "application/vnd.ms-outlook"}

try:
    _USER_AGENT = f"convertapi-haystack/{version('convertapi-haystack')}"
except PackageNotFoundError:  # running from a source checkout that is not installed
    _USER_AGENT = "convertapi-haystack"

# Looked up at call time so that tests can skip the waits between retries.
_sleep = time.sleep
_sleep_async = asyncio.sleep


@dataclass(frozen=True)
class ConversionRequest:
    """One ConvertAPI request: the endpoint, its form fields, the uploaded file and the source's metadata."""

    path: str
    fields: dict[str, str]
    file: tuple[str, bytes, str] | None
    meta: dict[str, Any]
    label: str


@dataclass(frozen=True)
class ConvertedFile:
    """A file returned by ConvertAPI."""

    name: str
    extension: str
    data: bytes


@dataclass(frozen=True)
class Settings:
    """Connection settings resolved by a component's `warm_up()`."""

    api_base_url: str
    token: str = field(repr=False)
    timeout: float = DEFAULT_TIMEOUT
    max_retries: int = 3


def resolve_settings(api_key: Secret, *, api_base_url: str, timeout: float, max_retries: int) -> Settings:
    """Resolve the API token and bundle it with the connection settings."""
    token = api_key.resolve_value()
    if not token:
        msg = f"The ConvertAPI API token is missing. Set the {TOKEN_ENV_VAR} environment variable or pass api_key."
        raise ValueError(msg)
    return Settings(api_base_url=api_base_url, token=token, timeout=timeout, max_retries=max_retries)


@overload
def normalize_format(value: str, name: str) -> str: ...


@overload
def normalize_format(value: str | None, name: str) -> str | None: ...


def normalize_format(value: str | None, name: str) -> str | None:
    """Turn `".DOCX"` or `" docx "` into `"docx"` and check that it looks like a ConvertAPI format name."""
    if value is None:
        return None
    if not isinstance(value, str):
        msg = f"{name} must be a string such as 'pdf', got {type(value).__name__}"
        raise TypeError(msg)
    text = value.strip().lower().lstrip(".")
    if not text or len(text) > _MAX_FORMAT_LENGTH or not _FORMAT_PATTERN.match(text):
        msg = f"{name} must be a ConvertAPI format name such as 'pdf' or 'docx', got {value!r}"
        raise ValueError(msg)
    return text


def validate_parameters(parameters: Mapping[str, Any] | None) -> dict[str, Any]:
    """Check conversion parameters and return them as a new dictionary."""
    if parameters is None:
        return {}
    if not isinstance(parameters, Mapping):
        msg = f"parameters must be a dictionary of ConvertAPI conversion parameters, got {type(parameters).__name__}"
        raise TypeError(msg)
    for key, value in parameters.items():
        if not isinstance(key, str) or not key.strip():
            msg = f"Conversion parameter names must be non-empty strings, got {key!r}"
            raise TypeError(msg)
        if key.strip().lower() in _RESERVED_PARAMETERS:
            msg = f"The {key!r} parameter is set by the component and cannot be passed in parameters"
            raise ValueError(msg)
        if value is not None and not isinstance(value, str | bool | int | float):
            msg = f"The value of the {key!r} parameter must be a string, number or boolean, got {type(value).__name__}"
            raise TypeError(msg)
    return dict(parameters)


def has_parameter(parameters: Mapping[str, Any], name: str) -> bool:
    """Return whether a parameter is set, comparing names case-insensitively as ConvertAPI does."""
    return any(key.strip().lower() == name.lower() for key in parameters)


def form_fields(parameters: Mapping[str, Any]) -> dict[str, str]:
    """Turn conversion parameters into form fields and make sure ConvertAPI does not store the result."""
    fields: dict[str, str] = {}
    for key, value in parameters.items():
        if value is None:
            continue
        if isinstance(value, bool):
            fields[key.strip()] = "true" if value else "false"
        elif isinstance(value, float) and value.is_integer():
            fields[key.strip()] = str(int(value))
        else:
            fields[key.strip()] = str(value)
    fields["StoreFile"] = "false"
    return fields


def validate_api_base_url(url: str) -> str:
    """Check that the base URL is an HTTP(S) URL and return it without a trailing slash."""
    msg = f"api_base_url must be an HTTP(S) URL such as {DEFAULT_API_BASE_URL!r}, got {url!r}"
    if not isinstance(url, str):
        raise TypeError(msg)
    parsed = urlparse(url.strip())
    try:
        parsed.port  # noqa: B018  # raises ValueError for a malformed port
    except ValueError as error:
        raise ValueError(msg) from error
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(msg)
    return url.strip().rstrip("/")


def validate_limits(*, timeout: float, max_retries: int, concurrency_limit: int) -> None:
    """Check the numeric settings shared by both components."""
    if timeout <= 0:
        msg = "timeout must be greater than zero"
        raise ValueError(msg)
    if max_retries < 0:
        msg = "max_retries must be zero or greater"
        raise ValueError(msg)
    if concurrency_limit < 1:
        msg = "concurrency_limit must be at least 1"
        raise ValueError(msg)


def check_sources(sources: Sequence[Any]) -> None:
    """Reject unsupported source types before any request is sent."""
    for source in sources:
        if not isinstance(source, str | Path | ByteStream):
            msg = f"Unsupported source type {type(source).__name__}; expected str, Path or ByteStream"
            raise TypeError(msg)


def is_url(source: Source) -> bool:
    """Return whether a source is a URL string (anything with a scheme such as `https://`)."""
    return isinstance(source, str) and "://" in source


def source_label(source: Source) -> str:
    """Describe a source for log and error messages."""
    if isinstance(source, ByteStream):
        name = _name_from_meta(source.meta) or source.meta.get("url")
        return str(name) if name else f"ByteStream ({source.mime_type or 'no MIME type'})"
    return str(source)


def mime_type_for(extension: str) -> str | None:
    """Return the MIME type of a converted file from its extension."""
    return _EXTENSION_MIME_TYPES.get(extension) or mimetypes.guess_type(f"file.{extension}", strict=False)[0]


def prepare_url(url: str, to_format: str, fields: Mapping[str, str]) -> ConversionRequest:
    """Build a request that has ConvertAPI open a web page and convert it."""
    parsed = urlparse(url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        msg = f"Unsupported URL {url!r}; only HTTP(S) web page URLs are supported"
        raise ValueError(msg)
    return ConversionRequest(
        path=f"/convert/html/to/{to_format}",
        fields={**fields, "Url": url},
        file=None,
        meta={"url": url},
        label=url,
    )


def prepare_file(
    source: str | Path | ByteStream, to_format: str, from_format: str | None, fields: Mapping[str, str]
) -> ConversionRequest:
    """
    Build a request that uploads a local file or a ByteStream.

    The input format comes from `from_format` if given. Otherwise a local file's format is its extension, and a
    ByteStream's is its MIME type, then the extension of `file_path` or `file_name` in its metadata, then the
    extension of a `url` in its metadata. The MIME type comes first because a converter's output keeps the
    `file_path` of its original source: a PDF made from `report.docx` still has `file_path="report.docx"`. Only the
    broad `text/plain` and `application/zip` types give way to a file name's extension. ConvertAPI resolves
    aliases such as `doc`, `htm` and `jpeg` itself.
    """
    label = source_label(source)
    if isinstance(source, ByteStream):
        data = source.data
        meta = dict(source.meta)
        name = _name_from_meta(meta)
        mime_type = _normalize_mime_type(source.mime_type)
        mime_extension = _MIME_TYPE_EXTENSIONS.get(mime_type or "") or _extension_from_mime_type(mime_type)
        broad = mime_type in _BROAD_MIME_TYPES
        url = meta.get("url")
        extension = (
            (None if broad else mime_extension)
            or _extension(name)
            or (mime_extension if broad else None)
            or (_extension(urlparse(url).path) if isinstance(url, str) else None)
        )
    else:
        path = Path(source)
        data = path.read_bytes()
        meta = {"file_path": str(source)}
        name = path.name
        mime_type = None
        extension = _extension(name)

    route_format = from_format or extension
    if route_format is None:
        msg = f"Could not tell the input format of {label}. Give it a file extension or set from_format."
        raise ValueError(msg)
    if not data:
        msg = f"{label} is empty"
        raise ValueError(msg)

    upload_extension = extension or (route_format if route_format != "file" else None)
    upload_name = _upload_name(name, upload_extension)
    content_type = mimetypes.guess_type(upload_name, strict=False)[0] or mime_type or "application/octet-stream"
    return ConversionRequest(
        path=f"/convert/{route_format}/to/{to_format}",
        fields=dict(fields),
        file=(upload_name, data, content_type),
        meta=meta,
        label=label,
    )


def create_client(settings: Settings, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """Create the HTTP client for one synchronous batch."""
    return httpx.Client(
        base_url=settings.api_base_url, headers=_headers(settings), timeout=_timeout(settings), transport=transport
    )


def create_async_client(settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """Create the HTTP client for one asynchronous batch."""
    return httpx.AsyncClient(
        base_url=settings.api_base_url, headers=_headers(settings), timeout=_timeout(settings), transport=transport
    )


def run_batch(
    sources: Sequence[Source],
    meta_list: Sequence[dict[str, Any]],
    *,
    prepare: Callable[[Source], ConversionRequest],
    finish: Callable[[ConversionRequest, list[ConvertedFile], dict[str, Any]], list[T]],
    settings: Settings,
    raise_on_failure: bool,
) -> list[T]:
    """
    Convert sources one by one and collect what `finish` makes of each result.

    A source that fails is logged and skipped, or its error is raised if `raise_on_failure` is set.
    """
    output: list[T] = []
    with create_client(settings) as client:
        for source, user_meta in zip(sources, meta_list, strict=True):
            try:
                request = prepare(source)
                files = _convert(client, request, settings.max_retries)
                output.extend(finish(request, files, user_meta))
            except (ConvertAPIError, OSError, ValueError) as error:
                if raise_on_failure:
                    raise
                _log_skipped(source, error)
    return output


async def run_batch_async(
    sources: Sequence[Source],
    meta_list: Sequence[dict[str, Any]],
    *,
    prepare: Callable[[Source], ConversionRequest],
    finish: Callable[[ConversionRequest, list[ConvertedFile], dict[str, Any]], list[T]],
    settings: Settings,
    raise_on_failure: bool,
    concurrency_limit: int,
) -> list[T]:
    """
    Convert sources concurrently and collect what `finish` makes of each result, in input order.

    At most `concurrency_limit` requests are in flight. Failures are handled as in `run_batch`, except that all
    requests finish before the first error, in input order, is raised.
    """
    semaphore = asyncio.Semaphore(concurrency_limit)

    async with create_async_client(settings) as client:

        async def convert_one(source: Source, user_meta: dict[str, Any]) -> list[T]:
            async with semaphore:
                request = await asyncio.to_thread(prepare, source)
                files = await _convert_async(client, request, settings.max_retries)
                return finish(request, files, user_meta)

        outcomes = await asyncio.gather(
            *(convert_one(source, user_meta) for source, user_meta in zip(sources, meta_list, strict=True)),
            return_exceptions=True,
        )

    output: list[T] = []
    for source, outcome in zip(sources, outcomes, strict=True):
        if isinstance(outcome, ConvertAPIError | OSError | ValueError):
            if raise_on_failure:
                raise outcome
            _log_skipped(source, outcome)
        elif isinstance(outcome, BaseException):
            raise outcome
        else:
            output.extend(outcome)
    return output


def _log_skipped(source: Source, error: Exception) -> None:
    logger.warning(
        "Could not convert {source} with ConvertAPI. Skipping it. Error: {error}",
        source=source_label(source),
        error=error,
    )


def _headers(settings: Settings) -> dict[str, str]:
    return {"Authorization": f"Bearer {settings.token}", "Accept": "application/json", "User-Agent": _USER_AGENT}


def _timeout(settings: Settings) -> httpx.Timeout:
    return httpx.Timeout(settings.timeout, connect=min(settings.timeout, _CONNECT_TIMEOUT))


def _convert(client: httpx.Client, request: ConversionRequest, max_retries: int) -> list[ConvertedFile]:
    attempt = 0
    while True:
        try:
            response = client.post(request.path, data=request.fields, files=_files(request))
        except _RETRY_ERRORS as error:
            if attempt >= max_retries:
                raise _transport_error(request, error) from error
            delay = _retry_delay(attempt, None)
        except httpx.HTTPError as error:
            raise _transport_error(request, error) from error
        else:
            if response.status_code not in _RETRY_STATUS_CODES or attempt >= max_retries:
                return parse_response(response, request)
            delay = _retry_delay(attempt, response.headers.get("Retry-After"))
        attempt += 1
        _log_retry(request, delay, attempt, max_retries)
        _sleep(delay)


async def _convert_async(
    client: httpx.AsyncClient, request: ConversionRequest, max_retries: int
) -> list[ConvertedFile]:
    attempt = 0
    while True:
        try:
            response = await client.post(request.path, data=request.fields, files=_files(request))
        except _RETRY_ERRORS as error:
            if attempt >= max_retries:
                raise _transport_error(request, error) from error
            delay = _retry_delay(attempt, None)
        except httpx.HTTPError as error:
            raise _transport_error(request, error) from error
        else:
            if response.status_code not in _RETRY_STATUS_CODES or attempt >= max_retries:
                return parse_response(response, request)
            delay = _retry_delay(attempt, response.headers.get("Retry-After"))
        attempt += 1
        _log_retry(request, delay, attempt, max_retries)
        await _sleep_async(delay)


def _files(request: ConversionRequest) -> dict[str, tuple[str, bytes, str]] | None:
    return {"File": request.file} if request.file else None


def _retry_delay(attempt: int, retry_after: str | None) -> float:
    if retry_after:
        try:
            return min(max(float(retry_after), 0.0), _MAX_RETRY_DELAY)
        except ValueError:
            pass  # an HTTP date; fall back to exponential backoff
    return min(2.0**attempt, _MAX_RETRY_DELAY)


def _log_retry(request: ConversionRequest, delay: float, attempt: int, max_retries: int) -> None:
    logger.info(
        "ConvertAPI is busy or unreachable for {source}; retry {attempt} of {max_retries} in {delay} s",
        source=request.label,
        attempt=attempt,
        max_retries=max_retries,
        delay=round(delay, 1),
    )


def _transport_error(request: ConversionRequest, error: httpx.HTTPError) -> ConvertAPIError:
    reason = f"{type(error).__name__}: {error}" if str(error) else type(error).__name__
    return ConvertAPIError(f"Could not get a response from ConvertAPI for {request.label}: {reason}")


def parse_response(response: httpx.Response, request: ConversionRequest) -> list[ConvertedFile]:
    """Return the converted files of a successful response, or raise the error ConvertAPI reported."""
    if not response.is_success:
        raise error_from_response(response, request)
    try:
        body = response.json()
    except ValueError as error:
        msg = f"ConvertAPI returned a response that is not JSON for {request.label}"
        raise ConvertAPIError(msg, status_code=response.status_code) from error
    items = body.get("Files") if isinstance(body, dict) else None
    if not isinstance(items, list) or not items:
        msg = f"ConvertAPI returned no files for {request.label}"
        raise ConvertAPIError(msg, status_code=response.status_code)

    files: list[ConvertedFile] = []
    for item in items:
        encoded = item.get("FileData") if isinstance(item, dict) else None
        if not isinstance(encoded, str):
            msg = f"ConvertAPI returned a file without content for {request.label}"
            raise ConvertAPIError(msg, status_code=response.status_code)
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as error:
            msg = f"ConvertAPI returned file content that is not valid base64 for {request.label}"
            raise ConvertAPIError(msg, status_code=response.status_code) from error
        name = str(item.get("FileName") or "")
        extension = str(item.get("FileExt") or PurePath(name).suffix.lstrip(".")).lower()
        files.append(ConvertedFile(name=name or f"file.{extension}", extension=extension, data=data))
    return files


def error_from_response(response: httpx.Response, request: ConversionRequest) -> ConvertAPIError:
    """Build a readable error from ConvertAPI's error response."""
    status = response.status_code
    code: int | None = None
    message = ""
    details = ""
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        raw_code = body.get("Code")
        code = raw_code if isinstance(raw_code, int) else None
        message = str(body.get("Message") or "").strip()
        invalid = body.get("InvalidParameters")
        if isinstance(invalid, dict):
            details = "; ".join(
                f"{name}: {' '.join(map(str, errors)) if isinstance(errors, list) else errors}"
                for name, errors in invalid.items()
            )

    route = request.path.removeprefix("/convert/").replace("/to/", " to ")
    parts = [f"ConvertAPI could not convert {request.label} ({route}): HTTP {status}"]
    if message:
        parts.append(message.rstrip(".") + ".")
    if details:
        parts.append(f"{details.rstrip('.')}.")
    hint = _hint(status, f"{message} {details}".lower())
    if hint:
        parts.append(hint)
    return ConvertAPIError(" ".join(parts), status_code=status, code=code)


def _hint(status: int, text: str) -> str:
    if "unsupported conversion" in text:
        return "See the supported conversions at https://www.convertapi.com/conversions."
    hints = {
        401: "Check the API token; you can find yours at https://www.convertapi.com/a/auth.",
        402: "The ConvertAPI account has no conversions left; see https://www.convertapi.com/a/billing.",
        413: "The file is too large for ConvertAPI.",
        429: "Too many requests at once; lower concurrency_limit or try again later.",
    }
    return hints.get(status, "")


def _name_from_meta(meta: Mapping[str, Any]) -> str | None:
    for key in ("file_path", "file_name"):
        value = meta.get(key)
        if isinstance(value, str | PurePath) and str(value).strip():
            return PurePath(str(value)).name
    return None


def _extension(name: str | None) -> str | None:
    if not name:
        return None
    suffix = PurePosixPath(name.replace("\\", "/")).suffix.lower().lstrip(".")
    return suffix if suffix and len(suffix) <= _MAX_FORMAT_LENGTH and _FORMAT_PATTERN.match(suffix) else None


def _normalize_mime_type(mime_type: str | None) -> str | None:
    if not mime_type:
        return None
    normalized = mime_type.split(";", maxsplit=1)[0].strip().lower()
    return normalized if normalized and normalized not in _GENERIC_MIME_TYPES else None


def _extension_from_mime_type(mime_type: str | None) -> str | None:
    if not mime_type:
        return None
    suffix = mimetypes.guess_extension(mime_type, strict=False)
    return _extension(f"file{suffix}") if suffix else None


def _upload_name(name: str | None, extension: str | None) -> str:
    stem = PurePosixPath((name or "").replace("\\", "/")).stem if name else ""
    stem = re.sub(r"[^\w .()-]", "_", stem).strip(" .") or "document"
    return f"{stem}.{extension}" if extension else stem
