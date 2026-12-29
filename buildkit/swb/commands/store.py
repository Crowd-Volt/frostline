"""flb store: the compiled files that flb keeps for all projects (swb/store.py), how much room they take, and how to be rid of them."""
import os

from listen import Fail, say


def run(options):
    import flb
    store, folder = flb.ours('store'), flb.cache() / 'compiled'
    if options.clear:
        store.clear(folder)
        say('the store is empty: %s' % folder)
        return
    try:
        size = store.wanted()
    except ValueError as error:
        raise Fail(str(error))
    more = '' if os.environ.get('FLB_STORE') else '; FLB_STORE=20G makes it larger'
    print('%s holds %s%s' % (folder, store.in_words(store.used(folder)), ' and may hold %s%s' % (store.in_words(size), more) if size else '. FLB_STORE is 0, so no build uses it'))


def add(commands):
    one = commands.add_parser('store', help='show how much room the kept C++ files take, or throw them away')
    one.add_argument('--clear', action='store_true', help='throw them away')
    one.set_defaults(call=run)
