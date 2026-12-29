"""An extension that draws nothing has a process of its own for each host, as on iOS (launcher.c, "extension per host"): the voice
daemon and an app that speaks at the same moment must not meet in one engine. Compiled here from the launcher's own source."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1] / 'launcher.c'
AROUND = r'''
#define _GNU_SOURCE
#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
struct daemon_spec { char tag[128]; int ext; char xpcname[256]; int ext_slot; long ext_host; unsigned long long ext_instance; };
static struct daemon_spec daemon_specs[16]; static long daemon_pids[16]; static int daemon_count; static long gone[8];
static int alive(int pid, int s) { (void)s; for (int i = 0; i < 8; i++) if (gone[i] == pid) return -1; return 0; }
#define kill alive
#define DAEMON_DEMAND_PLACEHOLDER 0x7f000000L
'''
PROGRAM = r'''
#define E "com.example.Engine"
/* what linux_display_job_spawn_extension does with the place it gets */
static int start_one(long host, unsigned long long instance, long pid) {
    int slot = ext_slot_for("vs_x_engine", host, instance), idx = -1; char tag[128];
    if (slot > 1) snprintf(tag, sizeof tag, "vs_x_engine-%d", slot); else snprintf(tag, sizeof tag, "vs_x_engine");
    for (int i = 0; i < daemon_count; i++) if (!strcmp(daemon_specs[i].tag, tag)) idx = i;
    if (idx >= 0 && daemon_pids[idx] > 0 && !kill((int)daemon_pids[idx], 0) && !ext_left(&daemon_specs[idx], slot, instance)) { ext_goes_on(&daemon_specs[idx], slot, host); return slot; }
    if (idx < 0) idx = daemon_count++;
    struct daemon_spec *sp = &daemon_specs[idx]; snprintf(sp->tag, sizeof sp->tag, "%s", tag); snprintf(sp->xpcname, sizeof sp->xpcname, "%s", E);
    sp->ext = 1; ext_take(sp, slot, host, instance); daemon_pids[idx] = pid; return slot;
}
static int start(long host, long pid) { return start_one(host, 0, pid); }
static void says(long asker, const char *n) { char b[129]; snprintf(b, sizeof b, "%s", n); linux_display_job_extension_name(asker, b, sizeof b); printf("%s\n", b); }
int main(void) {
    struct daemon_spec *other = &daemon_specs[daemon_count]; other->ext = 1; other->ext_slot = 2; other->ext_host = 77;   /* another extension: its tag only begins the same */
    snprintf(other->tag, sizeof other->tag, "vs_x_enginetwo-2"); snprintf(other->xpcname, sizeof other->xpcname, "com.example.EngineTwo"); daemon_pids[daemon_count++] = 78;
    printf("%d %d %d %d\n", start(100, 11), start(200, 12), start(100, 13), start(200, 14));
    says(100, E); says(200, E); says(12, E ".viewservice"); says(11, E ".viewservice"); says(200, E "Two"); says(200, "com.example.other"); says(300, E);
    gone[0] = 200; printf("%d host %ld\n", start(300, 15), daemon_specs[2].ext_host);            /* its host ended: it goes on for the next one */
    gone[1] = 11; printf("%d pid %ld\n", start(100, 16), daemon_pids[1]);                          /* the process ended: the same host gets its place again */
    printf("%d %d %d\n", start(400, 17), start(500, 18), start(600, 19));                          /* four at most, the fifth shares the first */
    printf("%d %d\n", ext_slot_named(E), ext_slot_named(E ".viewservice#3"));
    char full[24]; snprintf(full, sizeof full, "%s", E ".v"); linux_display_job_extension_name(300, full, 21); printf("%s\n", full);   /* no room: the name stays whole */
    printf("%d %d\n", linux_display_job_extension_slot(12), linux_display_job_extension_slot(999));
    /* a name asked for before its engine checked in waits for that engine, not for the first one */
    printf("%ld %ld %ld\n", linux_display_job_extension_for_name(E ".viewservice"), linux_display_job_extension_for_name(E ".viewservice#2"), linux_display_job_extension_for_name(E ".viewservice#9"));
    /* one host with two instances: a process each, the same one for the same instance, and no guess at a bare name */
    memset(daemon_specs, 0, sizeof daemon_specs); memset(daemon_pids, 0, sizeof daemon_pids); memset(gone, 0, sizeof gone); daemon_count = 0;
    printf("%d %d %d %d\n", start_one(700, 7, 31), start_one(700, 8, 32), start_one(700, 7, 33), start_one(700, 8, 34));
    says(700, E); says(32, E ".viewservice"); says(31, E);
    gone[0] = 700; printf("%d %d\n", start_one(701, 9, 35), start_one(702, 8, 36));   /* their host ended: another instance gets a new one, the same goes on */
    /* a daemon that ends and comes back with new numbers, six times: each instance has a process that was started for it */
    memset(daemon_specs, 0, sizeof daemon_specs); memset(daemon_pids, 0, sizeof daemon_pids); memset(gone, 0, sizeof gone); daemon_count = 0;
    for (int k = 0; k < 6; k++) { for (int j = 0; j < 2; j++) { unsigned long long instance = 50 + 2 * k + j; int s = start_one(800 + k, instance, 60 + 2 * k + j);
            printf("%d%s ", s, daemon_specs[s - 1].ext_instance == instance && daemon_pids[s - 1] == 60 + 2 * k + j ? "" : " of another"); } gone[k] = 800 + k; }
    printf("\n");
    memset(gone, 0, sizeof gone);   /* and while the hosts of all four live, the fifth shares the first as it always did */
    printf("%d %d\n", start_one(900, 99, 90), ext_left(&daemon_specs[0], 1, 99));
    /* two extensions of one host, the name of one beginning with the other's */
    memset(daemon_specs, 0, sizeof daemon_specs); daemon_count = 2;
    for (int i = 0; i < 2; i++) { struct daemon_spec *sp = &daemon_specs[i]; sp->ext = 1; sp->ext_host = 100; sp->ext_slot = 1 + i; daemon_pids[i] = 11 + i;
        snprintf(sp->xpcname, sizeof sp->xpcname, i ? "x.preview.nonui" : "x.preview"); }
    says(100, "x.preview.nonui"); says(100, "x.preview.nonui.viewservice"); says(100, "x.preview"); says(100, "x.preview.other");
    daemon_specs[0].ext_slot = 2; daemon_specs[1].ext_slot = 1; says(100, "x.preview.nonui"); says(100, "x.preview");
    return 0;
}
'''


class ExtensionPerHostTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    def test_each_host_has_its_own(self):
        source = SOURCE.read_text()
        code = source.split('/* extension per host (begin)', 1)[1].split('/* extension per host (end) */', 1)[0]
        tagged = 'static int ext_of_tag(const struct daemon_spec *sp, const char *tag) {'
        code = '*/' + tagged + source.split(tagged, 1)[1].split('\n}\n', 1)[0] + '\n}\n/*' + code
        waits = 'long linux_display_job_extension_for_name(const char *name) {'
        code += waits + source.split(waits, 1)[1].split('\n}\n', 1)[0] + '\n}\n'
        with tempfile.TemporaryDirectory() as d:
            src, exe = Path(d) / 't.c', Path(d) / 't'
            src.write_text(AROUND + '/*' + code + PROGRAM)
            subprocess.run(['cc', '-Wall', '-Wextra', '-Werror', str(src), '-o', str(exe)], check=True)
            out = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30, check=True).stdout.split('\n')
        engine = 'com.example.Engine'
        self.assertEqual(out[0], '1 2 1 2')
        self.assertEqual(out[1:8], [engine, engine + '#2', engine + '.viewservice#2', engine + '.viewservice', engine + 'Two', 'com.example.other', engine])
        self.assertEqual(out[8:11], ['2 host 300', '1 pid 16', '3 4 1'])
        self.assertEqual(out[11:15], ['1 3', engine + '.v', '2 0', '16 12 0'])
        self.assertEqual(out[15:20], ['1 2 1 2', engine, engine + '.viewservice#2', engine, '3 2'])
        self.assertEqual(out[20:22], ['1 2 3 4 1 2 1 2 1 2 1 2 ', '1 0'])
        self.assertEqual(out[22:28], ['x.preview.nonui#2', 'x.preview.nonui.viewservice#2', 'x.preview', 'x.preview.other', 'x.preview.nonui', 'x.preview#2'])

    def test_a_start_writes_down_whose_process_it_is(self):
        """the place, the host and the instance of a new process (ext_take), and the end of one that was left (ext_left), in the launcher's own start"""
        start = SOURCE.read_text().split('long linux_display_job_spawn_extension(', 1)[1].split('\n}\n', 1)[0]
        self.assertEqual([start.count(x) for x in (' ext_take(sp,slot,host,instance);', 'if(runs&&ext_left(sp,slot,instance)){', 'kill((pid_t)cur,SIGKILL); runs=0;', 'ext_goes_on(sp,slot,host);')], [1] * 4)
        self.assertLess(start.index('ext_take('), start.index('daemon_spawn(idx)'))

    def test_the_registry_asks_which_one_is_meant_before_it_looks(self):
        display = (SOURCE.parent / 'display.c').read_text()
        asks = 'if(decoded&&linux_display_job_extension_name)linux_display_job_extension_name((long)sender.val[5],request.name,sizeof(request.name));'
        self.assertEqual(display.count(asks), 1)
        self.assertLess(display.index(asks), display.index('const char *name=decoded?request.name:"<unsupported-interface>";'))


if __name__ == '__main__':
    unittest.main()
