"""Regression tests for the narrowly scoped LAB-09 upload cleanup helper."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from cleanup_lab09_upload import cleanup_upload


class Lab09UploadCleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.media = self.root / "media"
        self.uploads = self.media / "lab_uploads"
        self.uploads.mkdir(parents=True)
        self.name = "a" * 32 + "_proof.exe.mp3"
        self.target = self.uploads / self.name
        self.target.write_bytes(b"MZLAB-NOT-EXECUTABLE")
        self.payload = self.root / "response.json"
        self.payload.write_text(
            json.dumps({"stored_name": f"lab_uploads/{self.name}"}),
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_removes_only_exact_lab09_upload(self):
        unrelated = self.uploads / "keep-me.mp3"
        unrelated.write_bytes(b"keep")
        self.assertTrue(cleanup_upload(self.payload, self.media))
        self.assertFalse(self.target.exists())
        self.assertTrue(unrelated.exists())

    def test_rejects_unexpected_storage_name(self):
        self.payload.write_text(
            json.dumps({"stored_name": "lab_uploads/../../important.txt"}),
            encoding="utf-8",
        )
        self.assertFalse(cleanup_upload(self.payload, self.media))
        self.assertTrue(self.target.exists())

    def test_rejects_symlinked_upload_directory(self):
        real_uploads = self.root / "real-uploads"
        real_uploads.mkdir()
        (real_uploads / self.name).write_bytes(b"keep")
        self.target.unlink()
        self.uploads.rmdir()
        self.uploads.symlink_to(real_uploads, target_is_directory=True)
        self.assertFalse(cleanup_upload(self.payload, self.media))
        self.assertTrue((real_uploads / self.name).exists())

    def test_rejects_symlinked_target(self):
        outside = self.root / "outside.txt"
        outside.write_text("keep", encoding="utf-8")
        self.target.unlink()
        self.target.symlink_to(outside)
        self.assertFalse(cleanup_upload(self.payload, self.media))
        self.assertTrue(outside.exists())


if __name__ == "__main__":
    unittest.main()
