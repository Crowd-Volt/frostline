#ifndef FROSTLINE_SECONDARY_OPEN_AUTH_H
#define FROSTLINE_SECONDARY_OPEN_AUTH_H

#include <errno.h>
#include <stdint.h>
#include <string.h>

/*
 * Pure authorization and scoping helpers for secondary top-level UI application jobs (e.g. an XCTest target app `uitarget`)
 * calling `com.apple.frontboard.open` on `org.ios-linux-lab.view-service-ui-initialization`.
 *
 * Security invariants:
 * 1. Only active when `scene_experiment` (LINUX_DISPLAY_UITEST_APP_SCENE=1) is on.
 * 2. Peer must present a valid kernel audit_token_t (pid > 0, audit version val[7] != 0) that matches, word for word, BOTH the
 *    independently kernel-captured bootstrap audit token AND the token recorded in the foreground lease.
 * 3. The foreground LEASE is the authority (review of #1137, was: a bare foreground pid). It names one registered XCTest target
 *    INSTANCE: the job's pid, its launcher instance number (a new spawn of the same job, or a recycled pid, is a different
 *    instance) and its full audit token. It is created when the scene grant starts, COMMITTED only after the scene was
 *    configured, and gone on failure, replacement, or when the job instance is no longer live. It is checked at EVERY request, not
 *    once at connection time: nothing stays authorized because it was authorized earlier.
 * 4. Peer must NOT be the primary owned child, must be a live hosted UI application job and NOT a view service or extension.
 * 5. Every unauthorized peer is refused with ENOTSUP (45 on Darwin).
 * 6. Even an authorized target may ONLY open a hosted VIEW-SERVICE job, resolved once from the bundle id to its registered job
 *    record and accepted by that record's kind (fl_job_is_view_service_kind), never a top-level application job, an extension
 *    (`vs_x_*`, or any job the launcher marks as one) or an arbitrary tag.
 */
struct fl_open_lease {
    long pid;                  /* the XCTest target granted the foreground scene */
    unsigned long long instance; /* its launcher instance number (0 = none) */
    uint32_t audit[8];         /* its full audit token */
    int committed;             /* set only after the scene was configured */
};

static inline void fl_lease_clear(struct fl_open_lease *l) { memset(l, 0, sizeof(*l)); }

/* The grant starts: the target is named, but nothing may open until fl_lease_commit. */
static inline int fl_lease_begin(struct fl_open_lease *l, long pid, unsigned long long live_instance, const uint32_t *audit_words) {
    fl_lease_clear(l);
    if (pid <= 0 || !live_instance || !audit_words || audit_words[7] == 0) return EACCES;
    l->pid = pid;
    l->instance = live_instance;
    memcpy(l->audit, audit_words, sizeof(l->audit));
    return 0;
}

/* The scene is configured: commit only while the same instance is still the live one. */
static inline int fl_lease_commit(struct fl_open_lease *l, unsigned long long live_instance) {
    if (l->pid <= 0 || !l->instance || l->committed || live_instance != l->instance) { fl_lease_clear(l); return EACCES; }
    l->committed = 1;
    return 0;
}

static inline int fl_authorize_secondary_open(
    int scene_experiment,
    const uint32_t *token_words,
    long actual_child_pid,
    const struct fl_open_lease *lease,
    unsigned long long live_instance,
    int is_ui_app,
    int is_view_service,
    int captured_audit_ok,
    const uint32_t *captured_audit_words) {
    if (!scene_experiment || !token_words) return ENOTSUP;
    long pid = (long)token_words[5];
    if (pid <= 0 || token_words[7] == 0) return ENOTSUP;
    if (actual_child_pid > 0 && pid == actual_child_pid) return ENOTSUP;
    if (!is_ui_app || is_view_service) return ENOTSUP;
    if (!lease || !lease->committed || lease->pid <= 0 || lease->pid != pid) return ENOTSUP;
    if (!live_instance || live_instance != lease->instance) return ENOTSUP;
    if (memcmp(lease->audit, token_words, 8 * sizeof(uint32_t)) != 0) return ENOTSUP;
    if (!captured_audit_ok || !captured_audit_words) return ENOTSUP;
    if (memcmp(captured_audit_words, token_words, 8 * sizeof(uint32_t)) != 0) return ENOTSUP;
    return 0;
}

/* The kind of a registered hosted job, as the launcher records it: a view service is a `vs_` job that is neither an extension
 * (the launcher's own flag, or the `vs_x_` naming of the RunningBoard extension jobs) nor a top-level application. */
static inline int fl_job_is_view_service_kind(const char *tag, int is_extension, int is_top_level_app) {
    if (!tag || is_extension || is_top_level_app) return 0;
    if (strncmp(tag, "vs_", 3) != 0 || tag[3] == '\0') return 0;
    return strncmp(tag, "vs_x_", 5) != 0;
}

static inline int fl_open_target_tag_allowed(const char *tag, int view_services_only) {
    if (!tag || !tag[0]) return 0;
    if (view_services_only) return strncmp(tag, "vs_", 3) == 0 && tag[3] != '\0';
    return 1;
}

#endif
