#ifndef CV_KEYBOARD_CLIENT_PROBE_H
#define CV_KEYBOARD_CLIENT_PROBE_H
#include <mach/mach.h>
#include <stddef.h>
#include <stdint.h>
/* Adapt existing controlled worker lease+emit callbacks, not the app. Parent
 * remains authority for all eight child audit words and live generation.
 * One fresh process, Linux whole-group hardstop <=25s is mandatory. Probe
 * installs a 20s SIGALRM hard exit before any genuine operation. */
struct cv_keyboard_probe_inputs {
    const char *back_board_services_path;
    int (*read_live_lease)(void *,audit_token_t *,uint64_t *);
    void (*emit_json)(void *,const char *,size_t);
    void *context;
};
/* 0 means genuine client returned an immutable zero-device array ONLY.
 * Parent must separately match provider endpoint + full audit/generation +
 * enabled/disabled registry snapshots before classifying the control green. */
int cv_keyboard_client_probe(const struct cv_keyboard_probe_inputs *);
#endif
