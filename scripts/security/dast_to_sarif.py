#!/usr/bin/env python3
"""Normalize scanner output and independently verified LAB test evidence to SARIF.

This module is a reporter/validator, not a vulnerability detector. Live LAB
checks are executed by broken_lab_dast_check.sh (and the offline component
harness); this module validates their structured evidence and maps each
scenario ID to its rule metadata and source-code navigation location.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

SARIF_VERSION = "2.1.0"
# This ZAP API-scan script flags HTML from UI routes, slash redirects and
# unsupported-method probes as Low. Keep the raw report; validate supported
# JSON API routes separately before creating Code Scanning alerts.
INFORMATIONAL_ZAP_PLUGIN_IDS = {"100001"}
LAB_METADATA: dict[str, dict[str, Any]] = {
    "01": {
        "source_location": {"uri": "config/settings_vulnerable.py", "start_line": 7},
        "title": "Django DEBUG error page disclosure",
        "cwe": "CWE-215",
        "severity": "high",
        "description": "A harmless missing-route request exposed Django debug URL-pattern details.",
        "remediation": "Disable DEBUG outside local development, use a generic error handler, and verify that 404/500 responses disclose no settings, paths, or route internals.",
    },
    "03": {
        "source_location": {"uri": "config/settings_vulnerable.py", "start_line": 21},
        "title": "CSRF protection disabled",
        "cwe": "CWE-352",
        "severity": "medium",
        "description": "The state-changing request succeeded without a CSRF token. This proves missing server-side token enforcement; browser cross-site cookie behavior (including SameSite) is not established by this HTTP check alone.",
        "remediation": "Enable Django CsrfViewMiddleware, retain CSRF protection on state-changing views, and validate Origin/Referer and CSRF tokens in an authenticated retest.",
    },
    "04": {
        "source_location": {"uri": "transfer/vulnerable_views.py", "start_line": 60},
        "title": "Insecure direct object reference",
        "cwe": "CWE-639",
        "severity": "high",
        "description": "A reader account accessed a synthetic private playlist owned by another account.",
        "remediation": "Scope every object lookup to the authenticated user or an explicit authorization policy; test cross-user read and write attempts.",
    },
    "05": {
        "source_location": {"uri": "transfer/vulnerable_views.py", "start_line": 89},
        "title": "Python eval code injection",
        "cwe": "CWE-95",
        "severity": "critical",
        "description": "A fixed benign expression executed and returned its marker through the vulnerable evaluation endpoint.",
        "remediation": "Remove eval/exec on untrusted input; use a strict allowlisted parser or typed operations, isolate workers, and retest with harmless markers.",
    },
    "06": {
        "source_location": {"uri": "transfer/vulnerable_views.py", "start_line": 123},
        "title": "Unsafe NLTK pickle deserialization",
        "cwe": "CWE-502",
        "cve": "CVE-2026-78683",
        "severity": "critical",
        "description": "The synthetic pickle marker was processed by the vulnerable NLTK model-loading path.",
        "remediation": "Upgrade NLTK to 3.10.0 or later (3.10.0 is the first fixed release for CVE-2026-78683); prefer the latest maintained release, recheck subsequent advisories, reject untrusted pickle artifacts, verify provenance and integrity, and isolate model-loading workers.",
    },
    "08": {
        "source_location": {"uri": "transfer/vulnerable_views.py", "start_line": 248},
        "title": "SQL injection in playlist search",
        "cwe": "CWE-89",
        "severity": "critical",
        "description": "A controlled SQL injection probe returned both synthetic users' private playlists.",
        "remediation": "Replace string-built SQL with Django ORM or parameterized queries, validate input by type/length, and retest with cross-account fixtures.",
    },
    "09": {
        "source_location": {"uri": "transfer/vulnerable_views.py", "start_line": 39},
        "title": "Upload validation bypass",
        "cwe": "CWE-434",
        "severity": "high",
        "description": "A harmless MZ-prefixed file with a double extension was accepted by the vulnerable upload handler; execution was not attempted.",
        "remediation": "Allowlist extensions, verify content using server-side parsers/signatures, generate storage names, store uploads outside executable/public paths, and enforce size limits.",
    },
    "10": {
        "source_location": {"uri": "transfer/vulnerable_views.py", "start_line": 206},
        "title": "Open redirect",
        "cwe": "CWE-601",
        "severity": "medium",
        "description": "The endpoint returned an external Location header; the .invalid destination was inspected but never followed.",
        "remediation": "Accept only relative local destinations or an explicit trusted-host allowlist; reject scheme-relative and external URLs and retest redirect chains.",
    },
    "11": {
        "source_location": {"uri": "transfer/vulnerable_views.py", "start_line": 294},
        "title": "Administrative authorization boundary failure",
        "cwe": "CWE-862",
        "severity": "high",
        "description": "An ordinary authenticated user could read the deliberately exposed LAB admin-surface endpoint while the protected control panel denied access.",
        "remediation": "Enforce server-side staff/superuser permissions on every administrative view and object; default-deny, audit authorization checks, and retest with ordinary, staff, and superuser roles.",
    },
    "13": {
        "source_location": {"uri": "transfer/vulnerable_views.py", "start_line": 411, "end_line": 412},
        "title": "Django ORM range lookup SQL injection precondition",
        "cwe": "CWE-89",
        "cve": "CVE-2026-132092",
        "severity": "high",
        "cvss": "8.8",
        "cvss_version": "3.1",
        "cvss_vector": "CVSS:3.1/AV:N/AC:L/PR:L/UI:N/S:U/C:H/I:H/A:H",
        "cvss_v4": "8.7",
        "cvss_v4_vector": "CVSS:4.0/AV:N/AC:L/AT:N/PR:L/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N",
        "upstream_cvss": "9.8",
        "upstream_cvss_version": "3.1",
        "upstream_cvss_vector": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H",
        "upstream_cvss_v4": "9.3",
        "upstream_cvss_v4_vector": "CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N",
        "description": "The upstream CVE is rated CVSS 3.1 9.8 (PR:N), but this LAB's HTTP exploit route requires an authenticated reader (PR:L). The scenario-specific score is therefore 8.8 High; the PoC exercises the percent-bearing range alias and records the bilateral __in driver rejection without claiming successful extraction.",
        "remediation": "Upgrade Django to 6.1.4, 6.0.11, or 5.2.20 as appropriate; never derive ORM aliases or key transforms from untrusted input; validate range lookups to exactly two typed values.",
    },
    "14": {
        "source_location": {"uri": "transfer/vulnerable_views.py", "start_line": 551, "end_line": 553},
        "title": "Django RasterField server-side file write",
        "cwe": "CWE-73",
        "cve": "CVE-2026-124827",
        "severity": "high",
        "cvss": "8.8",
        "cvss_version": "3.1",
        "cvss_vector": "CVSS:3.1/AV:N/AC:L/PR:L/UI:N/S:U/C:H/I:H/A:H",
        "cvss_v4": "8.7",
        "cvss_v4_vector": "CVSS:4.0/AV:N/AC:L/AT:N/PR:L/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N",
        "upstream_cvss": "8.8",
        "upstream_cvss_version": "3.1",
        "upstream_cvss_vector": "CVSS:3.1/AV:N/AC:L/PR:L/UI:N/S:U/C:H/I:H/A:H",
        "upstream_cvss_v4": "8.7",
        "upstream_cvss_v4_vector": "CVSS:4.0/AV:N/AC:L/AT:N/PR:L/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N",
        "description": "An authenticated reader caused GDAL to create a synthetic one-pixel TIFF when the lazy RasterField descriptor evaluated a user-influenced raster definition; the route requires PR:L and the PoC confines output to a disposable temporary directory without executing it.",
        "remediation": "Upgrade Django to 6.1.4, 6.0.11, or 5.2.20 as appropriate; do not expose RasterField through admin, ModelForms, or writable serializers to untrusted users; reject untrusted raster definitions and validate GDAL paths/drivers.",
    },
    "12": {
        "source_location": {"uri": "transfer/vulnerable_views.py", "start_line": 314},
        "title": "Django truncatechars_html HTML attribute injection",
        "cwe": "CWE-79",
        "cve": "CVE-2026-115868",
        "severity": "medium",
        "description": "An exact-length untrusted text value was returned as safe HTML by the affected Django 6.1.3 truncatechars_html filter and broke out of an HTML attribute. CI used an inert marker and did not execute JavaScript.",
        "remediation": "Upgrade Django to 6.1.4 or a newer supported security release, avoid rendering user-controlled safe HTML in attributes, retain template autoescaping, and retest the exact-length input and ordinary preview.",
    },
}

def _security_score(severity: str, cvss_score: str | None = None) -> str | None:
    # Preserve the assessed CVSS score for findings that carry one; use
    # normalized severity bands only when no finding-specific score exists.
    if cvss_score is not None:
        return cvss_score
    return {"critical": "9.5", "high": "8.0", "medium": "5.5", "low": "2.5"}.get(severity.lower())

def _level(severity: str) -> str:
    return {"critical": "error", "high": "error", "medium": "warning", "low": "note", "info": "note"}.get(severity.lower(), "warning")

def _result(rule_id: str, title: str, description: str, severity: str, artifact_uri: str,
            cwe: str | None = None, evidence: str | None = None,
            properties: dict[str, Any] | None = None, start_line: int = 1,
            end_line: int | None = None) -> dict[str, Any]:
    message = description
    if evidence:
        message += f"\n\nEvidence: {evidence[:2000]}"
    result: dict[str, Any] = {
        "ruleId": rule_id,
        "level": _level(severity),
        "message": {"text": message},
        "locations": [{
            "physicalLocation": {
                "artifactLocation": {"uri": artifact_uri, "uriBaseId": "%SRCROOT%"},
                "region": {"startLine": start_line, **({"endLine": end_line} if end_line is not None else {})},
            }
        }],
        "properties": {"severity": severity, **(properties or {})},
    }
    if cwe:
        result["properties"]["cwe"] = cwe
    if evidence:
        result["properties"]["evidence"] = evidence[:2000]
    return result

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

def parse_zap_report(path: Path) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    results: list[dict[str, Any]] = []
    rules: dict[str, dict[str, Any]] = {}
    for site in payload.get("site", []):
        for alert in site.get("alerts", []):
            plugin_id = str(alert.get("pluginid") or alert.get("alertRef") or "unknown")
            if plugin_id in INFORMATIONAL_ZAP_PLUGIN_IDS:
                continue
            rule_id = f"ZAP-{plugin_id}"
            title = str(alert.get("alert") or alert.get("name") or f"ZAP alert {plugin_id}")
            description = str(alert.get("desc") or alert.get("description") or title)
            solution = str(alert.get("solution") or "Review the scanner evidence and apply the vendor-recommended remediation.")
            cwe_id = str(alert.get("cweid") or "").strip()
            cwe = f"CWE-{cwe_id}" if cwe_id.isdigit() and int(cwe_id) > 0 else None
            severity = _zap_risk(alert)
            # Informational observations stay in the full report artifact, not security alerts.
            if severity == "info":
                continue
            rules[rule_id] = {
                "name": title,
                "shortDescription": {"text": title},
                "fullDescription": {"text": description},
                "help": {"text": solution},
                "defaultConfiguration": {"level": _level(severity)},
                "properties": {"tags": ["security", "DAST"] + ([cwe] if cwe else []), "severity": severity, "precision": "medium", **({"security-severity": _security_score(severity)} if _security_score(severity) else {})},
            }
            instances = alert.get("instances") or [{}]
            endpoints: list[str] = []
            evidence_parts: list[str] = []
            for instance in instances:
                uri = str(instance.get("uri") or site.get("@name") or site.get("name") or "unknown")
                if uri not in endpoints:
                    endpoints.append(uri)
                details = [
                    f"Method: {instance.get('method')}" if instance.get("method") else "",
                    f"Parameter: {instance.get('param')}" if instance.get("param") else "",
                    f"Evidence: {instance.get('evidence')}" if instance.get("evidence") else "",
                    f"Attack: {instance.get('attack')}" if instance.get("attack") else "",
                ]
                detail_text = "; ".join(part for part in details if part)
                if detail_text and detail_text not in evidence_parts:
                    evidence_parts.append(detail_text)
            endpoint_summary = "\n".join(f"- {uri}" for uri in endpoints[:20])
            result_description = description
            if endpoint_summary:
                result_description += f"\n\nAffected endpoints ({len(endpoints)}):\n{endpoint_summary}"
            result_description += f"\n\nRemediation: {solution}"
            results.append(_result(
                rule_id, title, result_description, severity, "docs/security/dast-findings.md", cwe,
                " | ".join(evidence_parts[:20]),
                {
                    "scanner": "OWASP ZAP",
                    "pluginId": plugin_id,
                    "solution": solution,
                    "endpoint": endpoints[0] if endpoints else str(site.get("@name") or "unknown"),
                    "endpoints": endpoints[:20],
                    "instance_count": len(instances),
                    **({"endpoints_truncated": True} if len(endpoints) > 20 else {}),
                },
            ))
    return results, rules

def parse_broken_lab_report(path: Path) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Convert only independently validated live-HTTP evidence into SARIF."""
    if not path.is_file():
        raise FileNotFoundError(f"LAB DAST JSON evidence not found: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schema_version") != 1 or not isinstance(payload.get("findings"), list):
        raise ValueError("Unsupported LAB DAST evidence schema")

    component_probes = payload.get("component_probes", [])
    if not isinstance(component_probes, list):
        raise TypeError("LAB DAST component_probes must be a list")
    seen_component_probes: set[str] = set()
    for probe in component_probes:
        if not isinstance(probe, dict) or str(probe.get("lab_id", "")).zfill(2) != "07":
            raise ValueError("Unsupported LAB DAST component probe")
        if "07" in seen_component_probes:
            raise ValueError("LAB-07: duplicate offline component probe")
        seen_component_probes.add("07")
        if probe.get("confirmed") is not True or probe.get("verification") != "offline-component":
            raise ValueError("LAB-07: component evidence is not explicitly offline")
        if probe.get("component") != "Python Requests":
            raise ValueError("LAB-07: unexpected component")
        version = str(probe.get("component_version", ""))
        try:
            raw_version_parts = tuple(int(part) for part in version.split(".")[:3])
        except ValueError as exc:
            raise ValueError("LAB-07: invalid Requests version") from exc
        if len(raw_version_parts) < 2:
            raise ValueError("LAB-07: invalid Requests version")
        version_parts = raw_version_parts + (0,) * (3 - len(raw_version_parts))
        if not ((2, 3, 0) <= version_parts < (2, 31, 0)):
            raise ValueError("LAB-07: Requests version is outside CVE-2023-32681 affected range")
        if probe.get("redirect_destination") != "https://lab-destination.invalid/collect":
            raise ValueError("LAB-07: unexpected redirect destination")
        if probe.get("proxy_authorization_prepared") is not True:
            raise ValueError("LAB-07: prepared Proxy-Authorization evidence is missing")
        if probe.get("network_request_sent") is not False:
            raise ValueError("LAB-07: offline probe must not send a network request")
        if probe.get("destination_received_header") is not None:
            raise ValueError("LAB-07: offline probe cannot claim destination receipt")
        if not str(probe.get("proof_boundary", "")).strip():
            raise ValueError("LAB-07: proof boundary is missing")
    # LAB-07 remains component-level evidence and is never emitted as a SARIF
    # finding until a real application call path and network-level reproduction
    # are independently demonstrated.

    expected = {
        "01": (404, "GET", "anonymous", "/__broken_lab_dast_missing_route__/", ("Django tried these URL patterns", "config.vulnerable_urls")),
        "03": (200, "POST", "lab_dast_reader", "/_lab/csrf/change-state/", ("LAB-CSRF-DYNAMIC-MARKER",)),
        "04": (200, "GET", "lab_dast_reader", "/_lab/idor/playlists/", ("LAB DAST owner private track",)),
        "05": (200, "POST", "lab_dast_reader", "/_lab/rce/evaluate/", ("LAB-RCE-DYNAMIC-MARKER",)),
        "06": (200, "POST multipart", "lab_dast_reader", "/_lab/cve/nltk-model/", ("NLTK-CVE-78683-OK",)),
        "08": (200, "GET", "lab_dast_reader", "/_lab/sqli/playlists/", ("LAB DAST owner private playlist", "LAB DAST reader private playlist")),
        "09": (200, "POST multipart", "lab_dast_reader", "/_lab/upload/mime/", ('"accepted": true', '"content_starts_with_mz": true', '"execution_performed": false')),
        "10": (302, "GET", "anonymous", "/_lab/redirect/", ("Location: https://redirect-target.invalid/lab-proof",)),
        "11": (200, "GET", "lab_dast_reader", "/_lab/admin/", ('"is_staff": false', "lab_dast_staff")),
        "12": (200, "GET", "lab_dast_reader", "/_lab/cve/django-truncatechars-html/",
               ('data-preview="x" data-lab-xss="1"', 'data-django-version="6.1.3"')),
        "13": (200, "GET", "lab_dast_reader", "/_lab/cve/django-range-lookup/",
               ('"cve": "CVE-2026-132092"', '"alias": "lab%sy"', '"rhs_count": 3',
                "LAB-13-EXTRA-RHS-MARKER", '"lookup": "in"', '"transform": "bilateral"',
                '"json_key_transform": "candidates__x%sy"')),
        "14": (200, "POST", "lab_dast_reader", "/_lab/cve/django-rasterfield-write/",
               ('"cve": "CVE-2026-124827"', '"written": true', '"execution_performed": false', '"file_content_executed": false')),
    }
    control_specs = {
        "04": {"owner-baseline": (200, "GET", "lab_dast_owner", "/_lab/idor/playlists/", ("LAB DAST owner private track",))},
        "08": {"reader-baseline": (200, "GET", "lab_dast_reader", "/_lab/sqli/playlists/", ("LAB DAST reader private playlist",))},
        "09": {
            "metadata-baseline": (200, "POST multipart", "lab_dast_reader", "/_lab/upload/mime/", ('"accepted": true',)),
            "rejected-metadata-control": (415, "POST multipart", "lab_dast_reader", "/_lab/upload/mime/", ()),
        },
        "11": {"protected-control-denial": (302, "GET", "lab_dast_reader", "/control/", ())},
        "12": {
            "ordinary-preview-control": (
                200, "GET", "lab_dast_reader", "/_lab/cve/django-truncatechars-html/",
                ('data-preview="ordinary-preview"',),
            ),
            "truncator-ordinary-preview-control": (
                200, "GET", "lab_dast_reader", "/_lab/cve/django-truncatechars-html/",
                ('data-preview="ordinary-preview"',),
            ),
        },
    }

    def validate_controls(lab_id: str, finding: dict[str, Any], target: str) -> list[dict[str, Any]]:
        required = control_specs.get(lab_id)
        controls = finding.get("controls")
        if required is None:
            if controls not in (None, []):
                raise ValueError(f"LAB-{lab_id}: unexpected control evidence")
            return []
        if not isinstance(controls, list):
            raise TypeError(f"LAB-{lab_id}: structured control evidence is missing")
        by_name = {}
        for control in controls:
            if not isinstance(control, dict):
                raise TypeError(f"LAB-{lab_id}: malformed control evidence")
            name = str(control.get("name", ""))
            if not name or name in by_name:
                raise ValueError(f"LAB-{lab_id}: duplicate or unnamed control evidence")
            by_name[name] = control
        if set(by_name) != set(required):
            raise ValueError(f"LAB-{lab_id}: control evidence set is incomplete or unexpected")
        validated = []
        for name, (status_expected, method_expected, role_expected, path_expected, fragments) in required.items():
            control = by_name[name]
            endpoint = str(control.get("endpoint", ""))
            request = control.get("request") or {}
            response = control.get("response") or {}
            if not endpoint.startswith(target + path_expected):
                raise ValueError(f"LAB-{lab_id}: {name} endpoint is unexpected")
            if request.get("method") != method_expected or request.get("role") != role_expected or not request.get("description"):
                raise ValueError(f"LAB-{lab_id}: {name} request context is invalid")
            if response.get("status") != status_expected:
                raise ValueError(f"LAB-{lab_id}: {name} unexpected HTTP status")
            body = str(response.get("body_excerpt", ""))
            if any(fragment not in body for fragment in fragments):
                raise ValueError(f"LAB-{lab_id}: {name} response is missing proof fragments")
            validated.append({"name": name, "endpoint": endpoint, "http_method": method_expected,
                              "http_status": status_expected, "role": role_expected, "body_excerpt": body[:1000]})
        return validated

    results: list[dict[str, Any]] = []
    rules: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    for finding in payload["findings"]:
        lab_id = str(finding.get("lab_id", "")).zfill(2)
        spec = LAB_METADATA.get(lab_id)
        if lab_id not in expected or spec is None:
            raise ValueError(f"LAB-{lab_id}: no eligible live-HTTP DAST rule")
        if lab_id in seen:
            raise ValueError(f"LAB-{lab_id}: duplicate evidence record")
        seen.add(lab_id)
        if finding.get("confirmed") is not True or finding.get("verification") != "live-http":
            raise ValueError(f"LAB-{lab_id}: finding is not confirmed by live HTTP")
        endpoint = str(finding.get("endpoint", ""))
        target = str(payload.get("target", ""))
        if not endpoint.startswith(target) or not target.startswith(("http://127.0.0.1:", "http://localhost:")):
            raise ValueError(f"LAB-{lab_id}: endpoint is outside the isolated local target")
        request = finding.get("request") or {}
        response = finding.get("response") or {}
        method = str(request.get("method", ""))
        status = response.get("status")
        body = str(response.get("body_excerpt", ""))
        proof = str(finding.get("proof", ""))
        expected_status, expected_method, expected_role, expected_path, required_fragments = expected[lab_id]
        if not method or not request.get("description") or not request.get("role"):
            raise ValueError(f"LAB-{lab_id}: request context is incomplete")
        if method != expected_method or request["role"] != expected_role:
            raise ValueError(f"LAB-{lab_id}: unexpected method/role {method!r}/{request.get('role')!r}")
        if not endpoint.startswith(target + expected_path):
            raise ValueError(f"LAB-{lab_id}: unexpected endpoint {endpoint!r}")
        if status != expected_status:
            raise ValueError(f"LAB-{lab_id}: unexpected HTTP status {status!r}")
        body_for_match = body.casefold() if lab_id == "10" else body
        missing = [
            fragment for fragment in required_fragments
            if (fragment.casefold() if lab_id == "10" else fragment) not in body_for_match
        ]
        if missing:
            raise ValueError(f"LAB-{lab_id}: response does not contain proof fragments: {missing}")
        if not proof:
            raise ValueError(f"LAB-{lab_id}: proof description is empty")
        validated_controls = validate_controls(lab_id, finding, target)

        source_location = spec.get("source_location") or {}
        artifact_uri = str(source_location.get("uri", ""))
        start_line = source_location.get("start_line")
        end_line = source_location.get("end_line")
        source_path = Path(artifact_uri)
        source_line_count = len(source_path.read_text(encoding="utf-8").splitlines()) if source_path.is_file() else 0
        if (
            not artifact_uri
            or not source_path.is_file()
            or not isinstance(start_line, int)
            or start_line < 1
            or start_line > source_line_count
            or (end_line is not None and (
                not isinstance(end_line, int) or end_line < start_line or end_line > source_line_count
            ))
        ):
            raise ValueError(f"LAB-{lab_id}: invalid SARIF source location {artifact_uri!r}:{start_line!r}")

        rule_id = f"BROKEN-LAB-{lab_id}"
        title = f"LAB-{lab_id}: {spec['title']}"
        description = (
            f"{spec['description']}\n\n"
            f"Observed endpoint: {endpoint}\n"
            f"Request: {method} — {request['description']} (role: {request['role']})\n"
            f"Observed HTTP status: {status}\n"
            f"Verified response evidence: {proof}\n\n"
            f"Remediation: {spec['remediation']}"
        )
        rules[rule_id] = {
            "name": title,
            "shortDescription": {"text": title},
            "fullDescription": {"text": description},
            "help": {"text": spec["remediation"]},
            "defaultConfiguration": {"level": _level(spec["severity"])},
            "properties": {
                "tags": ["security", "DAST", spec["cwe"], f"LAB-{lab_id}"] + ([spec["cve"]] if spec.get("cve") else []),
                "severity": spec["severity"],
                "precision": "very-high",
                "security-severity": _security_score(spec["severity"], spec.get("cvss")),
                **({
                    "cvss": spec["cvss"],
                    "cvss_version": spec["cvss_version"],
                    "cvss_vector": spec["cvss_vector"],
                    "cvss_v4": spec["cvss_v4"],
                    "cvss_v4_vector": spec["cvss_v4_vector"],
                    "upstream_cvss": spec["upstream_cvss"],
                    "upstream_cvss_version": spec["upstream_cvss_version"],
                    "upstream_cvss_vector": spec["upstream_cvss_vector"],
                    "upstream_cvss_v4": spec["upstream_cvss_v4"],
                    "upstream_cvss_v4_vector": spec["upstream_cvss_v4_vector"],
                } if spec.get("cvss") else {}),
            },
        }
        properties = {
            "scanner": "playlist-bridge live HTTP DAST",
            "lab": f"LAB-{lab_id}",
            "remediation": spec["remediation"],
            "endpoint": endpoint,
            "http_method": method,
            "http_status": status,
            "verification": "live-http",
            "role": request["role"],
            "controls": validated_controls,
        }
        if spec.get("cve"):
            properties["cve"] = spec["cve"]
        if spec.get("cvss"):
            for key in (
                "cvss", "cvss_version", "cvss_vector", "cvss_v4", "cvss_v4_vector",
                "upstream_cvss", "upstream_cvss_version", "upstream_cvss_vector",
                "upstream_cvss_v4", "upstream_cvss_v4_vector",
            ):
                properties[key] = spec[key]
        results.append(_result(
            rule_id, title, description, spec["severity"],
            artifact_uri, spec["cwe"],
            f"Request: {request['description']} | Response: {body[:1500]}",
            properties, start_line, end_line,
        ))
    if seen != set(expected):
        missing = sorted(set(expected) - seen)
        raise ValueError(f"LAB DAST evidence is incomplete; missing findings: {missing}")
    if seen_component_probes != {"07"}:
        raise ValueError("LAB-07: exactly one offline component probe is required")
    return results, rules

def build_sarif(zap_paths: list[Path], broken_path: Path | None) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    zap_results: dict[str, dict[str, Any]] = {}
    rules: dict[str, dict[str, Any]] = {}
    for path in zap_paths:
        if not path.is_file():
            raise FileNotFoundError(f"OWASP ZAP JSON report not found: {path}")
        found, found_rules = parse_zap_report(path)
        rules.update(found_rules)
        for result in found:
            rule_id = result["ruleId"]
            existing = zap_results.get(rule_id)
            if existing is None:
                zap_results[rule_id] = result
                continue
            old_properties = existing["properties"]
            new_properties = result["properties"]
            endpoints = list(dict.fromkeys(
                old_properties.get("endpoints", []) + new_properties.get("endpoints", [])
            ))
            old_properties["endpoints"] = endpoints[:20]
            old_properties["instance_count"] = (
                old_properties.get("instance_count", 0) + new_properties.get("instance_count", 0)
            )
            if len(endpoints) > 20:
                old_properties["endpoints_truncated"] = True
            base_message = existing["message"]["text"].split("\n\nAffected endpoints", 1)[0]
            old_evidence = old_properties.get("evidence", "")
            new_evidence = new_properties.get("evidence", "")
            evidence_parts = list(dict.fromkeys(
                part for part in (old_evidence + " | " + new_evidence).split(" | ") if part
            ))
            merged_evidence = " | ".join(evidence_parts)[:2000]
            if merged_evidence:
                old_properties["evidence"] = merged_evidence
            endpoint_summary = "\n".join(f"- {uri}" for uri in endpoints[:20])
            solution = old_properties.get("solution", "")
            existing["message"]["text"] = base_message
            existing["message"]["text"] += (
                f"\n\nAffected endpoints ({len(endpoints)}):\n{endpoint_summary}"
            )
            if solution:
                existing["message"]["text"] += f"\n\nRemediation: {solution}"
            if merged_evidence:
                existing["message"]["text"] += f"\n\nEvidence: {merged_evidence}"
    results.extend(zap_results.values())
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
            "originalUriBaseIds": {
                "%SRCROOT%": {
                    "uri": Path.cwd().resolve().as_uri().rstrip("/") + "/",
                    "description": {"text": "Repository checkout root"},
                }
            },
            "results": results,
            "columnKind": "utf16CodeUnits",
        }],
    }

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zap-report", action="append", default=[], help="OWASP ZAP JSON report; may be repeated")
    parser.add_argument("--broken-lab-report", type=Path, help="Structured JSON evidence from live HTTP checks")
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
