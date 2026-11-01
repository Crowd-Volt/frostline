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
    /* Optional Manager input enabling pending deferring-rule registration.
     * Called with retained_provider_owner, the live full child audit and its
     * generation, never under the Manager lock. Success (0): *retained_binding
     * is a +1 immutable NSDictionary copied from the provider's ACTUAL owned
     * host scene and display (CV_HID_BINDING_* keys below), with full audit and
     * lease generation rechecked before and after the copy. Failure leaves it
     * NULL. Missing callback keeps the original submitRuleChanges: refusal. */
    int (*copy_host_binding)(void *provider, const audit_token_t *child,
                             uint64_t generation, void **retained_binding);
};
/* Binding keys. Strings are copies of genuine getter results; absent values
 * are omitted, never defaulted. canonical_scene_token is the genuine
 * FBSSceneIdentityToken stringRepresentation made by the genuine factory from
 * the provider's own workspace listener endpoint and the frozen host identity;
 * when it cannot be made, canonical_scene_token_errno says why. */
#define CV_HID_BINDING_GENERATION @"generation"
#define CV_HID_BINDING_SCENE_IDENTIFIER @"scene_identifier"
#define CV_HID_BINDING_WORKSPACE_IDENTIFIER @"internal_workspace_identifier"
#define CV_HID_BINDING_DISPLAY_HARDWARE_IDENTIFIER @"display_hardware_identifier"
#define CV_HID_BINDING_CANONICAL_SCENE_TOKEN @"canonical_scene_token"
#define CV_HID_BINDING_CANONICAL_SCENE_TOKEN_ERRNO @"canonical_scene_token_errno"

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
/* Pending deferring-rule registration (only when copy_host_binding is set):
 * after the existing full peer audit + live generation checks, a complete
 * contentsMask==2 transaction replaces THIS client's deferring category with
 * validated actual immutable rules, stored PENDING. Nothing is routed, no
 * observation/resolution/callback is produced, oneway submit stays unanswered,
 * and close retires the per-client registry. Every unsupported shape keeps
 * the original refusal and close. Policy observations are not changed. */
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
