#ifndef CV_FRONTBOARD_PROVIDER_BRIDGE_H
#define CV_FRONTBOARD_PROVIDER_BRIDGE_H
#include <mach/mach.h>
#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>
#ifdef __cplusplus
extern "C" {
#endif

/* Snapshot of the EXISTING display.c owner's allocations. No pointers into
 * Apple objects. The owner retains the mapping/rights until process exit and
 * retires admission/generation before listener stop. FD remains open only in
 * this opt-in. The concrete producer is included in the display.c proposal. */
struct cv_provider_resource {
    int framebuffer_fd;
    void *framebuffer_address;
    size_t framebuffer_bytes, row_bytes;
    uint32_t width, height, scale, display_id, provider_pid;
    uint64_t generation;
    mach_port_t registry, bks, ca, workspace;
    uintptr_t mode_address;
    size_t mode_allocation_bytes;
    char display_uuid[37];
    /* Genuine QuartzCore server mode: no synthetic mode page/UUID; the server's
     * own registered virtual display name is the expected main-display name. */
    int genuine_ca_server;
    char genuine_display_name[128];
};
enum cv_provider_image {
    CV_IMAGE_BASEBOARD, CV_IMAGE_BOARDSERVICES, CV_IMAGE_FRONTBOARDSERVICES,
    CV_IMAGE_QUARTZCORE, CV_IMAGE_UIKITSERVICES, CV_IMAGE_UIKITCORE,
    CV_IMAGE_COUNT
};
struct cv_provider_bridge_inputs {
    const char *image_paths[CV_IMAGE_COUNT];
    int (*read_resource)(void *, struct cv_provider_resource *);
    int (*read_owned_child_audit)(void *, audit_token_t *);
    int (*read_scene_child_audit)(void *, long, audit_token_t *); /* C123: optional per-application authority */
    int (*may_present_child)(void *, long); /* C123: the foreground display grant */
    void (*record_json)(void *, const char *, size_t);
    void *owner;
    /* Optional first-frame lease (both NULL = off; both or neither). The owner
     * takes the lease/retirement lock, validates the full independently
     * captured child audit, live generation and framebuffer FD/mmap identity
     * against expected, calls copy EXACTLY ONCE synchronously and returns its
     * result. copy makes no Apple call. Never retained or scheduled. Retirement
     * of the generation serializes against copy through the same lock. */
    int (*with_lease)(void *owner, const struct cv_provider_resource *expected,
                      const audit_token_t *child,
                      int (*copy)(void *context, const struct cv_provider_resource *live),
                      void *context);
    /* Borrowed +0 genuine CA owner (CVGenuineCAOutput) retained by the C owner
     * until process exit. The bridge retains it again for its own lifetime. */
    void *genuine_ca_owner;
    /* Required with the first-frame lease: independently arm an unblockable
     * process hard stop before private calls, then disarm on EVERY return or
     * exception. seconds is 1..25; production uses 25 (inside the <=30s
     * module contract). Arm failure forbids rendering. Cancel failure
     * terminates only this owned provider; it cannot grant frame credit. */
    int (*arm_render_watchdog)(void *owner, uint32_t seconds, int *timer);
    void (*disarm_render_watchdog)(void *owner, int timer);
};
/* Hash all six inputs before the listener loads BoardServices/UIKitServices.
 * Copies paths, retains a real owner object, loads no Apple framework. */
int cv_provider_bridge_create(const struct cv_provider_bridge_inputs *, void **);
/* ONLY after registry/CA responders and the UIS+workspace SAME-domain listener
 * are live and published at the existing exact bootstrap name. No listener
 * monitor may surround this call. Self-init refusals are fatal, never bypassed. */
int cv_provider_bridge_load(void *);
/* These implement the listener's optional callbacks, not unimplemented hooks.
 * Borrowed connection is an unactivated genuine BSServiceConnection. */
int cv_provider_bridge_configure(void *, void *, const audit_token_t *);
/* lab 2 C184: app_executable (may be NULL) = the app whose Info.plist gives the new scene its launch orientation; NULL = the
 * process's (C90) */
int cv_provider_bridge_configure_secondary(void *, void *, const audit_token_t *, const char *, void **);
void cv_provider_bridge_close(void *);
/* lab 2 C18: deliver an open-URL action to the hosted scene (FrontBoard's openApplication with a payload URL). */
int cv_provider_bridge_open_url(void *, const char *);
int cv_provider_bridge_open_job_url(void *, const audit_token_t *, const char *);
int cv_provider_bridge_send_actions(void *, void *);   /* lab 2 C51: (bridge, NSSet of scene actions) */
int cv_provider_bridge_set_foreground(void *, int, const char *);   /* lab 2 C106: (bridge, foreground, why) */
int cv_provider_bridge_set_deactivation(void *, unsigned long long, int, const char *);   /* lab 2 t120: (bridge, reason mask, on, why) */
int cv_provider_bridge_starting(void *);   /* 1: its app has no scene yet, or was not told that it is active */
void *cv_provider_bridge_copy_scene_settings(void *);   /* +1: the scene settings the app has now, or NULL */
/* Read-only HID binding of the bound host scene (host_scene.h). Borrowed
 * bridge, child and provider-owned workspace listener endpoint (may be NULL:
 * the canonical token is then reported unavailable). Requires the bridge's
 * retained lease to hold exactly this child and generation before and after.
 * Success (0) returns a +1 immutable NSDictionary through out; failure NULL. */
int cv_provider_bridge_copy_hid_binding(void *bridge, const audit_token_t *child, uint64_t generation,
                                        void *workspace_endpoint, void **out);
void cv_provider_bridge_release(void *);
/* lab 3 v75 (L3-0387): the identifier of the host's legacy scene for provider pid and resource generation (the format the
 * bridge assigns); 0, or ENOSPC when buf is too small. */
int cv_provider_bridge_scene_identifier(uint32_t provider_pid, uint64_t generation, char *buf, size_t size);
#ifdef __cplusplus
}
#endif
#endif
