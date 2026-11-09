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
 *   - a service in the pre-granted set (default kTCCServiceUbiquity, kTCCServiceLiverpool: iCloud document and CloudKit
 *     access, which iOS does not prompt for) is allowed;
 *   - any other service is "not determined" (auth_value 1, preflight_unknown) until a prompting request asks for it;
 *   - a prompting request records the configured prompt answer (default denied: the automated user declines every
 *     prompt; LINUX_DISPLAY_TCCD_PROMPT_ANSWER=allowed flips it) for that executable and service, and every later
 *     preflight or request in this run returns the recorded answer ("persist per app run": the table lives as long as
 *     this DisplayHost, one app run). Answers are also appended to LINUX_DISPLAY_TCCD_STATE (a run-directory file).
 *   - do_not_cache is always set, so the client never caches an unknown across a recorded answer.
 *   - every other "function" gets an empty reply when one is expected, logged by name.
 * Bounded logging: the first 64 requests (with the request shape), then every power of two.
 * Opt-in: run.py --tccd-stub (env LINUX_DISPLAY_TCCD_STUB=1, ARM_TCCD_STUB). */
#include <xpc/xpc.h>
#include <dispatch/dispatch.h>
#include <mach/mach.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>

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
static struct { char exe[512]; char service[128]; uint64_t value; } tc_records[TC_MAX_RECORDS];
static unsigned tc_nrecords;
static char tc_grants[TC_MAX_GRANTS][128];
static unsigned tc_ngrants;
static uint64_t tc_prompt_answer = 0;   /* 0 denied, 2 allowed */
static const char *tc_state_path;
static xpc_object_t tc_peers_alive;     /* keeps accepted peers alive until they close */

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

static void tc_record(const char *exe, const char *service, uint64_t value) {
    int i = tc_find(exe, service);
    if (i < 0) {
        if (tc_nrecords >= TC_MAX_RECORDS) { TC_LOG("record-table-full service=%s\n", service); return; }
        i = (int)tc_nrecords++;
        snprintf(tc_records[i].exe, sizeof tc_records[i].exe, "%s", exe);
        snprintf(tc_records[i].service, sizeof tc_records[i].service, "%s", service);
    }
    tc_records[i].value = value;
    if (tc_state_path) {
        FILE *f = fopen(tc_state_path, "a");
        if (f) { fprintf(f, "{\"exe\":\"%s\",\"service\":\"%s\",\"auth_value\":%llu}\n", exe, service, (unsigned long long)value); fclose(f); }
    }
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
    char exe[512] = "?";
    if (pid <= 0 || proc_pidpath(pid, exe, sizeof exe) <= 0) snprintf(exe, sizeof exe, "pid:%d", pid);
    uint64_t value, reason; const char *why;
    int rec = service ? tc_find(exe, service) : -1;
    if (!service) { value = 0; reason = 1; why = "no-service"; }
    else if (tc_granted(service)) { value = 2; reason = 5; why = "pre-granted"; }
    else if (rec >= 0) { value = tc_records[rec].value; reason = 2; why = "recorded"; }
    else if (preflight) { value = 1; reason = 0; why = "not-determined"; }
    else { value = tc_prompt_answer; reason = 2; why = "prompt-answered"; tc_record(exe, service, value); }
    if (tc_should_log(n))
        TC_LOG("request n=%lu pid=%d service=%s preflight=%d prompt_policy=%llu auth_value=%llu (%s) exe=%s\n", n, pid,
               service ? service : "(none)", preflight, (unsigned long long)prompt_policy, (unsigned long long)value, why, exe);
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

int cv_tccd_stub_start(mach_port_t (*copy_listener_port)(xpc_endpoint_t), mach_port_t *port) {
    if (!copy_listener_port || !port) return EINVAL;
    const char *ans = getenv("LINUX_DISPLAY_TCCD_PROMPT_ANSWER");
    tc_prompt_answer = ans && !strcmp(ans, "allowed") ? 2 : 0;
    const char *grants = getenv("LINUX_DISPLAY_TCCD_GRANTED");
    tc_parse_grants(grants ? grants : "kTCCServiceUbiquity,kTCCServiceLiverpool");
    const char *state = getenv("LINUX_DISPLAY_TCCD_STATE");
    tc_state_path = state && *state ? strdup(state) : NULL;
    unsetenv("LINUX_DISPLAY_TCCD_PROMPT_ANSWER"); unsetenv("LINUX_DISPLAY_TCCD_GRANTED"); unsetenv("LINUX_DISPLAY_TCCD_STATE");
    tc_peers_alive = xpc_array_create(NULL, 0);
    tc_queue = dispatch_queue_create("com.rowan.display.tccd", DISPATCH_QUEUE_SERIAL);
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
    TC_LOG("listening port=%u services=com.apple.tccd,com.apple.tccd.system prompt_answer=%s granted=%u\n", right,
           tc_prompt_answer == 2 ? "allowed" : "denied", tc_ngrants);
    return 0;
}
