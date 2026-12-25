from __future__ import annotations

import json

import pytest

from scripts.security.dast_to_sarif import build_sarif


def _lab_finding(lab_id, endpoint, body, status=200, method="GET", role="lab_dast_reader"):
    control_data = {
        "04": [{"name": "owner-baseline", "endpoint": "http://127.0.0.1:8001/_lab/idor/playlists/30000000-0000-4000-8000-000000000001/",
                "request": {"method": "GET", "description": "Owner baseline", "role": "lab_dast_owner"},
                "response": {"status": 200, "body_excerpt": "LAB DAST owner private track"}}],
        "08": [{"name": "reader-baseline", "endpoint": "http://127.0.0.1:8001/_lab/sqli/playlists/",
                "request": {"method": "GET", "description": "Reader baseline", "role": "lab_dast_reader"},
                "response": {"status": 200, "body_excerpt": "LAB DAST reader private playlist"}}],
        "09": [
            {"name": "metadata-baseline", "endpoint": "http://127.0.0.1:8001/_lab/upload/mime/",
             "request": {"method": "POST multipart", "description": "MP3 metadata baseline", "role": "lab_dast_reader"},
             "response": {"status": 200, "body_excerpt": '"accepted": true'}},
            {"name": "rejected-metadata-control", "endpoint": "http://127.0.0.1:8001/_lab/upload/mime/",
             "request": {"method": "POST multipart", "description": "Rejected generic MIME control", "role": "lab_dast_reader"},
             "response": {"status": 415, "body_excerpt": "Unsupported media type"}},
        ],
        "11": [{"name": "protected-control-denial", "endpoint": "http://127.0.0.1:8001/control/",
                "request": {"method": "GET", "description": "Protected control panel denial", "role": "lab_dast_reader"},
                "response": {"status": 302, "body_excerpt": ""}}],
        "12": [
            {"name": "ordinary-preview-control",
             "endpoint": "http://127.0.0.1:8001/_lab/cve/django-truncatechars-html/",
             "request": {"method": "GET", "description": "Ordinary text preview baseline", "role": "lab_dast_reader"},
             "response": {"status": 200, "body_excerpt": 'data-preview="ordinary-preview"'}},
            {"name": "truncator-ordinary-preview-control",
             "endpoint": "http://127.0.0.1:8001/_lab/cve/django-truncatechars-html/",
             "request": {"method": "GET", "description": "Ordinary text preview baseline for Truncator API", "role": "lab_dast_reader"},
             "response": {"status": 200, "body_excerpt": 'data-preview="ordinary-preview"'}},
        ],
    }
    finding = {
        "lab_id": lab_id,
        "confirmed": True,
        "verification": "live-http",
        "endpoint": endpoint,
        "request": {
            "method": method,
            "description": "authenticated controlled probe",
            "role": role,
        },
        "response": {"status": status, "body_excerpt": body},
        "proof": "The live HTTP response contains the expected exploitation evidence.",
    }
    if lab_id in control_data:
        finding["controls"] = control_data[lab_id]
    return finding


def test_broken_lab_sarif_requires_structured_live_http_evidence(tmp_path):
    report = tmp_path / "broken-lab-dast.json"
    report.write_text(json.dumps({
        "schema_version": 1,
        "target": "http://127.0.0.1:8001",
        "findings": [
            _lab_finding(
                "01", "http://127.0.0.1:8001/__broken_lab_dast_missing_route__/",
                "Django tried these URL patterns config.vulnerable_urls", status=404,
                method="GET", role="anonymous",
            ),
            _lab_finding(
                "03", "http://127.0.0.1:8001/_lab/csrf/change-state/",
                "LAB-CSRF-DYNAMIC-MARKER", method="POST",
            ),
            _lab_finding(
                "04", "http://127.0.0.1:8001/_lab/idor/playlists/30000000-0000-4000-8000-000000000001/",
                "LAB DAST owner private track",
            ),
            _lab_finding(
                "05", "http://127.0.0.1:8001/_lab/rce/evaluate/",
                "LAB-RCE-DYNAMIC-MARKER", method="POST",
            ),
            _lab_finding(
                "06", "http://127.0.0.1:8001/_lab/cve/nltk-model/",
                "NLTK-CVE-78683-OK", method="POST multipart",
            ),
            _lab_finding(
                "08", "http://127.0.0.1:8001/_lab/sqli/playlists/",
                "LAB DAST owner private playlist; LAB DAST reader private playlist",
            ),
            _lab_finding(
                "09", "http://127.0.0.1:8001/_lab/upload/mime/",
                '"accepted": true "content_starts_with_mz": true "execution_performed": false',
                method="POST multipart",
            ),
            _lab_finding(
                "10", "http://127.0.0.1:8001/_lab/redirect/",
                "Location: https://redirect-target.invalid/lab-proof", status=302,
                method="GET", role="anonymous",
            ),
            _lab_finding(
                "11", "http://127.0.0.1:8001/_lab/admin/",
                '"is_staff": false lab_dast_staff',
            ),
            _lab_finding(
                "12", "http://127.0.0.1:8001/_lab/cve/django-truncatechars-html/",
                '<div id="lab-preview" data-preview="x" data-lab-xss="1"> data-django-version="6.1.3"',
            ),
            _lab_finding(
                "13", "http://127.0.0.1:8001/_lab/cve/django-range-lookup/",
                '"cve": "CVE-2026-132092" "alias": "lab%sy" "rhs_count": 3 LAB-13-EXTRA-RHS-MARKER "lookup": "in" "transform": "bilateral" "json_key_transform": "candidates__x%sy"',
            ),
            _lab_finding(
                "14", "http://127.0.0.1:8001/_lab/cve/django-rasterfield-write/",
                '"cve": "CVE-2026-124827" "written": true "execution_performed": false "file_content_executed": false',
                method="POST",
            ),
        ],
        "component_probes": [{
            "lab_id": "07",
            "confirmed": True,
            "verification": "offline-component",
            "component": "Python Requests",
            "component_version": "2.30.0",
            "redirect_destination": "https://lab-destination.invalid/collect",
            "proxy_authorization_prepared": True,
            "network_request_sent": False,
            "destination_received_header": None,
            "proof_boundary": "Prepared request only; no network traffic was sent.",
        }],
    }), encoding="utf-8")

    sarif = build_sarif([], report)
    run = sarif["runs"][0]
    assert sarif["version"] == "2.1.0"
    assert {item["ruleId"] for item in run["results"]} == {
        "BROKEN-LAB-01", "BROKEN-LAB-03", "BROKEN-LAB-04",
        "BROKEN-LAB-05", "BROKEN-LAB-06", "BROKEN-LAB-08",
        "BROKEN-LAB-09", "BROKEN-LAB-10", "BROKEN-LAB-11", "BROKEN-LAB-12",
        "BROKEN-LAB-13", "BROKEN-LAB-14",
    }
    expected_locations = {
        "BROKEN-LAB-01": ("config/settings_vulnerable.py", 7),
        "BROKEN-LAB-03": ("config/settings_vulnerable.py", 21),
        "BROKEN-LAB-04": ("transfer/vulnerable_views.py", 60),
        "BROKEN-LAB-05": ("transfer/vulnerable_views.py", 89),
        "BROKEN-LAB-06": ("transfer/vulnerable_views.py", 123),
        "BROKEN-LAB-08": ("transfer/vulnerable_views.py", 248),
        "BROKEN-LAB-09": ("transfer/vulnerable_views.py", 39),
        "BROKEN-LAB-10": ("transfer/vulnerable_views.py", 206),
        "BROKEN-LAB-11": ("transfer/vulnerable_views.py", 294),
        "BROKEN-LAB-12": ("transfer/vulnerable_views.py", 314),
        "BROKEN-LAB-13": ("transfer/vulnerable_views.py", 411, 412),
        "BROKEN-LAB-14": ("transfer/vulnerable_views.py", 551, 553),
    }
    for result in run["results"]:
        physical = result["locations"][0]["physicalLocation"]
        expected = expected_locations[result["ruleId"]]
        assert physical["artifactLocation"]["uri"] == expected[0]
        assert physical["region"]["startLine"] == expected[1]
        if len(expected) == 3:
            assert physical["region"]["endLine"] == expected[2]

    first = next(item for item in run["results"] if item["ruleId"] == "BROKEN-LAB-01")
    assert "partialFingerprints" not in first
    assert first["properties"]["verification"] == "live-http"
    assert first["properties"]["http_status"] == 404
    assert "Django tried these URL patterns" in first["message"]["text"]
    for lab_id in ("04", "08", "09", "11", "12"):
        item = next(result for result in run["results"] if result["ruleId"] == f"BROKEN-LAB-{lab_id}")
        assert item["properties"]["controls"]
    nltk_result = next(item for item in run["results"] if item["ruleId"] == "BROKEN-LAB-06")
    assert nltk_result["properties"]["cve"] == "CVE-2026-78683"
    django_result = next(item for item in run["results"] if item["ruleId"] == "BROKEN-LAB-12")
    assert django_result["properties"]["cve"] == "CVE-2026-115868"
    assert django_result["properties"]["cwe"] == "CWE-79"
    rules_by_id = {rule["id"]: rule for rule in run["tool"]["driver"]["rules"]}
    expected_scores = {
        "13": {"cve": "CVE-2026-132092", "upstream_cvss": "9.8", "upstream_cvss_v4": "9.3"},
        "14": {"cve": "CVE-2026-124827", "upstream_cvss": "8.8", "upstream_cvss_v4": "8.7"},
    }
    for lab_id, expected in expected_scores.items():
        finding = next(item for item in run["results"] if item["ruleId"] == f"BROKEN-LAB-{lab_id}")
        rule = rules_by_id[f"BROKEN-LAB-{lab_id}"]
        for properties in (finding["properties"], rule["properties"]):
            assert properties["severity"] == "high"
            assert properties["cvss"] == "8.8"
            assert properties["cvss_version"] == "3.1"
            assert properties["cvss_vector"] == "CVSS:3.1/AV:N/AC:L/PR:L/UI:N/S:U/C:H/I:H/A:H"
            assert properties["cvss_v4"] == "8.7"
            assert properties["cvss_v4_vector"] == "CVSS:4.0/AV:N/AC:L/AT:N/PR:L/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N"
            assert properties["upstream_cvss"] == expected["upstream_cvss"]
            assert properties["upstream_cvss_v4"] == expected["upstream_cvss_v4"]
        assert finding["properties"]["cve"] == expected["cve"]
        assert rule["properties"]["security-severity"] == "8.8"
    assert "CWE-215" in next(
        rule for rule in run["tool"]["driver"]["rules"] if rule["id"] == "BROKEN-LAB-01"
    )["properties"]["tags"]

    payload = json.loads(report.read_text(encoding="utf-8"))
    payload["component_probes"] = []
    report.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="exactly one offline component probe"):
        build_sarif([], report)


def test_broken_lab_sarif_rejects_text_only_pass_markers(tmp_path):
    report = tmp_path / "broken-lab-dast.txt"
    report.write_text(
        "Broken LAB DAST report\\nPASS LAB-01 DEBUG disclosure (HTTP 404)\\n",
        encoding="utf-8",
    )
    with pytest.raises((json.JSONDecodeError, ValueError)):
        build_sarif([], report)


def test_broken_lab_sarif_rejects_missing_runtime_proof(tmp_path):
    report = tmp_path / "broken-lab-dast.json"
    report.write_text(json.dumps({
        "schema_version": 1,
        "target": "http://127.0.0.1:8001",
        "findings": [_lab_finding(
            "04",
            "http://127.0.0.1:8001/_lab/idor/playlists/1/",
            "Access denied",
            status=403,
        )],
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="unexpected HTTP status"):
        build_sarif([], report)


def test_zap_unexpected_content_type_script_heuristic_is_not_a_security_alert(tmp_path):
    report = tmp_path / "zap-api-report.json"
    report.write_text(json.dumps({
        "site": [{
            "@name": "http://127.0.0.1:8000",
            "alerts": [{
                "pluginid": "100001",
                "alert": "Unexpected Content-Type was returned",
                "riskcode": "1",
                "riskdesc": "Low (High)",
                "desc": "A Content-Type of text/html was returned by the server.",
                "cweid": "-1",
                "instances": [{"uri": "http://127.0.0.1:8000/api/v1/status", "method": "GET", "evidence": "text/html"}],
            }],
        }],
    }), encoding="utf-8")

    sarif = build_sarif([report], None)
    assert sarif["runs"][0]["results"] == []
    assert sarif["runs"][0]["tool"]["driver"]["rules"] == []

def test_zap_json_is_converted_with_solution_and_cwe(tmp_path):
    zap_report = tmp_path / "zap.json"
    zap_report.write_text(
        json.dumps(
            {
                "site": [
                    {
                        "@name": "http://127.0.0.1:8000",
                        "alerts": [
                            {
                                "pluginid": "10021",
                                "alert": "X-Content-Type-Options Header Missing",
                                "riskcode": "2",
                                "desc": "The response is missing a security header.",
                                "solution": "Set X-Content-Type-Options: nosniff.",
                                "cweid": "693",
                                "instances": [
                                    {
                                        "uri": "http://127.0.0.1:8000/",
                                        "method": "GET",
                                        "evidence": "header missing",
                                    }
                                ],
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    sarif = build_sarif([zap_report], None)
    result = sarif["runs"][0]["results"][0]

    assert result["ruleId"] == "ZAP-10021"
    assert "partialFingerprints" not in result
    assert result["level"] == "warning"
    assert result["properties"]["cwe"] == "CWE-693"
    zap_rule = sarif["runs"][0]["tool"]["driver"]["rules"][0]
    assert zap_rule["properties"]["security-severity"] == "5.5"
    assert result["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == (
        "docs/security/dast-findings.md"
    )
    assert result["properties"]["endpoint"] == "http://127.0.0.1:8000/"
    assert "Set X-Content-Type-Options" in result["properties"]["solution"]


def test_zap_filters_informational_and_aggregates_instances_across_reports(tmp_path):
    full_report = tmp_path / "zap-full.json"
    api_report = tmp_path / "zap-api.json"
    full_report.write_text(
        json.dumps({
            "site": [{
                "@name": "http://127.0.0.1:8000",
                "alerts": [{
                    "pluginid": "10021",
                    "alert": "X-Content-Type-Options Header Missing",
                    "riskcode": "2",
                    "riskdesc": "Medium",
                    "desc": "The response is missing a security header.",
                    "solution": "Set X-Content-Type-Options: nosniff.",
                    "instances": [
                        {"uri": "http://127.0.0.1:8000/api/a", "method": "GET"},
                        {"uri": "http://127.0.0.1:8000/api/b", "method": "POST"},
                    ],
                }],
            }],
        }),
        encoding="utf-8",
    )
    api_report.write_text(
        json.dumps({
            "site": [{
                "@name": "http://127.0.0.1:8000",
                "alerts": [
                    {
                        "pluginid": "10021",
                        "alert": "X-Content-Type-Options Header Missing",
                        "riskcode": "2",
                        "riskdesc": "Medium",
                        "desc": "The response is missing a security header.",
                        "solution": "Set X-Content-Type-Options: nosniff.",
                        "instances": [{"uri": "http://127.0.0.1:8000/api/c", "method": "GET"}],
                    },
                    {
                        "pluginid": "100000",
                        "alert": "Client Error response",
                        "riskcode": "0",
                        "riskdesc": "Informational",
                        "instances": [{"uri": "http://127.0.0.1:8000/api/missing"}],
                    },
                ],
            }],
        }),
        encoding="utf-8",
    )

    sarif = build_sarif([full_report, api_report], None)
    results = sarif["runs"][0]["results"]

    assert len(results) == 1
    finding = results[0]
    assert finding["ruleId"] == "ZAP-10021"
    assert finding["properties"]["instance_count"] == 3
    assert "Evidence:" in finding["message"]["text"]
    assert finding["properties"]["endpoints"] == [
        "http://127.0.0.1:8000/api/a",
        "http://127.0.0.1:8000/api/b",
        "http://127.0.0.1:8000/api/c",
    ]
    assert "Affected endpoints (3)" in finding["message"]["text"]
    assert "http://127.0.0.1:8000/api/c" in finding["message"]["text"]
    assert "\nAffected endpoints (3):\n" in finding["message"]["text"]
    assert "Remediation: Set X-Content-Type-Options: nosniff." in finding["message"]["text"]
    assert "Evidence: Method: GET" in finding["message"]["text"]


def test_lab07_offline_component_probe_is_validated_but_never_emitted_to_sarif(tmp_path):
    report = tmp_path / "broken-lab-dast.json"
    payload = {
        "schema_version": 1,
        "target": "http://127.0.0.1:8001",
        "findings": [
            _lab_finding("01", "http://127.0.0.1:8001/__broken_lab_dast_missing_route__/",
                         "Django tried these URL patterns config.vulnerable_urls",
                         status=404, method="GET", role="anonymous"),
            _lab_finding("03", "http://127.0.0.1:8001/_lab/csrf/change-state/",
                         "LAB-CSRF-DYNAMIC-MARKER", method="POST"),
            _lab_finding("04", "http://127.0.0.1:8001/_lab/idor/playlists/30000000-0000-4000-8000-000000000001/",
                         "LAB DAST owner private track"),
            _lab_finding("05", "http://127.0.0.1:8001/_lab/rce/evaluate/",
                         "LAB-RCE-DYNAMIC-MARKER", method="POST"),
            _lab_finding("06", "http://127.0.0.1:8001/_lab/cve/nltk-model/",
                         "NLTK-CVE-78683-OK", method="POST multipart"),
            _lab_finding("08", "http://127.0.0.1:8001/_lab/sqli/playlists/",
                         "LAB DAST owner private playlist; LAB DAST reader private playlist"),
            _lab_finding("09", "http://127.0.0.1:8001/_lab/upload/mime/",
                         '"accepted": true "content_starts_with_mz": true "execution_performed": false',
                         method="POST multipart"),
            _lab_finding("10", "http://127.0.0.1:8001/_lab/redirect/",
                         "Location: https://redirect-target.invalid/lab-proof",
                         status=302, method="GET", role="anonymous"),
            _lab_finding("11", "http://127.0.0.1:8001/_lab/admin/",
                         '"is_staff": false lab_dast_staff'),
            _lab_finding("12", "http://127.0.0.1:8001/_lab/cve/django-truncatechars-html/",
                         '<div id="lab-preview" data-preview="x" data-lab-xss="1"> data-django-version="6.1.3"'),
            _lab_finding("13", "http://127.0.0.1:8001/_lab/cve/django-range-lookup/",
                         '"cve": "CVE-2026-132092" "alias": "lab%sy" "rhs_count": 3 LAB-13-EXTRA-RHS-MARKER "lookup": "in" "transform": "bilateral" "json_key_transform": "candidates__x%sy"'),
            _lab_finding("14", "http://127.0.0.1:8001/_lab/cve/django-rasterfield-write/",
                         '"cve": "CVE-2026-124827" "written": true "execution_performed": false "file_content_executed": false',
                         method="POST"),
        ],
        "component_probes": [{
            "lab_id": "07",
            "confirmed": True,
            "verification": "offline-component",
            "component": "Python Requests",
            "component_version": "2.30.0",
            "redirect_destination": "https://lab-destination.invalid/collect",
            "proxy_authorization_prepared": True,
            "network_request_sent": False,
            "destination_received_header": None,
            "proof_boundary": "Prepared request only; no network traffic was sent.",
        }],
    }
    report.write_text(json.dumps(payload), encoding="utf-8")

    sarif = build_sarif([], report)
    result_ids = {item["ruleId"] for item in sarif["runs"][0]["results"]}
    assert "BROKEN-LAB-07" not in result_ids
    assert len(result_ids) == 12


@pytest.mark.parametrize("overrides, message", [
    ({"network_request_sent": True}, "must not send a network request"),
    ({"destination_received_header": True}, "cannot claim destination receipt"),
    ({"component_version": "2.31.0"}, "outside CVE-2023-32681 affected range"),
    ({"proxy_authorization_prepared": False}, "prepared Proxy-Authorization evidence is missing"),
])
def test_lab07_offline_component_probe_rejects_overstated_or_inapplicable_evidence(
    tmp_path, overrides, message
):
    report = tmp_path / "broken-lab-dast.json"
    probe = {
        "lab_id": "07",
        "confirmed": True,
        "verification": "offline-component",
        "component": "Python Requests",
        "component_version": "2.30.0",
        "redirect_destination": "https://lab-destination.invalid/collect",
        "proxy_authorization_prepared": True,
        "network_request_sent": False,
        "destination_received_header": None,
        "proof_boundary": "Prepared request only; no network traffic was sent.",
    }
    probe.update(overrides)
    report.write_text(json.dumps({
        "schema_version": 1,
        "target": "http://127.0.0.1:8001",
        "findings": [],
        "component_probes": [probe],
    }), encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        build_sarif([], report)


@pytest.mark.parametrize("lab_id", ["04", "08", "09", "11", "12"])
def test_broken_lab_sarif_rejects_missing_control_evidence(tmp_path, lab_id):
    report = tmp_path / "broken-lab-dast.json"
    payload = {
        "schema_version": 1,
        "target": "http://127.0.0.1:8001",
        "findings": [
            _lab_finding("01", "http://127.0.0.1:8001/__broken_lab_dast_missing_route__/",
                         "Django tried these URL patterns config.vulnerable_urls", status=404, role="anonymous"),
            _lab_finding("03", "http://127.0.0.1:8001/_lab/csrf/change-state/", "LAB-CSRF-DYNAMIC-MARKER", method="POST"),
            _lab_finding("04", "http://127.0.0.1:8001/_lab/idor/playlists/30000000-0000-4000-8000-000000000001/", "LAB DAST owner private track"),
            _lab_finding("05", "http://127.0.0.1:8001/_lab/rce/evaluate/", "LAB-RCE-DYNAMIC-MARKER", method="POST"),
            _lab_finding("06", "http://127.0.0.1:8001/_lab/cve/nltk-model/", "NLTK-CVE-78683-OK", method="POST multipart"),
            _lab_finding("08", "http://127.0.0.1:8001/_lab/sqli/playlists/", "LAB DAST owner private playlist; LAB DAST reader private playlist"),
            _lab_finding("09", "http://127.0.0.1:8001/_lab/upload/mime/", '"accepted": true "content_starts_with_mz": true "execution_performed": false', method="POST multipart"),
            _lab_finding("10", "http://127.0.0.1:8001/_lab/redirect/", "Location: https://redirect-target.invalid/lab-proof", status=302, role="anonymous"),
            _lab_finding("11", "http://127.0.0.1:8001/_lab/admin/", '"is_staff": false lab_dast_staff'),
            _lab_finding("12", "http://127.0.0.1:8001/_lab/cve/django-truncatechars-html/",
                         '<div id="lab-preview" data-preview="x" data-lab-xss="1"> data-django-version="6.1.3"'),
        ],
    }
    finding = next(item for item in payload["findings"] if item["lab_id"] == lab_id)
    finding.pop("controls", None)
    if lab_id == "09":
        finding["controls"] = _lab_finding(lab_id, "", "")["controls"][:1]
    report.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises((TypeError, ValueError), match="control evidence"):
        build_sarif([], report)
