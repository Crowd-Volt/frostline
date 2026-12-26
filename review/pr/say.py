#!/usr/bin/env python3
"""What did this pull request do to the app? From the evidence of a run to the comment and the page.

  say.py seal  EVIDENCE                               write the list of sums, print the evidence's number
  say.py page  EVIDENCE --pull PULL.json --out OUT    check every sum, write OUT/page and OUT/verdict.json
  say.py comment EVIDENCE --pull PULL.json --out OUT --page-url URL [--see-url URL] [--pictures-url URL]
                                                      write OUT/comment.md, and OUT/pairs/SUM.png when pictures have an address
  say.py none  --out OUT --head COMMIT --why TEXT     there is no answer for this commit: OUT/comment.md says so, in place of an older answer

EVIDENCE holds from.json (which commits and apps) and flows/NAME/ (one answer each, `frostline review … --out`). PULL.json is
{"title", "body", "url", "number"} as GitHub's API gives them. Give --number NUMBER to insist on one evidence.

This runs where the token is, on files that a stranger's app may have had a hand in: it runs none of them, refuses what does not fit
its sum or its format, and shows every word as text. Exit 0 when it wrote what was asked, whatever that says; 2 when it refused.
Stdlib only.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import answer  # noqa: E402
import asked  # noqa: E402
import comment  # noqa: E402
import page  # noqa: E402
import png  # noqa: E402
import tell  # noqa: E402

ADDRESS = re.compile(r'https://[^\s()<>"\'\\]+')


def address(value: str) -> str:
    if value and not ADDRESS.fullmatch(value):
        raise argparse.ArgumentTypeError('not an https address without spaces or brackets')
    return value


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('what', choices=('seal', 'page', 'comment', 'none'))
    ap.add_argument('evidence', type=Path, nargs='?')
    ap.add_argument('--pull', type=Path)
    ap.add_argument('--out', type=Path)
    ap.add_argument('--number', help='the evidence must be this one')
    ap.add_argument('--page-url', type=address, default='')
    ap.add_argument('--see-url', type=address, default='', help='an address that shows the page itself, so that #DIFFERENCE opens one of them')
    ap.add_argument('--pictures-url', type=address, default='', help='the address that OUT/pairs will have')
    ap.add_argument('--signer', default='', help='the workflow and the branch whose signature the evidence has: o/r/.github/workflows/x.yml@refs/heads/main')
    ap.add_argument('--head', default='', help='the commit that the evidence has to be for')
    ap.add_argument('--why', default='')
    a = ap.parse_args(argv)
    if a.what == 'none':
        if not a.out:
            ap.error('none needs --out')
        a.out.mkdir(parents=True, exist_ok=True)
        (a.out / 'comment.md').write_text(comment.none(a.head, a.why, a.page_url))
        (a.out / 'verdict.json').write_text(json.dumps({'format': 'frostline.review-verdict/1', 'verdict': 'none', 'sentence': answer.text(a.why)}) + '\n')
        return 0
    if not a.evidence:
        ap.error('%s needs the folder of evidence' % a.what)
    try:
        if a.what == 'seal':
            print(answer.seal(a.evidence))
            return 0
        if not a.pull or not a.out:
            ap.error('%s needs --pull and --out' % a.what)
        number, came, answers = answer.evidence(a.evidence, a.number)
        if a.head and came.get('head_revision') != a.head:
            raise answer.Wrong('the evidence is for the commit %s and not for %s' % (answer.text(came.get('head_revision'), 40) or '?', a.head))
        came['signer'] = a.signer   # only this job knows: the evidence cannot say that it was signed
        pull = answer.read_json(a.pull)
        asked.sort(answers, str(pull.get('title') or ''), str(pull.get('body') or ''))
        r = tell.result(answers, came)
        a.out.mkdir(parents=True, exist_ok=True)
        if a.what == 'page':
            shutil.rmtree(a.out / 'page', ignore_errors=True)
            page.write(a.out / 'page', r, answers, came, number, pull)
            said = {'format': 'frostline.review-verdict/1', 'verdict': r.verdict, 'sentence': r.sentence, 'evidence': number, 'surprises': len(r.surprises),
                    'slower': len(r.slower), 'asked': len(r.asked), 'moved': len(r.moved), 'pages': {'same': len(r.same_pages), 'moved': len(r.moved_pages)},
                    'told': [{'group': t.d['group'], 'kind': t.d['kind'], 'what': t.head, 'says': t.rest, 'page': t.where + t.seen, 'flow': answers[t.flow]['name'], 'ref': t.ref}
                             for t in r.surprises + r.slower + r.asked], 'not_looked': r.not_looked, 'unsure': r.unsure}
            (a.out / 'verdict.json').write_text(json.dumps(said, indent=1, ensure_ascii=False) + '\n')
            print(json.dumps({k: said[k] for k in ('verdict', 'sentence', 'evidence')}, ensure_ascii=False))
            return 0
        if not a.page_url:
            ap.error('comment needs --page-url')
        shutil.rmtree(a.out / 'pairs', ignore_errors=True)
        see = a.see_url.rstrip('#')
        text = comment.comment(r, answers, came, number, a.page_url, lambda ref: '%s#%s' % (see, ref) if see else a.page_url,
                               comment.keep_in(a.out / 'pairs', a.pictures_url))
        (a.out / 'comment.md').write_text(text)
        return 0
    except (answer.Wrong, png.Unreadable, OSError) as err:
        print('say.py: refused: %s' % err, file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
