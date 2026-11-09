#ifndef CV_KEYBOARD_SERVICE_H
#define CV_KEYBOARD_SERVICE_H
#include "../arm-hid-delivery/hid_delivery.h"
/* Default-off SAME existing HID domain. Reuses input lease/log/lifetime
 * contracts; policy/host-binding callbacks are ignored, never altered.
 * Eight independently owned peers maximum, one full child/lifetime/store.
 * Every peer owns its BOOL subscription, serial queue, audit and close state.
 * configure never activates; listener owns failed incoming connections.
 * All C exports contain ObjC exceptions. Sync refusal records a stage,
 * invalidates and returns nil (failure only), never throws from the target.
 * No callbacks: registry is immutable and no sources can register. */
int cv_keyboard_service_create(const struct cv_hid_delivery_inputs *, void **);
int cv_keyboard_service_load(void *);
int cv_keyboard_service_configure(void *, void *, const audit_token_t *);
void cv_keyboard_service_close(void *);
void cv_keyboard_service_release(void *);
#endif
