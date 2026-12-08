#!/usr/bin/env python3
"""Safely remove the exact LAB-09 upload created by an isolated DAST run."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

STORED_NAME = re.compile(r"lab_uploads/([0-9a-f]{32}_(?:baseline\.mp3|proof\.exe\.mp3))\Z")


def cleanup_upload(payload_path: Path, media_root: Path) -> bool:
    """Delete only the named regular file directly inside a real media/lab_uploads dir."""
    try:
        payload = json.loads(Path(payload_path).read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return False
        stored_name = payload.get("stored_name")
        match = STORED_NAME.fullmatch(stored_name) if isinstance(stored_name, str) else None
        if match is None:
            return False

        media_path = Path(media_root)
        if media_path.is_symlink():
            return False
        root = media_path.resolve(strict=True)
        upload_dir = root / "lab_uploads"
        # Do not follow a symlinked upload directory or a symlinked target file.
        if upload_dir.is_symlink():
            return False
        resolved_upload_dir = upload_dir.resolve(strict=True)
        if resolved_upload_dir != upload_dir or not resolved_upload_dir.is_dir():
            return False

        target = resolved_upload_dir / match.group(1)
        if target.is_symlink() or not target.is_file():
            return False
        target.unlink()
        return True
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        # Cleanup is best-effort and must not hide the original DAST result.
        return False


def main() -> int:
    if len(sys.argv) < 3:
        print("Usage: cleanup_lab09_upload.py UPLOAD_RESPONSE_JSON [UPLOAD_RESPONSE_JSON ...] MEDIA_ROOT", file=sys.stderr)
        return 2
    media_root = Path(sys.argv[-1])
    cleaned = sum(cleanup_upload(Path(payload), media_root) for payload in sys.argv[1:-1])
    if cleaned:
        print(f"Cleaned {cleaned} exact LAB-09 DAST upload(s)")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
