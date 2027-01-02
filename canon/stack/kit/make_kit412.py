#!/usr/bin/env python3
"""Build the installed-mode Frostline kit from the tree it runs from and the build's one inputs file.

  make_kit412.py STAGE_DIR --inputs FILE --go-pins DIR [--include-ipsw] [--bootstrap]

FILE is the inputs file (kit_inputs.py, format frostline-kit-inputs-1); the tree is the checkout that holds this script
(stack/kit/make_kit412.py). The inputs' `record` names the recorded store (every kit but a --bootstrap one needs it). With
no `download` folder in the inputs the kit is the import-only kit (kit_variant.py): no Apple file hash, no download route.

The kit unpacks into FROSTLINE_HOME (install.sh: /opt/frostline) with stack/ at the top. It contains Frostline code and
Frostline-made metadata only: no Apple file. Everything Apple comes from the user's own `frostline setup` (the genuine
23F77 runtime layer) or, for `frostline test xctest`, from the user's Xcode (XCTest platform files); `frostline setup` derives
the input trees from them (derive/, frostline_derive.py) and checks every file against the pins here. The kit's derive/
layouts are the ones derive_inputs.py wrote into the inputs' `derived` folder from the builder's own runtime.
"""
import argparse
import ast, hashlib, importlib.util, io, json, os, re, shutil, stat, subprocess, sys, tarfile, tempfile
from pathlib import Path

import derive_inputs as DI
import kit_inputs

parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
parser.add_argument('stage', type=Path)
parser.add_argument('--inputs', type=Path, required=True, help="the build's inputs file (kit_inputs.py)")
parser.add_argument('--go-pins', type=Path, required=True, help="go-pins.sh's output: the digests of its two Go builds")
parser.add_argument('--bootstrap', action='store_true',
                    help='no recorded launches: the canary build installs this kit for the core its recording runs against')
parser.add_argument('--include-ipsw', action='store_true', help='bundle the pinned executable for offline legacy setup')
args = parser.parse_args()
try:
    INPUTS = kit_inputs.load(args.inputs)
except kit_inputs.InputsError as _e:
    raise SystemExit('make_kit: %s' % _e)
STAGE = args.stage
GO_PINS = args.go_pins.resolve()
C = Path(__file__).resolve().parents[2]   # the tree: stack/, darling/, docs/, go/, extensions/
S = C / 'stack'
DERIVED = Path(INPUTS['derived'])
CORE = Path(INPUTS['core'])
CACHE = Path(INPUTS['cache'])   # the pinned archives (TypeScript, DNS-SD, LZFSE), each checked by sha256 when used
WORK = Path(INPUTS['work'])
# the recorded store the recording wrote (build.sh --record-prebuilt: the account's $FROSTLINE_STATE/tmp/frostline-prebuilt-record)
RECORD = Path(INPUTS['record']) if 'record' in INPUTS else None
if RECORD is None and not args.bootstrap:
    raise SystemExit("make_kit: the inputs file names no 'record': every kit but a --bootstrap one needs the recorded store "
                     "(the account's record folder build.sh --record-prebuilt wrote)")
# the vendored launch infrastructure, by seal.py's own rule: the provider tree's runtime/ folder, or the lab's under the
# inputs' `infra`
_seal_spec = importlib.util.spec_from_file_location('kit_seal', S / 'seal.py')
assert _seal_spec is not None and _seal_spec.loader is not None
_seal = importlib.util.module_from_spec(_seal_spec)
_seal_spec.loader.exec_module(_seal)
V10, _lab_only, _ = _seal.infrastructure(INPUTS.get('infra'))
FROM_TREE = not _lab_only   # a kit from the tree's infrastructure, not a lab's own folder
# the provider checkout (its runtime/ ships as frostline/runtime) and the recipe, by seal.py's rule: this checkout, at its root,
# and the recipe a tree seal wrote into the work folder; or a lab tree's frostline/ checkout and its sealed stack/core.json
PROVIDER = _seal.provider(INPUTS.get('infra'))
RECIPE = _seal.tree_recipe(INPUTS) if FROM_TREE else S / 'core.json'
# canon4.11 (fresh-VM K3): every variant the CLI/MCP documents must have recorded entries (build.sh --record-prebuilt)
VARIANTS = [l.split('#')[0].strip() for l in (S / 'kit/variants.txt').read_text().splitlines() if l.split('#')[0].strip()]
VERSION = '4.12.0'   # the recipe format (frostline_update.py and install.sh read it); the release is RELEASE
# lab 4 L4-0189 (dogfood 4.34 #9): the release name users see (`frostline --version`, `update --list`, the installer banner):
# FROSTLINE_KIT_RELEASE, else canon/LABEL next to this stack (e.g. canon4.35)
_label = S.parent / 'LABEL'
RELEASE = os.environ.get('FROSTLINE_KIT_RELEASE') or (_label.read_text().strip() if _label.is_file() else '')


def prebuilt_coverage_missing(labels, variants):
    """C150: UI capability must not ship without its AX helper compile and link."""
    links = labels.get('default', set()) & {'display-link', 'observer-link'}
    assert links, 'no default link steps recorded'
    missing = {}
    for variant in variants:
        need = links | ({'ax-systemwide-compile', 'ax-systemwide-link'} if variant == 'xct.ui' else set())
        if variant.startswith('location.'):   # lab 4 t129: --location needs the simulated-location helper
            need = need | {'location-sim-compile', 'location-sim-link'}
        absent = need - labels.get(variant, set())
        if absent:
            missing[variant] = sorted(absent)
    return missing


def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 22), b''):
            h.update(b)
    return h.hexdigest()


BACKUP = __import__('re').compile(r'\.(pre-[\w.-]+|bak\w*|orig)$')   # canon4.34: the 4.33 kit shipped stack/xct/libFrostlineXCTConfig2.dylib.pre-c427r2


def put(rel, src=None, text=None, mode=0o644):
    if src is not None and BACKUP.search(Path(rel).name):   # canon4.34: a lab backup (.pre-*, .bak, .orig) never ships
        return None
    d = STAGE / rel
    d.parent.mkdir(parents=True, exist_ok=True)
    if text is not None:
        d.write_text(text)
    else:
        shutil.copyfile(src, d)
    os.chmod(d, mode)
    return d


def tpidrro_problems(art, darling):
    """D65's TPIDRRO kit row: the kernels in ART must name ART's libsystem_pthread, or mldr never prebinds it and no app
    reaches a first screen (lab 6 12-12). One rule for core_public.py, this recipe and labctl overlay: DARLING/tpidrro_rows.py"""
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location('tpidrro_rows', Path(darling) / 'tpidrro_rows.py')
    if spec is None or spec.loader is None:
        raise SystemExit('make_kit: cannot load %s/tpidrro_rows.py' % darling)
    rows = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rows)
    return rows.check_dir(art)


def darling_tools(inputs, here):
    """the folder holding the repository's canon/darling/tpidrro_rows.py: the inputs' `darling_tools` when given, else the
    repository layout (canon/stack/kit -> canon/darling). A lab tree's stack/ sits in frostline-canon3/, whose darling/ is
    the Darling source checkout, so the canary names its composed checkout's canon/darling."""
    from pathlib import Path
    d = Path(inputs['darling_tools']) if 'darling_tools' in inputs else Path(here).resolve().parents[2] / 'darling'
    if not (d / 'tpidrro_rows.py').is_file():
        raise SystemExit("make_kit: %s has no tpidrro_rows.py: name the repository's canon/darling as the inputs' 'darling_tools'" % d)
    return d


def apple_sourced(setup):
    """the files setup/tools.json records as downloaded from apple.com: {'files': names under SETUP, 'sha256': digests}.
    Apple's files never ship in a kit; `frostline setup` fetches each from Apple on the user's machine."""
    from urllib.parse import urlsplit
    tools = json.loads((setup / 'tools.json').read_text()) if (setup / 'tools.json').is_file() else {}
    out = {'files': set(), 'sha256': set()}
    for v in (tools.get('tools') or {}).values():
        host = (urlsplit(str(v.get('url', ''))).hostname or '') if isinstance(v, dict) else ''
        if host == 'apple.com' or host.endswith('.apple.com'):
            if v.get('file'):
                out['files'].add(str(v['file']))
            if v.get('sha256'):
                out['sha256'].add(str(v['sha256']))
    return out


# the setup folders of the download route: from the inputs' `download` folder, never from the tree's stack/setup
DOWNLOAD_SETUP = ('layouts', 'manifests')


def setup_kit_files(setup):
    """(name under SETUP, path) of every setup file the kit carries from the tree: no byte code, no vendor tree, nothing from
    apple.com, and none of the download route's folders (DOWNLOAD_SETUP)"""
    apple = apple_sourced(setup)['files']
    out = []
    for p in sorted(setup.rglob('*')):
        rel = p.relative_to(setup)
        if (p.is_file() and '__pycache__' not in rel.parts and 'vendor' not in rel.parts and str(rel) not in apple
                and rel.parts[0] not in DOWNLOAD_SETUP):
            out.append((str(rel), p))
    return out


def download_setup_files(download):
    """(name under stack/setup, path) of the download route's files in the inputs' `download` folder (layouts/, manifests/)"""
    out = []
    for top in DOWNLOAD_SETUP:
        if not (download / top).is_dir():
            raise SystemExit("make_kit: the inputs' 'download' folder %s has no %s/" % (download, top))
        out += [(str(p.relative_to(download)), p) for p in sorted((download / top).rglob('*'))
                if p.is_file() and '__pycache__' not in p.parts]
    return out


def apple_sourced_in_kit(files, apple):
    """the staged kit files (name -> sha256) that are a file recorded as Apple's, by digest or by setup name"""
    return sorted(n for n, h in files.items()
                  if h in apple['sha256'] or (n.startswith('stack/setup/') and n[len('stack/setup/'):] in apple['files']))


# the review tree's ops tools: the review-bundle server, the lab take-over, the state differ (and its committed binary), the
# page's replay server and its data, the flows, the tests and the renderer's own tools. Nothing in the browser view needs
# them, and they are never public: a kit that would carry one is not made
REVIEW_OPS = __import__('re').compile(
    r'(?:^|/)review/(?:(?:serve|takeover_lab)\.py$|statediff/|canvas/dev/|flows/|tests/|live/scene/tools/)')


def review_ops_in_kit(files):
    """the kit paths of FILES (KIT-FILES.json's list) that are one of the review tree's ops tools (REVIEW_OPS)"""
    return sorted(n for n in files if REVIEW_OPS.search(n))


def stage_setup_vendor(setup, include_ipsw=False):
    vendor = setup / 'vendor'
    ipsw = vendor / 'ipsw/ipsw'
    if include_ipsw and not ipsw.is_file():
        raise SystemExit('make_kit: --include-ipsw requires stack/setup/vendor/ipsw/ipsw')
    for p in sorted(vendor.rglob('*')):
        if p.is_file() and (p != ipsw or include_ipsw):
            put('stack/setup/' + str(p.relative_to(setup)), p, mode=0o755 if os.access(p, os.X_OK) else 0o644)


def portable_prebuilt_meta(meta):
    # Replay uses the recorded lookup key, input paths and output digests. argv, output paths
    # and stderr are descriptive. run.py already names the compiler lane <NATIVE_BUILD> in each of them.
    def scrub(text):
        text = re.sub(r"/home/[\w.-]+", "<BUILD_HOME>", text)
        return re.sub(r'/run/ios-linux-lab-\d+(?![\w-])', '<BUILD_RUN>', text)

    return {**meta, 'argv': [scrub(arg) for arg in meta['argv']],
            'outputs': [{**output, 'path': scrub(output['path'])} for output in meta['outputs']],
            'stderr': scrub(meta.get('stderr', ''))}


def release_fields(series, release):
    """what the kit says its release is (stack/KIT-RELEASE.json, inside the content digest, and the pin files core.json,
    KIT-FILES.json and KIT-VERSION.json). SERIES is the recipe's core series (seal.py series_claim), None for a lab core,
    whose release is RELEASE (FROSTLINE_KIT_RELEASE or canon/LABEL). A public core's kit is a release only on the seal's
    positive claim: release_series true, the seal's --release equal to series_release, and no mark; its label is that
    --release, never RELEASE, and it says it is a claim not verified against a published digest. Every other series (a
    contributor seal, a missing or empty mark, no claim) has `release` null and `not_a_release`, so `frostline version`
    shows it and promote (release_check.py) refuses it."""
    if series is None:
        return {'release': release or None}
    claimed = series.get('release')
    if ('not_a_release' not in series and series.get('release_series') is True and isinstance(claimed, str) and claimed
            and series.get('series_release') == claimed):
        return {'release': 'canon' + claimed, 'release_claim': 'release claim, not verified against a published digest'}
    return {'release': None, 'not_a_release': series.get('not_a_release') or 'not a release: the seal made no release claim'}


def build_fields(series, head, clean_at, status_now):
    """what the kit says about the tree it was built from, beside its release mark in stack/KIT-RELEASE.json: a release seal's
    kit (SERIES with a `release`) names the provider commit HEAD, and build_tree_clean is true only when build.sh --release
    found the checkout clean at that same commit (FROSTLINE_KIT_TREE_CLEAN, CLEAN_AT) AND this script found it clean again
    itself when it wrote the mark (STATUS_NOW, the output of `git status --porcelain --untracked-files=all`, '' when clean,
    None when git failed). The environment alone never makes a kit clean. release_cut.py refuses a kit that does not name
    the commit it releases, built clean. Every other kit says nothing here."""
    if not isinstance(series, dict) or not series.get('release'):
        return {}
    return {'build_commit': head, 'build_tree_clean': bool(head) and clean_at == head and status_now == ''}


def tree_status(provider):
    """`git status --porcelain --untracked-files=all` of PROVIDER now ('' when clean), None when git cannot tell"""
    p = subprocess.run(['git', '-C', str(provider), 'status', '--porcelain', '--untracked-files=all'], capture_output=True, text=True)
    return p.stdout if p.returncode == 0 else None


def kit_darling_tree(digest, series, darling_tree):
    """the kit recipe's darling_tree, from the sealed recipe's fields: its core entry's series DIGEST, the one the seal
    computed from the tree it sealed (both routes: core_public.py parity compares a public build of a release series with
    it), the report the seal checked against that digest (DARLING_TREE's core_check for a release, route_drift for a lab
    core, none for a contributor's), and for a public core the seal's series claim beside them (SERIES: release_series,
    series_at; not_a_release for a contributor's). A lab core's holds the digest and the drift report alone, which is how
    release_check.py tells it from a public core's. The caller names each field it reads (labctl's recipeReads)."""
    if not isinstance(digest, dict):
        raise SystemExit('make_kit: the recipe pins no core series digest (sealed before every core recorded one): seal it again')
    reports = {key: report for key in ('core_check', 'route_drift') if (report := (darling_tree or {}).get(key)) is not None}
    return dict(series or {}, series_digest=digest, **reports)


def portable_core_record(record):
    """The kit's copy of a core record or its build receipt: the build lab's folders become tokens in every string.

    Almost all of such a record is the build log. A launch reads `kind`, `passed`, `capabilities`, `diagnostic_receipt`,
    `inputs` and `build.artifacts`: `inputs` is compared with the kit's own arm-workqueue/inputs.json and so stays as it
    is, and launch.py sets each artifact's path (and the receipt's owner) on the installed machine."""
    def scrub(value):
        if isinstance(value, dict):
            return {scrub(k): scrub(v) for k, v in value.items()}
        if isinstance(value, list):
            return [scrub(v) for v in value]
        if not isinstance(value, str):
            return value
        value = re.sub(r'/(?:home|Users)/[\w.-]+/work/ios-linux-lab/native-build(?![\w-])', '<NATIVE_BUILD>', value)
        value = re.sub(r'/(?:home|Users)/[\w.-]+/work/ios-linux-lab(?![\w-])', '<LAB_WORK>', value)
        value = re.sub(r'/run/ios-linux-lab-\d+(?![\w-])', '<BUILD_RUN>', value)
        return re.sub(r'/(?:home|Users)/(?!runner\b)[\w.-]+', '<BUILD_HOME>', value)

    out = {scrub(k): v if k == 'inputs' else scrub(v) for k, v in record.items()}
    assert len(out) == len(record), 'two keys of the record became one'
    return out


def core_template(core, vendored_inputs):
    """The kit's core.template.json: the core record made portable (portable_core_record), refused unless its `inputs` are the
    launch inputs this kit vendors (VENDORED_INPUTS: arm-workqueue/inputs.json, parsed). A launch compares the two, and the
    template then carries the kit's own file and never another tree's copy: the .39 kit's was the lab's, with a lab record
    path under a home folder and the private app's name, where the seal's public core now records the export's. No other field
    may name a home folder."""
    if core.get('inputs') != vendored_inputs:
        raise SystemExit("make_kit: the core record's inputs are not the arm-workqueue/inputs.json this kit vendors: the core "
                         'was built from another tree (the seal core is built from the export the kit is sealed from)')
    out = portable_core_record(core)
    rest = json.dumps({k: v for k, v in out.items() if k != 'inputs'})
    home = re.search(r'/(?:home|Users)/(?!runner\b)[^"/]*', rest)
    if home:
        raise SystemExit('make_kit: the core template still names a home folder (%s)' % home.group(0))
    return out


def stage_overlay(rel, source, digest, copies):
    # All staged overlay payloads have mode 0644. Derived modes and mtimes come from the layout.
    if BACKUP.search(Path(rel).name):
        return
    if digest in copies:
        dest = STAGE / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.link(copies[digest], dest)
    else:
        copies[digest] = put(rel, source)


def check_runtime_pins(transfer_receipt, reader):
    """The runtime transfer receipt the kit ships against the two digests ui-frame-probe pins (READER, the run.py the kit
    vendors): selected_runtime checks them on every launch, so a kit whose receipt is not the pinned one is refused here.
    The launch reads the pins themselves, no lab run record (scrub gate 12-14)."""
    receipt = json.loads(Path(transfer_receipt).read_text())
    got = {'manifest_sha256': receipt['manifest']['sha256'], 'receipt_sha256': sha(transfer_receipt)}
    pins = {}
    for node in ast.parse(reader).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and node.targets[0].id in ('RECEIPT', 'MANIFEST') and isinstance(node.value, ast.Constant):
            pins[node.targets[0].id] = node.value.value
    want = {'manifest_sha256': pins.get('MANIFEST'), 'receipt_sha256': pins.get('RECEIPT')}
    if got != want:
        raise SystemExit("make_kit: the runtime transfer receipt the inputs' 'derived' folder holds is %s (manifest %s); "
                         'ui-frame-probe pins %s (manifest %s)' % (got['receipt_sha256'][:12], got['manifest_sha256'][:12],
                                                                   str(want['receipt_sha256'])[:12], str(want['manifest_sha256'])[:12]))


def import_only(stage, inventory, variant):
    """The staged kit made the import-only kit by VARIANT (kit_variant.py) with the runtime's canonical INVENTORY, then pinned
    again. Returns (what make_import_only did, the new content digest)."""
    spec = importlib.util.spec_from_file_location('kit_variant', variant)
    assert spec is not None and spec.loader is not None
    kv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(kv)
    before = json.loads((Path(stage) / 'stack/KIT-FILES.json').read_text())
    made = kv.make_import_only(Path(stage), Path(inventory))
    return made, kv.repin(Path(stage), before)


def harness_pin_problem(workqueue_inputs, lock):
    """None when the launch inputs the kit vendors (arm-workqueue/inputs.json, which the core's record carries too) pin the
    arm-hello lock the kit ships, else why not: a kit must not vendor one harness pin and ship another harness."""
    pin = json.loads(Path(workqueue_inputs).read_text()).get('baseline_hello_lock_sha256')
    if pin == sha(lock):
        return None
    return ('the vendored arm-workqueue/inputs.json pins the harness lock %s; the kit ships %s'
            % (str(pin)[:12], sha(lock)[:12]))


def derived_records(derived, want):
    """{folder: {file: sha256}} of what derive_inputs.py wrote into DERIVED (each folder's derive.json), after the checks
    that it was derived for this build: WANT holds the format, the runtime build and fingerprint the tree pins, the
    digests of the tree's derive spec and derive script, and the inputs' xct. A refusal names the inputs' 'derived' key."""
    def refuse(why):
        raise SystemExit("make_kit: the inputs' 'derived' folder %s %s: make it again with kit/derive_inputs.py derive"
                         % (derived, why))
    try:
        top = json.loads((Path(derived) / 'derive.json').read_text())
    except (OSError, ValueError) as error:
        refuse('has no readable derive.json (%s)' % error)
    for key in ('format', 'runtime_build', 'fingerprint', 'spec_sha256', 'script_sha256', 'xct'):
        if top.get(key) != want[key]:
            refuse('was made with %s %s; this build needs %s' % (key, top.get(key), want[key]))
    # derive.json names each file whose bytes differ from the release the spec was made from: a kit of other bytes is
    # another release, which a new spec (derive_inputs.py spec) makes
    if top.get('differs_from_release') != []:
        refuse('differs from the release in %s' % ', '.join(map(str, top.get('differs_from_release') or ['?'])))
    records = {}
    for folder in top.get('folders') or []:
        try:
            rec = json.loads((Path(derived) / folder / 'derive.json').read_text())
        except (OSError, ValueError) as error:
            refuse('has no readable %s/derive.json (%s)' % (folder, error))
        if rec.get('folder') != folder or rec.get('fingerprint') != want['fingerprint']:
            refuse('holds %s/derive.json of another folder or runtime' % folder)
        records[folder] = rec.get('files') or {}
    return records


def derived_file(derived, records, folder, rel):
    """DERIVED/FOLDER/REL, after a check of its bytes against FOLDER's derive.json."""
    path = Path(derived) / folder / rel
    want = (records.get(folder) or {}).get(rel)
    if want is None:
        raise SystemExit("make_kit: the inputs' 'derived' folder %s has no %s/%s" % (derived, folder, rel))
    if sha(path) != want:
        raise SystemExit("make_kit: the inputs' 'derived' folder %s: %s/%s differs from its derive.json" % (derived, folder, rel))
    return path


def derived_tree_files(layout, records, folder):
    """{name under files/: sha256} of one derived tree, after the check that its layout names exactly these Frostline files
    (the entries with src 'kit') with these digests."""
    files = {rel[len('files/'):]: h for rel, h in (records.get(folder) or {}).items() if rel.startswith('files/')}
    kit = {e['p']: e.get('h') for e in layout['entries'] if e.get('src') == 'kit'}
    if kit != files:
        odd = sorted(set(kit.items()) ^ set(files.items()))
        raise SystemExit("make_kit: the inputs' 'derived' folder: %s/layout.json and %s/files/ disagree (first: %s)"
                         % (folder, folder, odd[0][0]))
    return files


def put_runner_entrypoints():
    source_rel = 'frostline/runtime/app-runner/run.py'
    source_digest = sha(STAGE / source_rel)
    entries = {}
    for key, name in (('runner', 'run.py'), ('xct_runner', 'xct-run.py')):
        rel = 'stack/runner/' + name
        wrapper = put(rel, S / 'runner/entrypoint.py')
        entries[key] = {'path': '${HOME}/' + rel, 'sha256': sha(wrapper),
                        'implementation_sha256': source_digest}
    return entries


def infra_root_problem(recipe, v10):
    """None when the recipe sealed the infrastructure this build vendors (V10), else why not: a seal made with the inputs'
    `infra` and a build without it (or the reverse) would ship helpers the recipe never pinned."""
    want = str(v10 / 'app-runner/run.py')
    if want in ((recipe.get('shared_infrastructure') or {}).get('files') or {}):
        return None
    return ("the recipe pins no %s: seal and build with the same inputs file (no 'infra' for a tree build, the lab root for "
            'the lab)' % want)


def sub(text, pairs, what):
    for a, b in pairs:
        assert text.count(a) == 1, (what, a[:90], text.count(a))
        text = text.replace(a, b)
    return text


recipe_lab = json.loads(RECIPE.read_text())
SERIES = recipe_lab['core'].get('series')   # a public core's seal: release or contributor (seal.py series_claim)
if (recipe_lab['core'].get('route') == 'public') != (SERIES is not None):
    raise SystemExit('make_kit: the recipe\'s core route and series claim disagree: seal.py verify')
DARLING_TREE = kit_darling_tree(recipe_lab['core'].get('series_digest'), recipe_lab['core'].get('series'),
                                recipe_lab.get('darling_tree'))   # refused here, before any staging, when the recipe pins no digest
_problem = infra_root_problem(recipe_lab, V10)
if _problem:
    raise SystemExit('make_kit: ' + _problem)
# iOS-version-as-data: the runtime descriptors and their loader (the derived trees must be of the default runtime)
_rds = importlib.util.spec_from_file_location('kit_runtime_descriptor', S / 'runtimes/runtime_descriptor.py')
assert _rds is not None and _rds.loader is not None
_rd = importlib.util.module_from_spec(_rds)
_rds.loader.exec_module(_rd)
_descriptor = _rd.load_descriptor()
DERIVED_RECORDS = derived_records(DERIVED, {
    'format': DI.FORMAT, 'runtime_build': _descriptor['runtime']['build'],
    'fingerprint': _descriptor['pins']['base_layer']['inventory_sha256'], 'spec_sha256': sha(S / 'derive-spec/spec.json'),
    'script_sha256': sha(S / 'kit/derive_inputs.py'), 'xct': INPUTS['xct']})
# the XCTest helper in derived/xct links against the SDK ours.lock.json names; the inputs' SDK is that one
if INPUTS['xct'] == 'build' and DI.sdk_version(Path(INPUTS['sdk'])) != DI.sdk_link_version():
    raise SystemExit("make_kit: the inputs' 'sdk' %s is iPhoneSimulator %s; this tree's XCTest helper links against %s"
                     % (INPUTS['sdk'], DI.sdk_version(Path(INPUTS['sdk'])), DI.sdk_link_version()))
if STAGE.exists():
    shutil.rmtree(STAGE)
STAGE.mkdir(parents=True)

# 1. provider runtime tree (exported at HEAD) + head
def extract_runtime(provider, dest):
    """The provider's runtime/ at HEAD into DEST/runtime, by seal's one rule: a lab's evidence and the tests stay out."""
    arch = subprocess.run(['git', 'archive', '--format=tar', 'HEAD', 'runtime'], cwd=provider, capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(arch)) as tar:
        keep = [m for m in tar if not _seal.kit_evidence(m.name.removeprefix('runtime/') + ('/-' if m.isdir() else ''))]
        tar.extractall(dest, members=keep, filter='tar')


head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=PROVIDER, text=True).strip()
(STAGE / 'frostline').mkdir()
extract_runtime(PROVIDER, STAGE / 'frostline')
put('frostline/PROVIDER-HEAD', text=head + '\n')

# 2. stack: tools, runner entry points, setup inputs, xct helper, rnskia headers
TOOLS = ['frostline.py', 'frostline_core.py', 'frostline_parser.py', 'frostline_shutdown.py', 'frostline_run_policy.py', 'frostline_test.py', 'frostline_setup.py', 'frostline_fetch.py', 'frostline_unit.py',
         'sample.sh', 'monitor.py', 'trust_roots.py',
         'frostline_config.py', 'frostline_gc.py', 'frostline_newer.py', 'frostline_stats.py', 'frostline_look.py', 'frostline_tapjudge.py', 'frostline_wait.py', 'frostline_forward.py', 'frostline_forward_lease.py', 'frostline_fwdnames.py', 'frostline_conditions.py', 'frostline_dispatch_probe.py', 'frostline_runs.py', 'frostline_errors.py', 'frostline_guard.py', 'frostline_cliux.py', 'verdict_store.py', 'readahead.py', 'dnssd_reuse.py', 'frostline_mount.py', 'frostline_ui.py', 'frostline_stream.py', 'frostline_apfs.py', 'frostline_extract.py', 'frostline_human.py', 'frostline_hostcheck.py', 'frostline_client.py', 'frostline_client_main.py', 'frostline_pyc.py', 'frostline_ext.py', 'nsprune.py', 'kit_native_prebuilt.py', 'frostline_ocr.py', 'frostline_exec.py', 'appdata.py', 'frostline_appstage.py', 'frostline_cow.py', 'frostline_record.py', 'frostline_audio.py', 'frostline_framelogs.py', 'frostline_scrub.py', 'frostline_update.py', 'frostline_views.py', 'frostline_skill.py', 'frostline_project.py', 'frostline_open_url.py', 'frostline_session.py', 'frostline_surprise.py',
         'frostline_names.py', 'frostline_corecall.py', 'frostline_openat.py', 'frostline_sessions.py', 'frostline_overlay.py', 'frostline_motion.py', 'frostline_maestro.py', 'frostline_flow_device.py', 'frostline_flow_picture.py', 'frostline_flow_script.py', 'frostline_type_secret.py', 'frostline_type_ack.py', 'frostline_watch.py', 'frostline_posture.py', 'frostline_devices.py', 'frostline_labels.py', 'frostline_demand.py', 'frostline_frame.py',
         'frostline_nsguard.py', 'frostline_launch.py', 'frostline_nsd.py', 'frostline_nsproto.py', 'frostline_memshare.py', 'frostline_seccomp.py', 'frostline_arbiter.py', 'frostline_fwlease.py', 'frostline_buildlease.py', 'frostline_bgbuild.py', 'frostline_store.py', 'frostline_store_mode.py', 'frostline_tree.py', 'frostline_code_mode.py', 'frostline_artifacts.py', 'frostline_resident.py', 'frostline-resident', 'frostline_region_record.py', 'frostline_fingers.py', 'verbs.json', 'removed_verbs.json', 'core-dispatch.json', 'frostline-goru', 'fl.js', 'prelude.js', 'fl.d.ts', 'frostline_guard_uninstall.py', 'frostline_cgroup.py', 'frostline_ksm.py', 'frostline_warm_pool.py', 'frostline_markers.py', 'frostline_runtimes.py', 'frostline_map_store.py', 'frostline_ios_end.py']   # canon4.37.7.1: lab 3 v143 #792's F1 helper (sudoers entry in install.sh)   # canon4.37.7: lab 5 #766 frostline explore (the take left it out of the kit; found by the import check below)   # canon4.34: lab 4 #312 report, #314 update, the view GC   # canon4.29: lab 2 C109 frostline audio (#226 left it out of the kit)   # canon4.25 goal 1 (run.sh saves app data)   # canon4.22: lab 3 v48 frostline exec (#43)   # canon4.16 lab 4 L4-0109 (OCR engine fetched on first use)   # canon4.15 lab 3 v34 0223   # canon4.12 r18 lab 4 L4-0095   # canon4.12 devx DX-0001..0006   # canon4.11 lab 4 L4-0050/0051/0054   # canon4.11 H13: one resolver. stack/harness (lab app fixtures) is never shipped
COMMAND_TOOLS = [
    'frostline_commands/flows.py',
    'frostline_commands/conditions.py',
    'frostline_commands/defaults.py',
    'frostline_commands/__init__.py',
    'frostline_commands/host.py',
    'frostline_commands/input.py',
    'frostline_commands/interactive_specs.py',
    'frostline_commands/launch_date.py',
    'frostline_commands/launch_specs.py',
    'frostline_commands/lifecycle.py',
    'frostline_commands/observation.py',
    'frostline_commands/host_reads.py',
    'frostline_commands/capture.py',
    'frostline_commands/reference.py',
    'frostline_commands/registry.py',
    'frostline_commands/schema.py',
    'frostline_commands/specs.py',
    'frostline_commands/status.py',
    'frostline_commands/tap.py',
    'frostline_commands/up.py',
    'frostline_commands/app_only.py',
    'frostline_commands/up_effects.py',
    'frostline_commands/up_plan.py',
]
TOOLS.extend(COMMAND_TOOLS)


def go_pin(source, binary, target='linux-arm64'):
    """The digest file go-pins.sh wrote for SOURCE after its two builds agreed; BINARY, built here to be packed, must match."""
    pin = GO_PINS / source / f'{target}.sha256'
    if sha(binary) != pin.read_text().strip():
        raise RuntimeError(f'{source}: the {target} binary to pack differs from the one go-pins.sh built twice')
    return pin


def put_goru_worker():
    worker = S / 'tools/goru-worker'
    with tempfile.TemporaryDirectory(prefix='frostline-goru-kit-') as scratch:
        binary = Path(scratch) / 'frostline-goru'
        env = dict(os.environ, GOOS='linux', GOARCH='arm64', GOARM64='v8.0', GOTOOLCHAIN='go1.25.14', GOFLAGS='')
        notices = Path(scratch) / 'frostline-goru-NOTICES.txt'
        subprocess.run(['bash', str(worker / 'build.sh'), str(binary), str(notices)], env=env, check=True)
        pin = go_pin('stack/tools/goru-worker', binary)
        put('stack/tools/frostline-goru', binary, mode=0o755)
        put('stack/tools/frostline-goru-NOTICES.txt', notices)
        put('stack/tools/frostline-goru.sha256', pin)


def put_resident_worker():
    """go-device-worker: the per-device resident Go worker (stack/tools/frostline-resident), built with the pinned Go
    toolchain (GOTOOLCHAIN=go1.25.14, standard library only) and checked against this build's go-pins.sh digest."""
    import tempfile
    worker = S / 'tools/resident-worker'
    with tempfile.TemporaryDirectory(prefix='frostline-resident-kit-') as scratch:
        binary = Path(scratch) / 'frostline-resident'
        env = dict(os.environ, GOOS='linux', GOARCH='arm64', GOARM64='v8.0', GOTOOLCHAIN='go1.25.14', GOFLAGS='', CGO_ENABLED='0')
        subprocess.run(['bash', str(worker / 'build.sh'), str(binary)], env=env, check=True)
        pin = go_pin('stack/tools/resident-worker', binary)
        put('stack/tools/frostline-resident', binary, mode=0o755)
        put('stack/tools/frostline-resident.sha256', pin)


def put_core():
    """The user's core (libexec/frostline-core), built from canon/go with the pinned Go toolchain and checked against this
    build's go-pins.sh digest, and its systemd USER units (install.sh fills in the prefix and enables them for the account)."""
    source = S.parent / 'go/cmd/frostline-core'
    with tempfile.TemporaryDirectory(prefix='frostline-core-kit-') as scratch:
        binary = Path(scratch) / 'frostline-core'
        env = dict(os.environ, GOOS='linux', GOARCH='arm64', GOARM64='v8.0', GOTOOLCHAIN='go1.25.14', GOFLAGS='', CGO_ENABLED='0')
        subprocess.run(['bash', str(source / 'build.sh'), str(binary)], env=env, check=True)
        pin = go_pin('go/cmd/frostline-core', binary)
        put('libexec/frostline-core', binary, mode=0o755)
        put('libexec/frostline-core.sha256', pin)
    for unit in ('frostline-core.socket', 'frostline-core.service', 'frostline-serve.service', 'frostline-mcp-broker.socket', 'frostline-mcp-broker.service',
                 'frostline-forward-broker.socket', 'frostline-forward-broker.service'):   # tenancy P3: a member's own serve and its brokers
        put('install/systemd/' + unit, S / 'kit/systemd' / unit)


FRONT_TARGETS = ('darwin-amd64', 'darwin-arm64', 'linux-amd64', 'linux-arm64')


def put_front():
    source = S.parent / 'go/cmd/frostline'
    with tempfile.TemporaryDirectory(prefix='frostline-front-kit-') as scratch:
        subprocess.run(['bash', str(source / 'build.sh'), scratch], check=True)
        # the box runs linux-arm64; a member's laptop installs the one for its own system from the box (/v1/client)
        for target in FRONT_TARGETS:
            binary = Path(scratch) / f'frostline-{target}'
            pin = go_pin('go/cmd/frostline', binary, target)
            put(f'libexec/frostline-client/{binary.name}', binary, mode=0o755)
            put(f'libexec/frostline-client/{target}.sha256', pin)
    # the installer a box answers GET /i/CODE with (frostline serve reads it at start; a kit without it cannot start serve)
    put('libexec/frostline-client/install.sh', S / 'kit/client-install.sh', mode=0o755)


def put_typescript():
    """The pre-run type check's compiler (canon/go/codemode/typecheck): the pinned TypeScript package, unpacked by the
    repository's own go/tools/typescript.py (labctl overlays run the same), cached beside the other pinned archives."""
    sys.path.insert(0, str(S.parent / 'go/tools'))
    import typescript
    with tempfile.TemporaryDirectory(prefix='frostline-tsc-kit-') as scratch:
        built = Path(scratch) / 'frostline-tsc'
        typescript.unpack(typescript.fetch('linux-arm64', CACHE), built)
        for file in sorted(built.iterdir()):
            put('stack/tools/frostline-tsc/' + file.name, file, mode=0o755 if file.name == 'tsc' else 0o644)
        put('stack/tools/frostline-tsc.sha256', built.with_name('frostline-tsc.sha256'))


put_core()
put_front()
put_typescript()
for t in TOOLS:
    if t == 'frostline-goru':
        put_goru_worker()
    elif t == 'frostline-resident':
        put_resident_worker()
    else:
        put('stack/tools/' + t, S / 'tools' / t, mode=0o755 if t.endswith('.sh') or t == 'frostline_launch.py' else 0o644)   # the launcher is exec'd by path (the unit's ExecStart and the front); the service runs by python3 -IB, never by an account
put('libexec/frostline/frostline-matrix', S / 'tools/frostline_matrix.py', mode=0o755)
put('libexec/frostline/matrix.ext.json', S / 'tools/matrix.ext.json', mode=0o644)   # without it the front does not run the extension
put('libexec/frostline/frostline-limits', S / 'tools/frostline_limits.py', mode=0o755)
put('libexec/frostline/limits.ext.json', S / 'tools/limits.ext.json', mode=0o644)
put('libexec/frostline/frostline-usage', S / 'tools/frostline_usage.py', mode=0o755)
put('libexec/frostline/usage.ext.json', S / 'tools/usage.ext.json', mode=0o644)
put('libexec/frostline/rn/markers.json', S.parent / 'extensions/rn/markers.json')
put('libexec/frostline/rn/observer/js_console.m', S.parent / 'extensions/rn/observer/js_console.m')

for t in ('kit_verify.py', 'frostline_derive.py'):
    put('stack/tools/' + t, S / 'tools' / t)
# canon4.17: every canon tool the shipped tools or the runner load by file name must be in the kit (canon4.17 r5 shipped
# without trust_roots.py: `frostline device trust` failed with FileNotFoundError on installed kits, MEASURED)
import re as _re
_shipped = set(TOOLS) | {'kit_verify.py', 'frostline_derive.py'}
_missing = set()
# the installer's own scripts load tools too: 4.38.9-4.38.12 shipped without the tool that moves a 4.38 team box, which only install.sh runs
for _f in [S / 'tools' / t for t in sorted(_shipped) if t.endswith('.py')] + [STAGE / 'frostline/runtime/app-runner/run.py',
                                                                              S / 'kit/install.sh', S / 'kit/userns-setup.sh']:
    if _f.is_file():
        for _m in _re.finditer(r"with_name\('([\w.-]+\.py)'\)|tools/([\w.-]+\.py)", _f.read_text(errors='replace')):
            _n = _m.group(1) or _m.group(2)
            if (S / 'tools' / _n).is_file() and _n not in _shipped:
                _missing.add('%s (loaded by %s)' % (_n, _f.name))
# canon4.37.7: ... or import as a module (`import frostline_explore` inside a verb's function: #766's first final kit shipped
# the verb without its file; the name patterns above cannot see an import)
import ast as _ast
for _f in [S / 'tools' / t for t in sorted(_shipped) if t.endswith('.py')]:
    if _f.is_file():
        for _n in _ast.walk(_ast.parse(_f.read_text(errors='replace'))):
            _names = [a.name for a in _n.names] if isinstance(_n, _ast.Import) else (
                [_n.module] if isinstance(_n, _ast.ImportFrom) and _n.module and not _n.level else [])
            for _nm in _names:
                _t = _nm.split('.')[0] + '.py'
                if (S / 'tools' / _t).is_file() and _t not in _shipped:
                    _missing.add('%s (imported by %s)' % (_t, _f.name))
if _missing:
    raise SystemExit('make_kit: the kit misses canon tools that shipped code loads: ' + ', '.join(sorted(_missing)))
put('stack/runner/launch.py', S / 'runner/launch.py')
put('stack/runner/launch_main.py', S / 'runner/launch_main.py')
put('stack/runner/switches.json', S / 'runner/switches.json')
put('stack/runner/run.sh', S / 'runner/run.sh', mode=0o755)
runner_entries = put_runner_entrypoints()
# device-sizes step 1: the device profiles launch.py resolves `devicetype.<id>` to (run.py --device-profile)
for p in sorted((S / 'devices').glob('*.json')):
    put('stack/devices/' + p.name, p)
# the XCTest helper's source and pin from the tree; its dylib is the one derive_inputs.py built with the builder's SDK
# (derived/xct), and a kit with "xct": "omit" has none
_helper = json.loads((S / 'xct/helper.json').read_text())
for p in sorted((S / 'xct').rglob('*')):
    if p.is_file() and '__pycache__' not in p.parts and p.relative_to(S / 'xct') != Path(_helper['dylib']):
        put('stack/xct/' + str(p.relative_to(S / 'xct')), p, mode=0o755 if os.access(p, os.X_OK) else 0o644)
if INPUTS['xct'] == 'build':
    _dylib = derived_file(DERIVED, DERIVED_RECORDS, 'xct', _helper['dylib'])
    if sha(_dylib) != _helper['sha256']:
        raise SystemExit("make_kit: the inputs' 'derived' folder: xct/%s is not the dylib stack/xct/helper.json pins" % _helper['dylib'])
    put('stack/xct/' + _helper['dylib'], _dylib)
# iOS-version-as-data: the runtime descriptors and their loader, next to stack/tools as in the checkout (frostline_setup
# BUILDS, frostline_runtimes and runtime/ui-runtime-inputs/runtime_pins.py read them; a kit without them cannot set up)
DOWNLOAD = Path(INPUTS['download']) if 'download' in INPUTS else None
try:   # #1255 review R3/R4: the exact catalog (one complete default, unique builds and pins), complete manifests staged
    _cat = _rd.check_catalog(DOWNLOAD)
except _rd.DescriptorError as _e:
    raise SystemExit('make_kit: %s' % _e)
if _cat['unstaged_partial']:
    print('make_kit: partial runtimes without a staged manifest (setup reports them unavailable): %s'
          % ', '.join(_cat['unstaged_partial']), file=sys.stderr)
for _n in _cat['files']:
    put('stack/runtimes/' + _n, S / 'runtimes' / _n)
for _rel, _p in setup_kit_files(S / 'setup') + (download_setup_files(DOWNLOAD) if DOWNLOAD else []):
    put('stack/setup/' + _rel, _p)
stage_setup_vendor(S / 'setup', args.include_ipsw)
_rnskia = _seal.rnskia_tree(CACHE)   # made by kit/fetch_rnskia.py from its pinned npm archive, its digest checked
for p in sorted(_rnskia.rglob('*')):
    if p.is_file():
        put('stack/rnskia/' + str(p.relative_to(_rnskia)), p)
# the live canvas's CanvasKit: made by kit/fetch_canvaskit.py (our pinned Skia build), each file's sha256 checked again
# here; its notices (everything canvaskit.wasm links) beside it
import fetch_canvaskit as _fetch_canvaskit  # noqa: E402 (beside derive_inputs, on the kit folder's path)
_canvaskit = _fetch_canvaskit.canvaskit_dir(CACHE)
for _n in sorted(_fetch_canvaskit.FILES):
    put('stack/canvaskit/' + _n, _canvaskit / _n)
put('stack/canvaskit/NOTICES.txt', Path(__file__).resolve().parent / 'canvaskit-NOTICES.txt')
# the browser view (`frostline view`, canon/go/cli/view runs it): the canvas server and the page it serves, the page built from
# review/canvas/src (canon/ci/canvas_build_gate.py holds dist to a rebuild of it). The drawn renderer is in the page's build.
_review = C.parent / 'review'
for _n in ('live.py', 'appfiles.py'):
    put('stack/review/live/' + _n, _review / 'live' / _n)
for _p in sorted((_review / 'canvas/dist').rglob('*')):
    if _p.is_file():
        put('stack/review/canvas/dist/' + _p.relative_to(_review / 'canvas/dist').as_posix(), _p)
put('bin/frostline', text='#!/bin/sh\n# frostline CLI (installed kit). FROSTLINE_HOME defaults to this kit.\n'
    'HERE=$(cd "$(dirname "$0")/.." && pwd)\nexport FROSTLINE_HOME="${FROSTLINE_HOME:-$HERE}"\n'
    'export FROSTLINE_STATE="${FROSTLINE_STATE:-$HOME/.local/state/frostline}"\n'
    'export OS_ACTIVITY_MODE=disable\n'
    '# systemd --user (launch units) is reached through the account\'s lingering user manager\n'
    'export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"\n'
    '# The CLI is imported, never run as a script (a script is compiled from source on every call: 0.46-0.74 s of CPU per call\n'
    '# for frostline.py, MEASURED cv-ci r4). lab 3 v51 L3-0293: its bytecode is cached in the state, $FROSTLINE_STATE/cache/pycache,\n'
    '# when that folder is (or can be made) a writable real folder; -P: no cwd on sys.path, as for a script. cv-ci r4: otherwise\n'
    '# (no state cache, or a pycache this user cannot write: both compiled every call before) the caller\'s own checked-hash cache\n'
    '# in /var/tmp (frostline_pyc.py, as the installed client). FROSTLINE_NO_PYCACHE=1 = no cache (compiled in memory).\n'
    'PC="$FROSTLINE_STATE/cache/pycache"\n'
    'if [ -z "${FROSTLINE_NO_PYCACHE:-}" ] && [ ! -L "$PC" ] && { [ -d "$PC" ] || mkdir -m 0700 "$PC" 2>/dev/null; } && [ -w "$PC" ]; then\n'
    '  export PYTHONPYCACHEPREFIX="$PC"\n'
    '  exec python3 -P -c \'import sys; sys.argv[0] = sys.argv.pop(1); sys.path.insert(0, sys.argv[0].rpartition("/")[0]); import frostline; frostline.main()\' "$FROSTLINE_HOME/stack/tools/frostline.py" "$@"\n'
    'fi\n'
    'exec python3 -B -P -c \'import sys; sys.argv[0] = sys.argv.pop(1); sys.path.insert(0, sys.argv[0].rpartition("/")[0]); import frostline_pyc; frostline_pyc.use(sys.argv[0]); import frostline; frostline.main()\' "$FROSTLINE_HOME/stack/tools/frostline.py" "$@"\n', mode=0o755)
# canon4.34: the licences (stack/legal) and the GPL source offer for the Darling fork (`frostline version --licence` prints it).
# The offer names the source tarball of this core's build, so it comes from the core folder, written by the core's build from
# stack/legal/SOURCE-OFFER.json (its fixed text) and the tarball it made: the committed file names no build's tarball.
LEGAL = S / 'legal'
for dest, src in (('LICENSE', LEGAL / 'LICENSE'), ('THIRD-PARTY-NOTICES', LEGAL / 'THIRD-PARTY-NOTICES'),
                  ('stack/SOURCE-OFFER.json', CORE / 'SOURCE-OFFER.json')):
    if not src.is_file():
        raise SystemExit('make_kit: %s is missing (canon4.34: every kit carries its licences and source offer)' % src)
    put(dest, src)
# The docs the kit ships, by name, from their one copy in canon/docs (alpha_doc_check.py and release_preflight.py read these two
# lists from this file). A missing one stops the build: every kit ships all of them.
SHIPPED_DOCS = ('ALPHA-QUICKSTART.md', 'ALPHA-UPDATE.md', 'ALPHA-KNOWN-ISSUES.md', 'DEV-OVERLAY.md')
SHIPPED_AGENT_DOCS = ('SKILL.md', 'AGENTS.md')   # docs/agent/: `frostline mcp skill --print` prints SKILL.md
for _dest, _src in [('docs/' + n, C / 'docs' / n) for n in SHIPPED_DOCS] + [('docs/agent/' + n, C / 'docs/agent' / n) for n in SHIPPED_AGENT_DOCS]:
    if not _src.is_file():
        raise SystemExit('make_kit: canon/%s is missing (every kit ships it)' % _dest)
    put(_dest, _src)
if (S / 'kit/install.sh').is_file():
    put('install/install.sh', S / 'kit/install.sh', mode=0o755)
put('install/get.sh', C.parent / 'get.sh', mode=0o755)   # `frostline update` alone asks it for the newest release
put('install/userns-setup.sh', S / 'kit/userns-setup.sh', mode=0o755)   # tenancy P2: the host side of the launcher
for unit in ('frostline-nsd.socket', 'frostline-nsd-root.socket', 'frostline-nsd.service'):   # tenancy P2 r2: the namespace service (system units)
    put('install/systemd/' + unit, S / 'kit/systemd' / unit)

# canon4.35 (root, dogfood 4.34 #10): no shipped doc names the founder's app or a lab round (the 4.34 kit's ALPHA-PLAN,
# AGENT-INTERFACE and QUICKSTART did)
_leak = re.compile(r'demoapp|demoorb|\blab ?[1-4] (?:v|t|turn )\d+|\bfastloop/', re.I)
for _d in sorted(STAGE.glob('docs/**/*.md')):
    _m = _leak.search(_d.read_text(errors='replace'))
    if _m:
        raise SystemExit('make_kit: %s names %r (internal: no shipped doc may)' % (_d.relative_to(STAGE), _m.group(0)))
# canon4.37.1 (build stream via root, 11-16): every `--variant TOKEN` a shipped doc names must launch on an installed kit. A
# token with its own link steps needs its entries recorded (kit/variants.txt; `nohostedtree` was documented and refused);
# the tokens below were MEASURED on installed 4.37 to launch on the default entries. The installed bar launches each one.
# canon4.37.7: `nonetstate` (drops the configd_sim demand job and run.py's network-state step: a subset of the default
# entries). MEASURED on installed 4.37.7 build 1 aa2c50c41e10, main lab: `up settings --variant nonetstate` ready in 16.8 s,
# no network-state step in its run record (the default launch has the compile and the link step).
# canon4.37.17 (B9): main after 4.37.16 documents `--variant device+dhcache` and `ksm` / `noksm` (ALPHA-KNOWN-ISSUES, #1183) and
# `--variant indiummetal` (DEV-OVERLAY.md). They change run.py flags or the launch worker only, no compile or link step.
# MEASURED on installed 4.37.16 d67146c8151b, lab 4, 2026-11-23: `up settings --variant device+dhcache` ready 45.5 s,
# `--variant indiummetal` ready 12.5 s (indiummetal is also on by itself for every Metal app on the board). ksm / noksm only
# set or clear the KSM prctl mark (ksm_plan); measured on the installed 4.37.17 kit before its seal.
# canon4.38.1 (#1667): ALPHA-KNOWN-ISSUES documents `--variant pwpicker+pwsharingd`. They only drop the child-env entry
# that defers the picker extension / sharingd to first use (launch.py picker_prewarm_child_env, device_profile): no compile
# or link step. INFERRED from the code; the canary's install of the first 4.38.1 kit with them is the measurement.
# webgl: ALPHA-KNOWN-ISSUES documents `--variant webgl`. It adds run.py flags (--webgl, --msl-cache) to the WebKit bridge, the
# Indium layer and the MSL plugin the default entries already carry: no compile or link step. MEASURED on 4.38.21 with the
# branch overlaid, lab 4, 2026-12-04: `up APP --variant webgl` ready in 5.4-6.5 s (3 launches).
# noappsvc: ALPHA-KNOWN-ISSUES documents it. iOS's services on demand get no table (launch.py services_on_demand): fewer jobs, no
# compile or link step. Settings' own phone starts without them on the default entries already.
_DOC_VARIANTS_ON_DEFAULT = {'noindiummetal', 'nopwkbd', 'notccprompt', 'nonetstate', 'pwkbd', 'lean',
                            'device', 'dhcache', 'ksm', 'noksm', 'indiummetal', 'noframestep', 'pwpicker', 'pwsharingd',
                            'webgl', 'nowebgl', 'norelaunch', 'nopark', 'instantnav', 'noappsvc'}
for _d in sorted(STAGE.glob('docs/**/*.md')):
    for _tok in re.findall(r'--variant[ =]([a-z0-9.]+(?:\+[a-z0-9.]+)*)', _d.read_text()):
        for _t in _tok.split('+'):
            if _t not in VARIANTS and _t not in _DOC_VARIANTS_ON_DEFAULT:
                raise SystemExit('make_kit: %s names --variant %s, which this kit does not record (kit/variants.txt)'
                                 % (_d.relative_to(STAGE), _t))

# 3. core artifacts + templates (the inputs' core record; paths are bound per machine by launch.py)
core = json.loads((CORE / 'core.json').read_text())
# lab or public from the record's evidence (seal.py core_route), never from build.route alone, and the route the recipe sealed
_route, _problem = _seal.core_route(core, json.loads((CORE / 'fastloop-build-receipt.json').read_text()), CORE)
if _problem or (_route == 'public') != (SERIES is not None):
    raise SystemExit('make_kit: %s is not the route the recipe sealed: %s' % (CORE / 'core.json', _problem or _route))
for rel, art in core['build']['artifacts'].items():
    if '..' in Path(art['path']).parts:
        raise SystemExit('make_kit: core artifact %s is outside its folder: %s' % (rel, art['path']))
    _art = CORE / art['path']   # a public core (core_public.py record) names its artifacts relative to its folder
    assert sha(_art) == art['sha256']
    put('core/artifacts/' + Path(rel).name, _art, mode=0o755 if os.access(_art, os.X_OK) else 0o644)
_rows = tpidrro_problems(STAGE / 'core/artifacts', darling_tools(INPUTS, __file__))
if _rows:
    raise SystemExit('make_kit: ' + '; '.join(_rows))
put('core/core.template.json', text=json.dumps(core_template(core, json.loads((V10 / 'arm-workqueue/inputs.json').read_text())),
                                                indent=2, sort_keys=True) + '\n')
put('core/fastloop-build-receipt.template.json', text=json.dumps(
    portable_core_record(json.loads((CORE / 'fastloop-build-receipt.json').read_text())), indent=2, sort_keys=True) + '\n')

# 4. vendored launch infrastructure (Frostline code + metadata, unchanged unless noted)
V10_DIRS = ['arm-workqueue', 'arm-cpu-query', 'arm-dnssd', 'ui-frame-probe', 'ui-runtime-inputs', 'arm-inputs', 'arm-bootstrap']


def vendored_infra_files(v10, from_tree):
    """The helper files the kit vendors, relative to V10: whole helper directories (Frostline code, patches, JSON pins), run
    artefacts skipped. A kit built from the tree's infrastructure is a kit that can go public: of arm-inputs it vendors
    only the extract verifier, never acquire.py (the maintainers' one-time Mac export; root 12-11). The lab's own kits vendor
    the whole folder as before."""
    skip = ('.log', '.stdout', '.stderr', '.gz', '.png', '.pyc', '.rgba')
    only = {'arm-inputs': ('verify_extract.py',)} if from_tree else {}
    out = []
    for d in V10_DIRS:
        for p in sorted((v10 / d).rglob('*')):
            if (p.is_file() and not p.name.endswith(skip) and '__pycache__' not in p.parts and p.name != '.gitignore'
                    and not _seal.kit_evidence(str(p.relative_to(v10)))):
                if d not in only or str(p.relative_to(v10 / d)) in only[d]:
                    out.append(str(p.relative_to(v10)))
    return out


# The helper scripts a kit carries changed: {path: ((the text in the tree, the text in the kit), ...)}, each text there exactly once.
# Plain values and not code, because canon/ci/release_kit_files.py reads these three out of a release's commit, makes the scripts
# again and compares them with the kit's. The order: LAB_LINE, INFRA_EDITS, and TREE_EDITS in a kit from the tree alone.
# the frozen reader names the lab account's work tree, whoever runs this build
LAB_LINE = (r"(?m)^LAB = Path\('/home/[^/']+/work/ios-linux-lab'\)$", "LAB = Path('<LAB_WORK>')")
INFRA_EDITS = {
    # the private output root may be FROSTLINE_STATE (still owned and 0700)
    'arm-cpu-query/workspace.py': ((
        "def _private_roots():\n    name = 'ios-linux-lab-' + str(os.getuid())\n    return (",
        "def _private_roots():\n    name = 'ios-linux-lab-' + str(os.getuid())\n"
        "    if os.environ.get('FROSTLINE_STATE'):   # canon4.10 kit: an installed box's state root (owned, 0700)\n"
        "        return (Path(os.environ['FROSTLINE_STATE']),)\n    return ("),),
    # the harness from the kit; no git in the kit
    'ui-frame-probe/run.py': (
        ("LAB = Path('<LAB_WORK>')\n", "LAB = Path(os.environ['FROSTLINE_HOME']) / 'infra/ios-linux-lab'  # canon4.10 kit\n"),
        ("'source_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=HERE).decode().strip(),",
         "'source_commit': os.environ.get('FROSTLINE_PROVIDER_HEAD', 'kit'),")),
    'ui-runtime-inputs/inputs.py': ((
        "    commit = subprocess.check_output(['git', '-C', str(HERE), 'rev-parse', 'HEAD']).decode().strip()\n",
        "    commit = os.environ.get('FROSTLINE_PROVIDER_HEAD') or subprocess.check_output(['git', '-C', str(HERE), 'rev-parse', 'HEAD']).decode().strip()   # canon4.10 kit\n"),),
}
TREE_EDITS = {
    'ui-runtime-inputs/inputs.py': ((
        "             HERE.parent / 'arm-inputs/acquire.py', HERE.parent / 'arm-bootstrap/closure.py',\n",
        "             HERE.parent / 'arm-bootstrap/closure.py',   # tree kit: the verifier only, no acquire.py\n"),),
}


def tree_kit_inputs(text, from_tree):
    """ui-runtime-inputs/inputs.py as a kit vendors it. tool() hashes the arm-inputs helpers on every run (the runner's
    runtime-after verify); a kit built from the tree ships the verifier only, so its copy stops naming acquire.py."""
    if not from_tree:
        return text
    return sub(text, TREE_EDITS['ui-runtime-inputs/inputs.py'], 'inputs tree')


def tree_receipt_template(text, vendored):
    """the derived runtime receipt template as a kit vendors it. frostline_derive.runtime_receipt hashes each tool file it
    names from the kit's infra/runtime-verdict10. A kit built from the tree (VENDORED: the helper files it vendors; None
    for a lab kit, which vendors them all) ships no arm-inputs/acquire.py, so its template stops naming it, as its
    inputs.py does (tree_kit_inputs); any other name it does not vendor is refused here, not at every install's derive."""
    if vendored is None:
        return text
    r = json.loads(text)
    files = r['tool']['files_sha256']
    files.pop('runtime/arm-inputs/acquire.py', None)
    missing = sorted(n for n in files if n.split('/', 1)[1] not in vendored)
    if missing:
        raise SystemExit('make_kit: the runtime receipt template names %s, which a kit from the tree does not vendor: '
                         'frostline_derive would fail every install' % ', '.join(missing))
    return json.dumps(r, indent=1, sort_keys=True) + '\n'


V10_FILES = vendored_infra_files(V10, FROM_TREE)
for rel in V10_FILES:
    put('infra/runtime-verdict10/' + rel, V10 / rel)
(STAGE / 'infra/runtime-verdict10/app-runner').mkdir(parents=True, exist_ok=True)
put('infra/runtime-verdict10/app-runner/README', text='canon4.10 kit: the runner\'s HERE (launch infrastructure lives in its parent).\n')
for rel, _edits in INFRA_EDITS.items():
    _text = sub(re.sub(*LAB_LINE, (V10 / rel).read_text()), _edits, rel)
    put('infra/runtime-verdict10/' + rel, text=tree_kit_inputs(_text, FROM_TREE) if rel in TREE_EDITS else _text)
# the runner's harness, which it loads by this kit path (the frozen tool's name, which the runner and ui-frame-probe use),
# from the same root as the launch inputs that pin it: the provider tree's runtime/, or the lab's harness folder (`harness`)
HELLO = PROVIDER / 'runtime' if FROM_TREE else Path(INPUTS['harness'])
# every file of it is the one the recipe sealed (seal.py harness_record): a harness changed since the seal is refused
if recipe_lab['harness'] != {'path': str(HELLO), 'files': {rel: sha(HELLO / rel) for rel in _seal.HARNESS_FILES}}:
    raise SystemExit('make_kit: the harness in %s is not the one the recipe sealed (%s): seal and build with the same inputs '
                     'file, after the harness last changed' % (HELLO, recipe_lab['harness']['path']))
for rel in _seal.HARNESS_FILES:
    put('infra/ios-linux-lab/arm-hello/tool/015d75f57f53/runtime/' + rel, HELLO / rel)
# the core and the vendored launch inputs name the harness lock they were made with: it must be the one the harness comes with
_problem = harness_pin_problem(STAGE / 'infra/runtime-verdict10/arm-workqueue/inputs.json', HELLO / 'arm-hello/hello.lock.json')
if _problem:
    raise SystemExit('make_kit: ' + _problem)
# the runtime closure's receipt and manifest (metadata), as derive_inputs.py wrote them; the manifest ships uncompressed
# (an xz stream cannot be made again byte for byte from derived text)
for name in ('receipt.json', 'manifest.jsonl'):
    put('infra/runtime-transfer/' + name, derived_file(DERIVED, DERIVED_RECORDS, DI.TRANSFER, name))
check_runtime_pins(STAGE / 'infra/runtime-transfer/receipt.json', (STAGE / 'infra/runtime-verdict10/ui-frame-probe/run.py').read_text())

# 5. prebuilt tool steps (recorded on the lab with variant pbrec)
index = {}
labels = {}
if args.bootstrap:
    # Never shipped: it carries the core and the tools the recording runs against, and no recorded launch (those are what
    # the recording makes). It is named so in its release, which `frostline --version` and the installer show.
    assert RELEASE.endswith('-bootstrap'), 'a bootstrap kit needs a release ending in -bootstrap (FROSTLINE_KIT_RELEASE)'
    put('prebuilt/index.json', text='{}\n')
    put('prebuilt/VARIANTS.json', text='{}\n')
    print('prebuilt bootstrap: none recorded')
else:
    for d in sorted(RECORD.iterdir()):
        if not (d / 'meta.json').is_file():
            continue
        meta = json.loads((d / 'meta.json').read_text())
        for k, o in enumerate(meta['outputs']):
            assert sha(d / ('out%d' % k)) == o['sha256']
            put('prebuilt/%s/out%d' % (d.name, k), d / ('out%d' % k), mode=0o644)
        put('prebuilt/%s/meta.json' % d.name, text=json.dumps(portable_prebuilt_meta(meta), indent=1) + '\n')
        index.setdefault(meta['lookup'], []).append(d.name)
    put('prebuilt/index.json', text=json.dumps(index, indent=1, sort_keys=True) + '\n')
    # canon4.11 (fresh-VM K3): coverage. A launch of variant V replays every toolchain step; the ones whose argv depends on the
    # variant are the links and the DisplayHost/observer compiles. Each documented variant must carry the observer and DisplayHost
    # link steps (recorded under its label), else the build stops: a kit never ships a documented variant it cannot launch.
    for d in sorted(RECORD.iterdir()):
        if (d / 'meta.json').is_file():
            m = json.loads((d / 'meta.json').read_text())
            for l in m.get('labels', []):   # app arguments (arg.<hex>) never change a tool step
                # canon4.37.6: nor does the screen scale. Since 4.37.5 the CLI adds screenscale.1 to every launch that names no
                # scale, so a record made through it is labelled `screenscale.1`, `screenscale.1+swkbd`, ... (the same 99 entries
                # and lookups as the unlabelled record of 4.37.5 r2, MEASURED) and the coverage check found no `default`.
                l = '+'.join(t for t in l.split('+') if not t.startswith(('arg.', 'screenscale.'))) or 'default'
                labels.setdefault(l, set()).add(m['name'])
    need = {n for n in labels.get('default', set()) if n in ('display-link', 'observer-link')}   # canon4.15: the variant-dependent links
    assert need, "no default link steps recorded (the inputs' record %s)" % RECORD
    missing = prebuilt_coverage_missing(labels, VARIANTS)
    assert not missing, 'prebuilt store misses documented variants (record them: build.sh --record-prebuilt): %s' % missing
    put('prebuilt/VARIANTS.json', text=json.dumps({v: sorted(labels.get(v, set())) for v in sorted(labels)}, indent=1, sort_keys=True) + '\n')
    print('prebuilt variants', sorted(labels), 'link steps', sorted(need))
    print('prebuilt entries', sum(len(v) for v in index.values()))

# 6. derive layouts: each tree's layout.json and files/ exactly as derive_inputs.py wrote them into the inputs' `derived`
# folder (every file checked against its folder's derive.json), and the composed runtime's layout and receipt template
OVERLAY_COPIES = {}
KIT_TREES = ('font', 'coreglyphs', 'extra-fonts', 'icu', 'textinputui', 'additions', 'additions-glass', 'additions-car',
             'additions-xct')
for name in KIT_TREES:
    folder = DI.TREES[name]
    _layout_path = derived_file(DERIVED, DERIVED_RECORDS, folder, 'layout.json')
    _layout = json.loads(_layout_path.read_text())
    _files = derived_tree_files(_layout, DERIVED_RECORDS, folder)
    for rel in sorted(_files):
        stage_overlay('derive/%s/files/%s' % (name, rel), derived_file(DERIVED, DERIVED_RECORDS, folder, 'files/' + rel),
                      _files[rel], OVERLAY_COPIES)
    put('derive/%s/layout.json' % name, _layout_path)
    print('derive', name, len(_layout['entries']), 'entries;', len(_files), 'kit files')
put('derive/runtime/layout.json', derived_file(DERIVED, DERIVED_RECORDS, DI.COMBINED, 'layout.json'))
put('derive/runtime/receipt.template.json', text=tree_receipt_template(
    derived_file(DERIVED, DERIVED_RECORDS, DI.COMBINED, 'receipt.template.json').read_text(), V10_FILES if FROM_TREE else None))

# 7. install units, docs placeholder dir
put('install/systemd/frostline-gc.service', text='[Unit]\nDescription=Frostline: remove launch prefixes, and runs older than 7 days that no pin holds\n\n'
    '[Service]\nType=oneshot\nEnvironment=FROSTLINE_STATE=%S/frostline\n'
    # a folder that is not there yet (an account that never launched) is nothing to clean, not a failed unit; every step runs
    'ExecStart=/bin/sh -c \'S="$FROSTLINE_STATE"; [ -d "$S" ] || exit 0; rc=0; find "$S" -mindepth 1 -maxdepth 1 -name "dn-*" -mtime +1 -exec rm -rf {} + || rc=1; '
    # records go by gc's own pin rules (PINNED, KEEP, .pin, gc-pins.json): a find of its own removed pinned ones. 192 h is
    # the age `find -mtime +7` meant
    '/usr/bin/python3 -IB @PREFIX@/stack/tools/frostline_gc.py "$S" 192 || rc=1; '
    # what is no record (a test run's .lock file, a link, a hidden folder): gc never lists it, so it goes by its own age
    'for d in "$S/runs" "$S/launch/r"; do [ ! -d "$d" ] || find "$d" -mindepth 1 -maxdepth 1 "(" ! -type d -o -name ".*" ")" -mtime +7 -exec rm -rf {} + || rc=1; done; '
    # then the agent sessions that left, are over their grace and have no keeper (a keeper ends after a day and with the
    # box): last, so a core that answers nothing delays no cleanup, and a session that cannot end never fails the unit
    '/usr/local/bin/frostline _session-expire || true; exit $rc\'\n'
    # canon4.35: and interrupted shared-cache builds whose builder exited, plus views the GC rules let go (frostline _views-gc)
    'ExecStartPost=-/usr/local/bin/frostline _views-gc\n'
    # and whether a newer release is out: `frostline up` says so once a day, nothing updates by itself
    'ExecStartPost=-/usr/bin/python3 -IB @PREFIX@/stack/tools/frostline_newer.py @PREFIX@ %S/frostline\n')
put('install/systemd/frostline-gc.timer', text='[Unit]\nDescription=Frostline daily state cleanup\n\n[Timer]\nOnCalendar=daily\nPersistent=true\n\n'
    '[Install]\nWantedBy=timers.target\n')

# 7b. lab 3 v34 0223 (canon4.15): the host-native helpers (DNS-SD daemon template, LZFSE decoder) built once here, so a user's box
# runs no C compiler. Pinned archives cached in the inputs' cache (sha256-checked by the tool); --twice = same bytes.
_ar = CACHE
_fetch = ("import sys, json; sys.path.insert(0, sys.argv[1]); import kit_native_prebuilt as K, frostline_stream as FS; "
          "from pathlib import Path; a = Path(sys.argv[2]); u = json.loads(Path(sys.argv[3]).read_text())['upstream']; "
          "(a / 'mdns.tgz').exists() or K.fetch(u['archive_url'], u['archive_sha256'], u['archive_bytes'], a / 'mdns.tgz'); "
          "(a / 'lzfse.tgz').exists() or K.fetch(FS.LZFSE_SRC['url'], FS.LZFSE_SRC['sha256'], FS.LZFSE_SRC['bytes'], a / 'lzfse.tgz')")
subprocess.run([sys.executable, '-B', '-c', _fetch, str(STAGE / 'stack/tools'), str(_ar), str(STAGE / 'frostline/runtime/arm-dnssd/inputs.json')],
               check=True)
_nh = WORK / 'kit-native-home'   # canon4.15: one home per work folder, so recorded input paths are the same in every build
if _nh.exists():
    shutil.rmtree(_nh)
for _rel in ('frostline/runtime/arm-dnssd', 'stack/tools'):
    shutil.copytree(STAGE / _rel, _nh / _rel, ignore=shutil.ignore_patterns('__pycache__'))
(_nh / 'frostline/runtime/indium-metal/msl').mkdir(parents=True)   # the MSL compiler's pass plugin (flmsl_service.kit_plugin)
shutil.copy2(STAGE / 'frostline/runtime/indium-metal/msl/flmsl-plugin.cpp', _nh / 'frostline/runtime/indium-metal/msl/flmsl-plugin.cpp')
_kr = subprocess.run([sys.executable, '-B', str(_nh / 'stack/tools/kit_native_prebuilt.py'), '--home', str(_nh), '--twice',
                      '--dnssd-archive', str(_ar / 'mdns.tgz'), '--lzfse-archive', str(_ar / 'lzfse.tgz')], capture_output=True, text=True)
assert _kr.returncode == 0, 'kit_native_prebuilt failed: ' + (_kr.stderr or _kr.stdout)[-800:]
for _top in ('prebuilt-dnssd', 'prebuilt-native'):
    shutil.move(str(_nh / _top), str(STAGE / _top))
for _bj in (STAGE / 'prebuilt-dnssd').glob('*/build.json'):   # canon4.15: the build duration is not a kit input
    _bj.write_text(re.sub(r'\n  "seconds": [0-9.eE+-]+', '\n  "seconds": 0', _bj.read_text(), count=1))
    # nor is the build host's CPU list: build.py runs each step under `taskset -c <this machine's CPUs>` (limits cpus = host)
    # and records that argv, so a kit built on 8 CPUs differed from one built on 4 (release-driver replay of 4.37.8.4,
    # MEASURED 2026-11-20). The record names the rule instead. The mdnsd binary itself was byte-identical in those two kits.
    _rec = json.loads(_bj.read_text())
    _cpus = json.loads((STAGE / 'frostline/runtime/arm-dnssd/inputs.json').read_text())['limits']['cpus']
    for _row in _rec.get('steps', []):
        _a = _row.get('argv') or []
        if _cpus == 'host' and len(_a) > 2 and _a[0] == 'taskset' and _a[1] == '-c':
            _a[2] = 'host'
    _bj.write_text(json.dumps(_rec, indent=2) + '\n')
shutil.rmtree(_nh)
for _p in list(STAGE.rglob('__pycache__')):
    shutil.rmtree(_p)
print('kit native prebuilt', sorted(str(x.relative_to(STAGE)) for top in ('prebuilt-dnssd', 'prebuilt-native') for x in (STAGE / top).glob('*')))

# 7c. the modules that a device's start imports, compiled by the Python that will import them (kit_pyc.py says why and how it stays true)
subprocess.run(['/usr/bin/python3', '-B', '-I', str(S / 'kit/kit_pyc.py'), str(STAGE)], check=True)

# 8. kit recipe: placeholders for the per-machine parts
derived_pin = {}
for name in KIT_TREES:
    derived_pin[name] = json.loads((STAGE / 'derive' / name / 'layout.json').read_text())['receipt_sha256']
kit = {
    'kind': 'frostline-canon3-recipe', 'version': VERSION, **release_fields(SERIES, RELEASE),
    'lab': 'installed kit (built on the main lab)',
    'darling_tree': DARLING_TREE,
    'core': {'name': 'frostline-canon3', 'path': '${STATE}/core/core.json', 'sha256': None,
             'artifacts': {k: v['sha256'] for k, v in core['build']['artifacts'].items()}},
    **runner_entries,
    'rnskia_include': dict(recipe_lab['rnskia_include'], path='${HOME}/stack/rnskia/cpp/skia'),
    'runtime_base': {k: recipe_lab['runtime_base'][k] for k in ('label', 'runtime_version', 'runtime_build', 'entries', 'files',
                     'symlinks', 'directories', 'bytes', 'manifest_sha256', 'inventory_sha256')},
    'dns_sd_serve': {'path': '${HOME}/frostline/runtime/arm-dnssd/serve.py', 'sha256': sha(STAGE / 'frostline/runtime/arm-dnssd/serve.py')},
    'additions': {'path': '${STATE}/derived/additions', 'receipt_sha256': derived_pin['additions']},
    'additions_glass': {'path': '${STATE}/derived/additions-glass', 'receipt_sha256': derived_pin['additions-glass']},
    'additions_car': {'path': '${STATE}/derived/additions-car', 'receipt_sha256': derived_pin['additions-car']},
    'additions_xct': {'path': '${STATE}/derived/additions-xct', 'receipt_sha256': derived_pin['additions-xct']},
    'derived': derived_pin,
    'dns_upstream': json.loads((V10 / 'arm-dnssd/inputs.json').read_text())['upstream'],
    'provider_head': head, 'metro_bundle_sha256': recipe_lab.get('metro_bundle_sha256'),
}
# the release mark inside the content digest: editing a pin file alone never removes it (release_check.py reads both)
_build = build_fields(SERIES, head, os.environ.get('FROSTLINE_KIT_TREE_CLEAN'), tree_status(PROVIDER))
if _build and not _build['build_tree_clean']:
    raise SystemExit('make_kit: a release kit builds from a clean checkout at the commit build.sh found clean: %s is not '
                     '(git status --porcelain --untracked-files=all, HEAD %s)' % (PROVIDER, head[:12]))
put('stack/KIT-RELEASE.json', text=json.dumps(dict(release_fields(SERIES, RELEASE), **_build), sort_keys=True) + '\n')
files = {}
for p in sorted(STAGE.rglob('*')):
    if p.is_file():
        files[str(p.relative_to(STAGE))] = sha(p)
_apple = apple_sourced_in_kit(files, apple_sourced(S / 'setup'))
if _apple:
    raise SystemExit('make_kit: Apple files never ship in a kit (frostline setup fetches them): %s' % ', '.join(_apple))
_ops = review_ops_in_kit(files)
if _ops:
    raise SystemExit('make_kit: the review tree\'s ops tools never ship in a kit (the browser view needs none): %s' % ', '.join(_ops))
content = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
kit['kit'] = {'recipe_content_sha256': content, 'frostline_overlay_version': content, 'files': len(files)}
put('stack/core.json', text=json.dumps(kit, indent=1, sort_keys=True) + '\n')
put('stack/KIT-FILES.json', text=json.dumps({'version': VERSION, **release_fields(SERIES, RELEASE), 'content_sha256': content, 'files': files}, indent=0, sort_keys=True) + '\n')
# W1-front: the kit's identity in a few bytes (the front's `version` read the 218 KB file list for these three values). Written
# after the list, like core.json and KIT-FILES.json; the same values, so nothing new to verify.
put('stack/KIT-VERSION.json', text=json.dumps({'format': VERSION, **release_fields(SERIES, RELEASE), 'content_sha256': content}, sort_keys=True) + '\n')
# 8b. with no `download` folder the kit is the import-only kit: kit_variant.py's own transform of the kit just staged (no
# download route, no Apple file hash: the user brings the runtime with frostline setup --import-from), pinned again
if DOWNLOAD is None:
    _made, content = import_only(STAGE, derived_file(DERIVED, DERIVED_RECORDS, 'runtime-base', 'inventory.jsonl.xz'),
                                 S / 'kit/kit_variant.py')
    print('import-only kit:', _made['removed'], 'files removed,', _made['tokenised'], 'tokenised; content', content[:12])
# 9. hygiene: modes, no byte code but 7c's
subprocess.run(['/usr/bin/python3', '-B', '-I', str(S / 'kit/kit_pyc.py'), '--check', str(STAGE)], check=True)
for p in STAGE.rglob('*'):
    m = p.lstat().st_mode
    if stat.S_ISDIR(m):
        os.chmod(p, 0o755)
    elif stat.S_ISREG(m):
        os.chmod(p, 0o755 if m & 0o111 else 0o644)
print('kit staged', STAGE, len(json.loads((STAGE / 'stack/KIT-FILES.json').read_text())['files']), 'files, content', content[:12])
