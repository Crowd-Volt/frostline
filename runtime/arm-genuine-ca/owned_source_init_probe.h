#ifndef CV_OWNED_SOURCE_INIT_PROBE_H
#define CV_OWNED_SOURCE_INIT_PROBE_H
#include <mach/mach.h>
#include <stddef.h>
#include <stdint.h>

/* FALLBACK discriminator only. No source registration, discovery or events.
 * Owner must call this in ONE fresh controlled worker, with its dedicated owned parent registry in a fresh
 * private prefix; no successful check-in/discovery is required. Never call in the active transport process.
 * Whole worker/process group MUST be under the Linux <=25s SIGKILL watchdog.
 * read_live_lease is the existing owner's independent live lease callback, NOT
 * a snapshot synthesized from this worker's task_info result. This worker must
 * itself be the actual admitted child named by that lease.
 * emit_json must synchronously copy one bounded row and must not call Apple or
 * reenter this function. Keep owner/transport locks out of genuine calls.
 */
struct cv_owned_source_probe_inputs {
 int (*read_live_lease)(void *context, audit_token_t *audit, uint64_t *generation);
 void (*emit_json)(void *context, const char *bytes, size_t length);
 void *context;
};
enum cv_owned_source_probe_stop {
 CV_SOURCE_PROBE_INVALID = 64,
 CV_SOURCE_PROBE_REUSED = 65,
 CV_SOURCE_PROBE_AUDIT = 66,
 CV_SOURCE_PROBE_LEASE = 67,
 CV_SOURCE_PROBE_CREATE_NULL = 68,
 CV_SOURCE_PROBE_OPEN_FALSE = 69,
 CV_SOURCE_PROBE_BOUNDARY = 78 /* init returned; discovery still unimplemented */
};
/* Always stops. CV_SOURCE_PROBE_BOUNDARY is NOT success, classification, or
 * permission to continue. No private object memory is read or modified.
 * Do not call close/release/retry after this function: exit the fresh worker.
 * OS process teardown owns cleanup; genuine teardown could block as well.
 */
int cv_owned_source_init_probe(const struct cv_owned_source_probe_inputs *inputs);
#endif
