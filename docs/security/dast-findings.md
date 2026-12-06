# DAST findings in Code Scanning

This file is the stable repository location used by SARIF records produced from
authenticated OWASP ZAP scans. Each alert retains its exact runtime endpoint,
HTTP method, parameter, evidence, scanner rule ID, CWE (when supplied), and
remediation in the SARIF result properties. The finding's Code Scanning location
points here because a runtime URL is not a source-code file path.

For the isolated vulnerable LAB overlay, SARIF locations instead point to the
specific vulnerable implementation or dependency pin in the repository. Those
alerts are emitted only when the corresponding synthetic DAST check passes.

## Result categories

- `owasp-zap-authenticated`: authenticated DAST against the ordinary protected
  Compose deployment. Informational observations are retained in the full JSON/HTML
  artifacts but excluded from Code Scanning; repeated instances of one ZAP rule are
  consolidated into one alert with a bounded endpoint/evidence list.
- `broken-lab-dast`: intentionally vulnerable LAB regression checks against
  the isolated loopback-only overlay.

LAB-02 is not emitted by HTTP DAST. Static secrets and configuration are reviewed
through whitebox inspection and secret-scanning tools; the pipeline must not
manufacture an HTTP finding for a scenario that has no HTTP proof.

SARIF locations are navigation anchors, not a substitute for the full evidence
artifact. Review the matching workflow artifact for the complete ZAP or LAB
transcript before triaging or closing an alert.

GitHub's SARIF `security-severity` field uses normalized priority bands
(critical 9.5, high 8.0, medium 5.5, low 2.5) so the findings are treated as
security alerts and can be filtered by severity. These are prioritization values,
not CVSS scores; CVSS remains documented separately in each LAB passport. The ZAP
SARIF converter does not turn every scanner observation into an open vulnerability:
only Low/Medium/High findings are uploaded, while informational results remain in
the downloadable scan artifacts.
