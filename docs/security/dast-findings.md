# DAST evidence and SARIF reporting

The scanners and scenario tests perform detection. The SARIF adapter does not
scan source code or send HTTP requests: it validates structured results that
have already been produced, then maps a confirmed scanner rule or LAB scenario
ID to severity, CWE/CVE metadata, remediation, and a source-code navigation
range. This metadata mapping is deliberately explicit so that a result is
labelled consistently; it is not itself proof that a vulnerability exists.

For the isolated vulnerable LAB overlay, broken_lab_dast_check.sh performs
the live HTTP requests and checks response behavior, role boundaries, status
codes, control requests, and synthetic evidence. The Requests redirect issue
(LAB-07) is verified by a separate loopback component harness, not by HTTP
testing of this Django application. The adapter rejects incomplete or
unexpected evidence before it emits a SARIF result. Its scenario IDs and
expected response checks are hand-authored regression tests, not general
automatic discovery of arbitrary vulnerabilities.

## Result categories

- `owasp-zap-authenticated`: authenticated DAST against the ordinary protected
  Compose deployment. Informational observations are retained in the full JSON/HTML
  artifacts but excluded from Code Scanning; repeated instances of one ZAP rule are
  consolidated into one alert with a bounded endpoint/evidence list.
- `broken-lab-dast`: confirmed live-HTTP LAB checks against the isolated
  loopback-only overlay. The offline Requests component probe is deliberately
  excluded from web DAST findings because it does not perform a live HTTP exploit.

LAB-02 is not emitted by HTTP DAST. Static secrets and configuration require
secret scanning and explicit configuration analysis. Dependency advisories
(LAB-06/LAB-07/LAB-12/LAB-13/LAB-14) are best identified by SCA, while runtime
exploitability still needs a targeted test. Generic Bandit, Semgrep, CodeQL,
ZAP, and Trivy runs are complementary and do not guarantee discovery of all
fourteen application-specific scenarios without dedicated rules, authenticated
test cases, and dependency checks.

SARIF locations are navigation anchors, not a substitute for the full evidence
artifact. Review the matching workflow artifact for the complete ZAP or LAB
transcript before triaging or closing an alert.

For findings with an assessed CVSS vector, SARIF `security-severity`
carries that finding-specific numeric score (for example, the LAB-13/14
authenticated routes use CVSS 3.1 8.8). Findings without a CVSS assessment use
normalized fallback bands (critical 9.5, high 8.0, medium 5.5, low 2.5); those
fallbacks must not be presented as CVSS scores. Upstream CVE scores and
scenario-specific scores are retained separately when their attack prerequisites
differ. The ZAP SARIF converter does not turn every scanner observation into an
open vulnerability: only Low/Medium/High findings are uploaded, while
informational results remain in the downloadable scan artifacts.

The ZAP API scanner's script alert `100001` ("Unexpected Content-Type") is
kept in downloadable raw reports but excluded from Code Scanning: in this
application it fires on HTML UI routes, slash-normalization redirects and
unsupported-method probes, not just valid API operations. Supported JSON API
routes are checked separately by the authenticated DAST preflight. This avoids
promoting a generic content-type heuristic to a vulnerability alert.
