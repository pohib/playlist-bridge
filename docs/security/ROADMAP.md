# Security testing roadmap

This document tracks the security-testing work for the isolated vulnerable branch and its reproducible laboratory environment. It is separate from the production hardening backlog: the vulnerable overlay intentionally contains test weaknesses, while every LAB guide documents how to remediate and retest them.

## Current baseline

Last fully successful CI baseline before the current documentation/test updates:

- Commit: `5cda1641d9e56372eed2945d786f4166e6b51f8c`
- Workflow run: [47687840833](https://github.com/pohib/playlist-bridge/actions/runs/47687840833)
- Jobs: tests, container, SAST/SCA/secrets, CodeQL, OWASP ZAP DAST and broken-LAB DAST — all successful.

The follow-up commit that adds the LAB-07 application call-path test and updates its analysis must receive its own completed CI run before it is considered verified.

## Coverage status

| LAB | Verification model | Current evidence boundary |
|---|---|---|
| LAB-01 | Live HTTP DAST | Django DEBUG error disclosure |
| LAB-02 | Static/configuration and secret review | Not represented as a live HTTP finding |
| LAB-03 | Live HTTP DAST | Missing CSRF enforcement on the isolated state-changing endpoint; browser cookie delivery is a separate question |
| LAB-04 | Live HTTP DAST | Cross-account read demonstrated with owner and reader controls |
| LAB-05 | Live HTTP DAST | Benign code-execution marker only; no destructive command or host escape |
| LAB-06 | Live HTTP DAST | Isolated NLTK deserialization proof with a benign marker |
| LAB-07 | Offline component probe plus application call-path analysis | PreparedRequest behavior confirmed; app path to iTunes/Deezer requests confirmed; proxy-userinfo configuration and attacker-controlled HTTPS redirect are not confirmed; no network leak claimed |
| LAB-08 | Live HTTP DAST | SQL injection exposes synthetic records across profiles |
| LAB-09 | Live HTTP DAST | MIME/extension validation bypass accepts a harmless MZ marker; execution is not claimed |
| LAB-10 | Live HTTP DAST | External Location header demonstrated |
| LAB-11 | Live HTTP DAST | Isolated administrative information disclosure/authorization scenario |

Every LAB has a standalone guide under `docs/security/labs/` with reconnaissance, preconditions, safe reproduction, impact/risk, remediation, retest criteria and a full test-case passport. `scripts/security/validate_lab_guides.py` enforces the minimum document structure, including an explicit CVE applicability decision and remediation/retest content.

## Completed work

- [x] Isolated vulnerable Compose overlay and synthetic test identities.
- [x] Eleven standalone LAB guides with Blackbox-to-Whitebox workflow and remediation guidance.
- [x] Kali local reproduction instructions that use a dedicated `.env.broken-lab` and host-only networking.
- [x] CI Compose validation now explicitly checks the `.env.broken-lab` selection path; the Kali dotenv example sets `APP_ENV_FILE=.env.broken-lab`.
- [x] Live HTTP evidence for nine LABs, kept separate from LAB-02 static checks and LAB-07 component evidence.
- [x] SARIF conversion validates structured proof, route, method, role and response evidence; text-only PASS output cannot create an alert.
- [x] CI uploads OWASP ZAP and vulnerable-LAB results as separate SARIF categories.
- [x] CI cancellation on newer commits remains enabled; a cancelled superseded run is not treated as a security finding or a completed validation.
- [x] LAB-07 analysis now traces the real authenticated catalog-search route to the iTunes/Deezer Requests adapters and distinguishes code reachability from exploitability prerequisites.

## Next stages

### 1. Complete LAB-07 network-level validation

- [x] Build `scripts/security/lab07_proxy_auth_harness.py`: loopback-only HTTP CONNECT proxy + local TLS origin, synthetic credentials, generated certificate, and a hard allow-list for the local destination host/port.
- [ ] CI now runs the harness against Requests 2.30.0 and 2.31.0; verify the vulnerable origin receives the header and the patched origin does not before treating the network-level component behavior as confirmed.
- [ ] Retain sanitized receiver-side JSON output and exact dependency versions as CI evidence.
- [ ] Keep all traffic on loopback; do not use a public proxy, real credentials or an external redirect target.
- [ ] Separately verify whether a supported deployment actually configures `HTTPS_PROXY`/`ALL_PROXY` with URL userinfo and whether an upstream redirect can be attacker-controlled. Do not mark the application exploitable unless all required conditions are demonstrated.
- [ ] If the app-level chain remains unproven, retain LAB-07 as a dependency/component finding and do not emit a live-HTTP SARIF alert.

### 2. Expand route and role reconnaissance

- [ ] Export a route inventory from the running vulnerable application and compare it with URLconf/OpenAPI.
- [ ] Record unauthenticated, ordinary-user, staff and superuser baselines for discovered sensitive routes.
- [ ] Run authenticated ZAP spider/passive analysis first; keep active scanning limited to safe, explicitly allow-listed endpoints.
- [ ] Manually corroborate each candidate before promoting it into a LAB or SARIF finding.

### 3. Strengthen reproducibility and remediation verification

- [ ] Run each LAB guide from a clean Kali VM against the isolated host-only Compose stack and retain sanitized evidence.
- [ ] Run the new LAB-07 loopback harness locally from Kali and compare its receiver-side output with CI.
- [ ] Add a remediation verification profile for each LAB, without removing the intentionally vulnerable profile.
- [ ] Keep the vulnerable and remediated dependency/configuration results side by side.
- [ ] Ensure every remediation retest checks both the negative security case and the legitimate application workflow.
- [ ] Keep the guide validator and focused regression tests in CI.

## Evidence and reporting rules

1. Use synthetic accounts, data and credentials only.
2. Keep offline component evidence distinct from live network evidence.
3. Record the exact commit, tool/dependency versions, UTC time and SHA-256 for retained evidence.
4. Redact cookies, authorization headers, tokens, proxy credentials and personal data.
5. A CVE in a dependency is not automatically an exploitable application vulnerability; document the reachable call path and all runtime preconditions.
6. Do not infer execution, exfiltration, cross-account access or browser impact beyond what the captured evidence demonstrates.
