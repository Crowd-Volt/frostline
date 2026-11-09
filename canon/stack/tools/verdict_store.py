"""lab 4 L4-0050: the launch harness's view of the protected verdict store (provider ui-runtime-inputs/verdicts.py).

The CLI re-hashed every recipe pin (seal.py verify: runner, tools, 327 provider sources, RN Skia headers, setup
vendor binaries, shared infrastructure) and every byte of the app it stages on each `frostline up`; after a page-cache
drop that was most of the 6.8 s before run.sh. The same identity-keyed verdicts as the runner apply: a recorded full
hash is reused only while (dev, inode, size, mtime_ns, ctime_ns) is unchanged. FROSTLINE_VERDICTS=off, an
unprotected store or a missing verdict module mean full hashing.
"""
import importlib.util
import os
from pathlib import Path
import re

import sys  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import frostline_config as _FC   # noqa: E402  canon4.11: one resolver
_CFG = _FC.resolve(export=False)
ROOT = _CFG.state   # the launch output root (workspace.output_root())
# lab 3 0225: an installed kit carries the provider module in FROSTLINE_HOME (the main lab's route keeps it under the state
# root). The state-root path alone never exists on an installed box, so store() was None there and every `frostline up`
# re-hashed every byte of the app (MEASURED lab 3, Wikipedia 311 MB: stage_app 7.8 s of a 19.2 s cold up).
_HOME = os.environ.get('FROSTLINE_HOME')
MODULE = (Path(_HOME) / 'frostline/runtime/ui-runtime-inputs/verdicts.py') if _HOME and \
    (Path(_HOME) / 'frostline/runtime/ui-runtime-inputs/verdicts.py').is_file() else \
    ROOT / 'frostline-canon3/frostline/runtime/ui-runtime-inputs/verdicts.py'
_STORE = []


def guest_roots(root=ROOT):
    """every root a launch can grant its guest (source_guard --allow-output): runs, tmp, DNS-SD outputs, dn-* namespaces"""
    roots = [root / 'tmp', root / 'demoapp-launch', root / 'arm-dnssd']
    try:
        roots += [p for p in root.iterdir() if re.fullmatch(r'dn-[0-9a-f]{8}', p.name)]
    except OSError:
        pass
    return roots


def store():
    """the shared Store, or None (full hashing)"""
    if _STORE:
        return _STORE[0]
    s = None
    directory = _CFG.protected / 'verdicts'
    if os.environ.get('FROSTLINE_VERDICTS', 'on') != 'off' and MODULE.is_file() and directory.is_dir():
        spec = importlib.util.spec_from_file_location('frostline_verdicts', MODULE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        s = module.Store(directory, guest_roots())
        if not s.enabled:
            s = None
    _STORE.append(s)
    return s


def flush():
    if _STORE and _STORE[0] is not None:
        try:
            _STORE[0].flush()
        except OSError:
            pass
