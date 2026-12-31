#!/usr/bin/env bash
# Copyright (c) 2026 A.I. Hero, Inc.
# All Rights Reserved.

# Tests for the shell steps of .github/workflows/zap-baseline.yaml.
# Every fleet app runs them from main, and what they must hold is that no
# caller's input reaches a shell or moves the scan off localhost.
#
# Not -e: the suite observes non-zero exits.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$HERE/.."
WF="$ROOT/.github/workflows/zap-baseline.yaml"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASS=0
FAIL=0
check() {
  local name="$1" expected="$2" actual="$3"
  if [[ "$expected" == "$actual" ]]; then
    PASS=$((PASS + 1))
  else
    FAIL=$((FAIL + 1))
    echo "FAIL: $name"
    echo "  expected: $expected"
    echo "  actual:   $actual"
  fi
}

# Writes the steps to $WORK and prints what the YAML itself must hold.
uv run --quiet --no-project --with-requirements "$HERE/check_docs.py" python - "$WF" "$WORK" > "$WORK/facts" <<'EOF'
import pathlib, re, sys, yaml
doc = yaml.safe_load(open(sys.argv[1]))
job = doc["jobs"]["zap-baseline"]
steps = {s["name"]: s for s in job["steps"]}
names = [s["name"] for s in job["steps"]]
for n in ("Prepare", "Boot the dev stack", "Wait for /readyz", "Scan"):
    pathlib.Path(sys.argv[2], f"{n.replace('/', '')}.sh").write_text(steps[n]["run"])
call = doc[True]["workflow_call"]
print("inputs", *sorted(call["inputs"]))
print("secrets", "secrets" in call or "secrets." in open(sys.argv[1]).read())
print("expression in run", any("${{" in s.get("run", "") for s in job["steps"]))
print("pin read before boot", names.index("Prepare") < names.index("Boot the dev stack"))
print("permissions", doc["permissions"], job["permissions"])
opts = steps["Scan"]["env"]["ZAP_OPTIONS"].split()
host = re.compile(next(o.split("=", 1)[1] for o in opts if "exclusion(0).host=" in o))
print("ZAP reaches", *(h for h in ("localhost", "cfu.zaproxy.org", "github.com", "release-assets.githubusercontent.com",
                                   "auth.aihero.studio", "localhost.example.com", "evilgithub.com", "github.com.example.com",
                                   "127.0.0.1") if host.search(h)))
print("everything else goes to", *(o.split("=", 1)[1] for o in opts if re.search(r"httpProxy[.](enabled|host|port)=", o)))
print("persisted credentials", [s["name"] for s in job["steps"] if "checkout@" in s.get("uses", "")
                                and s["with"].get("persist-credentials") is not False])
EOF
check "workflow facts" "inputs env-file start-path
secrets False
expression in run False
pin read before boot True
permissions {} {'contents': 'read'}
ZAP reaches localhost cfu.zaproxy.org github.com release-assets.githubusercontent.com
everything else goes to true 127.0.0.1 9
persisted credentials []" "$(cat "$WORK/facts")"

PIN=$(sed -n 's/^FROM //p' "$ROOT/pins/zap/Dockerfile")

prepare() { # START_PATH ENV_FILE [FROM line] -> rc, in a fresh $WORK/repo
  rm -rf "$WORK/repo"
  mkdir -p "$WORK/repo/.zap-pin/pins/zap"
  cp "$ROOT/pins/zap/hooks.py" "$WORK/repo/.zap-pin/pins/zap/"
  printf 'FROM %s\n' "${3-$PIN}" > "$WORK/repo/.zap-pin/pins/zap/Dockerfile"
  : > "$WORK/out"
  : > "$WORK/env"
  (cd "$WORK/repo" && START_PATH="$1" ENV_FILE="$2" GITHUB_OUTPUT="$WORK/out" GITHUB_ENV="$WORK/env" \
    RUNNER_TEMP="$WORK" bash -e "$WORK/Prepare.sh" > /dev/null 2>&1)
  echo $?
}

check "the committed pin and the defaults pass" "0" "$(prepare /status '')"
check "the image comes from the pin" "image=$PIN" "$(cat "$WORK/out")"
check "a random session secret is set" "1" "$(grep -cE '^SESSION_SECRET=[0-9a-f]{64}$' "$WORK/env")"
check "no env file is made unasked" "" "$(ls -A "$WORK/repo")"
check "a named env file is made empty" "0 .env.hiro 0" \
  "$(prepare / .env.hiro) $(ls -A "$WORK/repo") $(wc -c < "$WORK/repo/.env.hiro" | tr -d ' ')"
check "a tag without a digest is refused" "1" "$(prepare / '' ghcr.io/zaproxy/zaproxy:2.17.1)"
check "another image is refused" "1" "$(prepare / '' "evil.example/zap:1@sha256:${PIN##*:}")"
for bad in 'status' '' 'https://example.com' '/a b' "/\$(id)" '/a;id' '/a@example.com' $'/a\n/b' '/../x'; do
  check "start-path '$bad' is refused" "1" "$(prepare "$bad" '')"
done
for bad in 'x' '../.env' '/etc/passwd' '.env/../x' '.env.' '.env x' "\$(id)" '.github'; do
  check "env-file '$bad' is refused" "1" "$(prepare / "$bad")"
done

# The fake docker answers the container lookups, says CODE for the curl, and
# records what ZAP was given.
mkdir -p "$WORK/bin"
cat > "$WORK/bin/docker" <<'EOF'
#!/usr/bin/env bash
case "$*" in
  ps*) echo "${FAKE_APP-abc123}" ;;
  "port ") exit 1 ;;
  port*) printf '%b' "$FAKE_PORTS" ;;
  *zap-baseline.py*)
    printf '%s\n' "$@" > "$ARGV"
    echo run >> "$ARGV.runs"
    [ "$(wc -l < "$ARGV.runs")" -gt "${FAKE_ZAP_FAILS:-0}" ] || exit 3
    ;;
  *" curl "*) echo "$FAKE_CODE" ;;
esac
EOF
chmod +x "$WORK/bin/docker"

step() { # STEP CODE PORTS -> rc
  rm -rf "$WORK/repo" "$WORK/argv" "$WORK/argv.runs"
  mkdir "$WORK/repo"
  : > "$WORK/env"
  (cd "$WORK/repo" && PATH="$WORK/bin:$PATH" FAKE_CODE="$2" FAKE_PORTS="$3" ARGV="$WORK/argv" \
    RUNNER_TEMP="$WORK" GITHUB_ENV="$WORK/env" IMAGE=img ZAP_OPTIONS="-config guard" HOST_PORT=33099 START_PATH=/status APP_CONTAINER=abc123 \
    APP_ORIGIN=https://localhost:3000 bash -e "$WORK/$1.sh" > "$WORK/said" 2>&1)
  echo $?
}
after() { grep -A1 "^$1\$" "$WORK/argv" 2>/dev/null | tail -1; }

check "the app's own port is found" "0 https://localhost:3001" \
  "$(step 'Boot the dev stack' 200 '3001/tcp -> 127.0.0.1:33099\n9/tcp -> 0.0.0.0:1\n') $(sed -n 's/^APP_ORIGIN=//p' "$WORK/env")"
check "an IPv4 and an IPv6 binding are one port" "0" \
  "$(step 'Boot the dev stack' 200 '3000/tcp -> 0.0.0.0:33099\n3000/tcp -> [::]:33099\n')"
check "no published port fails the boot" "1" "$(step 'Boot the dev stack' 200 '')"
check "no running container is said to be the reason" "1 ::error::no running container publishes 33099" \
  "$(FAKE_APP='' step 'Boot the dev stack' 200 '') $(grep '^::error::' "$WORK/said")"
check "a ready stack passes" "0" "$(step 'Wait for readyz' 200 '')"
check "ZAP gets the stack's own page and network" "0 https://localhost:3000/status container:abc123" \
  "$(step Scan 200 '') $(after -t) $(after --network)"
check "the hook runs, and the framework that ignores it does not" "2" \
  "$(grep -cxE -- '--autooff|--hook=/hooks.py' "$WORK/argv")"
check "the crawl starts at the start page" "https://localhost:3000/status" \
  "$(START_PAGE=https://localhost:3000/status uv run --quiet --no-project python -c '
import runpy, sys
print(runpy.run_path(sys.argv[1])["zap_spider"](None, "https://localhost:3000/")[1])' "$ROOT/pins/zap/hooks.py")"
check "ZAP is given the host guard" "-config guard" "$(after -z)"
check "a scan that works runs once" "0 1" "$(step Scan 200 '') $(grep -c run "$WORK/argv.runs")"
check "ZAP is started again when it fails" "0 3" \
  "$(FAKE_ZAP_FAILS=2 step Scan 200 '') $(grep -c run "$WORK/argv.runs")"
check "ZAP failing three times fails the run" "1 3 ::error::ZAP failed three times" \
  "$(FAKE_ZAP_FAILS=9 step Scan 200 '') $(grep -c run "$WORK/argv.runs") $(grep '^::error::' "$WORK/said")"
check "a ZAP that never starts is given up on in minutes" "3" "$(after -T)"
check "a start page that redirects never reaches ZAP" "1 " "$(step Scan 307 '') $(after -t)"
check "a start page that errors never reaches ZAP" "1 " "$(step Scan 500 '') $(after -t)"

echo "zap-baseline: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
