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
    /* Actual retained Objective-C provider owner, keeps callback state alive. */
    void *retained_provider_owner;
};

/* create hashes/copies all paths and retains the real provider; loads nothing.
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
void cv_hid_delivery_close(void *);
void cv_hid_delivery_release(void *);
#endif
