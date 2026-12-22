from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from lab02_secret_config_check import build_sarif, scan


class Lab02SecretConfigScannerTests(unittest.TestCase):
    def test_detects_literal_secret_without_disclosing_value(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "config"
            config.mkdir()
            secret = "unit-test-secret-value-must-not-leak"
            (config / "settings_vulnerable.py").write_text(
                f'SECRET_KEY = "{secret}"\n'
                'DEMO_INTERNAL_API_TOKEN = "demo-token-value"\n',
                encoding="utf-8",
            )

            findings = scan(root)
            self.assertEqual(
                {finding["secret_name"] for finding in findings},
                {"SECRET_KEY", "DEMO_INTERNAL_API_TOKEN"},
            )
            sarif = json.dumps(build_sarif(findings))
            self.assertNotIn(secret, sarif)
            self.assertNotIn("demo-token-value", sarif)
            self.assertIn("valueRedacted", sarif)
            self.assertNotIn("sha256", sarif.lower())
            self.assertNotIn("fingerprint", sarif.lower())

    def test_ignores_environment_backed_and_empty_values(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "config"
            config.mkdir()
            (config / "settings.py").write_text(
                'SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]\n'
                'SPOTIFY_CLIENT_SECRET = os.getenv("SPOTIFY_CLIENT_SECRET", "")\n',
                encoding="utf-8",
            )
            self.assertEqual(scan(root), [])

    def test_ignores_common_documentation_placeholders(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "config"
            config.mkdir()
            (config / "settings.py").write_text(
                'SECRET_KEY = "change-me"\n',
                encoding="utf-8",
            )
            self.assertEqual(scan(root), [])


if __name__ == "__main__":
    unittest.main()
