#!/usr/bin/env python3
"""Targeted AST scanner for hard-coded secrets in Django settings.

The scanner reports identifiers, source locations, lengths and one-way
fingerprints only. Secret values are never copied to stdout, JSON or SARIF.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path
from typing import Any

SECRET_NAMES = {
    "SECRET_KEY": "LAB02-HARDCODED-DJANGO-SECRET-KEY",
    "DEMO_INTERNAL_API_TOKEN": "LAB02-HARDCODED-APPLICATION-SECRET",
    "SPOTIFY_CLIENT_SECRET": "LAB02-HARDCODED-APPLICATION-SECRET",
    "SOUNDCLOUD_CLIENT_SECRET": "LAB02-HARDCODED-APPLICATION-SECRET",
}
RULES: dict[str, dict[str, str]] = {
    "LAB02-HARDCODED-DJANGO-SECRET-KEY": {
        "name": "HardcodedDjangoSecretKey",
        "shortDescription": {"text": "Django SECRET_KEY is hard-coded"},
        "fullDescription": {"text": "A non-empty string literal is assigned to Django SECRET_KEY instead of loading a deployment secret from a protected environment or secret manager."},
        "help": {"text": "Load SECRET_KEY from a deployment secret store, rotate the exposed value, and invalidate sessions/signatures created with the old key where appropriate."},
        "defaultConfiguration": {"level": "error"},
    },
    "LAB02-HARDCODED-APPLICATION-SECRET": {
        "name": "HardcodedApplicationSecret",
        "shortDescription": {"text": "Application credential is hard-coded"},
        "fullDescription": {"text": "A non-empty string literal is assigned to a client secret or internal API token in source code."},
        "help": {"text": "Remove the literal, rotate the credential if it was ever usable, and load it from a protected deployment secret store."},
        "defaultConfiguration": {"level": "warning"},
    },
}


def _target_names(target: ast.expr) -> set[str]:
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, (ast.Tuple, ast.List)):
        names: set[str] = set()
        for item in target.elts:
            names.update(_target_names(item))
        return names
    return set()


def _is_placeholder(value: str) -> bool:
    normalized = value.strip().lower()
    return not normalized or normalized in {
        "changeme", "change-me", "your-secret-here", "example", "placeholder",
    }


def scan_file(path: Path, root: Path) -> list[dict[str, Any]]:
    try:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
    except (OSError, UnicodeError, SyntaxError):
        return []

    findings: list[dict[str, Any]] = []
    for node in ast.walk(tree):
        targets: set[str] = set()
        value_node: ast.expr | None = None
        if isinstance(node, ast.Assign):
            value_node = node.value
            for target in node.targets:
                targets.update(_target_names(target))
        elif isinstance(node, ast.AnnAssign):
            value_node = node.value
            targets.update(_target_names(node.target))

        if not targets or not isinstance(value_node, ast.Constant) or not isinstance(value_node.value, str):
            continue
        value = value_node.value
        if _is_placeholder(value):
            continue

        for name in sorted(targets & SECRET_NAMES.keys()):
            fingerprint = hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]
            findings.append({
                "ruleId": SECRET_NAMES[name],
                "path": path.relative_to(root).as_posix(),
                "line": getattr(node, "lineno", 1),
                "secret_name": name,
                "value_length": len(value),
                "fingerprint": fingerprint,
            })
    return findings


def scan(root: Path) -> list[dict[str, Any]]:
    candidates = sorted({
        *root.glob("config/**/*.py"),
        *root.glob("transfer/**/*.py"),
    })
    findings: list[dict[str, Any]] = []
    for path in candidates:
        findings.extend(scan_file(path, root))
    return findings


def build_sarif(findings: list[dict[str, Any]]) -> dict[str, Any]:
    results = []
    for finding in findings:
        results.append({
            "ruleId": finding["ruleId"],
            "level": RULES[finding["ruleId"]]["defaultConfiguration"]["level"],
            "message": {
                "text": (
                    f"Hard-coded {finding['secret_name']} literal detected; "
                    f"length={finding['value_length']}, "
                    f"sha256_prefix={finding['fingerprint']}. Value redacted."
                )
            },
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {"uri": finding["path"], "uriBaseId": "%SRCROOT%"},
                    "region": {"startLine": finding["line"]},
                }
            }],
            "properties": {
                "secretName": finding["secret_name"],
                "valueLength": finding["value_length"],
                "sha256Prefix": finding["fingerprint"],
                "valueRedacted": True,
            },
        })
    return {
        "version": "2.1.0",
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "runs": [{
            "tool": {
                "driver": {
                    "name": "Playlist Bridge LAB-02 semantic config scanner",
                    "informationUri": "https://github.com/pohib/playlist-bridge",
                    "rules": [
                        {"id": rule_id, **metadata}
                        for rule_id, metadata in RULES.items()
                    ],
                }
            },
            "results": results,
        }],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--sarif", type=Path, required=True)
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument("--require-lab02", action="store_true")
    args = parser.parse_args()

    root = args.root.resolve()
    findings = scan(root)
    args.sarif.parent.mkdir(parents=True, exist_ok=True)
    args.summary.parent.mkdir(parents=True, exist_ok=True)
    args.sarif.write_text(json.dumps(build_sarif(findings), indent=2) + "\n", encoding="utf-8")
    summary = {
        "scanner": "lab02-secret-config",
        "finding_count": len(findings),
        "findings": findings,
        "values_redacted": True,
    }
    args.summary.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    for finding in findings:
        print(
            f"{finding['path']}:{finding['line']}: {finding['secret_name']} "
            f"length={finding['value_length']} sha256_prefix={finding['fingerprint']} "
            "(value redacted)"
        )

    if args.require_lab02:
        names = {finding["secret_name"] for finding in findings}
        required = {"SECRET_KEY", "DEMO_INTERNAL_API_TOKEN"}
        missing = sorted(required - names)
        if missing:
            print("LAB-02 scanner regression: expected hard-coded settings not detected: " + ", ".join(missing))
            return 1
    print(f"LAB-02 semantic config scan complete: {len(findings)} finding(s); values redacted")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
