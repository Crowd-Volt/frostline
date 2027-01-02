/* lab 3 verdict27 (0189): minimal TCC service (plain C + blocks) (com.apple.tccd, com.apple.tccd.system) hosted in DisplayHost.
 *
 * No tccd runs under Frostline. Every TCC client in an app sees its bootstrap lookup fail (124): the legacy
 * TCCAccessPreflight() then answers 1 (denied) for every service, and a prompting request (for example
 * ATTrackingManager requestTrackingAuthorizationWithCompletionHandler:) completes with an error.
 *
 * Wire protocol (MEASURED, 23F77 TCC.framework disassembly):
 *   request  XPC dictionary, "function" = "TCCAccessRequest" for both the legacy TCCAccessRequest/TCCAccessPreflight path
 *            and the tcc_server_message_request_authorization path; "service" = the kTCCService name; the legacy path sends
 *            "preflight" (bool), the tcc_server path sends "TCCD_MSG_MESSAGE_OPTION_REQUEST_PROMPT_POLICY_KEY" (uint64;
 *            ATT's preflight uses 2, its prompting request 0) and the subject credential dictionaries.
 *   reply    legacy (___TCCAccessRequest_block_invoke_8): "result" (bool granted), "preflight_unknown", "restricted",
 *            "do_not_cache"; tcc_server (___tcc_server_send_request_authorization_block_invoke_3): "auth_value" (required,
 *            uint64: 0 denied, 1 unknown, 2 allowed, 3 limited), "auth_reason", "auth_version", "do_not_cache".
 *   Both reply key sets are written on every answer, so either client path reads the same decision.
 *
 * Semantics (a fresh simulator device; INFERRED defaults, kept small and logged):
 *   - a kit helper job (launcher.c cv_job_tcc_allows: the job's live pid, and a service its own entitlements file lists) is
 *     allowed, before every other rule, as the genuine tccd allows a com.apple.private.tcc.allow entitlement: when it asks for
 *     itself, and when the runtime daemon that serves it (assetsd, contactsd) asks about it. `device media add`'s import helper
 *     (Photos, AddressBook) is the one such job. Those runtime daemons asking for themselves get their own services, as their
 *     own entitlements give them under the genuine tccd. An app is never such a job nor such a daemon, so no app gets an answer
 *     this way, whatever it claims;
 *   - a service in the pre-granted set (default kTCCServiceUbiquity, kTCCServiceLiverpool: iCloud document and CloudKit
 *     access, which iOS does not prompt for) is allowed;
 *   - any other service is "not determined" (auth_value 1, preflight_unknown) until a prompting request asks for it;
 *   - a prompting request records the configured prompt answer (default denied: the automated user declines every
 *     prompt; LINUX_DISPLAY_TCCD_PROMPT_ANSWER=allowed flips it) for that executable and service, and every later
 *     preflight or request in this run returns the recorded answer ("persist per app run": the table lives as long as
 *     this DisplayHost, one app run). Answers are also appended to LINUX_DISPLAY_TCCD_STATE (a run-directory file).
 *   - do_not_cache is always set, so the client never caches an unknown across a recorded answer.
 *   - "TCCAccessResetInternal" from XCTest's daemon (a UI test's resetAuthorizationStatus): the answers kept for "client" (a bundle id) and
 *     "service" are forgotten, reply "result" true. From anybody else it is one of the others:
 *   - every other "function" gets an empty reply when one is expected, logged by name.
 * Bounded logging: the first 64 requests (with the request shape), then every power of two.
 * Opt-in: run.py --tccd-stub (env LINUX_DISPLAY_TCCD_STUB=1, ARM_TCCD_STUB).
 *
 * `device privacy` (host_scene.m's privacy follower, cv_tccd_stub_privacy): an answer set for a bundle id and service, kept in the
 * device home (Library/TCC/FrostlinePrivacy, one "<bundle> <service> <auth_value>" line each) so a relaunch keeps it, as tccd keeps
 * TCC.db. It comes before every other rule; a reset drops it and this run's recorded answers for that bundle, so the next prompting
 * request asks again. A peer's bundle id is the one RunningBoard holds for its pid (runningboard_stub.m, the identity the running
 * check uses too); a peer RunningBoard does not list as an application (a helper, a daemon, or no RunningBoard stub) gets none of
 * these answers. No file is read for it on tc_queue. The file is read again whenever it changed (a warm-pool claim restores the
 * app's home after this host started). It sits in the app's own home, so the app can write it as well: it is a test convenience,
 * not a boundary, and its parent folders are not checked for links for the same reason (DisplayHost has the app's write rights). */
#include <xpc/xpc.h>
#include <dispatch/dispatch.h>
#include <mach/mach.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/stat.h>
#include <CoreFoundation/CoreFoundation.h>   /* types only: the functions are looked up at run time */

extern int proc_pidpath(int pid, void *buffer, uint32_t buffersize);
extern pid_t tc_peer_pid(xpc_connection_t) __asm__("_xpc_connection_get_pid");
extern bool xpc_dictionary_expects_reply(xpc_object_t);
#define TC_LOG(...) fprintf(stderr, "linux-display tccd " __VA_ARGS__)
#define TC_MAX_PEERS 256
#define TC_MAX_RECORDS 256
#define TC_MAX_GRANTS 32

static dispatch_queue_t tc_queue;
static xpc_connection_t tc_listener;
static _Atomic unsigned long tc_requests, tc_peers;
static struct { char exe[512]; char bundle[256]; char service[128]; uint64_t value; } tc_records[TC_MAX_RECORDS];
static unsigned tc_nrecords;
static char tc_grants[TC_MAX_GRANTS][128];
static unsigned tc_ngrants;
static uint64_t tc_prompt_answer = 0;   /* 0 denied, 2 allowed */
static const char *tc_state_path;
static xpc_object_t tc_peers_alive;     /* keeps accepted peers alive until they close */
#define TC_MAX_SET 1024   /* every app of a device together; "all" is 12 TCC services an app */
static struct { char bundle[256]; char service[128]; uint64_t value; } tc_set[TC_MAX_SET];   /* device privacy */
static unsigned tc_nset;
static bool tc_started;   /* the listener is up: only then is this the TCC service apps reach */
static char tc_set_path[1024];
static struct timespec tc_set_mtime; static ino_t tc_set_ino; static bool tc_set_seen;
static bool tc_set_over;   /* the file holds more answers than TC_MAX_SET: never written, so none is lost */

static int tc_should_log(unsigned long n) { return n <= 64 || !(n & (n - 1)); }

static void tc_parse_grants(const char *list) {
    tc_ngrants = 0;
    if (!list) return;
    char buf[2048]; snprintf(buf, sizeof buf, "%s", list);
    for (char *save = NULL, *t = strtok_r(buf, ",", &save); t && tc_ngrants < TC_MAX_GRANTS; t = strtok_r(NULL, ",", &save))
        if (*t) snprintf(tc_grants[tc_ngrants++], sizeof tc_grants[0], "%s", t);
}

static bool tc_granted(const char *service) {
    for (unsigned i = 0; i < tc_ngrants; i++) if (!strcmp(tc_grants[i], service)) return true;
    return false;
}

static int tc_find(const char *exe, const char *service) {
    for (unsigned i = 0; i < tc_nrecords; i++)
        if (!strcmp(tc_records[i].exe, exe) && !strcmp(tc_records[i].service, service)) return (int)i;
    return -1;
}

static void tc_record(const char *exe, const char *bundle, const char *service, uint64_t value) {
    int i = tc_find(exe, service);
    if (i < 0) {
        if (tc_nrecords >= TC_MAX_RECORDS) { TC_LOG("record-table-full service=%s\n", service); return; }
        i = (int)tc_nrecords++;
        snprintf(tc_records[i].exe, sizeof tc_records[i].exe, "%s", exe);
        snprintf(tc_records[i].service, sizeof tc_records[i].service, "%s", service);
    }
    snprintf(tc_records[i].bundle, sizeof tc_records[i].bundle, "%s", bundle);
    tc_records[i].value = value;
    if (tc_state_path) {
        FILE *f = fopen(tc_state_path, "a");
        if (f) { fprintf(f, "{\"exe\":\"%s\",\"service\":\"%s\",\"auth_value\":%llu}\n", exe, service, (unsigned long long)value); fclose(f); }
    }
}

/* The bundle id RunningBoard holds for pid, or "" (not an application peer, or no RunningBoard stub: runningboard_stub.m is
 * linked only with --runningboard-stub, so it is looked up at run time, as host_scene.m does). */
static void tc_bundle_of(pid_t pid, char *out, size_t size) {
    typedef int (*bundle_of_fn)(long, char *, size_t);
    static bundle_of_fn bundle_of; static bool looked;
    if (!looked) { looked = true; bundle_of = (bundle_of_fn)dlsym(RTLD_DEFAULT, "cv_runningboard_bundle_of_pid"); }
    out[0] = 0;
    if (pid > 0 && bundle_of && bundle_of(pid, out, size)) out[0] = 0;
}

static int tc_set_find(const char *bundle, const char *service) {
    for (unsigned i = 0; i < tc_nset; i++)
        if (!strcmp(tc_set[i].bundle, bundle) && !strcmp(tc_set[i].service, service)) return (int)i;
    return -1;
}

/* Reads the device's privacy answers again when the file changed. On tc_queue. */
static void tc_set_load(void) {
    if (!tc_set_path[0]) return;
    int fd = open(tc_set_path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    struct stat st;
    if (fd < 0 || fstat(fd, &st) || !S_ISREG(st.st_mode)) {
        if (fd >= 0) close(fd);
        if (tc_set_seen || tc_nset) TC_LOG("privacy-load none path=%s\n", tc_set_path);
        tc_nset = 0; tc_set_seen = false; tc_set_over = false;
        return;
    }
    if (tc_set_seen && st.st_ino == tc_set_ino && st.st_mtimespec.tv_sec == tc_set_mtime.tv_sec &&
        st.st_mtimespec.tv_nsec == tc_set_mtime.tv_nsec) { close(fd); return; }
    tc_set_seen = true; tc_set_ino = st.st_ino; tc_set_mtime = st.st_mtimespec;
    static char buf[TC_MAX_SET * 400];
    size_t n = 0; ssize_t r;
    while (n < sizeof buf - 1 && (r = read(fd, buf + n, sizeof buf - 1 - n)) > 0) n += (size_t)r;
    close(fd);
    buf[n] = 0;
    tc_nset = 0; tc_set_over = n == sizeof buf - 1;   /* a file past the buffer is not read whole either */
    unsigned dropped = 0;
    for (char *save = NULL, *line = strtok_r(buf, "\n", &save); line; line = strtok_r(NULL, "\n", &save)) {
        char bundle[256], service[128]; unsigned long long value;
        if (sscanf(line, "%255s %127s %llu", bundle, service, &value) != 3 || (value != 0 && value != 2)) continue;
        if (tc_nset == TC_MAX_SET) { tc_set_over = true; dropped++; continue; }
        snprintf(tc_set[tc_nset].bundle, sizeof tc_set[0].bundle, "%s", bundle);
        snprintf(tc_set[tc_nset].service, sizeof tc_set[0].service, "%s", service);
        tc_set[tc_nset++].value = value;
    }
    TC_LOG("privacy-load path=%s answers=%u dropped=%u%s\n", tc_set_path, tc_nset, dropped,
           tc_set_over ? (n == sizeof buf - 1 ? " (file past the read limit: not written over)" : " (more than this host keeps: not written over)") : "");
}

/* Writes the device's privacy answers (tmp, then rename). On tc_queue. */
static int tc_set_save(void) {
    if (tc_set_over) return EFBIG;
    char dir[1024], tmp[1100];
    snprintf(dir, sizeof dir, "%s", tc_set_path);
    char *slash = strrchr(dir, '/');
    if (!slash) return EINVAL;
    *slash = 0;
    char *library = strrchr(dir, '/');   /* <home>/Library, then <home>/Library/TCC */
    if (library) { *library = 0; if (mkdir(dir, 0755) && errno != EEXIST) return errno; *library = '/'; }
    if (mkdir(dir, 0755) && errno != EEXIST) return errno;
    snprintf(tmp, sizeof tmp, "%s.tmp", tc_set_path);
    unlink(tmp);
    int fd = open(tmp, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC, 0644);
    if (fd < 0) return errno;
    int rc = 0;
    for (unsigned i = 0; i < tc_nset && !rc; i++) {
        char line[400];
        int len = snprintf(line, sizeof line, "%s %s %llu\n", tc_set[i].bundle, tc_set[i].service, (unsigned long long)tc_set[i].value);
        if (len <= 0 || (size_t)len >= sizeof line || write(fd, line, (size_t)len) != len) rc = EIO;
    }
    if (close(fd) && !rc) rc = errno;
    if (!rc && rename(tmp, tc_set_path)) rc = errno;
    if (rc) { unlink(tmp); return rc; }
    struct stat st;
    if (!stat(tc_set_path, &st)) { tc_set_seen = true; tc_set_ino = st.st_ino; tc_set_mtime = st.st_mtimespec; }
    return 0;
}

/* The request's subject: kind 0 when it is the caller itself (authenticator type 0, nothing else), 1 when the caller names
 * another process by its 32-byte audit token (type 1 and the token, whose sixth word is the pid; *subject gets that pid), -1 for
 * any other shape. */
static int tc_subject(xpc_object_t msg, pid_t caller, long *subject) {
    *subject = caller;
    xpc_object_t cred = xpc_dictionary_get_value(msg, "TCC_MSG_REQUEST_AUTHORIZATION_SUBJECT_CREDENTIAL_DICTIONARY_KEY");
    if (!cred || xpc_get_type(cred) != XPC_TYPE_DICTIONARY) return -1;
    xpc_object_t type = xpc_dictionary_get_value(cred, "TCCD_MSG_CREDENTIAL_AUTHENTICATOR_TYPE_KEY");
    if (!type || xpc_get_type(type) != XPC_TYPE_UINT64) return -1;
    uint64_t kind = xpc_uint64_get_value(type);
    if (kind == 0 && xpc_dictionary_get_count(cred) == 1) return 0;
    if (kind != 1 || xpc_dictionary_get_count(cred) != 2) return -1;
    size_t len = 0;
    const void *token = xpc_dictionary_get_data(cred, "TCCD_MSG_CREDENTIAL_AUTHENTICATOR_AUDIT_TOKEN_KEY", &len);
    if (!token || len != 32) return -1;
    uint32_t words[8];
    memcpy(words, token, sizeof words);
    if (!words[5]) return -1;
    *subject = (long)words[5];
    return 1;
}

/* A kit job allowed the service by launcher.c's tables: a kit helper or a runtime daemon asking for itself, or a runtime daemon
 * asking about the kit helper it serves. */
typedef int (*tc_job_allows_fn)(long, long, const char *);
static bool tc_kit_job(pid_t pid, int kind, long subject, const char *service) {
    static tc_job_allows_fn allows;
    static dispatch_once_t once;
    dispatch_once(&once, ^{ allows = (tc_job_allows_fn)dlsym(RTLD_DEFAULT, "cv_job_tcc_allows"); });
    if (!allows || pid <= 0 || kind < 0 || !service) return false;
    return allows(pid, subject, service) == 1;
}

/* this run's answers to prompts for the bundle go, so the next request asks again */
static void tc_forget(const char *bundle, const char *service) {
    for (unsigned r = 0; r < tc_nrecords; )
        if (!strcmp(tc_records[r].service, service) && !strcmp(tc_records[r].bundle, bundle)) tc_records[r] = tc_records[--tc_nrecords];
        else r++;
}

/* One service of one app as if nobody had answered yet, asked by pid. On tc_queue. false: not allowed, not understood, or not kept. */
static bool tc_reset_for(pid_t pid, xpc_object_t msg) {
    typedef int (*resets_fn)(long);
    static resets_fn resets;
    if (!resets) resets = (resets_fn)dlsym(RTLD_DEFAULT, "cv_job_tcc_resets");
    const char *type = xpc_dictionary_get_string(msg, "client_type"), *bundle = xpc_dictionary_get_string(msg, "client"),
               *service = xpc_dictionary_get_string(msg, "service");
    if (!resets || resets(pid) != 1 || !type || strcmp(type, "bundle") || !bundle || !*bundle || !service || !*service) return false;
    int rc = 0;
    if (tc_set_path[0]) {
        tc_set_load();
        int i = tc_set_find(bundle, service);
        if (i >= 0) {
            tc_set[i] = tc_set[--tc_nset];
            rc = tc_set_save();
            if (rc) { tc_set_seen = false; tc_set_load(); }   /* the file's answer stays in force */
        }
    }
    if (!rc) tc_forget(bundle, service);
    TC_LOG("reset bundle=%s service=%s rc=%d\n", bundle, service, rc);
    return !rc;
}

static void tc_handle(xpc_connection_t peer, xpc_object_t msg) {
    unsigned long n = atomic_fetch_add(&tc_requests, 1) + 1;
    const char *fn = xpc_dictionary_get_string(msg, "function");
    bool expects = xpc_dictionary_expects_reply(msg);
    xpc_object_t reply = expects ? xpc_dictionary_create_reply(msg) : NULL;
    pid_t pid = tc_peer_pid(peer);
    if (n <= 8) {   /* request shape, bounded */
        char *d = xpc_copy_description(msg);
        if (d) { TC_LOG("request-shape n=%lu pid=%d %.1500s\n", n, pid, d); free(d); }
    }
    if (fn && !strcmp(fn, "TCCAccessResetInternal") && tc_reset_for(pid, msg)) {
        if (reply) { xpc_dictionary_set_bool(reply, "result", true); xpc_connection_send_message(peer, reply); xpc_release(reply); }
        return;
    }
    if (!fn || strcmp(fn, "TCCAccessRequest")) {
        if (tc_should_log(n)) TC_LOG("request n=%lu pid=%d function=%s reply=%s\n", n, pid, fn ? fn : "(none)", reply ? "empty" : "none");
        if (reply) { xpc_connection_send_message(peer, reply); xpc_release(reply); }
        return;
    }
    const char *service = xpc_dictionary_get_string(msg, "service");
    bool preflight = xpc_dictionary_get_bool(msg, "preflight");
    xpc_object_t policy = xpc_dictionary_get_value(msg, "TCCD_MSG_MESSAGE_OPTION_REQUEST_PROMPT_POLICY_KEY");
    uint64_t prompt_policy = policy && xpc_get_type(policy) == XPC_TYPE_UINT64 ? xpc_uint64_get_value(policy) : 0;
    if (policy && prompt_policy == 2) preflight = true;
    char exe[512] = "?", bundle[256];
    if (pid <= 0 || proc_pidpath(pid, exe, sizeof exe) <= 0) snprintf(exe, sizeof exe, "pid:%d", pid);
    tc_bundle_of(pid, bundle, sizeof bundle);
    uint64_t value, reason; const char *why;
    int rec = service ? tc_find(exe, service) : -1;
    if (rec >= 0 && !tc_records[rec].bundle[0] && bundle[0])   /* answered before RunningBoard knew the pid: a reset finds it now */
        snprintf(tc_records[rec].bundle, sizeof tc_records[rec].bundle, "%s", bundle);
    if (service) tc_set_load();
    int set = service && tc_nset && bundle[0] ? tc_set_find(bundle, service) : -1;
    long subject;
    int kind = tc_subject(msg, pid, &subject);
    if (!service) { value = 0; reason = 1; why = "no-service"; }
    else if (tc_kit_job(pid, kind, subject, service)) { value = 2; reason = 4; why = "kit-job"; }
    else if (set >= 0) { value = tc_set[set].value; reason = 3; why = "device-privacy"; }
    else if (tc_granted(service)) { value = 2; reason = 5; why = "pre-granted"; }
    else if (rec >= 0) { value = tc_records[rec].value; reason = 2; why = "recorded"; }
    else if (preflight) { value = 1; reason = 0; why = "not-determined"; }
    else { value = tc_prompt_answer; reason = 2; why = "prompt-answered"; tc_record(exe, bundle, service, value); }
    if (tc_should_log(n))
        TC_LOG("request n=%lu pid=%d subject=%s%ld service=%s preflight=%d prompt_policy=%llu auth_value=%llu (%s) exe=%s bundle=%s\n",
               n, pid, kind == 0 ? "self:" : kind == 1 ? "token:" : "other:", subject, service ? service : "(none)", preflight,
               (unsigned long long)prompt_policy, (unsigned long long)value, why, exe, bundle[0] ? bundle : "-");
    if (!reply) return;
    xpc_dictionary_set_bool(reply, "result", value == 2 || value == 3);
    xpc_dictionary_set_bool(reply, "preflight_unknown", value == 1);
    xpc_dictionary_set_bool(reply, "restricted", false);
    xpc_dictionary_set_bool(reply, "do_not_cache", true);
    xpc_dictionary_set_uint64(reply, "auth_value", value);
    xpc_dictionary_set_uint64(reply, "auth_reason", reason);
    xpc_dictionary_set_uint64(reply, "auth_version", 1);
    xpc_connection_send_message(peer, reply);
    xpc_release(reply);
}

/* device privacy: value 2 (allowed) or 0 (denied) for bundle's service, or a reset (value < 0). 0 when it is kept, ENOTCONN when
 * this service is not running, or the error that kept the answer from being written. */
/* 1 when this host serves com.apple.tccd (host_scene.m's media follower: a launch with no TCC service imports nothing) */
__attribute__((visibility("default"))) int cv_tccd_stub_running(void) { return tc_started ? 1 : 0; }

__attribute__((visibility("default"))) int cv_tccd_stub_privacy(const char *bundle, const char *service, int value) {
    if (!tc_started) return ENOTCONN;
    if (!tc_set_path[0]) return ENOENT;   /* no device home: nothing could be kept, so nothing is changed */
    if (!bundle || !service || !*bundle || !*service || strlen(bundle) >= sizeof tc_set[0].bundle ||
        strlen(service) >= sizeof tc_set[0].service || (value != 2 && value != 0 && value >= 0)) return EINVAL;
    __block int rc = 0;
    dispatch_sync(tc_queue, ^{
        tc_set_load();
        int i = tc_set_find(bundle, service);
        if (value < 0) {
            if (i >= 0) tc_set[i] = tc_set[--tc_nset];
        } else {
            if (i < 0) {
                if (tc_nset >= TC_MAX_SET) { rc = ENOSPC; return; }
                i = (int)tc_nset++;
                snprintf(tc_set[i].bundle, sizeof tc_set[i].bundle, "%s", bundle);
                snprintf(tc_set[i].service, sizeof tc_set[i].service, "%s", service);
            }
            tc_set[i].value = (uint64_t)value;
        }
        rc = tc_set_save();
        if (rc) { tc_set_seen = false; tc_set_load(); }   /* not kept: the answers in force are the file's, as before */
        else if (value < 0)   /* kept */
            tc_forget(bundle, service);
        TC_LOG("privacy bundle=%s service=%s value=%d rc=%d answers=%u\n", bundle, service, value, rc, tc_nset);
    });
    return rc;
}

int cv_tccd_stub_start(mach_port_t (*copy_listener_port)(xpc_endpoint_t), mach_port_t *port) {
    if (!copy_listener_port || !port) return EINVAL;
    const char *ans = getenv("LINUX_DISPLAY_TCCD_PROMPT_ANSWER");
    tc_prompt_answer = ans && !strcmp(ans, "allowed") ? 2 : 0;
    const char *grants = getenv("LINUX_DISPLAY_TCCD_GRANTED");
    tc_parse_grants(grants ? grants : "kTCCServiceUbiquity,kTCCServiceLiverpool");
    const char *state = getenv("LINUX_DISPLAY_TCCD_STATE");
    tc_state_path = state && *state ? strdup(state) : NULL;
    unsetenv("LINUX_DISPLAY_TCCD_PROMPT_ANSWER"); unsetenv("LINUX_DISPLAY_TCCD_GRANTED"); unsetenv("LINUX_DISPLAY_TCCD_STATE");
    { /* the device home, as NSHomeDirectory() names it for this host */
        typedef CFURLRef (*home_fn)(void);   /* CoreFoundation exports it; not every SDK header declares it for iOS */
        home_fn home_of = (home_fn)dlsym(RTLD_DEFAULT, "CFCopyHomeDirectoryURL");
        __typeof__(&CFURLGetFileSystemRepresentation) path_of; __typeof__(&CFRelease) release;
        path_of = (__typeof__(path_of))dlsym(RTLD_DEFAULT, "CFURLGetFileSystemRepresentation");
        release = (__typeof__(release))dlsym(RTLD_DEFAULT, "CFRelease");
        CFURLRef home = home_of ? home_of() : NULL;
        char base[900] = "";
        bool got = home && path_of && path_of(home, true, (UInt8 *)base, sizeof base) && base[0] == '/';
        if (!got) {   /* the environment CoreFoundation reads it from */
            const char *env = getenv("CFFIXED_USER_HOME");
            if (!env || env[0] != '/') env = getenv("HOME");
            snprintf(base, sizeof base, "%s", env && env[0] == '/' ? env : "");
        }
        if (base[0] == '/') snprintf(tc_set_path, sizeof tc_set_path, "%s/Library/TCC/FrostlinePrivacy", base);
        if (home && release) release(home);
    }
    tc_peers_alive = xpc_array_create(NULL, 0);
    tc_queue = dispatch_queue_create("dev.frostline.display.tccd", DISPATCH_QUEUE_SERIAL);
    tc_listener = xpc_connection_create(NULL, tc_queue);
    if (!tc_listener) return ENOMEM;
    xpc_connection_set_event_handler(tc_listener, ^(xpc_object_t event) {
        if (xpc_get_type(event) != XPC_TYPE_CONNECTION) return;
        xpc_connection_t peer = (xpc_connection_t)event;
        unsigned long p = atomic_fetch_add(&tc_peers, 1) + 1;
        if (p > TC_MAX_PEERS) { TC_LOG("peer-refused n=%lu bound=%d\n", p, TC_MAX_PEERS); xpc_connection_cancel(peer); return; }
        xpc_array_append_value(tc_peers_alive, peer);
        xpc_connection_set_target_queue(peer, tc_queue);
        xpc_connection_set_event_handler(peer, ^(xpc_object_t message) {
            if (xpc_get_type(message) == XPC_TYPE_ERROR) {
                if (message == XPC_ERROR_CONNECTION_INVALID) TC_LOG("peer-closed pid=%d requests=%lu records=%u\n", tc_peer_pid(peer), tc_requests, tc_nrecords);
                return;
            }
            if (xpc_get_type(message) == XPC_TYPE_DICTIONARY) tc_handle(peer, message);
        });
        if (tc_should_log(p)) TC_LOG("peer n=%lu pid=%d\n", p, tc_peer_pid(peer));
        xpc_connection_resume(peer);
    });
    xpc_connection_resume(tc_listener);
    xpc_endpoint_t endpoint = xpc_endpoint_create(tc_listener);
    if (!endpoint) return EIO;
    mach_port_t right = copy_listener_port(endpoint);
    mach_port_type_t type = 0;
    if (!MACH_PORT_VALID(right) || mach_port_type(mach_task_self(), right, &type) || !(type & MACH_PORT_TYPE_SEND)) return EIO;
    *port = right;
    tc_started = true;
    TC_LOG("listening port=%u services=com.apple.tccd,com.apple.tccd.system prompt_answer=%s granted=%u privacy=%s\n", right,
           tc_prompt_answer == 2 ? "allowed" : "denied", tc_ngrants, tc_set_path[0] ? tc_set_path : "-");
    return 0;
}
