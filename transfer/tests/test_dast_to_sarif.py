from __future__ import annotations

import json

from scripts.security.dast_to_sarif import LAB_RULES, _source_line, build_sarif


def test_broken_lab_transcript_creates_only_confirmed_findings(tmp_path):
    report = tmp_path / "broken-lab-dast.txt"
    report.write_text(
        "Broken LAB DAST report\n"
        "Target: http://127.0.0.1:8001\n"
        "PASS LAB-01 Django DEBUG 404 disclosure (HTTP 404)\n"
        "PASS LAB-04 IDOR marker (HTTP 200)\n"
        "PASS LAB-06 NLTK pickle marker (HTTP 200)\n",
        encoding="utf-8",
    )

    sarif = build_sarif([], report)
    run = sarif["runs"][0]

    assert sarif["version"] == "2.1.0"
    assert {item["ruleId"] for item in run["results"]} == {
        "BROKEN-LAB-01",
        "BROKEN-LAB-04",
        "BROKEN-LAB-06",
    }
    first = run["results"][0]
    assert first["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == (
        "config/settings_vulnerable.py"
    )
    assert "partialFingerprints" not in first
    assert first["properties"]["endpoint"] == (
        "http://127.0.0.1:8001/__broken_lab_dast_missing_route__/"
    )
    nltk_result = next(item for item in run["results"] if item["ruleId"] == "BROKEN-LAB-06")
    assert nltk_result["properties"]["cve"] == "CVE-2026-78683"
    lab_rule = run["tool"]["driver"]["rules"][0]
    assert "CWE-215" in lab_rule["properties"]["tags"]
    assert lab_rule["properties"]["security-severity"] == "8.0"
    assert lab_rule["shortDescription"]["text"].startswith("LAB-01")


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


def test_all_lab_sarif_anchors_resolve_to_real_source_lines():
    for spec in LAB_RULES.values():
        line_number = _source_line(spec["source"], spec["source_needle"])
        assert line_number > 0


def test_zap_filters_informational_and_aggregates_instances_across_reports(tmp_path):
    full_report = tmp_path / "zap-full.json"
    api_report = tmp_path / "zap-api.json"
    full_report.write_text(
        json.dumps({
            "site": [{
                "@name": "http://127.0.0.1:8000",
                "alerts": [{
                    "pluginid": "100001",
                    "alert": "Unexpected Content-Type",
                    "riskcode": "1",
                    "riskdesc": "Low",
                    "desc": "Unexpected content type.",
                    "solution": "Set the correct content type.",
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
                        "pluginid": "100001",
                        "alert": "Unexpected Content-Type",
                        "riskcode": "1",
                        "riskdesc": "Low",
                        "desc": "Unexpected content type.",
                        "solution": "Set the correct content type.",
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
    assert finding["ruleId"] == "ZAP-100001"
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
    assert "Remediation: Set the correct content type." in finding["message"]["text"]
    assert "Evidence: Method: GET" in finding["message"]["text"]
