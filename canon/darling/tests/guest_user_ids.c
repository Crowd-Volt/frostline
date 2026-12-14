/* D355 guest probe: a device's processes run as the simulator's user.
 *   - a process started with no Darwin parent has uid 501 and gid 20: getuid/geteuid/getgid/getegid, and its audit token
 *     (auid, euid, egid, ruid, rgid);
 *   - setuid(0) is refused with EPERM and changes nothing;
 *   - a forked child has the same ids;
 *   - stat of a file it created names it as the owner;
 *   - a grandchild whose parent exited first still has the same ids;
 *   - seteuid to its own id works and seteuid(0) is refused with EPERM;
 *   - settid (pthread_setugid_np) and setgroups are refused with EPERM, as on Darwin for a process that is not root;
 *   - root mode: seteuid(501) then seteuid(0) works (the saved uid), and setuid(-2) gives uid 4294967294 in a child;
 *     settid(501, 20) sets the effective ids and settid(KAUTH_UID_NONE, KAUTH_GID_NONE) sets them back.
 * GUEST_IDS_EXPECT=root (the runner sets it with DARLINGSERVER_GUEST_ROOT=1 for darlingserver) expects the former ids, 0.
 * darlingserver must answer a port round trip after each. Prints one ROW per case and a VERDICT line; exits 0 when every
 * case holds. */
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <pthread.h>
#include <mach/mach.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>

#ifndef KAUTH_UID_NONE
#define KAUTH_UID_NONE (~(uid_t)0 - 100)
#define KAUTH_GID_NONE (~(gid_t)0 - 100)
#endif
int pthread_setugid_np(uid_t, gid_t);
#include <unistd.h>

static int failures;
static int cases;

static int server_alive(void)
{
    /* port rights live in darlingserver's IPC space: this round trip needs the server */
    mach_port_t port = MACH_PORT_NULL;
    if (mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &port) != KERN_SUCCESS) {
        return 0;
    }
    mach_port_type_t type = 0;
    kern_return_t kr = mach_port_type(mach_task_self(), port, &type);
    return mach_port_mod_refs(mach_task_self(), port, MACH_PORT_RIGHT_RECEIVE, -1) == KERN_SUCCESS && kr == KERN_SUCCESS;
}

static void row(const char *name, int ok, const char *detail)
{
    int alive = server_alive();
    ok = ok && alive;
    cases++;
    failures += !ok;
    printf("ROW %s %s server=%s %s\n", name, detail, alive ? "alive" : "gone", ok ? "ok" : "FAIL");
    fflush(stdout);
}

static int token(audit_token_t *out)
{
    mach_msg_type_number_t count = TASK_AUDIT_TOKEN_COUNT;
    return task_info(mach_task_self(), TASK_AUDIT_TOKEN, (task_info_t)out, &count) == KERN_SUCCESS;
}

/* 1 when the ids and the token are uid/gid */
static int ids_are(unsigned uid, unsigned gid, char *detail, size_t size)
{
    audit_token_t t;
    memset(&t, 0xff, sizeof(t));
    int have = token(&t);
    snprintf(detail, size, "uid=%u euid=%u gid=%u egid=%u token=[%u %u %u %u %u]", (unsigned)getuid(), (unsigned)geteuid(),
             (unsigned)getgid(), (unsigned)getegid(), t.val[0], t.val[1], t.val[2], t.val[3], t.val[4]);
    return have && getuid() == uid && geteuid() == uid && getgid() == gid && getegid() == gid && t.val[0] == uid &&
           t.val[1] == uid && t.val[2] == gid && t.val[3] == uid && t.val[4] == gid;
}

int main(void)
{
    setvbuf(stdout, NULL, _IONBF, 0);
    const char *expect = getenv("GUEST_IDS_EXPECT");
    int root = expect && !strcmp(expect, "root");
    unsigned uid = root ? 0 : 501, gid = root ? 0 : 20;
    char detail[200];

    row("ids.start", ids_are(uid, gid, detail, sizeof(detail)), detail);

    if (!root) {
        errno = 0;
        int raised = setuid(0);
        int error = errno;
        char after[200];
        int same = ids_are(uid, gid, after, sizeof(after));
        snprintf(detail, sizeof(detail), "ret=%d errno=%d %s", raised, error, after);
        row("ids.setuid_0_refused", raised == -1 && error == EPERM && same, detail);
    }

    int pipefd[2];
    if (pipe(pipefd) != 0) {
        printf("VERDICT FAIL pipe errno=%d\n", errno);
        return 1;
    }
    pid_t child = fork();
    if (child == 0) {
        close(pipefd[0]);
        char d[200];
        char ok = ids_are(uid, gid, d, sizeof(d)) ? '1' : '0';
        (void)write(pipefd[1], &ok, 1);
        _exit(0);
    }
    close(pipefd[1]);
    char got = '?';
    ssize_t n = read(pipefd[0], &got, 1);
    close(pipefd[0]);
    int status = -1;
    waitpid(child, &status, 0);
    snprintf(detail, sizeof(detail), "child=%d read=%zd ids=%c status=%d", (int)child, n, got, status);
    row("ids.child", child > 0 && n == 1 && got == '1' && status == 0, detail);

    /* a grandchild whose parent exits right after the fork. It still registers under that parent: a fork does not return
     * until the child has checked in, so this is inheritance across two forks. The parentless branch (a process whose Darling
     * parent is gone when it registers) is checked on the host: run_dserver_safety_test.sh first_ids. */
    int gp[2];
    char ggot = '?';
    if (pipe(gp) == 0) {
        pid_t mid = fork();
        if (mid == 0) {
            if (fork() == 0) {
                usleep(200000);   /* its parent has exited by now */
                char d[200];
                char ok = ids_are(uid, gid, d, sizeof(d)) ? '1' : '0';
                (void)write(gp[1], &ok, 1);
                _exit(0);
            }
            _exit(0);
        }
        close(gp[1]);
        int st = 0;
        waitpid(mid, &st, 0);
        (void)read(gp[0], &ggot, 1);
        close(gp[0]);
    }
    snprintf(detail, sizeof(detail), "ids=%c", ggot);
    row("ids.grandchild", ggot == '1', detail);

    if (!root) {
        int own = seteuid(uid);
        errno = 0;
        int up = seteuid(0);
        int error = errno;
        char after[200];
        int same = ids_are(uid, gid, after, sizeof(after));
        snprintf(detail, sizeof(detail), "own=%d up=%d errno=%d %s", own, up, error, after);
        row("ids.seteuid", own == 0 && up == -1 && error == EPERM && same, detail);

        errno = 0;
        int st_rc = pthread_setugid_np(uid, gid);
        int st_err = errno;
        same = ids_are(uid, gid, after, sizeof(after));
        snprintf(detail, sizeof(detail), "rc=%d errno=%d %s", st_rc, st_err, after);
        row("ids.settid_refused", st_rc != 0 && st_err == EPERM && same, detail);

        gid_t g0 = 0;
        gid_t before[16], later[16];
        int nb = getgroups(16, before);
        errno = 0;
        int sg = setgroups(1, &g0);
        int sg_err = errno;
        int na = getgroups(16, later);
        snprintf(detail, sizeof(detail), "rc=%d errno=%d groups=%d->%d", sg, sg_err, nb, na);
        row("ids.setgroups_refused", sg == -1 && sg_err == EPERM && nb == na && (nb <= 0 || !memcmp(before, later, nb * sizeof(gid_t))), detail);
    } else {
        int down = seteuid(501);
        unsigned mid_e = geteuid(), mid_r = getuid();
        int back = seteuid(0);
        char after[200];
        int same = ids_are(0, 0, after, sizeof(after));
        snprintf(detail, sizeof(detail), "down=%d euid=%u uid=%u back=%d %s", down, mid_e, mid_r, back, after);
        row("ids.root_seteuid_round_trip", down == 0 && mid_e == 501 && mid_r == 0 && back == 0 && same, detail);

        int as = pthread_setugid_np(501, 20);
        unsigned as_e = geteuid(), as_r = getuid(), as_g = getegid();
        int rev = pthread_setugid_np(KAUTH_UID_NONE, KAUTH_GID_NONE);
        same = ids_are(0, 0, after, sizeof(after));
        snprintf(detail, sizeof(detail), "set=%d euid=%u uid=%u egid=%u revert=%d %s", as, as_e, as_r, as_g, rev, after);
        row("ids.root_settid_revert", as == 0 && as_e == 501 && as_r == 0 && as_g == 20 && rev == 0 && same, detail);

        // setuid by root sets the real, effective and saved uid; uid -2 (nobody) is an id like any other
        int np[2];
        struct { int set, same; char ids[160]; } nobody;
        memset(&nobody, 0, sizeof(nobody));
        if (pipe(np) == 0) {
            pid_t c = fork();
            if (c == 0) {
                nobody.set = setuid((uid_t)-2) == 0;
                audit_token_t t;
                memset(&t, 0xff, sizeof(t));
                token(&t);
                snprintf(nobody.ids, sizeof(nobody.ids), "uid=%u euid=%u token=[%u %u %u %u %u]", (unsigned)getuid(),
                         (unsigned)geteuid(), t.val[0], t.val[1], t.val[2], t.val[3], t.val[4]);
                nobody.same = getuid() == (uid_t)-2 && geteuid() == (uid_t)-2 && t.val[1] == (unsigned)-2 && t.val[3] == (unsigned)-2;
                (void)write(np[1], &nobody, sizeof(nobody));
                _exit(0);
            }
            close(np[1]);
            (void)read(np[0], &nobody, sizeof(nobody));
            close(np[0]);
            int st = 0;
            waitpid(c, &st, 0);
        }
        nobody.ids[sizeof(nobody.ids) - 1] = 0;
        snprintf(detail, sizeof(detail), "set=%d %s", nobody.set, nobody.ids);
        row("ids.root_setuid_nobody", nobody.set == 1 && nobody.same, detail);
    }

    char path[] = "guest_user_ids.XXXXXX";
    int fd = mkstemp(path);
    struct stat st;
    memset(&st, 0, sizeof(st));
    int rc = fd >= 0 ? fstat(fd, &st) : -1;
    snprintf(detail, sizeof(detail), "fd=%d rc=%d st_uid=%u", fd, rc, (unsigned)st.st_uid);
    row("file.owner", fd >= 0 && rc == 0 && st.st_uid == uid, detail);
    if (fd >= 0) {
        close(fd);
        unlink(path);
    }

    printf("VERDICT %s cases=%d failures=%d expect=%s\n", failures ? "FAIL" : "PASS", cases, failures, root ? "root" : "501");
    return failures != 0;
}
