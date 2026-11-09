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

#endif
