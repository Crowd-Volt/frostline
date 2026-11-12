#ifndef CV_IOHID_TOUCH_INJECTOR_H
#define CV_IOHID_TOUCH_INJECTOR_H

#include "iohid_transport.h"

/* Starts one detached, finite request consumer. The app-side observer may
 * publish exactly one context-bound point to /frames/frostline-touch-request.bin.
 * The consumer turns that point into a genuine digitizer down/up pair and
 * publishes both events through cv_iohid_transport_publish. */
int cv_iohid_touch_injector_start(struct cv_iohid_transport *transport,
    int (*read_live_lease)(void *, audit_token_t *, uint64_t *), void *lease_context,
    void (*record_json)(void *, const char *, size_t), void *record_context);

/* lab 2 C69: event routing by scene. Without a router (or when it answers nonzero) every plan goes to the app's transport,
 * exactly as before. With one, a plan with a touch-down is routed by the hit test at its first down point (the process
 * owning the topmost scene there), and a key-only plan goes to the keyboard focus (the last touched scene's process). The
 * router fills the transport, its lease and the CA context to carry; dx/dy move every point into that context's space. */
struct cv_iohid_route {
    struct cv_iohid_transport *transport;
    int (*read_live_lease)(void *, audit_token_t *, uint64_t *);
    void *lease_context;
    uint32_t context_id;
    double dx, dy;
    long pid;
    const char *why;
};
typedef int (*cv_iohid_router)(double x, double y, int key_only, uint32_t app_context, struct cv_iohid_route *out);
void cv_iohid_touch_injector_set_router(cv_iohid_router router);

/* C124: rebuild a decoded single-contact digitizer or keyboard event through the normal authenticated input path. */
int cv_iohid_touch_injector_dispatch_decoded(const void *event);

#endif
