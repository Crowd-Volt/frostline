#ifndef CV_HID_DELIVERY_REFUSAL_H
#define CV_HID_DELIVERY_REFUSAL_H
#include <mach/mach.h>
#include <stddef.h>
#include <stdint.h>

/* Source candidate only. No listener, port, bootstrap encoder, event source,
 * focus policy, or synthetic HID state is implemented here. The existing
 * arm-uis-initialization listener owns the separate anonymous BS transport. */
struct cv_hid_delivery_inputs {
    const char *base_board_path, *board_services_path, *back_board_services_path;
    /* Return the live EXISTING provider generation after independently checking
     * its full child token, resource rights and lifetime. Never trust an RPC
     * dictionary, PID alone, or peer-provided lease. Called without our lock. */
    int (*read_live_lease)(void *, const audit_token_t *, uint64_t *);
    /* Retires ONLY com.apple.backboard.hid-services.xpc admission. */
    void (*retire_admission)(void *);
    void (*record_json)(void *, const char *, size_t);
    void *owner;
    /* Borrowed actual Objective-C provider pointer. create takes its own strong
     * retain; it does not consume the caller's ownership. release drops that
     * retain. This provider must own the state addressed by borrowed owner. */
    void *retained_provider_owner;
    /* Optional readonly Observer input. Borrowed owner/child; generation must
     * match the independently authenticated live provider lease. No callout
     * runs under the Observer lock. Success (0): *retained_snapshot is a +1
     * immutable NSSet copied from the actual Manager-owned policy store.
     * Failure (errno): *retained_snapshot is NULL, never an empty/nil success.
     * Receiver consumes exactly once with __bridge_transfer/CFBridgingRelease,
     * even for an unexpected error+object. Caller serializes callback-owner
     * lifetime; retained_provider_owner keeps provider callback state alive.
     * Missing callback refuses the operation; it never supplies a fallback. */
    int (*copy_policy_observations)(void *owner, const audit_token_t *child,
                                    uint64_t generation, void **retained_snapshot);
};

/* create borrows inputs, hashes/copies all paths and retains the real provider;
 * on success returns a +1 opaque handle, balanced by release; loads nothing.
 * load uses normal dlopen, checks mapped files, method origins/code and ABIs;
 * call only after the existing bootstrap/CA/UIS domains are live. It never
 * instantiates BKSHIDEventDeliveryManager or calls its sharedInstance. */
int cv_hid_delivery_create(const struct cv_hid_delivery_inputs *, void **);
int cv_hid_delivery_load(void *);
/* One unactivated genuine accepted BS connection and actual frozen child token.
 * Listener owns activation. First semantic operation retires admission and
 * invalidates this connection; oneway has no reply. Sync queries throw after
 * invalidation so they cannot manufacture a nil/string answer. */
int cv_hid_delivery_configure(void *, void *, const audit_token_t *);
/* Borrowed Manager handle and child. Caller must protect handle lifetime
 * against release. Requires loaded/notclosed Manager + live full-child lease
 * before/after copy; binds the fresh store to that child/generation on first
 * authenticated read (no Manager connection is required). Different/stale
 * identities, unsupported/nonempty stores, and absent state fail explicitly.
 * Same +1 immutable NSSet / NULL-on-error contract as the callback above.
 * No rule acceptance, mutation, or application is performed. */
int cv_hid_delivery_copy_policy_observations(void *manager, const audit_token_t *child,
                                            uint64_t generation, void **retained_snapshot);
void cv_hid_delivery_close(void *);
void cv_hid_delivery_release(void *);
#endif
