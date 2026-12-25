#!/usr/bin/env python3
"""Verify that patched NLTK rejects the LAB-06 pickle payload before execution."""
from __future__ import annotations

import json
import pickle
import subprocess
import sys
import tempfile
from pathlib import Path

import nltk
from nltk.parse.transitionparser import TransitionParser


def main() -> int:
    version = tuple(int(part) for part in nltk.__version__.split(".")[:3])
    if version < (3, 10, 0):
        raise SystemExit(
            f"LAB-06 fixed-version retest requires NLTK >=3.10.0, got {nltk.__version__}"
        )

    with tempfile.TemporaryDirectory(prefix="lab06-fixed-nltk-") as directory:
        root = Path(directory)
        model_path = root / "untrusted-model.pkl"
        marker_path = root / "must-not-exist.txt"

        class MarkerPayload:
            def __reduce__(self):
                command = (
                    "from pathlib import Path; "
                    f"Path({str(marker_path)!r}).write_text('NLTK-CVE-78683-EXECUTED')"
                )
                return subprocess.check_output, ([sys.executable, "-c", command],)

        model_path.write_bytes(pickle.dumps(MarkerPayload()))
        parser = TransitionParser(TransitionParser.ARC_STANDARD)
        try:
            parser.parse([], str(model_path))
        except pickle.UnpicklingError as exc:
            if marker_path.exists():
                raise SystemExit("LAB-06 regression failed: pickle payload executed") from exc
            print(json.dumps({
                "lab_id": "06",
                "nltk_version": nltk.__version__,
                "verification": "patched-component",
                "blocked": True,
                "exception": type(exc).__name__,
                "marker_created": False,
            }, sort_keys=True))
            return 0

        if marker_path.exists():
            raise SystemExit("LAB-06 regression failed: pickle payload executed")
        raise SystemExit(
            "LAB-06 regression failed: patched TransitionParser.parse accepted the untrusted pickle"
        )


if __name__ == "__main__":
    raise SystemExit(main())
