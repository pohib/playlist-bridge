# DAST findings in Code Scanning

This file is the stable repository location used by SARIF records produced from
authenticated OWASP ZAP scans. Each alert retains its exact runtime endpoint,
HTTP method, parameter, evidence, scanner rule ID, CWE (when supplied), and
remediation in the SARIF result properties. The finding's Code Scanning location points here because a runtime URL is not
a source-code file path. Runtime endpoint, request, response and verification
details are preserved in SARIF properties and message text.

For the isolated vulnerable LAB overlay, SARIF locations point to this evidence
catalog. An alert is emitted only from a structured JSON record containing the
actual target, request method, test role, HTTP status, response excerpt, and
proof description. The converter independently checks the expected response
status and proof fragments; it does not parse PASS strings or search source-code
class/function names to decide whether a vulnerability exists.

## Result categories

- `owasp-zap-authenticated`: authenticated DAST against the ordinary protected
  Compose deployment. Informational observations are retained in the full JSON/HTML
  artifacts but excluded from Code Scanning; repeated instances of one ZAP rule are
  consolidated into one alert with a bounded endpoint/evidence list.
- `broken-lab-dast`: confirmed live-HTTP LAB checks against the isolated
  loopback-only overlay. The offline Requests component probe is deliberately
  excluded from web DAST findings because it does not perform a live HTTP exploit.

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

The ZAP API scanner's script alert `100001` ("Unexpected Content-Type") is
kept in downloadable raw reports but excluded from Code Scanning: in this
application it fires on HTML UI routes, slash-normalization redirects and
unsupported-method probes, not just valid API operations. Supported JSON API
routes are checked separately by the authenticated DAST preflight. This avoids
promoting a generic content-type heuristic to a vulnerability alert.
