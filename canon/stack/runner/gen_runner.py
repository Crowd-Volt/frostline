#!/usr/bin/env python3
"""Generate the canon3 lab runner from the canon3 provider tree's run.py.

The lab runner is runtime/demoapp-launch/run.py of /run/ios-linux-lab-1000/frostline-canon3/frostline with
exactly these substitutions (recorded in the recipe):
  1. HERE -> the shared runtime-verdict10 demoapp-launch directory (launch infrastructure: harness, workspace,
     arm-workqueue admission/inputs, DNS-SD build, textinputui pins), as every lab recipe did;
  2. SRC  -> the canon3 provider tree's runtime/ (every UI source compiled into DisplayHost and the observer);
  3. lab-only, default-off --lab-census: a read-only task_threads census module (tools/census.m, 60 s) linked into
     LinuxUIObserver.dylib for validation runs. Not part of frostline-canon3.
  4. canon4 H01 (lab 3 0120): --js-location / --initial-url (defaults = the shared 18081 route) feed the app's
     -RCT_jsLocation and Expo --initialUrl, so launch.py can point them at the per-run Metro front;
  5. canon4 harness limit: the app exec (APP_LIMITS: the app, its DisplayHost and daemons; darlingserver is started
     separately by the harness Server and keeps its own limit) gets RLIMIT_NOFILE 4096.
"""
import hashlib, json, sys
from pathlib import Path

C = Path('/run/ios-linux-lab-1000/frostline-canon3')
SOURCE = C / 'frostline/runtime/demoapp-launch/run.py'
OUT = C / 'stack/runner/run.py'
SUBS = [
    ("HERE = Path(__file__).resolve().parent\n",
     "HERE = Path('/run/ios-linux-lab-1000/tool/fastloop-app5-taskBfix/runtime-verdict10/demoapp-launch')  # canon3 lab runner\n"),
    ("SRC = HERE.parent\n", "SRC = Path('/run/ios-linux-lab-1000/frostline-canon3/frostline/runtime')  # canon3 lab runner\n"),
    ("    ap.add_argument('--trustd-daemon', ",
     "    ap.add_argument('--lab-census', action='store_true', help='canon3 lab validation only: link the read-only task_threads census (60 s).')\n"
     "    ap.add_argument('--trustd-daemon', "),
    ("                observer_objects.append(glass_obj)\n",
     "                observer_objects.append(glass_obj)\n"
     "                if args.lab_census:\n"
     "                    census_source = Path('/run/ios-linux-lab-1000/frostline-canon3/stack/tools/census.m')\n"
     "                    census_obj = run / 'census.o'\n"
     "                    command('lab-census-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',\n"
     "                            '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-Wextra',\n"
     "                            '-c', census_source, '-o', census_obj])\n"
     "                    observer_objects.append(census_obj)\n"
     "                    record['lab_census'] = {'source_sha256': sha(census_source), 'interval_seconds': 60,\n"
     "                        'mechanism': 'read-only task_threads() count and /proc/self/status Threads to stderr (frostline-census)'}\n"),
    ("    ap.add_argument('--trustd-daemon', ",
     "    ap.add_argument('--js-location', default='127.0.0.1:18081', help='canon4 H01: RCT_jsLocation (packager host).')\n"
     "    ap.add_argument('--initial-url', default='http://127.0.0.1:18081', help='canon4 H01: Expo dev-launcher --initialUrl.')\n"
     "    ap.add_argument('--trustd-daemon', "),
    ("            '-RCT_jsLocation', '127.0.0.1:18081',\n            '--initialUrl', 'http://127.0.0.1:18081',\n",
     "            '-RCT_jsLocation', args.js_location,\n            '--initialUrl', args.initial_url,\n"),
    ("        record['metro_route'] = {'host': '127.0.0.1', 'port': 18081,\n",
     "        record['metro_route'] = {'host': '127.0.0.1', 'port': 18081, 'js_location': args.js_location, 'initial_url': args.initial_url,\n"),
    ("APP_LIMITS = ['taskset', '-c', '4,5', 'prlimit', '--as=34359738368', '--', 'nice', '-n', '10']\n",
     "APP_LIMITS = ['taskset', '-c', '4,5', 'prlimit', '--as=34359738368', '--nofile=4096', '--', 'nice', '-n', '10']  # canon4: app-only nofile\n"),
]


def main():
    s = SOURCE.read_text()
    for a, b in SUBS:
        assert s.count(a) == 1, a
        s = s.replace(a, b, 1)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(s)
    rec = {'source': str(SOURCE), 'source_sha256': hashlib.sha256(SOURCE.read_bytes()).hexdigest(),
           'output': str(OUT), 'output_sha256': hashlib.sha256(OUT.read_bytes()).hexdigest(),
           'substitutions': [a.strip()[:80] for a, _ in SUBS]}
    (OUT.parent / 'run.py.gen.json').write_text(json.dumps(rec, indent=2) + '\n')
    print(json.dumps(rec))


if __name__ == '__main__':
    main()
