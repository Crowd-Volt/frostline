"""frostline_skill.py: `frostline skill`, the agent cheat sheet shipped with the kit (docs/agent/SKILL.md).

  frostline skill                    print where SKILL.md and AGENTS.md are
  frostline skill --install          copy SKILL.md to ~/.claude/skills/frostline/SKILL.md (Claude Code's skill folder)
  frostline skill --install --dir D  copy it to D/SKILL.md instead

It reads only the kit's docs and writes only the destination you name. From another account the client runs it as you
(frostline_client.py), so --install writes into your home, not the service user's.
"""
import argparse
import json
import os
import shutil
import sys
from pathlib import Path


def kit_root():
    """The kit (or repo canon/) root: stack/tools/../.. ; FROSTLINE_HOME when this file is not inside a kit."""
    here = Path(__file__).resolve().parents[2]
    if (here / 'docs/agent/SKILL.md').is_file():
        return here
    return Path(os.environ.get('FROSTLINE_HOME') or '/opt/frostline')


def skill_paths(root=None):
    root = Path(root) if root else kit_root()
    return {'skill': root / 'docs/agent/SKILL.md', 'agents': root / 'docs/agent/AGENTS.md'}


def default_dest():
    return Path.home() / '.claude/skills/frostline'


def run(argv, root=None, json_out=True):
    ap = argparse.ArgumentParser(prog='frostline skill', description='the agent cheat sheet shipped with this kit')
    action = ap.add_mutually_exclusive_group()
    action.add_argument('--print', action='store_true', help='write the shipped skill to stdout')
    action.add_argument('--install', action='store_true', help='copy SKILL.md into a skills folder (default ~/.claude/skills/frostline)')
    ap.add_argument('--dir', help='with --install: the folder to copy SKILL.md into')
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    p = skill_paths(root)
    out = {'ok': True, 'cmd': 'skill', 'skill': str(p['skill']), 'agents': str(p['agents'])}
    if not p['skill'].is_file():
        out.update(ok=False, error='not-found', message='no SKILL.md at %s' % p['skill'],
                   next='set FROSTLINE_HOME to the unpacked kit')
        return _emit(out, json_out, 7)
    if a.dir and not a.install:
        out.update(ok=False, error='usage', message='--dir goes with --install', next='frostline skill --install --dir %s' % a.dir)
        return _emit(out, json_out, 2)
    if a.print:
        sys.stdout.buffer.write(p['skill'].read_bytes())
        return 0
    if a.install:
        dest = Path(a.dir).expanduser() if a.dir else default_dest()
        try:
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p['skill'], dest / 'SKILL.md')
        except OSError as e:
            out.update(ok=False, error='permission', message='could not write %s: %s' % (dest / 'SKILL.md', e.strerror or e),
                       next='frostline skill --install --dir A_WRITABLE_DIR')
            return _emit(out, json_out, 1)
        out['installed'] = str(dest / 'SKILL.md')
    else:
        out['next'] = 'frostline skill --install   (Claude Code: ~/.claude/skills/frostline/SKILL.md)'
    return _emit(out, json_out, 0)


def _emit(out, json_out, code):
    if json_out:
        print(json.dumps(out))
    elif out['ok']:
        print(('Installed %s' % out['installed']) if out.get('installed') else 'Skill:  %s\nAgents: %s' % (out['skill'], out['agents']))
        if out.get('next'):
            print('  Next:  %s' % out['next'])
    else:
        sys.stderr.write('x %s\n  Next:  %s\n' % (out['message'], out['next']))
    return code


if __name__ == '__main__':
    args = [x for x in sys.argv[1:] if x != '--json']
    sys.exit(run(args, json_out=not sys.stdout.isatty() or '--json' in sys.argv))
