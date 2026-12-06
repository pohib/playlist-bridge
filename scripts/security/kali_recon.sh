#!/usr/bin/env bash
set -euo pipefail

BASE_URL="\${1:?Usage: kali_recon.sh http://127.0.0.1:8000 [evidence-dir]}"
OUT_DIR="\${2:-evidence/recon-$(date -u +%Y%m%dT%H%M%SZ)}"

for tool in python3 curl nmap whatweb; do
  command -v "$tool" >/dev/null 2>&1 || {
    printf 'Missing Kali tool: %s\n' "$tool" >&2
    exit 2
  }
done

# Accept only literal loopback or RFC1918/private IPs. This helper is for the
# isolated lab and deliberately refuses public targets and DNS names.
read -r TARGET_IP TARGET_PORT < <(python3 - "$BASE_URL" <<'PY'
import ipaddress
import sys
from urllib.parse import urlsplit

parsed = urlsplit(sys.argv[1])
if parsed.scheme not in {"http", "https"} or not parsed.hostname:
    raise SystemExit("BASE_URL must be an absolute HTTP(S) URL")
if parsed.username or parsed.password or parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
    raise SystemExit("BASE_URL must contain only scheme, host and optional port")
try:
    address = ipaddress.ip_address(parsed.hostname)
except ValueError as exc:
    raise SystemExit("Use a literal loopback or private IP; DNS names are refused") from exc
private_networks = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("fc00::/7"),
)
if not (address.is_loopback or any(address.version == network.version and address in network for network in private_networks)):
    raise SystemExit("Refusing non-loopback, non-RFC1918/ULA target")
port = parsed.port or (443 if parsed.scheme == "https" else 80)
if not 1 <= port <= 65535:
    raise SystemExit("Invalid TCP port")
print(address.compressed, port)
PY
)

umask 077
mkdir -p "$OUT_DIR"
chmod 700 "$OUT_DIR"
printf '%s\n' "$BASE_URL" > "$OUT_DIR/base-url.txt"
date -u +"%Y-%m-%dT%H:%M:%SZ" > "$OUT_DIR/start-utc.txt"
ip route get "$TARGET_IP" > "$OUT_DIR/route.txt" 2>&1 || true

nmap -n -Pn -sT -sV -p "$TARGET_PORT" --reason "$TARGET_IP" \
  -oN "$OUT_DIR/nmap.txt"
whatweb -a 1 "$BASE_URL/" > "$OUT_DIR/whatweb.txt" 2>&1
curl --silent --show-error --max-time 10 \
  -D "$OUT_DIR/root.headers" -o "$OUT_DIR/root.html" "$BASE_URL/"

for resource in robots.txt sitemap.xml; do
  curl --silent --show-error --max-time 10 \
    -D "$OUT_DIR/$resource.headers" -o "$OUT_DIR/$resource.body" \
    "$BASE_URL/$resource" || true
done

grep -Eo '(href|action)="[^"]+"' "$OUT_DIR/root.html" \
  | sort -u > "$OUT_DIR/root-links.txt" || true
grep -Eo 'src="[^"]+\.js[^"]*"' "$OUT_DIR/root.html" \
  | sort -u > "$OUT_DIR/js-assets.txt" || true
sha256sum "$OUT_DIR"/* > "$OUT_DIR/SHA256SUMS.txt"

printf 'Reconnaissance baseline saved to %s\n' "$OUT_DIR"
printf 'Next: browse manually through Burp/ZAP, map authenticated workflows, and verify each discovered route before testing it.\n'
