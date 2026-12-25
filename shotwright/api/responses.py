"""Shared file-response helpers for temporary archives."""

from __future__ import annotations

import shutil
from pathlib import Path

from fastapi.responses import FileResponse
from starlette.background import BackgroundTask


def temporary_file_response(path: Path, *, media_type: str, filename: str) -> FileResponse:
    """Serve a file from a temporary directory, then remove that directory."""
    return FileResponse(
        path,
        media_type=media_type,
        filename=filename,
        background=BackgroundTask(shutil.rmtree, path.parent, True),
    )
