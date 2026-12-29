"""Which extensions of ExtensionKit DisplayHost starts by itself (runningboard_stub.m, rb_ext_launch): those that never draw, and the
photo picker; and when it hands out the endpoints of the extension's own service unasked (iOS 27)."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1] / 'runningboard_stub.m'
DRAW_NOTHING = ('com.apple.fileprovider-nonui', 'com.apple.AudioUnit-Speech', 'com.apple.quicklook.thumbnail', 'com.apple.quicklook.thumbnail.secure')
PICKER = 'com.apple.mobileslideshow.photo-picker'
STAY_AS_THEY_ARE = ('com.apple.quicklook.preview', 'com.apple.AudioUnit-UI', 'com.apple.AudioUnit',
                    'com.apple.quicklook.thumbnail.secure.more', 'com.apple.share-services', '-nonui', '')


class ExtensionPointsTest(unittest.TestCase):
    def rule(self):
        return SOURCE.read_text().split('/* point rule (begin)', 1)[1].split('*/', 1)[1].split('/* point rule (end) */', 1)[0]

    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    def test_a_host_on_ios_27_gets_the_endpoints_that_it_does_not_name(self):
        """iOS 26's hosts name what they want and get that alone; a launch by PlugInKit names the program and wants none."""
        asked = [(27, 0, 0), (28, 0, 0), (26, 0, 0), (27, 1, 0), (27, 0, 1), (18, 0, 0)]   # iOS, a program, how many names
        with tempfile.TemporaryDirectory() as d:
            src, exe = Path(d) / 't.c', Path(d) / 't'
            calls = ''.join('putchar(48 + rb_ext_wants_own_endpoints(%d, %d, %d)); ' % a for a in asked)
            src.write_text('#include <stdio.h>\n#include <string.h>\n' + self.rule() + 'int main(void) { (void)rb_ext_point_starts; %s return 0; }\n' % calls)
            subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', str(src), '-o', str(exe)], check=True)
            self.assertEqual(subprocess.run([str(exe)], capture_output=True, text=True, timeout=30, check=True).stdout, '110000')
        launch = SOURCE.read_text().split('static BOOL rb_ext_launch(', 1)[1].split('\n}\n', 1)[0]
        self.assertRegex(launch, r'if \(rb_ext_wants_own_endpoints\(.*majorVersion, exe != nil, .*\(ids\.count \+ map\.count\)\)\)\n'
                                 r'\s+for \(NSString \*n in @\[svc, \[svc stringByAppendingString:@"\.xpc-session"\]\]\) \{ endpoints\[n\] = n; \[names addObject:n\]; \}')
        self.assertLess(launch.index('endpoints[n] = n;'), launch.index('if (own.length)'))   # a further one of the kind has names of its own

    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    def test_engines_start_and_the_rest_keeps_its_answer(self):
        rule = self.rule()
        with tempfile.TemporaryDirectory() as d:
            src, exe = Path(d) / 't.c', Path(d) / 't'
            src.write_text('#include <stdio.h>\n#include <string.h>\n' + rule
                           + 'int main(int n, char **a) { (void)rb_ext_wants_own_endpoints; for (int i = 1; i < n; i++) putchar(\'0\' + rb_ext_point_draws_nothing(a[i]) + rb_ext_point_starts(a[i])); return 0; }\n')
            subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', str(src), '-o', str(exe)], check=True)
            out = subprocess.run([str(exe), *DRAW_NOTHING, PICKER, *STAY_AS_THEY_ARE], capture_output=True, text=True, timeout=30, check=True).stdout
        self.assertEqual(out, '2' * len(DRAW_NOTHING) + '1' + '0' * len(STAY_AS_THEY_ARE))

    def test_an_extension_on_ios_27_is_told_what_it_is(self):
        """Its host's messages mean nothing to one that is not told. What is said comes from ExtensionFoundation, and the lookup inside
        that would wait for the very queue it is asked on."""
        stub = SOURCE.read_text()
        told = stub.split('static NSData *rb_ext_arguments(', 1)[1].split('\n}\n', 1)[0]
        self.assertIn('majorVersion < 27 || host <= 0) return nil;', told)
        self.assertLess(told.index('if (!dispatch_get_specific(&rb_queue)) return was('), told.index('rb_handle_for(((pid_t'))
        self.assertLess(told.index('handleForIdentifier:error:'), told.index('objc_msgSend)(mine, sel_registerName("launchdJobDescriptorFor:error:"), ident,'))
        # the identity to ask is nil until ExtensionFoundation is there, so the request is read a second time
        read = stub.split('static id rb_launch_request(', 1)[1].split('\n}\n', 1)[0]
        self.assertRegex(read, r'majorVersion < 27 \|\| .* return req;\n\s+return dlopen\("/System/Library/Frameworks/ExtensionFoundation.*\? rb_arg\(message, cls, 0\) \?: req : req;')
        self.assertIn('rb_ext_launch(peer, event, rb_launch_request(message), pid)', stub)
        self.assertIn('if (!*argc && ![a hasPrefix:@"-"]) continue;', told)   # the program is the launcher's to name
        launch = stub.split('static BOOL rb_ext_launch(', 1)[1].split('\n}\n', 1)[0]
        self.assertRegex(launch, r'NSData \*told = rb_ext_arguments\(ident, host, &argc\);')
        self.assertIn('told.bytes, told.length, argc,', launch)
        self.assertIn('? host : 0, rb_ext_instance(ident), &reused);', launch)   # and which of its host's it is
        self.assertIn('majorVersion >= 27 && rb_ext_own_identity(ident) &&', stub.split('static unsigned long long rb_ext_instance(', 1)[1].split('\n}\n', 1)[0])

    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    def test_the_arguments_stand_behind_the_job_s_own_and_go_with_the_next_start(self):
        launcher = SOURCE.with_name('launcher.c').read_text()
        store = launcher.split('/* job options (begin)', 1)[1].split('*/', 1)[1].split('/* job options (end) */', 1)[0]
        cut = '      char *opt_argv['
        build = cut + launcher.split(cut, 1)[1].split('      opt_argv[base_argc+opt_argc]=NULL;', 1)[0]
        with tempfile.TemporaryDirectory() as d:
            src, exe = Path(d) / 't.c', Path(d) / 't'
            src.write_text(r"""
#define _GNU_SOURCE
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define DAEMON_OPT_ARGS_MAX 4
#define DAEMON_OPT_BYTES 64
struct daemon_spec { char *dargv[12]; int ext; char *optargs; size_t optargs_len; int optargc; char *optenv; };
static pthread_mutex_t daemon_opt_lock = PTHREAD_MUTEX_INITIALIZER;
static int daemon_tag_is_top_app(const char *t) { return !strcmp(t, "app"); }
""" + store + r"""
static void start(struct daemon_spec *sp, const char *tag) {
""" + build + r"""
    for (int i = 0; i < base_argc + opt_argc; i++) printf("%s ", opt_argv[i]);
    puts("."); free(opt_copy);
}
int main(void) {
    struct daemon_spec e = {.dargv = {"mldr", "/x"}, .ext = 1}, other = e; other.ext = 0;
    start(&e, "vs_x_e");
    printf("%d\n", daemon_store_options(&e, "-A\0b", 5, 2, NULL)); start(&e, "vs_x_e"); start(&e, "vs_x_e");
    printf("%d %d %d\n", daemon_store_options(&e, "-A\0bc", 5, 2, NULL), daemon_store_options(&e, "a", 2, 5, NULL), daemon_store_options(&e, NULL, 0, 1, NULL)); start(&e, "vs_x_e");
    printf("%d\n", daemon_store_options(&e, NULL, 0, 0, NULL)); start(&e, "vs_x_e");
    daemon_store_options(&other, "-A", 3, 1, NULL); start(&other, "daemon"); start(&other, "app");
    return 0;
}
""")
            subprocess.run(['cc', '-std=gnu11', '-Wall', '-Wextra', '-Werror', str(src), '-o', str(exe)], check=True)
            out = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30, check=True).stdout.split('\n')
        self.assertEqual(out[:-1], ['mldr /x .', '0', 'mldr /x -A b .', 'mldr /x -A b .', '-2 -2 -2', 'mldr /x -A b .', '0', 'mldr /x .', 'mldr /x .', 'mldr /x -A .'])
        spawn = launcher.split('long linux_display_job_spawn_extension(', 1)[1].split('\n}\n', 1)[0]
        self.assertLess(spawn.index('daemon_store_options(sp,args,args_len,argc,NULL)'), spawn.index('daemon_spawn(idx)'))


if __name__ == '__main__':
    unittest.main()
