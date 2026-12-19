/* launchd's idle exit for the hosted daemons that draw with Metal (launcher.c daemon_idle_main). launchd lets an idle
 * demand job exit and starts it again at the next lookup; iconservicesagent never exits on its own, so once it has drawn an
 * icon its Indium layer (Vulkan, lavapipe, Mesa's LLVM: ~330-450 MB PSS, MEASURED on a lab, kit 4.38.47) stayed for the
 * rest of the launch. The launcher stops such a job once its CPU time has stood still for the idle time: then it is answering
 * nothing, and its next lookup starts it again on the warm shader cache. Pure helpers here, so a host test can build them. */
#ifndef FL_JOB_IDLE_H
#define FL_JOB_IDLE_H
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define JIDLE_S 60        /* idle time before the exit. Fixed: no off switch, since a daemon's setting could not reach the
                           * launcher (its daemons' env is DisplayHost's own, which no run setting reaches). */
#define JIDLE_POLL_S 5    /* how often the launcher samples each job's CPU time */

/* utime + stime (clock ticks) of a process from a /proc/<pid>/stat line: the fields after the last ')' (the command may hold
 * spaces and parentheses). 0 on success. */
static int jidle_parse_stat(const char *line, unsigned long long *ticks) {
    const char *p = line ? strrchr(line, ')') : NULL;
    unsigned long long ut = 0, st = 0;
    if (!p || sscanf(p + 1, " %*c %*d %*d %*d %*d %*d %*u %*u %*u %*u %*u %llu %llu", &ut, &st) != 2) return -1;
    *ticks = ut + st;
    return 0;
}

static int jidle_ticks(const char *proc_root, long pid, unsigned long long *ticks) {
    char path[160], buf[1024];
    snprintf(path, sizeof(path), "%s/%ld/stat", proc_root, pid);
    FILE *f = fopen(path, "r");
    if (!f) return -1;
    char *ok = fgets(buf, sizeof(buf), f);
    fclose(f);
    return ok ? jidle_parse_stat(buf, ticks) : -1;
}

/* One job's idle window: the CPU time and the time it opened at. */
struct jidle { unsigned long long instance, start_ticks, since_ms; };

/* Feed one sample. A window opens at the first sample and again whenever the job used more than its slack (one tick per idle
 * second, under 1% of a core: an icon request takes far more); 1 once a window has stayed open `secs` seconds. */
static int jidle_step(struct jidle *s, unsigned long long ticks, unsigned long long now_ms, int secs) {
    if (secs <= 0) { s->since_ms = 0; return 0; }
    if (!s->since_ms || ticks < s->start_ticks || ticks - s->start_ticks > (unsigned long long)secs) {
        s->start_ticks = ticks;
        s->since_ms = now_ms ? now_ms : 1;
        return 0;
    }
    return now_ms - s->since_ms >= (unsigned long long)secs * 1000ULL;
}
#endif
