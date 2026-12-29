"""Issue #3287: the names of WebKit's helpers are given back when the helper ends, against the production header, and only the UI
process a name carries or a descendant of it can take one, against the registry thread's code cut out of display.c.

The Mach port calls are a small model of a task's port names: a right dies with its holder, a name whose receive right is gone is a
dead name, and a freed name number is handed out again at once. So a slot or a port number used twice shows up as a wrong port."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent

PORTS = r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <signal.h>
#include <errno.h>
#define MACH_PORT_RIGHT_RECEIVE 1
#define MACH_MSG_TYPE_MAKE_SEND 20
#define MACH_PORT_TYPE_DEAD_NAME 0x100000u
#define MACH_PORT_TYPE_RECEIVE 0x20000u
typedef uint32_t mach_port_type_t;
enum { NOBODY, PROVIDER, HELPER };
static struct { int used, holder, send; } ports[4096];
static int refuse_ports, gone_pid, gone_from = 1 << 30;
static uint32_t mach_task_self(void) { return 1; }
static void drop(uint32_t p) { if (ports[p].holder != PROVIDER && !ports[p].send) ports[p].used = 0; }
static int mach_port_allocate(uint32_t t, int r, uint32_t *p) {
 (void)t; (void)r; if (refuse_ports) return 6 /* KERN_RESOURCE_SHORTAGE */;
 for (uint32_t i = 1; i < 4096; i++) if (!ports[i].used) { ports[i].used = 1; ports[i].holder = PROVIDER; ports[i].send = 0; *p = i; return 0; }
 return 6;
}
static int mach_port_insert_right(uint32_t t, uint32_t n, uint32_t p, int k) { (void)t; (void)p; (void)k; ports[n].send++; return 0; }
static int mach_port_mod_refs(uint32_t t, uint32_t n, int r, int d) {
 (void)t; (void)r; (void)d; if (!ports[n].used || ports[n].holder != PROVIDER) { printf("BAD receive drop of %u\n", n); return 17; }
 ports[n].holder = NOBODY; drop(n); return 0;
}
static int mach_port_deallocate(uint32_t t, uint32_t n) {
 (void)t; if (!ports[n].used || !ports[n].send) { printf("BAD send drop of %u\n", n); return 17; }
 ports[n].send--; drop(n); return 0;
}
static int mach_port_type(uint32_t t, uint32_t n, uint32_t *type) {
 (void)t; *type = 0; if (!ports[n].used) return 15; *type = ports[n].holder == NOBODY ? MACH_PORT_TYPE_DEAD_NAME : ports[n].holder == PROVIDER ? MACH_PORT_TYPE_RECEIVE : 0; return 0;
}
static int fake_kill(pid_t pid, int sig) { (void)sig; if (pid == gone_pid || pid >= gone_from) { errno = ESRCH; return -1; } return 0; }
#define kill fake_kill
#define BOOTSTRAP_PROC_STAT "%ld.stat"
static void starts(long pid, int when) { char p[32]; snprintf(p, sizeof(p), BOOTSTRAP_PROC_STAT, pid); FILE *f = fopen(p, "w"); fprintf(f, "%ld (a) b) S 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 %d 20 21\n", pid, when); fclose(f); }
#include "bootstrap_wire.h"
static int in_use(void) { int n = 0; for (int i = 0; i < 4096; i++) n += ports[i].used; return n; }
static void title(char *out, int ui, int n) { snprintf(out, 128, "org.frostline.webkit.WebContent.%d.%d", ui, n); }
static int reserve(int ui, int n) { char s[128]; title(s, ui, n); return bootstrap_webkit_reserve(s); }
static struct bootstrap_webkit_entry *entry(int ui, int n) { char s[128]; title(s, ui, n); return bootstrap_webkit_find(s); }
static uint32_t look_up(int ui, int n, int *error) {
 struct bootstrap_lookup r; memset(&r, 0, sizeof(r)); r.type = 7; title(r.name, ui, n);
 *error = bootstrap_lookup_error(804, &r); return bootstrap_lookup_port(&r);
}
static uint32_t check_in(int ui, int n, long pid) { struct bootstrap_webkit_entry *w = entry(ui, n); char s[128]; starts(pid, 1); title(s, ui, n); bootstrap_webkit_claim(s, pid); w->e.moved = 1; ports[w->e.recv_port].holder = HELPER; return w->e.recv_port; }
static void helper_dies(uint32_t port) { ports[port].holder = NOBODY; drop(port); }
'''

NAMES = r'''
int main(void) {
 int error, bad = 0;
 /* names of launchd jobs, as many as a Wikipedia session has; one job is dead and not replaced yet */
 for (int i = 0; i < 211; i++) { char s[64]; snprintf(s, sizeof(s), "com.apple.job%d", i); bad += bootstrap_reserve_name(s) != 0; }
 struct bootstrap_reserved_entry *job = bootstrap_reserved_find("com.apple.job7");
 job->owner = 77; job->moved = 1; uint32_t job_port = job->send_port; helper_dies(job_port);
 int before = in_use(); static struct bootstrap_reserved_entry jobs_then[BOOTSTRAP_RESERVED_MAX]; memcpy(jobs_then, bootstrap_reserved, sizeof(jobs_then));
 /* 40 pages the app keeps, while 3000 others open and close */
 uint32_t kept[40];
 for (int i = 0; i < 40; i++) { bad += reserve(500, i) != 0; kept[i] = check_in(500, i, 9000 + i); }
 int refused = 0, wrong = 0, most = 0;
 for (int i = 40; i < 3040; i++) {
  if (reserve(500, i)) { refused++; continue; }
  uint32_t p = look_up(500, i, &error); wrong += error || !p; wrong += check_in(500, i, 20000 + i) != p;
  for (int k = 0; k < 40; k++) wrong += look_up(500, k, &error) != kept[k] || error;
  if (bootstrap_webkit_live() > most) most = bootstrap_webkit_live();
  helper_dies(p);
 }
 printf("churn refused=%d wrong=%d live<=%d ports=+%d\n", refused, wrong, most, in_use() - before);
 /* the last helper's name: ended on the next check, then no port and 124, and no check-in by anyone */
 struct bootstrap_webkit_entry *last = entry(500, 3039);
 printf("helper before=%d", bootstrap_webkit_is_helper(9001));
 int dead = bootstrap_webkit_is_helper(23039); printf(" dead=%d ended=%d", dead, last->ended != 0);
 uint32_t p = look_up(500, 3039, &error); printf(" port=%u error=%d owner=%ld again=%d\n", p, error, last->e.owner, reserve(500, 3039));
 /* a helper that ended before its check-in: its UI process says so; one whose UI process is gone */
 int held = in_use(); bad += reserve(500, 4000) != 0; char s[128]; title(s, 500, 4000); bootstrap_webkit_abandoned(s); look_up(500, 4000, &error);
 title(s, 500, 1); bootstrap_webkit_abandoned(s);   /* a running helper's name is not given up this way */
 printf("unclaimed error=%d ports=+%d", error, in_use() - held);
 p = look_up(500, 1, &error); printf(" running=%d", p == kept[1] && !error);
 bad += reserve(600, 1) != 0; bad += reserve(500, 4001) != 0; gone_pid = 600; bad += reserve(500, 4002) != 0;
 printf(" ui-gone=%d ui-alive=%d\n", entry(600, 1)->ended != 0, entry(500, 4001)->ended == 0);
 /* 2000 helpers that died while their check-in was answered: the receive right never left the provider */
 int live = bootstrap_webkit_live(), held2 = in_use(), trusted = 0;
 for (int i = 10000; i < 12000; i++) { bad += reserve(500, i) != 0; struct bootstrap_webkit_entry *w = entry(500, i); if (!w) { bad++; continue; } w->e.owner = 40000 + i; w->e.moved = 1; title(s, 500, i); bootstrap_webkit_reply_lost(s); trusted += bootstrap_webkit_is_helper(40000 + i); }
 printf("reply-lost live=+%d ports=+%d trusted=%d\n", bootstrap_webkit_live() - live, in_use() - held2, trusted);
 /* a helper that sent its receive right to an XPC listener of this process: the right is that connection's, the entry stays */
 bad += reserve(500, 13999) != 0; uint32_t given = check_in(500, 13999, 13999); ports[given].holder = PROVIDER; bootstrap_webkit_check(entry(500, 13999), 1);
 printf("receive right given back: ended=%d kept=%d\n", entry(500, 13999)->ended != 0, ports[given].holder == PROVIDER); helper_dies(given); bootstrap_webkit_check(entry(500, 13999), 1);
 /* 2000 helpers that are gone though their port never becomes a dead name: ended when the bridge reports them, the pid not trusted */
 int kept_slot = 0; trusted = 0;
 for (int i = 14000; i < 16000; i++) {
  bad += reserve(500, i) != 0; struct bootstrap_webkit_entry *w = entry(500, i); if (!w) { bad++; continue; } check_in(500, i, 90000 + i); bad += !bootstrap_webkit_is_helper(90000 + i);
  gone_from = 90000 + i; trusted += bootstrap_webkit_is_helper(90000 + i); kept_slot += !w->ended; gone_from = 1 << 30;
 }
 printf("helper-gone kept=%d trusted=%d ports=+%d\n", kept_slot, trusted, in_use() - held2);
 /* a helper's pid given to another process: neither trusted nor kept once anything asks about the helper; a late report by name does not
  * end the entry of the helper that has the pid now */
 bad += reserve(500, 16000) != 0; check_in(500, 16000, 777); printf("pid reuse: helper=%d", bootstrap_webkit_is_helper(777));
 starts(777, 101); int other = bootstrap_webkit_is_helper(777); printf(" other=%d ended=%d", other, entry(500, 16000)->ended != 0);
 bad += reserve(500, 16001) != 0; check_in(500, 16001, 777); entry(500, 16001)->start = 101; bad += reserve(500, 16002) != 0; check_in(500, 16002, 777);
 printf(" new helper=%d", bootstrap_webkit_is_helper(777)); title(s, 500, 16001); bootstrap_webkit_abandoned(s); printf(" after the late report=%d\n", bootstrap_webkit_is_helper(777));
 /* a start time that could not be read, at the check-in or now: not trusted, and the slot stays */
 bad += reserve(500, 16003) != 0; uint32_t unread = check_in(500, 16003, 778); entry(500, 16003)->start = 0; printf("no start time: then helper=%d", bootstrap_webkit_is_helper(778));
 entry(500, 16003)->start = 1; int known = bootstrap_webkit_is_helper(778); remove("778.stat"); printf(" known=%d now=%d ended=%d\n", known, bootstrap_webkit_is_helper(778), entry(500, 16003)->ended != 0); helper_dies(unread);
 starts(700, 100); bad += reserve(700, 1) != 0; starts(700, 101); bootstrap_webkit_check(entry(700, 1), 1); printf("ui pid reuse ended=%d\n", entry(700, 1)->ended != 0);
 helper_dies(entry(500, 16002)->e.send_port);
 /* 2000 helpers whose end the bridge reports before the UI process's first lookup: 124, and no entry that stays */
 int late = 0; for (int i = 12000; i < 14000; i++) { title(s, 500, i); bootstrap_webkit_abandoned(s); bad += reserve(500, i) != 0; late += look_up(500, i, &error) == 0 && error == 124; }
 printf("late-lookup refused=%d live=+%d ports=+%d\n", late, bootstrap_webkit_live() - live, in_use() - held2);
 /* full: every slot a live helper. One that ends makes room for one. */
 int n = 5000; while (!(error = reserve(500, n))) { check_in(500, n, 30000 + n); n++; }
 printf("full rc=%s live=%d", bootstrap_reserve_reason(error), bootstrap_webkit_live());
 helper_dies(entry(500, 5000)->e.send_port); int room = reserve(500, n); printf(" room=%d again=%s\n", room, bootstrap_reserve_reason(reserve(500, n + 1)));
 /* a report that never came, and the pid is another process's by now: found when the table is full */
 starts(30000 + 5002, 100); bootstrap_webkit_claim("org.frostline.webkit.WebContent.500.5002", 30000 + 5002); starts(30000 + 5002, 101); printf("missed report room=%d\n", reserve(500, n + 1));
 helper_dies(entry(500, 5001)->e.send_port); refuse_ports = 1; error = reserve(500, n + 2);
 printf("no-port rc=%d %s\n", error, bootstrap_reserve_reason(error)); refuse_ports = 0;
 /* the UI process in a name: the last part but one, whatever the kind is */
 static const char *names[] = { "WebContent.500.1", "WebContent.CaptivePortal.501.12", "GPU.1.3", "WebContent.500", "WebContent.500.", "WebContent.x5.1", "WebContent..1", ".500.1", "500.1", "WebContent.99999999999.1", "" };
 printf("ui"); for (unsigned i = 0; i < sizeof(names) / sizeof(names[0]); i++) { snprintf(s, sizeof(s), "org.frostline.webkit.%s", names[i]); printf(" %ld", bootstrap_webkit_ui_pid(s)); }
 printf("\n");
 /* the jobs' names: all there, the dead job's still its own, and other threads' lookup never sees a helper */
 int jobs = 0; for (int i = 0; i < 211; i++) { snprintf(s, sizeof(s), "com.apple.job%d", i); jobs += bootstrap_reserved_find(s) != NULL; }
 printf("jobs untouched=%d ", !memcmp(jobs_then, bootstrap_reserved, sizeof(jobs_then))); title(s, 500, 1); printf("jobs=%d n=%d dead-job-port=%d owner=%ld helper-in-jobs=%d bad=%d\n", jobs, atomic_load(&bootstrap_reserved_n), job->send_port == job_port, job->owner, bootstrap_reserved_find(s) != NULL, bad);
 return 0;
}
'''

REGISTRY = r'''
static struct { long pid, parent; } procs[] = { {50, 1}, {500, 50}, {501, 500}, {502, 501}, {503, 500}, {504, 500}, {600, 50}, {601, 600} };   /* 50: DisplayHost; 500, 600: apps */
#define getpid() 50
static int pid_owner_match(long pid, long owner) {
 while (pid > 1) { if (pid == owner) return 1; long up = 0; for (unsigned i = 0; i < sizeof(procs) / sizeof(procs[0]); i++) if (procs[i].pid == pid) up = procs[i].parent; pid = up; }
 return 0;
}
static int ld_reply_due(unsigned long long n) { return n == 1; }
static int perpid_service_alias(const char *a, long b, uint32_t c) { (void)a; (void)b; (void)c; return 0; }
static int registry_parent = 9, device_host_mode, forwarded, rc;   /* rc: what sending the answer returns */
#define MACH_PORT_VALID(p) ((p) != 0)
static int registry_try_forward(int *h, const char *name, uint32_t routine, long sender) { (void)h; (void)name; (void)routine; (void)sender; forwarded++; return 1; }
static void mach_msg_destroy(int *h) { (void)h; }
/* One request from pid, answered by production code. Prints label and the answer, unless label is NULL. */
static const char *ask(const char *label, unsigned long long routine, const char *what, uint32_t pid) {
 const char *o;
 struct bootstrap_lookup request; memset(&request, 0, sizeof(request)); request.type = 7; snprintf(request.name, sizeof(request.name), "org.frostline.webkit.%s", what);
 if (what[0] == '/') snprintf(request.name, sizeof(request.name), "%s", what + 1);
 struct { uint32_t val[8]; } sender = { .val = { [5] = pid } }; struct { int h; } raw = {0}; int decoded = 1, checkin = 0, told = 0, error = 0, before = forwarded; uint32_t service = 0;
 for (int once = 0; once < 1; once++) {
@RESERVE@
  service = bootstrap_lookup_port(&request);
  if (routine == 805 || routine == 206) {
   struct bootstrap_reserved_entry *re = bootstrap_service_find(request.name);
@CHECKIN@
   error = bootstrap_lookup_error((uint32_t)routine, &request);
  }
@FORWARD@
  const char *name = request.name; if (checkin && !rc) ports[service].holder = HELPER;
@LOST@
 }
 o = forwarded != before ? "forwarded" : error ? error == 124 ? "refused" : "error" : checkin ? "receive" : "send";
 if (label) printf("%s %s ", label, o);
 return o;
}
static int live; static void mark(void) { live = bootstrap_webkit_live(); } static void since(void) { printf("live=+%d\n", bootstrap_webkit_live() - live); }
int main(void) {
 mark(); ask("app", 804, "WebContent.500.0", 500); ask("helper", 805, "WebContent.500.0", 501); ask("again", 805, "WebContent.500.0", 501); since();
 mark(); ask("foreign lookup", 804, "WebContent.500.1", 600); ask("check-in", 805, "WebContent.500.1", 601); ask("legacy", 206, "WebContent.500.1", 601); since();
 mark(); ask("mine", 804, "WebContent.500.1", 500); ask("foreign check-in", 805, "WebContent.500.1", 601); ask("legacy", 206, "WebContent.500.1", 600); ask("descendant", 805, "WebContent.500.1", 502); since();
 mark(); ask("ancestor's", 804, "WebContent.50.1", 500); ask("check-in", 805, "WebContent.50.1", 501); since();
 mark(); ask("started", 804, "WebContent.500.3", 500); ask("helper", 805, "WebContent.500.3", 503); gone_pid = 503; ask("report of its end", 206, "WebContent.500.3", 500); ask("late lookup", 804, "WebContent.500.3", 500); since();
 int held = in_use(); mark(); ask("started", 804, "WebContent.500.4", 500); rc = 1; ask("answer lost", 805, "WebContent.500.4", 504); rc = 0; printf("ports=+%d ", in_use() - held); since();
 mark(); ask("ended", 206, "WebContent.500.2", 500); ask("late lookup", 804, "WebContent.500.2", 500); ask("legacy", 207, "WebContent.500.2", 500); since();
 int refused = 0; for (int i = 10; i < 1000; i++) { char s[64]; snprintf(s, sizeof(s), "WebContent.500.%d", i); refused += !strcmp(ask(NULL, 804, s, 500), "refused"); }
 printf("full refused=%d forwarded=%d ", refused, forwarded); ask("other name", 804, "/com.example.other", 500); printf("\n");
 return 0;
}
'''


def cut(source, start, end):
    """The production lines from the one that has start up to, not with, the one that has end."""
    lines = source.splitlines()
    first = [i for i, line in enumerate(lines) if start in line]
    if len(first) != 1:
        raise AssertionError(f'{len(first)} lines of display.c have {start!r}')
    last = next(i for i in range(first[0] + 1, len(lines)) if end in lines[i])
    return '\n'.join(lines[first[0]:last])


class WebKitNames(unittest.TestCase):
    maxDiff = None

    def run_c(self, text):
        """Build with the host cc against the header next door; what it prints."""
        cc = shutil.which('cc') or shutil.which('clang')
        if not cc:
            raise unittest.SkipTest('no C compiler')
        with tempfile.TemporaryDirectory(prefix='webkit-names-') as d:
            source, exe = Path(d) / 't.c', Path(d) / 't'
            source.write_text(text)
            subprocess.run([cc, '-O1', '-g', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function', '-I', str(HERE.parent), str(source), '-o', str(exe)], check=True)
            return subprocess.run([str(exe)], cwd=d, check=True, capture_output=True, text=True, timeout=60).stdout.splitlines()

    def test_only_the_ui_process_and_its_descendants_take_a_name(self):
        display = (HERE.parent / 'display.c').read_text()
        program = REGISTRY.replace('@RESERVE@', cut(display, 'if(decoded&&(routine==804||routine==805||routine==206)&&bootstrap_webkit_dynamic(', '/* lab 2 C95: a lookup of a running extension'))
        program = program.replace('@CHECKIN@', cut(display, 'if(re&&re->owner==0&&bootstrap_webkit_dynamic(re->name)', 'v10 behaviour for undecoded routines'))
        program = program.replace('@FORWARD@', cut(display, 'if(error==124&&!told&&decoded&&(routine==207||routine==804)&&(MACH_PORT_VALID(registry_parent)', '/* Nobody has the name:'))
        program = program.replace('@LOST@', cut(display, 'if(rc&&checkin)', 'if(rc)bootstrap_reply_lost('))
        self.assertEqual(self.run_c(PORTS + program), [
            'app send helper receive again send live=+1',
            'foreign lookup refused check-in refused legacy refused live=+0',
            'mine send foreign check-in refused legacy refused descendant receive live=+1',
            "ancestor's refused check-in refused live=+0",
            'started send helper receive report of its end refused late lookup refused live=+0',
            'started send answer lost receive ports=+0 live=+0',
            'ended refused late lookup refused legacy refused live=+0',
            'full refused=480 forwarded=0 other name forwarded '])

    def test_a_name_ends_with_its_helper(self):
        self.assertEqual(self.run_c(PORTS + NAMES), [
            'churn refused=0 wrong=0 live<=41 ports=+41',
            'helper before=1 dead=0 ended=1 port=0 error=124 owner=-1 again=0',
            'unclaimed error=124 ports=+0 running=1 ui-gone=1 ui-alive=1',
            'reply-lost live=+0 ports=+0 trusted=0',
            'receive right given back: ended=0 kept=1',
            'helper-gone kept=0 trusted=0 ports=+0',
            'pid reuse: helper=1 other=0 ended=1 new helper=1 after the late report=1',
            'no start time: then helper=0 known=1 now=0 ended=0',
            'ui pid reuse ended=1',
            'late-lookup refused=2000 live=+0 ports=+0',
            'full rc=table-full live=512 room=0 again=table-full',
            'missed report room=0',
            'no-port rc=6 port-allocation',
            'ui 500 501 0 0 0 0 0 0 0 0 0',
            'jobs untouched=1 jobs=211 n=211 dead-job-port=1 owner=77 helper-in-jobs=0 bad=0'])


if __name__ == '__main__':
    unittest.main()
