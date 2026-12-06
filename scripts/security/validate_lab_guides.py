#!/usr/bin/env python3
"""Validate minimum completeness of the security LAB guides.

This is a documentation quality gate, not a vulnerability scanner. It deliberately
checks for explicit applicability decisions (including N/A) instead of requiring
every LAB to have a CVE, ATT&CK technique, or dedicated WSTG test.
"""
from __future__ import annotations

import re
from pathlib import Path

LAB_DIR = Path("docs/security/labs")
EXPECTED_LABS = 11

def main() -> int:
    files = sorted(LAB_DIR.glob("LAB-*.md"))
    errors: list[str] = []
    if len(files) != EXPECTED_LABS:
        errors.append(f"Expected {EXPECTED_LABS} LAB guides, found {len(files)}")

    for path in files:
        text = path.read_text(encoding="utf-8")
        checks = {
            "CWE classification": re.search(r"CWE-\d+", text, re.IGNORECASE),
            "CVE or explicit non-applicability": re.search(
                r"CVE-\d{4}-\d+|CVE[^\n]{0,100}(?:не назнач|отсутств|не примен|not applicable|n/?a)",
                text, re.IGNORECASE
            ),
            "CVSS assessment": re.search(r"CVSS", text, re.IGNORECASE),
            "preconditions": re.search(r"предуслов|precondition", text, re.IGNORECASE),
            "tools": re.search(r"инструмент|tooling|Burp|Nmap|WhatWeb|curl", text, re.IGNORECASE),
            "reconnaissance": re.search(r"разведк|reconnaissance|blackbox", text, re.IGNORECASE),
            "evidence": re.search(r"доказательств|evidence", text, re.IGNORECASE),
            "impact": re.search(r"влияние|impact|CIA", text, re.IGNORECASE),
            "remediation section": re.search(
                r"^#{1,4} .*?(?:рекомендац.*устран|remediat)", text, re.IGNORECASE | re.MULTILINE
            ),
            "retest": re.search(r"ретест|повторн.*провер|retest", text, re.IGNORECASE),
            "WSTG applicability": re.search(r"WSTG-|WSTG[^\n]{0,100}(?:не назнач|не примен|not applicable)", text, re.IGNORECASE),
            "test-case passport": re.search(r"паспорт тест-кейс|test case|тест-кейс", text, re.IGNORECASE),
        }
        missing = [name for name, result in checks.items() if not result]
        if missing:
            errors.append(f"{path.name}: missing " + ", ".join(missing))

        if checks["remediation section"]:
            match = re.search(
                r"^#{1,4} .*?(?:рекомендац.*устран|remediat).*?$([\s\S]*?)(?=^#{1,4} |\Z)",
                text, re.IGNORECASE | re.MULTILINE
            )
            if not match or len(re.sub(r"[\s|*_>#-]", "", match.group(1))) < 100:
                errors.append(f"{path.name}: remediation section is too short or empty")

    if errors:
        print("LAB guide validation failed:")
        for error in errors:
            print(f"- {error}")
        return 1
    print(f"LAB guide validation passed: {len(files)} guides contain remediation and retest sections.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
