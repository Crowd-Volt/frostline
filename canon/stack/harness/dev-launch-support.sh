# Sourced by run.sh for the lab fixture's launches (source tree only). The runner owns cleanup and the launch arguments.
append_packager_arguments() {
  local authority="$1"
  if [[ ! "$authority" =~ ^[0-9A-Za-z.-]+:[0-9]{1,5}$ ]]; then
    echo "invalid packager authority: $authority"
    exit 8
  fi
  APPARGS+=(
    --app-argument=-RCT_jsLocation "--app-argument=$authority"
    --app-argument=--initialUrl "--app-argument=http://$authority"
    --app-argument=-EXDevMenuIsOnboardingFinished --app-argument=YES
    --app-argument=-EXDevMenuShowsAtLaunch --app-argument=NO
    --app-argument=-EXDevMenuDisableAutoLaunch --app-argument=YES
    --app-argument=-EXDevMenuShowFloatingActionButton --app-argument=NO
  )
}
if [ -z "${METRO_UPSTREAM:-}" ]; then echo "the fixture names no packager upstream"; exit 4; fi
# lab 4 L4-0101: the front binds the first free port of 18471-18479 itself and reports it (bind, then use). The old
# check-then-bind loop let two concurrent launches pick the same port; the loser's front then failed to bind and its app
# used the other launch's front (and lost it when that launch ended). canon: $STACK path, the app's Metro upstream.
rm -f "$RUN/metro-front.port" "$RUN/metro-front.device"
# lab 5 r19 (DJ trace audit L5-1): for an app's own Metro the front prewarms the exact bundle variant the dev client will ask
# for (the manifest's launchAsset url) before the app starts, and keeps what the app's requests came to for `frostline up`
# and `frostline logs` (metro-events.jsonl). The lab fixture route keeps its own precheck below.
# lab 5 r27 (the no-rewrite design): the front also faces the DEVICE at a loopback alias whose port equals Metro's port
# (FRONT_DEVICE_HOSTS; the first free alias wins and is written to metro-front.device). The launcher is pointed at that
# authority, the prime sends the same HOST:UPSTREAM, and Metro's URLs (its host header plus its own port) already name
# it - nothing is rewritten. The alias dies with the front (stop_front), so there is no rule to tear down.
PREWARM_FILE=""
if [ "${METRO_PRECHECK:-expo}" != expo ] && [ "${METRO_PREWARM:-on}" != off ]; then PREWARM_FILE="$RUN/metro-prewarm.json"; fi
FRONT_SCRIPT="$STACK/harness/metro-ws-front.py"
FRONT_EVENTS_FILE="$RUN/metro-events.jsonl" FRONT_PREWARM_FILE="$PREWARM_FILE" FRONT_PREWARM_S="${METRO_PREWARM_S:-240}" \
FRONT_READY_FILE="$RUN/metro-ready.json" \
FRONT_PORT_FILE="$RUN/metro-front.port" FRONT_DEVICE_FILE="$RUN/metro-front.device" \
FRONT_DEVICE_HOSTS="${FRONT_DEVICE_HOSTS:-127.0.0.2 127.0.0.3 127.0.0.4 127.0.0.5 127.0.0.6 127.0.0.7 127.0.0.8 127.0.0.9}" \
python3 -B "$FRONT_SCRIPT" 18471-18479 "$METRO_UPSTREAM" \
    "$RUN/metro-front.log" "$(( ${APP_SECONDS:-600} + 600 ))" > "$RUN/metro-front.stdout" 2>&1 < /dev/null &
FPID=$!
stop_front(){ [ -n "${FPID:-}" ] && kill "$FPID" 2>/dev/null; FPID=""; }
trap cleanup_launch_storage EXIT
for i in $(seq 1 50); do [ -s "$RUN/metro-front.port" ] && break; kill -0 "$FPID" 2>/dev/null || break; sleep 0.1; done
FPORT=$(tr -dc 0-9 < "$RUN/metro-front.port" 2>/dev/null)
# r27 read fix (A2): when no alias could be bound the front exits 8 with the specific reason (which address and port,
# whether a wildcard listener holds it, and what to do); print the front's own reason instead of a generic line.
[ -n "$FPORT" ] || {
  echo "no free Metro front port (the front's own reason follows)"
  tail -n 3 "$RUN/metro-front.log" 2>/dev/null | sed 's/^/  front: /'
  exit 8
}
# r27: the device-facing authority. The front refuses (exit 8) when no alias is free, which the port wait above sees as
# a dead process; a missing device file here means the launch cannot honor the no-rewrite design, so it is refused.
DEVICE_AUTH=$(cat "$RUN/metro-front.device" 2>/dev/null)
[ -n "$DEVICE_AUTH" ] || { echo "the Metro front has no device-facing authority (FRONT_DEVICE_HOSTS; the no-rewrite design needs device-facing port = Metro's port)"; exit 8; }
printf '{"port":%s,"pid":%s,"upstream":"%s","device":"%s"}\n' "$FPORT" "$FPID" "$METRO_UPSTREAM" "$DEVICE_AUTH" > "$RUN/metro-front.json"
echo "metro-front port=$FPORT pid=$FPID device=$DEVICE_AUTH"
append_packager_arguments "$DEVICE_AUTH"
# lab 5 r18: does the upstream answer now? Asked once here (frostline up puts it in the launch result); status asks again.
# A launch is not refused for it: Metro may be started a moment later, and the front answers 502 with the reason until then.
curl -sS --max-time 8 -o "$RUN/metro-upstream.json" "http://127.0.0.1:$FPORT/__frostline/upstream" 2>/dev/null || true
# lab 5 r24 (root brief item 2; build stream FROM-build-metro-manifest-stall): the launcher opens only after the front
# reports that it holds the manifest itself (state ready) or that it could not (failed). Waiting is bounded and says what
# it waits for and for how long; until ready the device's manifest request would race Metro's own manifest step, which
# was measured at 13+ s against the dev launcher's 10 s deadline.
READY_FILE="$RUN/metro-ready.json"
t_ready=$(date +%s)
while :; do
  rs=$(python3 -c 'import json,sys
try:
    print(json.load(open(sys.argv[1]))["state"])
except Exception:
    print("waiting")' "$READY_FILE" 2>/dev/null)
  case "$rs" in
    ready|plain|pass|failed) break ;;
  esac
  if [ $(( $(date +%s) - t_ready )) -ge "${METRO_READY_S:-90}" ]; then
    echo "metro-ready waited ${METRO_READY_S:-90}s for the front's manifest (state=$rs); the launcher opens anyway"
    break
  fi
  kill -0 "$FPID" 2>/dev/null || break
  sleep 0.2
done
echo "metro-ready $(cat "$READY_FILE" 2>/dev/null | cut -c1-400)"
phase precheck-start
if [ -n "$PREWARM_FILE" ]; then
  # wait for the prewarm to end (done, failed, skipped, timeout: each is final and none refuses the launch) or the front to exit
  phase prewarm-start
  for i in $(seq 1 $(( (${METRO_PREWARM_S:-240} + 40) * 5 ))); do
    grep -Eq '"state": "(done|failed|skipped|timeout)"' "$PREWARM_FILE" 2>/dev/null && break
    kill -0 "$FPID" 2>/dev/null || break
    sleep 0.2
  done
  echo "metro-prewarm $(cat "$PREWARM_FILE" 2>/dev/null | cut -c1-600)"
  phase prewarm-done
fi
if [ "${METRO_PRECHECK:-expo}" = expo ]; then
remote="$R/metro-precheck-$(python3 -c 'import secrets;print(secrets.token_hex(4))')"
mkdir -m 700 "$remote"
# r27: the precheck asks the front at the DEVICE-facing authority with the prime's own selectors (Expo-Platform + the
# Expo Accept; the prime sends exactly these), so it is answered from the held copy instead of racing Metro's manifest.
code=$(curl -sS --max-time 120 -H 'Expo-Platform: ios' -H 'Accept: application/expo+json,application/json' -o "$remote/manifest" -w '%{http_code}' http://$DEVICE_AUTH/)
if [ "$code" != 200 ]; then echo "manifest $code"; exit 4; fi
url=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["launchAsset"]["url"])' "$remote/manifest")
curl -sS --max-time 600 -o "$remote/bundle" -w '%{http_code}' "$url" > "$RUN/bundle-code"
sha=$(sha256sum "$remote/bundle" | awk '{print $1}')
bytes=$(wc -c < "$remote/bundle")
cp "$remote/manifest" "$RUN/manifest-response.bin"
python3 - "$RUN" "$code" "$sha" "$bytes" "$url" <<'PY'
import json,sys,hashlib,os
run,mc,sha,size,url=sys.argv[1:]
rec={'manifest_status':int(mc),'bundle_sha256':sha,'bundle_bytes':int(size),
 'launch_asset_url':url,'manifest_sha256':hashlib.sha256(open(run+'/manifest-response.bin','rb').read()).hexdigest(),
 'expected_bundle_sha256':os.environ.get('EXPECT_BUNDLE_SHA') or None,
 'expected_sha_match':(sha==os.environ['EXPECT_BUNDLE_SHA']) if os.environ.get('EXPECT_BUNDLE_SHA') else None}
open(run+'/readiness.json','w').write(json.dumps(rec,indent=2)+'\n')
print(json.dumps(rec))
PY
rm -rf "$remote"
if [ -n "${EXPECT_BUNDLE_SHA:-}" ] && [ "$sha" != "$EXPECT_BUNDLE_SHA" ]; then
  echo "PRECHECK FAILED sha=$sha expected=$EXPECT_BUNDLE_SHA"; wait "$DPID"; exit 5
fi
fi
if [ -n "${BACKEND_PRECHECK_URL:-}" ]; then
feed=$(curl -sS --max-time 30 -o "$RUN/feed.json" -w '%{http_code}' "$BACKEND_PRECHECK_URL")
echo "$feed" > "$RUN/feed-code"
if [ "$feed" != 200 ]; then echo "backend precheck failed ($feed)"; exit 7; fi
fi
phase precheck-done
