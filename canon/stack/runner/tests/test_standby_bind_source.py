"""lab 3 v194: the standby generation's bind channel, pinned in source.
The channel key is reserved (no request or bind line sets it); the device host hands it to generation 1 only, on the standby line,
and closes its own copy after that clone; the generation binds before anything that names the app runs (child service name,
per-generation jobs, the app); stage one passes it on and closes its copy, as it does the generation channel."""
import re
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
        bind = main.index('standby_bind(argc,argv)')
        self.assertLess(bind, main.index('child_service_environment()'))
        self.assertLess(main.index('linux_display_device_register_child()'), bind)

    def test_channel_checked_like_the_generation_channel(self):
        self.assertIn('if(generation_channel(retain)||bind_channel(retain))return guest_policy_exit;', CHILD)
        fn = CHILD[CHILD.index('static int bind_channel(int retain)'):]
        fn = fn[:fn.index('\n}\n')]
        for check in ('type!=5', 'unsetenv("LINUX_DISPLAY_BIND_CHANNEL")', 'linux_call(25,fd,2,1,0,0)'):
            self.assertIn(check, fn)
        self.assertTrue(re.search(r'if\(pass_fd>=0 && linux_call\(25,pass_fd,2,0,0,0\)<0\)', CHILD))


if __name__ == '__main__':
    unittest.main()
