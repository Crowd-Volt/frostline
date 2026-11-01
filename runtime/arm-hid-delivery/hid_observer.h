#ifndef CV_HID_OBSERVER_REFUSAL_H
#define CV_HID_OBSERVER_REFUSAL_H
#include "hid_delivery.h"

/* Source-only observer target. Reuse the shared cv_hid_delivery_inputs.
 * Integrator supplies -I runtime/arm-hid-delivery (or colocates this module).
 * One owner has its own observer reservation/connection/queue/audit/generation;
 * it does not reserve the manager connection or create a service/port/domain.
 * Inputs/retained_provider_owner have the same lifetime contract as delivery.
 * create authenticates/copies paths; load uses genuine pinned runtime classes
 * and protocols without instantiating BKSHIDEventObserver/sharedInstance.
 * configure accepts one UNACTIVATED genuine BS connection and independently
 * frozen complete child token. Caller serializes lifetime and owns activation,
 * failed incoming-connection invalidation and genuine service endpoint rights.
 * Only setObservesDeferringResolutions:(NSNumber *) is implemented: validates
 * the admitted currentContext/full audit/live generation before and after the
 * optional copy_policy_observations callback, consumes its +1 immutable NSSet,
 * then commits the per-client BOOL under lock. No provider callout holds that
 * lock. Repeated enable/disable works; close clears the subscription. Missing
 * store, invalid input, nonempty/unqualified state or validation failure closes
 * and throws CVHIDObserverSubscriptionRefused, never returns nil/empty as error.
 * Success returns the actual Manager snapshot, not a wire-delivery claim.
 * setObservesDeferringChainIdentities: remains unsupported, closes and throws
 * CVHIDObserverUnsupportedSemanticOperation. Neither setter is oneway. A named
 * refusal exception may terminate the provider. No client callbacks are sent.
 * retire_admission withdraws the existing HID name; it must be idempotent and
 * safe alongside the independent manager owner. No actual input is provided. */
#ifdef __cplusplus
extern "C" {
#endif
int cv_hid_observer_create(const struct cv_hid_delivery_inputs *inputs, void **owner);
int cv_hid_observer_load(void *owner);
int cv_hid_observer_configure(void *owner, void *connection, const audit_token_t *child);
void cv_hid_observer_close(void *owner);
void cv_hid_observer_release(void *owner);
#ifdef __cplusplus
}
#endif
#endif
