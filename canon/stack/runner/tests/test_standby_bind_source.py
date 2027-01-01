"""lab 3 v194: the standby generation's bind channel, pinned in source.
The channel key is reserved (no request or bind line sets it); the device host hands it to generation 1 only, on the standby line,
and closes its own copy after that clone; the generation binds before anything that names the app runs (child service name,
per-generation jobs, the app); stage one passes it on and closes its copy, as it does the generation channel."""
import os
import re
import shutil
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[4] / 'runtime/arm-display'
LAUNCHER = (SRC / 'launcher.c').read_text()
CHILD = (SRC / 'linux_child.c').read_text()


class BindSource(unittest.TestCase):
    def test_key_reserved(self):
        body = LAUNCHER[LAUNCHER.index('static int device_key_reserved'):]
        body = body[:body.index('\n}\n')]
        self.assertIn('LINUX_DISPLAY_BIND_CHANNEL', body)

    def test_generation_one_only_and_closed_after_clone(self):
        loop = LAUNCHER[LAUNCHER.index('static int device_host_loop'):LAUNCHER.index('static int standby_bind')]
        self.assertRegex(loop, r'if\(!strcmp\(l,"standby"\)\)\{ if\(gen==1&&')
        clone = loop.index('linux_display_clone_generation_fd(')
        self.assertIn('if(gen==1)linux_display_bind_channel_close();', loop[clone:clone + 200])

    def test_bind_before_anything_names_the_app(self):
        main = LAUNCHER[LAUNCHER.index('int main(int argc,char **argv)'):]
        bind = main.index('standby_bind(&argc,&argv)')
        self.assertLess(bind, main.index('child_service_environment()'))
        self.assertLess(main.index('linux_display_device_register_child()'), bind)

    def test_channel_checked_like_the_generation_channel(self):
        self.assertIn('if(generation_channel(retain)||bind_channel(retain))return guest_policy_exit;', CHILD)
        fn = CHILD[CHILD.index('static int bind_channel(int retain)'):]
        fn = fn[:fn.index('\n}\n')]
        for check in ('type!=5', 'unsetenv("LINUX_DISPLAY_BIND_CHANNEL")', 'linux_call(25,fd,2,1,0,0)'):
            self.assertIn(check, fn)
        self.assertTrue(re.search(r'if\(pass_fd>=0 && linux_call\(25,pass_fd,2,0,0,0\)<0\)', CHILD))


HARNESS = r"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "secret_env_file.h"
static int channel=3;
static int linux_display_bind_channel(void){return channel;}
static void linux_display_bind_channel_close(void){close(channel);channel=-1;}
static long linux_display_channel_send(int fd,const char *m,unsigned long n){return write(fd,m,n);}
static long linux_display_channel_recv(int fd,char *m,unsigned long n){return read(fd,m,n);}
%s
%s
int main(int argc,char **argv) {
 int rc=standby_bind(&argc,&argv);
 printf("%%d\n",rc);
 for(int i=0;i<argc;i++)printf("<%%s>\n",argv[i]);
 const char *early=getenv("LINUX_DISPLAY_JOB_PREWARM"); if(early)printf("early %%s\n",early);
 const char *file=getenv("FROSTLINE_SECRET_ENV_FILE"); if(file)printf("secrets %%s\n",file);
 return argv[argc]!=NULL;
}
"""


def bound(lines, argv=('mldr', '/none', '/sock', '/prefix', '-AppleLanguages', '(en)')):
    """(the generation's answer, standby_bind's result, its argv afterwards) for one bind message of LINES"""
    cc = shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')
    if not cc:
        raise unittest.SkipTest('no C compiler')

    def function(signature):
        start = LAUNCHER.index(signature)
        return LAUNCHER[start:LAUNCHER.index('\n}\n', start) + 3]
    source = HARNESS % (function('static int device_key_reserved'), function('enum { BIND_ARGS_MAX'))
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with tempfile.TemporaryDirectory() as d, ours:
        (Path(d) / 't.c').write_text(source.replace('__attribute__((weak_import))', '__attribute__((weak))'))
        subprocess.run([cc, '-O1', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-I', str(SRC), '-fsanitize=address,undefined', '-o', d + '/t', d + '/t.c'], check=True,
                       capture_output=True, text=True)
        with theirs:
            child = subprocess.Popen([d + '/t', *argv], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, pass_fds=(3,),
                                     preexec_fn=lambda: os.dup2(theirs.fileno(), 3), env={'ASAN_OPTIONS': 'detect_leaks=0'})
        ready = ours.recv(256)
        ours.send(('bind 1\n' + ''.join(line + '\n' for line in lines)).encode())
        answer = ours.recv(256)
        said = child.communicate(timeout=20)[0].splitlines()
    assert ready.startswith(b'R ') and child.returncode == 0, (ready, child.returncode)
    return answer.decode().strip(), int(said[0]), [x[1:-1] for x in said[1:]]


APP = ['argv\t2\t/a/App.app/App', 'env\tLINUX_DISPLAY_APP_BUNDLE_ID=x.app']


class BindRuns(unittest.TestCase):
    def test_an_app_without_arguments_keeps_those_the_phone_started_with(self):
        answer, rc, argv = bound(APP)
        self.assertEqual((answer, rc), ('B 2 0', 0))
        self.assertEqual(argv[1:], ['mldr', '/a/App.app/App', '/sock', '/prefix', '-AppleLanguages', '(en)'])

    def test_an_apps_arguments_take_the_place_of_the_phones(self):
        for given in (['-x'], ['-RCT_jsLocation', '127.1.2.3:8081', '', 'a b', '-AppleLanguages', '(en)'], [str(i) for i in range(56)]):
            answer, rc, argv = bound(APP + ['argv\t%d\t%s' % (5 + i, x) for i, x in enumerate(given)])
            self.assertEqual((answer, rc), ('B %d 0' % (2 + len(given)), 0))
            self.assertEqual(argv[1:], ['mldr', '/a/App.app/App', '/sock', '/prefix', *given])

    def test_the_services_that_start_with_the_app_come_with_it(self):
        answer, rc, said = bound(APP + ['env\tLINUX_DISPLAY_JOB_PREWARM=pasted@0,lsd@+0'])
        self.assertEqual((answer, rc, said[-1]), ('B 3 0', 0, 'arly pasted@0,lsd@+'))   # its first and last letter are cut, as an argument's
        self.assertEqual(bound(APP + ['unset\tLINUX_DISPLAY_JOB_PREWARM'])[:2], ('B 2 1', 24))

    def test_the_file_of_the_secrets_has_one_name(self):
        name = 'env\tFROSTLINE_SECRET_ENV_FILE='
        answer, rc, said = bound(APP + [name + '/frames/.fl-child-env'])
        self.assertEqual((answer, rc, said[-1]), ('B 3 0', 0, 'ecrets /frames/.fl-child-en'))
        for line in (name + '/frames/other', name, name + '/frames/.fl-child-env2', 'unset\tFROSTLINE_SECRET_ENV_FILE',
                     'env\tFROSTLINE_SECRET_ARGS_FILE=/frames/.fl-child-args', 'env\tFROSTLINE_CHILD_ENV_KEY=value'):
            self.assertEqual(bound(APP + [line])[:2], ('B 2 1', 24), line)

    def test_a_line_that_is_out_of_order_or_too_much_ends_the_bind(self):
        for lines in (['argv\t6\t-x'], ['argv\t5\t-x', 'argv\t5\t-y'], ['argv\t5\t-x', 'argv\t7\t-y'], ['argv\t3\t/other'], ['argv\t5'],
                      ['argv\tx5\t-x'], ['argv\t2\t/b/B.app/B'], ['argv\t%d\t-x' % i for i in range(5, 62)]):
            answer, rc, argv = bound(APP + lines)
            self.assertEqual((answer.split()[2], rc), ('1', 24), lines)
            self.assertEqual(argv[2], '/none')   # nothing of a refused bind is applied


if __name__ == '__main__':
    unittest.main()
