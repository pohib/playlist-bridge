#!/usr/bin/env python3
"""Validate LAB guide completeness and methodology matrix coverage.

This is a documentation quality gate, not a vulnerability scanner. It checks
that each guide documents applicability decisions and that the matrix maps the
full methodology outline to the current set of LAB guides.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LAB_DIR = ROOT / "docs/security/labs"
MATRIX = ROOT / "docs/security/METHODOLOGY-COVERAGE-MATRIX.md"
EXPECTED_LABS = 14
REQUIRED_MATRIX_SECTIONS = {
    *(f"2.{number}" for number in range(1, 13)),
    *(f"3.{number}" for number in range(1, 10)),
}
INFORMAL_SECOND_PERSON = re.compile(
    r"\b(?:ты|тебе|тебя|твой|твоя|твои|твоё|твоего|твоей|твоим|твоих|"
    r"используй|возьми|используйтете|проверь|проверяй|создай|запусти|запускай|выполни|выполняй|"
    r"открой|перейди|сравни|сравнивай|зафиксируй|сохрани|сохраняй|удали|"
    r"укажи|замени|повтори|отправь|убедись|посмотри|получи|добавь|запиши|"
    r"скопируй|вернись|остановись|останови|сгенерируй|введи|попробуй|изучи|"
    r"установи|найди|проведи|перезапусти|сформируй|запроси|помести|ожидай|"
    r"войди|подставь|включи|включай|перехвати|сопоставь|выбери|меняй|"
    r"изменяй|смотри|анализируй|задавай|задай|оставь|прочитай|напиши|"
    r"подготовь|удостоверься|обратись|проследи|называй|заявляй|отслеживай|"
    r"подними|собери|выведи|определи|измерь|посчитай|объясни|разберись|"
    r"подтверди|пометь|ограничь|выдели|сверь|коммить|расширяй|приравнивай|"
    r"хочешь|проверил|переиспользуй|можешь|сможешь|видишь|знаешь|нажимаешь|получаешь|открываешь|переходишь|проверяешь|запускаешь|выполняешь|создаёшь|сохраняешь|удаляешь|отправляешь|сравниваешь|выбираешь|меняешь|добавляешь|помнишь|понимаешь|используешь|делаешь|читаешь|смотришь|пишешь|готовишь|находишь|следуешь|обнаружишь|преувеличивай|исследуй|отправляй|разделяй|перехвати|перехватывай|подставляй|неиспользуй|несчитай|неделай|неотправляй|неисследуй|несохраняй|некопируй|неоткрывай|незапускай|непроверяй|не меняй|не добавляй)\b",
    re.IGNORECASE,
)


def validate_guides(errors: list[str]) -> None:
    files = sorted(LAB_DIR.glob("LAB-*.md"))
    if len(files) != EXPECTED_LABS:
        errors.append(f"Expected {EXPECTED_LABS} LAB guides, found {len(files)}")

    for path in files:
        text = path.read_text(encoding="utf-8")
        prose = re.sub(r"```[\s\S]*?```", "", text)
        if INFORMAL_SECOND_PERSON.search(prose):
            errors.append(f"{path.name}: use formal second-person address (вы), not informal ты/imperatives")
        checks = {
            "CWE classification": re.search(r"CWE-\d+", text, re.IGNORECASE),
            "CVE or explicit non-applicability": re.search(
                r"CVE-\d{4}-\d+|CVE[^\n]{0,100}(?:не назнач|отсутств|не примен|not applicable|n/?a)",
                text,
                re.IGNORECASE,
            ),
            "CVSS assessment": re.search(r"CVSS", text, re.IGNORECASE),
            "preconditions": re.search(r"предуслов|precondition", text, re.IGNORECASE),
            "tools": re.search(r"инструмент|tooling|Burp|Nmap|WhatWeb|curl", text, re.IGNORECASE),
            "CLI walkthrough": re.search(
                r"^#{1,4} .*?(?:Приложение A|разбор команд|command walkthrough|Командный сценарий)",
                text,
                re.IGNORECASE | re.MULTILINE,
            ),
            "reconnaissance": re.search(r"разведк|reconnaissance|blackbox", text, re.IGNORECASE),
            "evidence": re.search(r"доказательств|evidence", text, re.IGNORECASE),
            "impact": re.search(r"влияние|impact|CIA", text, re.IGNORECASE),
            "remediation section": re.search(
                r"^#{1,4} .*?(?:рекомендац.*устран|remediat)",
                text,
                re.IGNORECASE | re.MULTILINE,
            ),
            "retest": re.search(r"ретест|повторн.*провер|retest", text, re.IGNORECASE),
            "WSTG applicability": re.search(
                r"WSTG-|WSTG[^\n]{0,100}(?:не назнач|не примен|not applicable)",
                text,
                re.IGNORECASE,
            ),
            "test-case passport": re.search(r"паспорт тест-кейс|test case|тест-кейс", text, re.IGNORECASE),
        }
        missing = [name for name, result in checks.items() if not result]
        if missing:
            errors.append(f"{path.name}: missing " + ", ".join(missing))

        # A CVSS heading or an unfilled bracketed template is not an assessment.
        cvss_rows = [
            line for line in text.splitlines()
            if line.lstrip().startswith("|") and re.search(r"\bCVSS\b", line, re.IGNORECASE)
        ]
        if not cvss_rows:
            errors.append(f"{path.name}: missing CVSS passport row")
        for row in cvss_rows:
            if "[" in row or "]" in row:
                errors.append(f"{path.name}: CVSS row still contains an unfilled template")
            if not re.search(
                r"NOT_SCORED|не оценивалось|Upstream CVSS|CVE upstream|CVSS:\d\.\d/",
                row,
                re.IGNORECASE,
            ):
                errors.append(
                    f"{path.name}: CVSS row must contain a justified pending status "
                    "or a sourced score/vector"
                )

        if "Burp" in text and not re.search(
            r"Burp[^\n]{0,100}(?:необязательн|альтернатив)|"
            r"(?:необязательн|альтернатив)[^\n]{0,100}Burp",
            text,
            re.IGNORECASE,
        ):
            errors.append(f"{path.name}: Burp must be documented as optional, not required")
        if not re.search(r"\bcurl\b", text, re.IGNORECASE):
            errors.append(f"{path.name}: missing CLI-first curl workflow")

        # Every LAB must contain a distinct vulnerability-specific exploitation
        # step inside its Blackbox flow, with runnable commands beside the prose.
        blackbox_start = re.search(r"^## \d+\. Blackbox", text, re.IGNORECASE | re.MULTILINE)
        if not blackbox_start:
            errors.append(f"{path.name}: missing top-level Blackbox section")
        else:
            next_top_level = re.search(
                r"^## \d+\. ",
                text[blackbox_start.end():],
                re.MULTILINE,
            )
            blackbox_end = (
                blackbox_start.end() + next_top_level.start()
                if next_top_level
                else len(text)
            )
            blackbox_text = text[blackbox_start.start():blackbox_end]
            if not re.search(
                r"^## \d+\. Whitebox",
                text[blackbox_end:],
                re.IGNORECASE | re.MULTILINE,
            ):
                errors.append(f"{path.name}: Blackbox must be followed by a top-level Whitebox section")
            exploit_section = re.search(
                r"^#{3,4} .*?(?:эксплуатац|exploit)[^\n]*\n([\s\S]*?)(?=^#{1,4} |\Z)",
                blackbox_text,
                re.IGNORECASE | re.MULTILINE,
            )
            if not exploit_section:
                errors.append(f"{path.name}: missing a dedicated exploitation subsection inside Blackbox")
            elif not re.search(r"```bash[\s\S]*?```", exploit_section.group(1), re.IGNORECASE):
                errors.append(f"{path.name}: exploitation subsection has no directly runnable Bash commands")

            # Recon must have its own executable discovery commands before the
            # exploitation payload; a prefilled route is not reconnaissance.
            discovery_heading = re.search(
                r"^#{3,4} .*?(?:обнаруж|разведк|поиск|инвентаризац|recon|surface)",
                blackbox_text[:exploit_section.start()],
                re.IGNORECASE | re.MULTILINE,
            )
            if not discovery_heading:
                errors.append(f"{path.name}: Blackbox has no dedicated discovery/recon subsection")
            else:
                discovery_text = blackbox_text[
                    discovery_heading.start():exploit_section.start()
                ]
                if not re.search(r"```bash[\s\S]*?```", discovery_text, re.IGNORECASE):
                    errors.append(f"{path.name}: Blackbox discovery subsection has no runnable Bash commands")

        # Whitebox must contain executable source/configuration tracing, not
        # only a prose statement that the root cause was reviewed.
        whitebox_heading = re.search(
            r"^##\s+\d+\.\s+Whitebox",
            text,
            re.IGNORECASE | re.MULTILINE,
        )
        if not whitebox_heading:
            errors.append(f"{path.name}: missing top-level Whitebox section")
        else:
            whitebox_tail = text[whitebox_heading.end():]
            next_section = re.search(r"^##\s+\d+\.\s+", whitebox_tail, re.MULTILINE)
            whitebox_text = whitebox_tail[:next_section.start()] if next_section else whitebox_tail
            if not re.search(r"```(?:bash|powershell)[\s\S]*?```", whitebox_text, re.IGNORECASE):
                errors.append(f"{path.name}: Whitebox section has no runnable source/configuration commands")

        # Retest must be a dedicated step with executable commands. A generic
        # mention of retesting elsewhere in the guide is insufficient.
        retest_heading = re.search(
            r"^##\s+\d+\.\s+.*?(?:ретест|retest|повторн.*провер)",
            text,
            re.IGNORECASE | re.MULTILINE,
        )
        if not retest_heading:
            errors.append(f"{path.name}: missing dedicated remediation/retest section")
        else:
            retest_tail = text[retest_heading.end():]
            next_section = re.search(r"^##\s+\d+\.\s+", retest_tail, re.MULTILINE)
            retest_text = retest_tail[:next_section.start()] if next_section else retest_tail
            if not re.search(r"```(?:bash|powershell)[\s\S]*?```", retest_text, re.IGNORECASE):
                errors.append(f"{path.name}: retest section has no runnable commands")

        # Guides keep executable commands beside the corresponding methodology
        # step. Do not require a second, duplicated Appendix A transcript.
        bash_blocks = re.findall(r"```bash\s*\n([\s\S]*?)```", text, re.IGNORECASE)
        if not bash_blocks:
            errors.append(f"{path.name}: missing fenced Bash commands for Kali walkthrough")
        elif not any(
            re.search(
                r"^\s*(?:curl|python3|sqlmap|ffuf|nmap|whatweb|nikto|git|sha256sum|file|docker)\b",
                block,
                re.IGNORECASE | re.MULTILINE,
            )
            for block in bash_blocks
        ):
            errors.append(f"{path.name}: Bash walkthrough has no directly executable CLI command")


        # Every guide must leave the disposable Kali workspace clean. The
        # cleanup command is scoped to filenames created by this LAB; shared
        # cookie jars and application data are intentionally preserved.
        cleanup_heading = re.search(
            r"^##\s+(?:\d+\.\s*)?(?:дополнительная\s+)?очистка\b",
            text,
            re.IGNORECASE | re.MULTILINE,
        )
        if not cleanup_heading:
            errors.append(f"{path.name}: missing a dedicated cleanup section")
        else:
            cleanup_text = text[cleanup_heading.end():]
            cleanup_block = re.search(r"\x60\x60\x60bash\s*\n([\s\S]*?)\x60\x60\x60", cleanup_text, re.IGNORECASE)
            if not cleanup_block:
                errors.append(f"{path.name}: cleanup section has no runnable Bash command")
            elif not re.search(r"\b(?:rm|unlink|cleanup_lab09_upload)\b", cleanup_block.group(1)):
                errors.append(f"{path.name}: cleanup section does not remove its scoped local artifacts")

        # Target placeholders make a guide non-reproducible: the lab endpoint
        # and parameters must be explicit, while temporary secrets may remain
        # variables when their setup is documented.
        for code_block in re.findall(r"\x60\x60\x60(?:bash|powershell)\s*\n([\s\S]*?)\x60\x60\x60", text, re.IGNORECASE):
            if re.search(r"\$(?:TARGET|URL|HOST|ENDPOINT|BASE|TARGET_URL)\b", code_block):
                errors.append(f"{path.name}: unresolved target placeholder in a command block")

        # Shared scope/fingerprint commands belong in KALI-QUICKSTART, not in
        # every LAB. Keep each guide focused on its vulnerability-specific flow.
        duplicated_baseline = re.compile(
            r"^\s*(?:nmap\s+-n\s+-Pn\s+-sT\s+-sV\s+-p\s+8001\s+127\.0\.0\.1|"
            r"whatweb\s+-a\s+1\s+[\"']?https?://127\.0\.0\.1:8001/|"
            r"curl\s+-sS\s+-i\s+http://127\.0\.0\.1:8001/(?:robots\.txt|sitemap\.xml))",
            re.IGNORECASE | re.MULTILINE,
        )
        if duplicated_baseline.search(text):
            errors.append(
                f"{path.name}: duplicated generic scope/fingerprint command; "
                "use KALI-QUICKSTART.md and keep only LAB-specific requests"
            )

        repeated_fingerprint_explanation = re.search(
            r"Nmap\s+-n\s+отключает DNS.{0,220}?WhatWeb\s+-a\s+1",
            prose,
            re.IGNORECASE | re.DOTALL,
        )
        if repeated_fingerprint_explanation:
            errors.append(
                f"{path.name}: repeated generic Nmap/WhatWeb flag explanation; "
                "keep the shared walkthrough in KALI-QUICKSTART.md"
            )

        repeated_recon_preamble = re.search(
            r"(?:Общие команды (?:scope|проверки scope)|"
            r"Общий fingerprint и правила первичного обхода).{0,180}?KALI-QUICKSTART",
            prose,
            re.IGNORECASE | re.DOTALL,
        )
        if repeated_recon_preamble:
            errors.append(
                f"{path.name}: repeated generic reconnaissance preamble; "
                "keep common setup in KALI-QUICKSTART.md"
            )
        if path.name == "LAB-11-admin-surface-and-authorization-bypass.md":
            discovery_scenario = re.search(
                r"### Командный сценарий: разведка административной поверхности\s*```bash([\s\S]*?)```",
                text,
                re.IGNORECASE,
            )
            if discovery_scenario and "/_lab/FUZZ" in discovery_scenario.group(1):
                errors.append(
                    f"{path.name}: hidden /_lab prefix must not be brute-forced before independent discovery"
                )
            if "Если предыдущий внешний ответ DEBUG действительно раскрыл префикс `/_lab/`" not in text:
                errors.append(f"{path.name}: missing evidence gate for the hidden /_lab prefix")
            for username in ("lab11-temp-superuser", "lab11-temp-admin"):
                if f"get_or_create(username='{username}'); assert created" not in text:
                    errors.append(f"{path.name}: temporary account {username} must refuse an existing username")
            if "username__in=['lab11-temp-superuser','lab11-temp-admin']" not in text:
                errors.append(f"{path.name}: temporary superuser cleanup must use exact fixture names")

        if path.name == "LAB-02-static-secrets-and-weak-secret-key.md":
            if "scripts/security/lab02_secret_config_check.py --root ." not in text:
                errors.append(f"{path.name}: missing the dedicated redacted AST config scan command")
            if "sha256_prefix" in text or "hashlib.sha256(value" in text:
                errors.append(f"{path.name}: secret-value fingerprinting is prohibited; hash evidence files only")
            if "value=REDACTED" not in text:
                errors.append(f"{path.name}: public-resource candidate output must be explicitly redacted")

        if path.name == "LAB-09-double-extension-upload.md":
            cleanup_command = re.search(
                r"cleanup_lab09_upload[.]py([^\r\n]*)",
                text,
            )
            if not cleanup_command or "lab09-exploit.json" not in cleanup_command.group(1):
                errors.append(f"{path.name}: cleanup must include the upload created by the exploit PoC")
            cleanup_test = ROOT / "scripts/security/test_cleanup_lab09_upload.py"
            if not cleanup_test.is_file():
                errors.append("Missing LAB-09 cleanup safety regression tests")
            workflow = ROOT / ".github/workflows/ci.yml"
            if workflow.is_file() and "test_cleanup_lab09_upload.py" not in workflow.read_text(encoding="utf-8"):
                errors.append("CI does not execute LAB-09 cleanup safety regression tests")

        if path.name == "LAB-07-requests-proxy-authorization.md":
            for required in (
                "`offline-component`",
                "`loopback-network`",
                "не доказывает достижимость атакуемого redirect",
                "origin_received_proxy_authorization",
                "external_network_used",
                "не открывает socket",
                "loopback harness",
                "external_network_used: false",
            ):
                if required not in text:
                    errors.append(
                        f"{path.name}: missing explicit distinction between offline and loopback evidence: {required}"
                    )
            if "**Ограничение:** offline probe; сетевой запрос не отправляется" in text:
                errors.append(
                    f"{path.name}: outdated header contradicts the loopback network harness"
                )

        if path.name == "LAB-08-sqli-playlist-search.md":
            for required in ("sqlmap -u", "--risk=1", "--technique=BE"):
                if required not in text:
                    errors.append(f"{path.name}: missing constrained sqlmap check {required}")

        if path.name == "LAB-10-open-redirect.md":
            required_commands = (
                "next=https://redirect-target.invalid/lab-proof",
                "next=/accounts/login/",
                "http://127.0.0.1:8001/_lab/redirect/",
                "http://127.0.0.1:8000/_lab/redirect/",
            )
            for required in required_commands:
                if required not in text:
                    errors.append(f"{path.name}: missing reproducible redirect check {required}")
            if not re.search(
                r"```bash[^\n]*\n(?:(?!```)[\s\S])*?next=https://redirect-target[.]invalid/lab-proof(?:(?!```)[\s\S])*?```",
                text,
            ):
                errors.append(f"{path.name}: external redirect request must be in a fenced Bash block")
            if not re.search(
                r"```bash[^\n]*\n(?:(?!```)[\s\S])*?next=/accounts/login/(?:(?!```)[\s\S])*?```",
                text,
            ):
                errors.append(f"{path.name}: internal redirect control must be in a fenced Bash block")
            if "Не добавляйте `-L`" not in text:
                errors.append(f"{path.name}: document why curl must not follow the redirect")

        if checks["remediation section"]:
            match = re.search(
                r"^#{1,4} .*?(?:рекомендац.*устран|remediat).*?$([\s\S]*?)(?=^#{1,4} |\Z)",
                text,
                re.IGNORECASE | re.MULTILINE,
            )
            if not match or len(re.sub(r"[\s|*_>#-]", "", match.group(1))) < 100:
                errors.append(f"{path.name}: remediation section is too short or empty")


    quickstart = LAB_DIR / "KALI-QUICKSTART.md"
    if not quickstart.is_file():
        errors.append("Missing Kali Quickstart: docs/security/labs/KALI-QUICKSTART.md")
    else:
        quickstart_text = quickstart.read_text(encoding="utf-8")
        quickstart_prose = re.sub(r"```[\s\S]*?```", "", quickstart_text)
        if INFORMAL_SECOND_PERSON.search(quickstart_prose):
            errors.append("KALI-QUICKSTART.md: use formal second-person address (вы)")
        for required in ("CLI-first", "sqlmap", "ffuf", "Nikto", "curl", "Burp Suite не является обязательной"):
            if required.casefold() not in quickstart_text.casefold():
                errors.append(f"KALI-QUICKSTART.md: missing {required} section")

        # Keep manual instructions synchronized with executable synthetic fixtures.
        bootstrap_path = ROOT / "scripts/security/broken_lab_dast_bootstrap.py"
        if not bootstrap_path.is_file():
            errors.append("Missing synthetic LAB bootstrap: scripts/security/broken_lab_dast_bootstrap.py")
        else:
            bootstrap_text = bootstrap_path.read_text(encoding="utf-8")
            bootstrap_markers = (
                'uuid.UUID("30000000-0000-4000-8000-000000000001")',
                'uuid.UUID("40000000-0000-4000-8000-000000000002")',
                '"lab_dast_owner"',
                '"lab_dast_reader"',
                '"lab_dast_staff"',
                '"LAB DAST owner private playlist"',
                '"LAB DAST reader private playlist"',
            )
            quickstart_markers = (
                "30000000-0000-4000-8000-000000000001",
                "40000000-0000-4000-8000-000000000002",
                "lab_dast_owner",
                "lab_dast_reader",
                "lab_dast_staff",
            )
            for marker in bootstrap_markers:
                if marker not in bootstrap_text:
                    errors.append(f"broken_lab_dast_bootstrap.py: missing fixture marker {marker}")
            for marker in quickstart_markers:
                if marker not in quickstart_text:
                    errors.append(f"KALI-QUICKSTART.md: fixture contract drift, missing {marker}")

            if "LAB-13-IN-FIRST-MARKER" not in bootstrap_text:
                errors.append("broken_lab_dast_bootstrap.py: missing LAB-13 bilateral __in synthetic track")

            lab_contracts = {
                "LAB-03-csrf-middleware-disabled.md": ("reader.cookies",),
                "LAB-04-idor-playlist-read.md": (
                    "30000000-0000-4000-8000-000000000001",
                    "40000000-0000-4000-8000-000000000002",
                    "owner.cookies",
                    "reader.cookies",
                ),
                "LAB-08-sqli-playlist-search.md": (
                    "LAB DAST owner private playlist",
                    "LAB DAST reader private playlist",
                    "reader.cookies",
                ),
                "LAB-11-admin-surface-and-authorization-bypass.md": (
                    "staff.cookies",
                    "reader.cookies",
                    "S1 без permissions",
                    "is_staff",
                ),
                "LAB-13-django-range-lookup-sqli.md": (
                    "LAB-13-IN-FIRST-MARKER",
                    "LAB-13-IN-CANARY",
                    "candidates__x%sy",
                ),
            }
            for filename, markers in lab_contracts.items():
                guide_path = LAB_DIR / filename
                if not guide_path.is_file():
                    errors.append(f"Missing fixture-dependent guide: {filename}")
                    continue
                guide_text = guide_path.read_text(encoding="utf-8")
                for marker in markers:
                    if marker not in guide_text:
                        errors.append(f"{filename}: fixture contract drift, missing {marker}")



def validate_dast_upload_cleanup(errors: list[str]) -> None:
    """Keep the automated LAB-09 cleanup narrow and tied to the returned storage key."""
    path = ROOT / "scripts/security/broken_lab_dast_check.sh"
    if not path.is_file():
        errors.append("Missing broken LAB DAST check script")
        return

    script = path.read_text(encoding="utf-8")
    helper = ROOT / "scripts/security/cleanup_lab09_upload.py"
    if not helper.is_file():
        errors.append("Missing isolated LAB-09 DAST upload cleanup helper")
    elif 'cleanup_upload(' not in helper.read_text(encoding="utf-8"):
        errors.append("LAB-09 cleanup helper is missing its tested cleanup_upload function")

    if 'python3 scripts/security/cleanup_lab09_upload.py "$TMP_DIR/baseline-upload.json" "$TMP_DIR/upload.json" media' not in script:
        errors.append("broken_lab_dast_check.sh: LAB-09 cleanup trap does not call the tested helper")
    if "trap cleanup EXIT" not in script:
        errors.append("broken_lab_dast_check.sh: missing exit cleanup trap")

    forbidden = ("rm -rf media", "shutil.rmtree(media", "find media -delete")
    for marker in forbidden:
        if marker in script:
            errors.append(f"broken_lab_dast_check.sh: broad media cleanup is forbidden: {marker}")

def validate_vulnerable_route_isolation(errors: list[str]) -> None:
    """Ensure documented LAB endpoints exist only in the vulnerable URLconf."""
    vulnerable_path = ROOT / "config/vulnerable_urls.py"
    normal_path = ROOT / "config/urls.py"
    if not vulnerable_path.is_file() or not normal_path.is_file():
        errors.append("Missing URL configuration needed for LAB route isolation checks")
        return

    vulnerable_urls = vulnerable_path.read_text(encoding="utf-8")
    normal_urls = normal_path.read_text(encoding="utf-8")
    route_contracts = {
        "LAB-03-csrf-middleware-disabled.md": "_lab/csrf/change-state/",
        "LAB-04-idor-playlist-read.md": "_lab/idor/playlists/",
        "LAB-05-python-eval-rce.md": "_lab/rce/evaluate/",
        "LAB-06-nltk-unsafe-pickle.md": "_lab/cve/nltk-model/",
        "LAB-07-requests-proxy-authorization.md": "_lab/cve/requests-redirect/",
        "LAB-08-sqli-playlist-search.md": "_lab/sqli/playlists/",
        "LAB-09-double-extension-upload.md": "_lab/upload/mime/",
        "LAB-10-open-redirect.md": "_lab/redirect/",
        "LAB-11-admin-surface-and-authorization-bypass.md": "_lab/admin/",
        "LAB-12-django-truncatechars-html-xss.md": "_lab/cve/django-truncatechars-html/",
        "LAB-13-django-range-lookup-sqli.md": "_lab/cve/django-range-lookup/",
        "LAB-14-django-rasterfield-file-write.md": "_lab/cve/django-rasterfield-write/",
    }
    for filename, route in route_contracts.items():
        guide_path = LAB_DIR / filename
        if not guide_path.is_file():
            errors.append(f"Missing route-dependent guide: {filename}")
            continue
        guide_text = guide_path.read_text(encoding="utf-8")
        if route not in guide_text:
            errors.append(f"{filename}: documented control route does not match route contract {route}")
        if route not in vulnerable_urls:
            errors.append(f"config/vulnerable_urls.py: missing documented route {route}")
        if route in normal_urls:
            errors.append(f"config/urls.py: vulnerable LAB route leaked into protected URLconf: {route}")

        first_route = guide_text.find(route)
        if first_route >= 0:
            route_line = guide_text.count("\n", 0, first_route) + 1
            if route_line <= 30:
                errors.append(
                    f"{filename}: hidden LAB route is disclosed in the opening section "
                    "instead of after Blackbox discovery"
                )
            blackbox_start = re.search(
                r"^## \d+\. Blackbox",
                guide_text,
                re.IGNORECASE | re.MULTILINE,
            )
            if not blackbox_start or first_route <= blackbox_start.start():
                errors.append(f"{filename}: route contract appears before the Blackbox section")
            else:
                blackbox_text = guide_text[blackbox_start.start():first_route]
                discovery_heading = re.search(
                    r"^#{3,4} .*?(?:обнаруж|разведк|поиск|инвентаризац|fingerprint|"
                    r"поверхност|первичной разведки|найдите точку ввода)",
                    blackbox_text,
                    re.IGNORECASE | re.MULTILINE,
                )
                if not discovery_heading:
                    errors.append(
                        f"{filename}: route contract appears before a documented Blackbox discovery step"
                    )


def validate_lab_detection_coverage(errors: list[str]) -> None:
    """Require an explicit, correctly bounded detector/evidence path for all 14 LABs."""
    dast_path = ROOT / "scripts/security/broken_lab_dast_check.sh"
    reporter_path = ROOT / "scripts/security/dast_to_sarif.py"
    workflow_path = ROOT / ".github/workflows/ci.yml"
    bootstrap_path = ROOT / "scripts/security/broken_lab_dast_bootstrap.py"
    lab02_scanner = ROOT / "scripts/security/lab02_secret_config_check.py"
    lab07_harness = ROOT / "scripts/security/lab07_proxy_auth_harness.py"
    lab06_fixed_retest = ROOT / "scripts/security/verify_lab06_fixed_nltk.py"
    lab06_guide = LAB_DIR / "LAB-06-nltk-unsafe-pickle.md"
    vulnerable_settings = ROOT / "config/settings_vulnerable.py"

    required_files = (
        dast_path, reporter_path, workflow_path, bootstrap_path,
        lab02_scanner, lab07_harness, lab06_fixed_retest, lab06_guide, vulnerable_settings,
    )
    missing = [str(path.relative_to(ROOT)) for path in required_files if not path.is_file()]
    if missing:
        errors.append("Missing LAB detection/evidence components: " + ", ".join(missing))
        return

    dast = dast_path.read_text(encoding="utf-8")
    reporter = reporter_path.read_text(encoding="utf-8")
    workflow = workflow_path.read_text(encoding="utf-8")
    bootstrap = bootstrap_path.read_text(encoding="utf-8")
    settings = vulnerable_settings.read_text(encoding="utf-8")

    # These LABs are positively confirmed by live HTTP requests against the
    # isolated overlay and must have both a detector and a SARIF rule mapping.
    live_http_labs = ("01", "03", "04", "05", "06", "08", "09", "10", "11", "12", "13", "14")
    for lab_id in live_http_labs:
        if f'record_finding "{lab_id}"' not in dast:
            errors.append(f"LAB-{lab_id}: missing live-HTTP evidence producer")
        if f'"{lab_id}": {{' not in reporter:
            errors.append(f"LAB-{lab_id}: missing SARIF rule metadata for its confirmed HTTP finding")

    # LAB-02 is a static/configuration check, not an HTTP endpoint. Keep its
    # redacted AST scanner, required markers, CI execution and SARIF upload linked.
    if "SECRET_KEY" not in settings or "DEBUG = True" not in settings:
        errors.append("LAB-01/02: vulnerable settings no longer expose the documented DEBUG/SECRET_KEY fixtures")
    if "--require-lab02" not in workflow or "lab02_secret_config_check.py" not in workflow:
        errors.append("LAB-02: CI does not execute the required semantic secret/configuration scan")
    if "Upload LAB-02 config findings to Code Scanning" not in workflow:
        errors.append("LAB-02: semantic scanner SARIF is not uploaded to Code Scanning")
    if "DEMO_INTERNAL_API_TOKEN" not in settings:
        errors.append("LAB-02: expected static token marker is absent from both scanner and fixtures")

    # LAB-07 is a component-level Requests reproduction. It must remain clearly
    # separate from live HTTP findings and must test vulnerable/fixed versions.
    if 'record_offline_component_probe "$TMP_DIR/requests.json"' not in dast:
        errors.append("LAB-07: missing explicitly offline component evidence")
    if '"network_request_sent": False' not in dast or '"destination_received_header": None' not in dast:
        errors.append("LAB-07: offline evidence must state that no network request or destination receipt occurred")
    if 'record_finding "07"' in dast:
        errors.append("LAB-07: offline component proof must not be mislabelled as a live-HTTP finding")
    if "--expect leak" not in workflow or "--expect blocked" not in workflow:
        errors.append("LAB-07: CI must compare vulnerable and fixed Requests behavior with the loopback harness")

    # LAB-12 must include a runnable JavaScript-execution proof for both affected APIs.
    lab12_guide = LAB_DIR / "LAB-12-django-truncatechars-html-xss.md"
    lab12_text = lab12_guide.read_text(encoding="utf-8")
    for marker in (
        'onmouseover="alert(1)"', "'limit=24'", "'method=filter'",
        "'method=truncator'", "assert len(payload) == 24",
    ):
        if marker not in lab12_text:
            errors.append(f"LAB-12: missing executable XSS proof element: {marker}")
    # LAB-03 must include a real browser-origin PoC, not only curl replay.
    lab03_guide = LAB_DIR / "LAB-03-csrf-middleware-disabled.md"
    lab03_text = lab03_guide.read_text(encoding="utf-8")
    for marker in (
        "app.lab.test", "evil.lab.test", "SameSite=Lax",
        "python3 -m http.server 8002", "LAB-CSRF-CROSS-ORIGIN-MARKER",
        "Request Origin", "Request Cookie",
    ):
        if marker not in lab03_text:
            errors.append(f"LAB-03: missing browser CSRF reproduction element: {marker}")

    # LAB-06 needs a true fixed-dependency retest; the vulnerable regression
    # test alone is not evidence that the patched unpickler blocks the payload.
    if "Verify LAB-06 fixed NLTK deserialization" not in workflow or "verify_lab06_fixed_nltk.py" not in workflow:
        errors.append("LAB-06: CI is missing the patched NLTK component retest")
    lab06_text = lab06_guide.read_text(encoding="utf-8")
    if "nltk==3.10.3" not in lab06_text or "verify_lab06_fixed_nltk.py" not in lab06_text:
        errors.append("LAB-06: guide is missing the reproducible fixed-version retest")
    retest_heading = "## 6. Рекомендации по устранению уязвимости и ретест"
    retest_start = lab06_text.find(retest_heading)
    if retest_start < 0:
        errors.append("LAB-06: fixed-version retest section is missing")
    else:
        retest_section = lab06_text[retest_start:]
        next_heading = retest_section.find("\n## ", len(retest_heading))
        if next_heading >= 0:
            retest_section = retest_section[:next_heading]
        if "manage.py test transfer.tests.test_broken_lab.BrokenLabCveTests" in retest_section or "curl.exe -sS -i -b reader.cookies" in retest_section:
            errors.append("LAB-06: fixed-version retest section contains commands for the vulnerable fixture or protected-route isolation")
        if "py -3 scripts/security/verify_lab06_fixed_nltk.py" not in retest_section or '"nltk==3.10.3"' not in retest_section:
            errors.append("LAB-06: fixed-version retest section is missing the isolated patched-component command")

    # LAB-13's __in path is a driver-rejection diagnostic, not a second canary.
    if "4 placeholders but 3 parameters" not in dast or 'if variant["query_completed"] or not variant["driver_rejected"]:' not in dast:
        errors.append("LAB-13: CI must assert the PostgreSQL __in rejection without claiming data extraction")
    if "exactly one offline component probe is required" not in reporter:
        errors.append("LAB-07: SARIF reporter must reject missing offline component evidence")
    if "LAB-13-IN-CANARY" not in bootstrap:
        errors.append("LAB-13: bootstrap is missing the documented synthetic JSON-key canary")

    # LAB-14 must prove the TIFF write and remove only its dedicated artifact.
    if "lab14-dast-proof.tif" not in dast or "/tmp/playlist-bridge-lab14" not in dast:
        errors.append("LAB-14: missing the constrained TIFF write or its exact cleanup target")
    expected = set(live_http_labs) | {"02", "07"}
    if expected != {f"{number:02d}" for number in range(1, EXPECTED_LABS + 1)}:
        errors.append("Internal LAB detection coverage contract does not account for exactly LAB-01 through LAB-14")


def validate_matrix(errors: list[str]) -> None:
    if not MATRIX.is_file():
        errors.append(f"Missing methodology coverage matrix: {MATRIX.relative_to(ROOT)}")
        return

    text = MATRIX.read_text(encoding="utf-8")
    missing_sections = sorted(
        section for section in REQUIRED_MATRIX_SECTIONS
        if not re.search(rf"(?<!\d){re.escape(section)}(?!\d)", text)
    )
    if missing_sections:
        errors.append("Coverage matrix missing methodology sections: " + ", ".join(missing_sections))

    missing_labs = [
        f"LAB-{number:02d}"
        for number in range(1, EXPECTED_LABS + 1)
        if f"LAB-{number:02d}" not in text
    ]
    if missing_labs:
        errors.append("Coverage matrix missing LAB references: " + ", ".join(missing_labs))

    for target in re.findall(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]+)?\)", text):
        if "://" in target or target.startswith(("mailto:", "#")):
            continue
        resolved = (MATRIX.parent / target).resolve()
        if not resolved.exists():
            errors.append(f"Coverage matrix contains broken local link: {target}")


def main() -> int:
    errors: list[str] = []
    validate_guides(errors)
    validate_dast_upload_cleanup(errors)
    validate_vulnerable_route_isolation(errors)
    validate_lab_detection_coverage(errors)
    validate_matrix(errors)

    if errors:
        print("Security documentation validation failed:")
        for error in errors:
            print(f"- {error}")
        return 1

    print(
        f"Security documentation validation passed: {EXPECTED_LABS} LAB guides "
        f"and methodology sections 2.1–2.12 / 3.1–3.9 are covered."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
