/* Derived from the existing server_init_fixture.m, retaining its exact genuine
 * Create/Open call shape. Adds checkpoints and live full-audit/generation checks.
 * See evidence/contract.json. SOURCE ONLY; never executed on the Mac.
 */
#ifndef CV_OWNED_SOURCE_INIT_CONTROL
#error "Controlled source-only initialization discriminator; explicit owner-only build required"
#endif
#include "owned_source_init_probe.h"
#include <CoreFoundation/CoreFoundation.h>
#include <mach/task_info.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

typedef struct __IOHIDEventSystem *CVHIDSystemRef;
extern CVHIDSystemRef IOHIDEventSystemCreate(CFAllocatorRef);
/* Reconstructed GP ABI from pinned code, identical to existing init fixture.
 * NULL callback/target/refcon; no callable event-callback ABI is asserted. */
extern Boolean IOHIDEventSystemOpen(CVHIDSystemRef, void *, void *, void *, uint32_t);
static atomic_flag attempted = ATOMIC_FLAG_INIT;

static void row(const struct cv_owned_source_probe_inputs *in, const char *stage,
                int code, int created, int opened, const audit_token_t *audit,
                uint64_t generation) {
 char b[1024];
 int n = snprintf(b, sizeof(b),
  "{\"kind\":\"owned-software-hid-init-discriminator\",\"stage\":\"%s\",\"code\":%d,"
  "\"created\":%s,\"opened\":%s,\"generation\":%llu,"
  "\"audit_words\":[%u,%u,%u,%u,%u,%u,%u,%u],"
  "\"metadata_observed\":false,\"service_id\":null,\"source32\":null,\"properties\":null,"
  "\"registered\":false,\"discovered\":false,\"classified\":false,"
  "\"actual_input\":false,\"ui_passed\":false,\"presentation_passed\":false,\"tap\":false}",
  stage, code, created ? "true" : "false", opened ? "true" : "false",
  (unsigned long long)generation,
  audit->val[0], audit->val[1], audit->val[2], audit->val[3],
  audit->val[4], audit->val[5], audit->val[6], audit->val[7]);
 if (n <= 0 || (size_t)n >= sizeof(b)) _exit(74);
 in->emit_json(in->context, b, (size_t)n);
}
static int same_live(const struct cv_owned_source_probe_inputs *in,
                     const audit_token_t *actual, uint64_t expected, uint64_t *observed) {
 audit_token_t lease = {{0}};
 uint64_t generation = 0;
 if (in->read_live_lease(in->context, &lease, &generation) || !generation ||
     (expected && generation != expected) || memcmp(&lease, actual, sizeof(lease))) return 0;
 *observed = generation;
 return 1;
}
int cv_owned_source_init_probe(const struct cv_owned_source_probe_inputs *in) {
 if (!in || !in->read_live_lease || !in->emit_json) return CV_SOURCE_PROBE_INVALID;
 if (atomic_flag_test_and_set_explicit(&attempted, memory_order_relaxed)) return CV_SOURCE_PROBE_REUSED;
 audit_token_t actual = {{0}};
 mach_msg_type_number_t n = TASK_AUDIT_TOKEN_COUNT;
 kern_return_t kr = task_info(mach_task_self(), TASK_AUDIT_TOKEN, (task_info_t)&actual, &n);
 if (kr || n != TASK_AUDIT_TOKEN_COUNT || actual.val[5] != (uint32_t)getpid()) {
  row(in, "stop-self-audit", (int)kr, 0, 0, &actual, 0);
  return CV_SOURCE_PROBE_AUDIT;
 }
 uint64_t generation = 0, observed = 0;
 if (!same_live(in, &actual, 0, &generation)) {
  row(in, "stop-independent-lease", CV_SOURCE_PROBE_LEASE, 0, 0, &actual, 0);
  return CV_SOURCE_PROBE_LEASE;
 }
 row(in, "lease-before-create", 0, 0, 0, &actual, generation);
 row(in, "enter-genuine-create", 0, 0, 0, &actual, generation);
 CVHIDSystemRef system = IOHIDEventSystemCreate(kCFAllocatorDefault);
 row(in, "return-genuine-create", 0, system != NULL, 0, &actual, generation);
 if (!same_live(in, &actual, generation, &observed)) {
  row(in, "stop-lease-after-create", CV_SOURCE_PROBE_LEASE, system != NULL, 0, &actual, generation);
  return CV_SOURCE_PROBE_LEASE;
 }
 row(in, "lease-after-create", 0, system != NULL, 0, &actual, generation);
 if (!system) {
  row(in, "stop-create-null-suberror-unexposed", CV_SOURCE_PROBE_CREATE_NULL, 0, 0, &actual, generation);
  return CV_SOURCE_PROBE_CREATE_NULL;
 }
 /* Independent live lease again immediately before the second private call. */
 if (!same_live(in, &actual, generation, &observed)) {
  row(in, "stop-lease-before-open", CV_SOURCE_PROBE_LEASE, 1, 0, &actual, generation);
  return CV_SOURCE_PROBE_LEASE;
 }
 row(in, "lease-before-open", 0, 1, 0, &actual, generation);
 row(in, "enter-genuine-open", 0, 1, 0, &actual, generation);
 Boolean opened = IOHIDEventSystemOpen(system, NULL, NULL, NULL, 0);
 row(in, "return-genuine-open", 0, 1, opened != 0, &actual, generation);
 if (!same_live(in, &actual, generation, &observed)) {
  row(in, "stop-lease-after-open", CV_SOURCE_PROBE_LEASE, 1, opened != 0, &actual, generation);
  return CV_SOURCE_PROBE_LEASE;
 }
 row(in, "lease-after-open", 0, 1, opened != 0, &actual, generation);
 if (!opened) {
  row(in, "stop-open-false-suberror-unexposed", CV_SOURCE_PROBE_OPEN_FALSE, 1, 0, &actual, generation);
  return CV_SOURCE_PROBE_OPEN_FALSE;
 }
 row(in, "stop-init-only-no-source-claim", CV_SOURCE_PROBE_BOUNDARY, 1, 1, &actual, generation);
 return CV_SOURCE_PROBE_BOUNDARY;
}
