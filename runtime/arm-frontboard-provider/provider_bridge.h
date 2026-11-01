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
    void (*record_json)(void *, const char *, size_t);
    void *owner;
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
void cv_provider_bridge_close(void *);
void cv_provider_bridge_release(void *);
#ifdef __cplusplus
}
#endif
#endif
