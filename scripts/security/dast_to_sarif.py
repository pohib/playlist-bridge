#!/usr/bin/env python3
"""Convert OWASP ZAP JSON and confirmed vulnerable-LAB checks to SARIF 2.1.0.

The LAB adapter reports only checks that actually passed in the DAST transcript.
It does not invent an HTTP finding for LAB-02 (static configuration/secrets).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

SARIF_VERSION = "2.1.0"
LAB_RULES: dict[str, dict[str, str]] = {
    "01": {
        "title": "Django DEBUG error page disclosure",
        "cwe": "CWE-215",
        "source_needle": "DEBUG = True",
        "severity": "high",
        "route": "/__broken_lab_dast_missing_route__/",
        "source": "config/settings_vulnerable.py",
        "source_needle": "DEBUG = True",
        "source": "config/settings_vulnerable.py",
        "source_needle": "DEBUG = True",
        "description": "A harmless missing-route request exposed Django debug URL-pattern details.",
        "remediation": "Disable DEBUG outside local development, use a generic error handler, and verify that 404/500 responses disclose no settings, paths, or route internals.",
    },
    "03": {
        "title": "CSRF protection disabled",
        "cwe": "CWE-352",
        "severity": "high",
        "route": "/_lab/csrf/change-state/",
        "source": "config/settings_vulnerable.py",
        "source_needle": "django.middleware.csrf.CsrfViewMiddleware",
        "source": "config/settings_vulnerable.py",
        "source_needle": "django.middleware.csrf.CsrfViewMiddleware",
        "description": "The synthetic state-changing request succeeded without a CSRF token.",
        "remediation": "Enable Django CsrfViewMiddleware, retain CSRF protection on state-changing views, and validate Origin/Referer and CSRF tokens in an authenticated retest.",
    },
    "04": {
        "title": "Insecure direct object reference",
        "cwe": "CWE-639",
        "severity": "high",
        "route": "/_lab/idor/playlists/30000000-0000-4000-8000-000000000001/",
        "source": "transfer/vulnerable_views.py",
        "source_needle": "def insecure_playlist_export",
        "source": "transfer/vulnerable_views.py",
        "source_needle": "def insecure_playlist_export",
        "description": "A reader account accessed a synthetic private playlist owned by another account.",
        "remediation": "Scope every object lookup to the authenticated user or an explicit authorization policy; test cross-user read and write attempts.",
    },
    "05": {
        "title": "Python eval code injection",
        "cwe": "CWE-95",
        "severity": "critical",
        "route": "/_lab/rce/evaluate/",
        "source": "transfer/vulnerable_views.py",
        "source_needle": "def insecure_expression_evaluator",
        "source": "transfer/vulnerable_views.py",
        "source_needle": "def insecure_expression_evaluator",
        "description": "A fixed benign expression executed and returned its marker through the vulnerable evaluation endpoint.",
        "remediation": "Remove eval/exec on untrusted input; use a strict allowlisted parser or typed operations, isolate workers, and retest with harmless markers.",
    },
    "06": {
        "title": "Unsafe NLTK pickle deserialization",
        "cwe": "CWE-502",
        "severity": "critical",
        "route": "/_lab/cve/nltk-model/",
        "source": "transfer/vulnerable_views.py",
        "source_needle": "def insecure_nltk_model_import",
        "source": "transfer/vulnerable_views.py",
        "source_needle": "def insecure_nltk_model_import",
        "description": "The synthetic pickle marker was processed by the vulnerable NLTK model-loading path.",
        "remediation": "Upgrade NLTK to a maintained patched release (at least 3.10.3 for the documented advisory set), reject untrusted pickle artifacts, verify provenance and integrity, and isolate model-loading workers.",
    },
    "07": {
        "title": "Proxy-Authorization forwarding exposure",
        "cwe": "CWE-200",
        "severity": "medium",
        "route": "/_lab/cve/requests-redirect/",
        "source": "requirements-vulnerable.txt",
        "source_needle": "requests==2.30.0",
        "source": "requirements-vulnerable.txt",
        "source_needle": "requests==2.30.0",
        "description": "The offline redirect-preparation probe confirmed that Proxy-Authorization would be forwarded; no network request or credential exfiltration was performed.",
        "remediation": "Upgrade Requests to at least 2.31.0 (prefer a maintained pinned release), keep proxy credentials out of URL userinfo, and prevent proxy authorization from crossing trust boundaries or reaching origin servers.",
    },
    "08": {
        "title": "SQL injection in playlist search",
        "cwe": "CWE-89",
        "severity": "critical",
        "route": "/_lab/sqli/playlists/",
        "source": "transfer/vulnerable_views.py",
        "source_needle": "def insecure_playlist_search_sql",
        "source": "transfer/vulnerable_views.py",
        "source_needle": "def insecure_playlist_search_sql",
        "description": "A controlled SQL injection probe returned both synthetic users' private playlists.",
        "remediation": "Replace string-built SQL with Django ORM or parameterized queries, validate input by type/length, and retest with cross-account fixtures.",
    },
    "09": {
        "title": "Upload validation bypass",
        "cwe": "CWE-434",
        "severity": "high",
        "route": "/_lab/upload/mime/",
        "source": "transfer/vulnerable_views.py",
        "source_needle": "def insecure_mime_upload",
        "source": "transfer/vulnerable_views.py",
        "source_needle": "def insecure_mime_upload",
        "description": "A harmless MZ-prefixed file with a double extension was accepted by the vulnerable upload handler; execution was not attempted.",
        "remediation": "Allowlist extensions, verify content using server-side parsers/signatures, generate storage names, store uploads outside executable/public paths, and enforce size limits.",
    },
    "10": {
        "title": "Open redirect",
        "cwe": "CWE-601",
        "severity": "medium",
        "route": "/_lab/redirect/",
        "source": "transfer/vulnerable_views.py",
        "source_needle": "def insecure_open_redirect",
        "source": "transfer/vulnerable_views.py",
        "source_needle": "def insecure_open_redirect",
        "description": "The endpoint returned an external Location header; the .invalid destination was inspected but never followed.",
        "remediation": "Accept only relative local destinations or an explicit trusted-host allowlist; reject scheme-relative and external URLs and retest redirect chains.",
    },
    "11": {
        "title": "Administrative authorization boundary failure",
        "cwe": "CWE-862",
        "severity": "high",
        "route": "/_lab/admin/",
        "source": "transfer/vulnerable_views.py",
        "source_needle": "def insecure_admin_console",
        "source": "transfer/vulnerable_views.py",
        "source_needle": "def insecure_admin_console",
        "description": "An ordinary authenticated user could read the deliberately exposed LAB admin-surface endpoint while the protected control panel denied access.",
        "remediation": "Enforce server-side staff/superuser permissions on every administrative view and object; default-deny, audit authorization checks, and retest with ordinary, staff, and superuser roles.",
    },
}

def _level(severity: str) -> str:
    return {"critical": "error", "high": "error", "medium": "warning", "low": "note", "info": "note"}.get(severity.lower(), "warning")

def _stable_fingerprint(rule_id: str, uri: str, message: str) -> str:
    return hashlib.sha256(f"{rule_id}|{uri}|{message}".encode("utf-8")).hexdigest()

def _result(rule_id: str, title: str, description: str, severity: str, artifact_uri: str,
            cwe: str | None = None, evidence: str | None = None,
            properties: dict[str, Any] | None = None, start_line: int = 1) -> dict[str, Any]:
    message = description
    result: dict[str, Any] = {
        "ruleId": rule_id,
        "level": _level(severity),
        "message": {"text": message},
        "locations": [{
            "physicalLocation": {
                "artifactLocation": {"uri": artifact_uri},
                "region": {"startLine": start_line},
            }
        }],
        "partialFingerprints": {
            "primaryLocationLineHash": _stable_fingerprint(rule_id, artifact_uri, message)
        },
        "properties": {"severity": severity, **(properties or {})},
    }
    if cwe:
        result["properties"]["cwe"] = cwe
    if evidence:
        result["properties"]["evidence"] = evidence[:2000]
    return result

def _source_line(path: str, needle: str) -> int:
    try:
        for line_number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
            if needle in line:
                return line_number
    except OSError:
        pass
    return 1

def _source_line(path: str, needle: str) -> int:
    try:
        for line_number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
            if needle in line:
                return line_number
    except OSError:
        pass
    return 1

def _zap_risk(alert: dict[str, Any]) -> str:
    raw = str(alert.get("riskcode", "")).strip()
    if raw == "3":
        return "high"
    if raw == "2":
        return "medium"
    if raw == "1":
        return "low"
    if raw == "0":
        return "info"
    text = str(alert.get("riskdesc", "")).lower()
    for name in ("high", "medium", "low", "informational"):
        if name in text:
            return "info" if name == "informational" else name
    return "medium"

def parse_zap_report(path: Path) -> tuple[list[dict[str, Any]], dict[str, dict[str, str]]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Warning: could not read ZAP JSON report {path}: {exc}")
        return [], {}
    results: list[dict[str, Any]] = []
    rules: dict[str, dict[str, str]] = {}
    for site in payload.get("site", []):
        for alert in site.get("alerts", []):
            plugin_id = str(alert.get("pluginid") or alert.get("alertRef") or "unknown")
            rule_id = f"ZAP-{plugin_id}"
            title = str(alert.get("alert") or alert.get("name") or f"ZAP alert {plugin_id}")
            description = str(alert.get("desc") or alert.get("description") or title)
            solution = str(alert.get("solution") or "Review the scanner evidence and apply the vendor-recommended remediation.")
            cwe_id = str(alert.get("cweid") or "").strip()
            cwe = f"CWE-{cwe_id}" if cwe_id.isdigit() and int(cwe_id) > 0 else None
            severity = _zap_risk(alert)
            rules[rule_id] = {
                "name": title,
                "shortDescription": title,
                "fullDescription": description,
                "help": solution,
                "defaultConfiguration": {"level": _level(severity)},
                "properties": {"tags": ["security", "DAST"] + ([cwe] if cwe else []), "severity": severity},
            }
            instances = alert.get("instances") or [{}]
            for instance in instances:
                uri = str(instance.get("uri") or site.get("@name") or site.get("name") or "unknown")
                evidence_parts = [
                    f"Method: {instance.get('method')}" if instance.get("method") else "",
                    f"Parameter: {instance.get('param')}" if instance.get("param") else "",
                    f"Evidence: {instance.get('evidence')}" if instance.get("evidence") else "",
                    f"Confidence: {alert.get('confidence')}" if alert.get("confidence") else "",
                ]
                results.append(_result(
                    rule_id, title, description, severity, "docs/security/dast-findings.md", cwe,
                    "; ".join(part for part in evidence_parts if part),
                    {"scanner": "OWASP ZAP", "pluginId": plugin_id, "solution": solution, "endpoint": uri},
                ))
    return results, rules

def parse_broken_lab_report(path: Path) -> tuple[list[dict[str, Any]], dict[str, dict[str, str]]]:
    if not path.exists():
        return [], {}
    text = path.read_text(encoding="utf-8", errors="replace")
    target_match = re.search(r"^Target:\s*(\S+)", text, re.MULTILINE)
    target = target_match.group(1).rstrip("/") + "/" if target_match else "http://127.0.0.1:8001/"
    results: list[dict[str, Any]] = []
    rules: dict[str, dict[str, str]] = {}
    for match in re.finditer(r"^PASS LAB-(\d{2}) (.+)$", text, re.MULTILINE):
        lab_id, evidence = match.groups()
        spec = LAB_RULES.get(lab_id)
        if not spec:
            continue
        rule_id = f"BROKEN-LAB-{lab_id}"
        endpoint = urljoin(target, spec["route"].lstrip("/"))
        source_path = spec["source"]
        source_line = _source_line(source_path, spec["source_needle"])
        title = f"LAB-{lab_id}: {spec['title']}"
        description = spec["description"]
        rules[rule_id] = {
            "name": title,
            "shortDescription": {"text": title},
            "fullDescription": {"text": description},
            "help": {"text": spec["remediation"]},
            "defaultConfiguration": {"level": _level(spec["severity"])},
            "properties": {"tags": ["security", "DAST", spec["cwe"], f"LAB-{lab_id}"], "severity": spec["severity"]},
        }
        results.append(_result(
            rule_id, title, description, spec["severity"], source_path, spec["cwe"], evidence,
            {"scanner": "playlist-bridge LAB DAST", "lab": f"LAB-{lab_id}", "remediation": spec["remediation"], "endpoint": endpoint},
            source_line,
        ))
    return results, rules

def build_sarif(zap_paths: list[Path], broken_path: Path | None) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    rules: dict[str, dict[str, str]] = {}
    for path in zap_paths:
        if path.exists():
            found, found_rules = parse_zap_report(path)
            results.extend(found)
            rules.update(found_rules)
    if broken_path:
        found, found_rules = parse_broken_lab_report(broken_path)
        results.extend(found)
        rules.update(found_rules)
    return {
        "version": SARIF_VERSION,
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "runs": [{
            "tool": {"driver": {
                "name": "DAST SARIF aggregator",
                "informationUri": "https://github.com/pohib/playlist-bridge",
                "rules": [{"id": rule_id, **definition} for rule_id, definition in sorted(rules.items())],
            }},
            "results": results,
            "columnKind": "utf16CodeUnits",
        }],
    }

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zap-report", action="append", default=[], help="OWASP ZAP JSON report; may be repeated")
    parser.add_argument("--broken-lab-report", type=Path, help="Transcript from broken_lab_dast_check.sh")
    parser.add_argument("--output", type=Path, required=True, help="Output SARIF file")
    args = parser.parse_args()
    zap_paths = [Path(item) for item in args.zap_report]
    sarif = build_sarif(zap_paths, args.broken_lab_report)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(sarif, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"SARIF written: {args.output} ({len(sarif['runs'][0]['results'])} findings)")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
