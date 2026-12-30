"""flb fetch PATH: fetch the Swift packages and the pods that a build of PATH needs, and stop. The build after it needs no network, unless a script of the project does."""
from pathlib import Path

import flb
from listen import Fail, say


def add(commands):
    one = flb.project_words(commands.add_parser('fetch', help='only fetch the packages and pods; the build after it needs no network'))
    one.set_defaults(call=run)


def run(options):
    if flb.kind_of(Path(options.path).resolve())[0] in ('package', 'swift', 'flutter'):
        raise Fail('fetch is for Xcode projects, also with pods, React Native or Expo; this one is built in one go')
    options.words = ['--only', 'packages']
    say('fetched in %.1f s what a build needs' % flb.build(options)[2])
