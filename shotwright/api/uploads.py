"""Shared bounded streaming for UploadFile endpoints."""

from __future__ import annotations

from pathlib import Path

from fastapi import HTTPException, UploadFile


def save_upload(
    file: UploadFile,
    target: Path,
    *,
    max_bytes: int,
    too_large: str,
    empty: str | None = None,
) -> int:
    """Stream an upload to ``target``, rejecting files above ``max_bytes``."""
    size = 0
    with target.open("wb") as handle:
        while chunk := file.file.read(1024 * 1024):
            size += len(chunk)
            if size > max_bytes:
                raise HTTPException(413, too_large)
            handle.write(chunk)
    if empty is not None and size == 0:
        raise HTTPException(422, empty)
    return size
