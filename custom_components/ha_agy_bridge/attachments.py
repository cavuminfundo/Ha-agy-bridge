from __future__ import annotations

import asyncio
import base64
from collections.abc import Sequence
import logging
import os
import stat
from typing import Any

_LOGGER = logging.getLogger(__name__)

SUPPORTED_IMAGE_MIME_TYPES: frozenset[str] = frozenset(
    {"image/jpeg", "image/png", "image/webp", "image/gif"}
)
MAX_ATTACHMENTS_PER_REQUEST = 4
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024
MAX_TOTAL_ATTACHMENT_BYTES = 12 * 1024 * 1024
UNAVAILABLE_ATTACHMENT_PLACEHOLDER = "[Previous image attachment unavailable]"


class AttachmentError(ValueError):
    """Raised when an attachment is missing, unsupported, invalid, or exceeds limits."""


def _normalize_mime_type(mime_type: str | None) -> str:
    if not isinstance(mime_type, str):
        raise AttachmentError("Attachment is missing a valid MIME type")
    normalized = mime_type.split(";", 1)[0].strip().lower()
    if normalized == "image/jpg":
        normalized = "image/jpeg"
    if normalized not in SUPPORTED_IMAGE_MIME_TYPES:
        raise AttachmentError(f"Unsupported image MIME type: {normalized or '<empty>'}")
    return normalized


def _matches_magic_bytes(raw: bytes, mime_type: str) -> bool:
    if mime_type == "image/jpeg":
        return raw.startswith(b"\xff\xd8\xff")
    if mime_type == "image/png":
        return raw.startswith(b"\x89PNG\r\n\x1a\n")
    if mime_type == "image/gif":
        return raw.startswith((b"GIF87a", b"GIF89a"))
    if mime_type == "image/webp":
        return len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
    return False


def _read_and_encode_attachment(
    path: str | os.PathLike[str],
    mime_type: str,
    max_bytes: int,
) -> tuple[str, int]:
    path_str = os.fspath(path)
    # O_NONBLOCK + fstat avoids blocking on FIFOs and prevents stat-to-open TOCTOU races.
    try:
        fd = os.open(path_str, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except OSError as err:
        raise AttachmentError(f"Failed to open attachment {path_str}: {err}") from err
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise AttachmentError(f"Attachment is not a regular file: {path_str}")
    except OSError as err:
        os.close(fd)
        raise AttachmentError(f"Failed to stat attachment {path_str}: {err}") from err
    except Exception:
        os.close(fd)
        raise
    try:
        with os.fdopen(fd, "rb") as fh:
            raw = fh.read(max_bytes + 1)
    except OSError as err:
        raise AttachmentError(f"Failed to read attachment {path_str}: {err}") from err
    if not raw:
        raise AttachmentError(f"Attachment is empty: {path_str}")
    if len(raw) > max_bytes:
        raise AttachmentError(f"Attachment exceeds {max_bytes} bytes: {path_str}")
    if not _matches_magic_bytes(raw, mime_type):
        raise AttachmentError(
            f"Attachment bytes do not match MIME type {mime_type}: {path_str}"
        )
    encoded = base64.b64encode(raw).decode("ascii")
    return f"data:{mime_type};base64,{encoded}", len(raw)


async def _run_in_executor(hass: Any | None, func: Any, *args: Any) -> Any:
    executor = getattr(hass, "async_add_executor_job", None) if hass is not None else None
    if callable(executor):
        return await executor(func, *args)
    return await asyncio.to_thread(func, *args)


async def _async_load_attachment(
    hass: Any | None,
    attachment: Any,
    *,
    cache: dict[tuple[str, str], tuple[str, int]] | None,
    max_attachment_bytes: int,
) -> tuple[str, int]:
    path = getattr(attachment, "path", None)
    if path is None or not isinstance(path, (str, os.PathLike)) or not os.fspath(path):
        raise AttachmentError("Attachment is missing a valid path")
    norm_mime = _normalize_mime_type(getattr(attachment, "mime_type", None))
    cache_key = (str(path), norm_mime)
    if cache is not None and cache_key in cache:
        data_uri, size = cache[cache_key]
        if size > max_attachment_bytes:
            raise AttachmentError(f"Attachment exceeds {max_attachment_bytes} bytes: {path}")
        return data_uri, size
    data_uri, size = await _run_in_executor(
        hass, _read_and_encode_attachment, path, norm_mime, max_attachment_bytes
    )
    if cache is not None:
        cache[cache_key] = (data_uri, size)
    return data_uri, size


async def _async_build_user_content_with_usage(
    hass: Any | None,
    text: str | None,
    attachments: Sequence[Any] | None,
    *,
    cache: dict[tuple[str, str], tuple[str, int]] | None,
    max_attachments: int,
    max_attachment_bytes: int,
    max_total_bytes: int,
) -> tuple[str | list[dict[str, Any]], int, int]:
    if not attachments:
        return text or "", 0, 0
    if len(attachments) > max_attachments:
        raise AttachmentError(
            f"Too many attachments ({len(attachments)}); maximum allowed is {max_attachments}"
        )
    parts: list[dict[str, Any]] = []
    if text and text.strip():
        parts.append({"type": "text", "text": text})
    total_bytes = 0
    for attachment in attachments:
        data_uri, size = await _async_load_attachment(
            hass,
            attachment,
            cache=cache,
            max_attachment_bytes=max_attachment_bytes,
        )
        total_bytes += size
        if total_bytes > max_total_bytes:
            raise AttachmentError(
                f"Total attachment size exceeds {max_total_bytes} bytes"
            )
        parts.append({"type": "image_url", "image_url": {"url": data_uri}})
    return parts, len(attachments), total_bytes


async def async_build_user_content(
    hass: Any | None,
    text: str | None,
    attachments: Sequence[Any] | None,
    *,
    cache: dict[tuple[str, str], tuple[str, int]] | None = None,
    max_attachments: int = MAX_ATTACHMENTS_PER_REQUEST,
    max_attachment_bytes: int = MAX_ATTACHMENT_BYTES,
    max_total_bytes: int = MAX_TOTAL_ATTACHMENT_BYTES,
) -> str | list[dict[str, Any]]:
    content, _, _ = await _async_build_user_content_with_usage(
        hass,
        text,
        attachments,
        cache=cache,
        max_attachments=max_attachments,
        max_attachment_bytes=max_attachment_bytes,
        max_total_bytes=max_total_bytes,
    )
    return content


async def async_prepare_chat_log_user_contents(
    hass: Any | None,
    user_items: Sequence[tuple[int, str, Sequence[Any]]],
    *,
    cache: dict[tuple[str, str], tuple[str, int]] | None = None,
    max_attachments: int = MAX_ATTACHMENTS_PER_REQUEST,
    max_attachment_bytes: int = MAX_ATTACHMENT_BYTES,
    max_total_bytes: int = MAX_TOTAL_ATTACHMENT_BYTES,
) -> dict[int, str | list[dict[str, Any]]]:
    if not user_items:
        return {}
    latest_idx = max(idx for idx, _, _ in user_items)
    remaining_count = max_attachments
    remaining_bytes = max_total_bytes
    prepared: dict[int, str | list[dict[str, Any]]] = {}

    # Allocate budget newest-first so the active user turn keeps priority over history.
    for idx, text, attachments in sorted(user_items, key=lambda entry: entry[0], reverse=True):
        if not attachments:
            prepared[idx] = text or ""
            continue
        if idx == latest_idx:
            content, used_count, used_bytes = await _async_build_user_content_with_usage(
                hass,
                text,
                attachments,
                cache=cache,
                max_attachments=remaining_count,
                max_attachment_bytes=max_attachment_bytes,
                max_total_bytes=remaining_bytes,
            )
            remaining_count -= used_count
            remaining_bytes -= used_bytes
            prepared[idx] = content
            continue

        image_parts: list[dict[str, Any]] = []
        unavailable = False
        for attachment in attachments:
            if remaining_count <= 0:
                _LOGGER.warning(
                    "Skipping historical attachment beyond remaining count budget"
                )
                unavailable = True
                continue
            try:
                data_uri, size = await _async_load_attachment(
                    hass,
                    attachment,
                    cache=cache,
                    max_attachment_bytes=max_attachment_bytes,
                )
            except AttachmentError as err:
                _LOGGER.warning("Skipping unavailable historical attachment: %s", err)
                unavailable = True
                continue
            if size > remaining_bytes:
                _LOGGER.warning(
                    "Skipping historical attachment exceeding remaining byte budget (%d > %d)",
                    size,
                    remaining_bytes,
                )
                unavailable = True
                continue
            remaining_count -= 1
            remaining_bytes -= size
            image_parts.append({"type": "image_url", "image_url": {"url": data_uri}})

        final_text = text or ""
        if unavailable:
            final_text = (
                f"{final_text}\n{UNAVAILABLE_ATTACHMENT_PLACEHOLDER}"
                if final_text.strip()
                else UNAVAILABLE_ATTACHMENT_PLACEHOLDER
            )
        if image_parts:
            parts: list[dict[str, Any]] = []
            if final_text.strip():
                parts.append({"type": "text", "text": final_text})
            parts.extend(image_parts)
            prepared[idx] = parts
        else:
            prepared[idx] = final_text

    return prepared
