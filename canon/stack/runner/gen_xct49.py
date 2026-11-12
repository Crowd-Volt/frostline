#!/usr/bin/env python3
"""canon4.9 H11 (frostline test): generate the XCTest runner stack/runner/xct-run.py from the canon lab runner stack/runner/run.py.
Port of lab 3 verdict24 tools/gen_xct24.py (lab 3 0169/0174) onto canon (P74 generic app input is already in canon).
Substitutions only (each must match exactly once):
  1. XCT = None (module global);  2. --xct CONFIG.json;
  3. the app receipt of the test host / test root is the config's (kind frostline-xctest-host-input);
  4. app arguments = the .xctestrun CommandLineArguments (+ the bundle path for logic bundles);
  5. env: config 'env' -> the launched image, config 'child_env' -> FROSTLINE_CHILD_ENV_* (DisplayHost app child only, P82);
     logic bundles: the DisplayHost child is the xctest agent from the receipt-bound resource view, its env child-only;
  6. a run-dir 'xct-stop' file ends the bounded wait early (the driver writes it once the suite has finished);
  7. after the run: the private mDNSResponder (serve.py's own child, exact pid) gets SIGTERM so serve.py records its result
     now instead of at the launch bound.
  gen_xct49.py   (writes stack/runner/xct-run.py and xct-run.py.gen.json)"""
import hashlib, json, sys
from pathlib import Path
C = Path('/run/ios-linux-lab-1000/frostline-canon3')
SOURCE = C / 'stack/runner/run.py'
OUT = C / 'stack/runner/xct-run.py'
SUBS = [
 ("SRC = Path('/run/ios-linux-lab-1000/frostline-canon3/frostline/runtime')  # canon3 lab runner\n",
  "SRC = Path('/run/ios-linux-lab-1000/frostline-canon3/frostline/runtime')  # canon3 lab runner\n"
  "XCT = None  # canon4.9 frostline test: --xct config (lab 3 verdict24 gen_xct24.py)\n"),
 ("    ap.add_argument('--seconds', type=int, default=30)\n",
  "    ap.add_argument('--seconds', type=int, default=30)\n"
  "    ap.add_argument('--xct', type=Path, help='canon4.9 frostline test: XCTest run config (JSON)')\n"),
 ("        assert sha(receipt_path) == args.app_receipt_sha256\n",
  "        assert sha(receipt_path) == args.app_receipt_sha256\n"
  "        global XCT\n"
  "        if args.xct:\n"
  "            XCT = json.loads(args.xct.read_text())\n"
  "            assert XCT['app_receipt_sha256'] == args.app_receipt_sha256\n"
  "            record['xct'] = dict(XCT, config=str(args.xct), config_sha256=sha(args.xct))\n"),
 ("        assert receipt['kind'] in ('existing-real-demoapp-simulator-product-input', 'frostline-generic-simulator-app-input')\n",
  "        assert receipt['kind'] in ('existing-real-demoapp-simulator-product-input', 'frostline-generic-simulator-app-input') + "
  "(('frostline-xctest-host-input',) if XCT else ())\n"),
 ("        (Path(prefix) / 'frames').mkdir()\n",
  "        # L3-0356: only the hosted test bundle is private and writable. The host and user's products stay authenticated.\n"
  "        if XCT and XCT['mode'] == 'hosted':\n"
  "            test_source = app / 'PlugIns' / Path(XCT['child_env']['XCTestBundlePath']).name\n"
  "            assert test_source.is_dir() and not test_source.is_symlink()\n"
  "            test_parent = Path(prefix) / 'frostline-tests'\n"
  "            test_parent.mkdir()\n"
  "            test_copy = test_parent / test_source.name\n"
  "            subprocess.run(['cp', '-a', '--reflink=auto', str(test_source), str(test_copy)], check=True)\n"
  "            for entry in [test_copy, *test_copy.rglob('*')]:\n"
  "                if not entry.is_symlink():\n"
  "                    os.chmod(entry, entry.stat().st_mode | (0o700 if entry.is_dir() else 0o600))\n"
  "            record['xct_writable_bundle'] = {'source': str(test_source), 'path': str(test_copy), 'copy': 'reflink-auto', 'scope': 'hosted test bundle only'}\n"
  "        (Path(prefix) / 'frames').mkdir()\n"),
 ("        if args.no_metro_args:\n            app_arguments = []   # P75: no packager, no dev launcher; the app loads what it embeds\n",
  "        if args.no_metro_args:\n            app_arguments = []   # P75: no packager, no dev launcher; the app loads what it embeds\n"
  "        if XCT:\n"
  "            app_arguments = list(XCT['arguments'])\n"),
 ("        barrier()\n        map_host_process = start_map_host(",
  "        if XCT:\n"
  "            darwin_app = '/Volumes/SystemRoot' + str(app_copy)  # dyld_sim does not find vchroot-relative /Applications/... images (lab 3 l3-194)\n"
  "            subst = lambda v: v.replace('@APPDIR@', darwin_app.rsplit('/', 1)[0]).replace('@APP@', darwin_app).replace('@SIMROOT@', env['SIMULATOR_ROOT'])\n"
  "            app_arguments = [subst(a) for a in app_arguments]\n"
  "            env.update({k: subst(v) for k, v in XCT.get('env', {}).items()})\n"
  "            for k, v in XCT.get('child_env', {}).items():\n"
  "                # lab 3 v58 (L3-0322): merge the app child's inserts (the Indium Metal layer of --indium-metal is set above);\n"
  "                # replacing them dropped the layer from every hosted test run (MTLCreateSystemDefaultDevice nil)\n"
  "                old = env.get('FROSTLINE_CHILD_ENV_' + k) if k == 'DYLD_INSERT_LIBRARIES' else None\n"
  "                env['FROSTLINE_CHILD_ENV_' + k] = (old + ':' if old else '') + subst(v)\n"
  "            if XCT['mode'] == 'hosted':\n"
  "                env['FROSTLINE_CHILD_ENV_XCTestBundlePath'] = '/Volumes/SystemRoot' + str(test_copy)\n"
  "            record['xct_paths'] = {'darwin_app': darwin_app, 'simulator_root': env['SIMULATOR_ROOT']}\n"
  "            if XCT['mode'] == 'logic':\n"
  "                agent = Path(record['resource_view']['view_root']) / 'Developer/Library/Xcode/Agents/xctest'\n"
  "                assert agent.is_file(), agent\n"
  "                assert args.software_display, 'logic bundles run as the DisplayHost child (bootstrap registry, daemons)'\n"
  "                for k in XCT.get('env', {}):\n"
  "                    env.pop(k, None)\n"
  "                    old = env.get('FROSTLINE_CHILD_ENV_' + k) if k == 'DYLD_INSERT_LIBRARIES' else None   # lab 3 v58 (L3-0322)\n"
  "                    env['FROSTLINE_CHILD_ENV_' + k] = (old + ':' if old else '') + subst(XCT['env'][k])\n"
  "                exe = str(app_copy / receipt['executable'])\n"
  "                assert argv.count(exe) == 1, 'app executable not in argv'\n"
  "                argv[argv.index(exe)] = str(agent)\n"
  "            argv = [subst(a) if isinstance(a, str) else a for a in argv]\n"
  "            record['xct_launch'] = {'argv': argv, 'env': {k: v for k, v in env.items() if 'XCT' in k or k.startswith(('DYLD_', 'FROSTLINE_CHILD_ENV_', 'TZ'))}}\n"
  "        barrier()\n        map_host_process = start_map_host("),
 ("                while proc.poll() is None and time.monotonic() - start < args.seconds:\n",
  "                while proc.poll() is None and time.monotonic() - start < args.seconds and not (XCT and (run / 'xct-stop').exists()):\n"),
 ("        if dns_process is not None:\n            record['dns_sd']['exit'] = dns_process.wait(",
  "        if XCT and dns_process is not None and dns_process.poll() is None:\n"
  "            kids = open('/proc/%d/task/%d/children' % (dns_process.pid, dns_process.pid)).read().split()\n"
  "            for k in kids:\n"
  "                os.kill(int(k), signal.SIGTERM)\n"
  "            record['xct_dns_early_stop'] = {'serve_pid': dns_process.pid, 'sigterm_children': kids}\n"
  "        if dns_process is not None:\n            record['dns_sd']['exit'] = dns_process.wait("),
]
s = SOURCE.read_text()
for a, b in SUBS:
    assert s.count(a) == 1, a[:80]
    s = s.replace(a, b, 1)
OUT.write_text(s)
rec = {'source': str(SOURCE), 'source_sha256': hashlib.sha256(SOURCE.read_bytes()).hexdigest(), 'output': str(OUT),
       'output_sha256': hashlib.sha256(s.encode()).hexdigest(), 'substitutions': [a.strip()[:70] for a, _ in SUBS]}
(OUT.parent / 'xct-run.py.gen.json').write_text(json.dumps(rec, indent=2) + '\n')
print(json.dumps(rec))
