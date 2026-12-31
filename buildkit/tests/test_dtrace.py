"""swb/bin/dtrace: the header for a project's DTrace scripts."""
import shutil
import subprocess

import support
from support import Case, unittest

CC = shutil.which('clang') or shutil.which('cc')


class Header(Case):
    def header(self, script, code=0):
        source = self.file('Cache.d', script)
        done = self.run_tool(support.ROOT / 'swb/bin/dtrace', '-h', '-s', source, '-o', self.dir / 'Cache.h', code=code)
        return done.stderr if code else (self.dir / 'Cache.h').read_text()

    def test_each_probe_is_a_macro_that_does_nothing(self):
        text = self.header('''#pragma D option quiet
/* provider Old { probe gone(); }; */
provider Cache {
    probe entry__added(char *name, long size);     // probe not_this(int a);
    probe cleared();
    probe closed(void);
    probe asked(int (*how)(int, int), char *name) : (char *);
};
provider Other__One { probe hit(int a); };
''')
        self.assertEqual([line[8:] for line in text.splitlines() if ' do ' in line], ['%s do { } while (0)' % one for one in (
            'CACHE_ENTRY_ADDED(arg0, arg1)', 'CACHE_CLEARED()', 'CACHE_CLOSED()', 'CACHE_ASKED(arg0, arg1)', 'OTHER_ONE_HIT(arg0)')])
        self.assertEqual(text.count('_ENABLED() (0)'), 5)

    @unittest.skipUnless(CC, 'no compiler on this machine')
    def test_a_source_can_use_it(self):
        self.header('provider Cache { probe added(char *name, long size); };')
        source = self.file('a.c', '#include "Cache.h"\n#include "Cache.h"\nint main(void) { if (CACHE_ADDED_ENABLED()) CACHE_ADDED("a", 1); else return 0; return 1; }\n')
        done = subprocess.run([CC, '-Wall', '-Werror', '-o', str(self.dir / 'a'), str(source)], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stderr), (0, ''))
        self.assertEqual(subprocess.run([str(self.dir / 'a')]).returncode, 0)

    def test_a_script_without_a_provider(self):
        """In the words that the engine shows as an error"""
        self.assertRegex(self.header('BEGIN { exit(0); }', code=1), r'^dtrace: failed to compile script \S+/Cache\.d: line 1: it has no provider')


if __name__ == '__main__':
    unittest.main()
