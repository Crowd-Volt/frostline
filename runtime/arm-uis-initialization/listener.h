#ifndef ARM_UIS_INITIALIZATION_LISTENER_H
#define ARM_UIS_INITIALIZATION_LISTENER_H

#include <mach/mach.h>
#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>
#include <xpc/xpc.h>

#ifdef __cplusplus
extern "C" {
#endif

struct arm_uis_listener_inputs {
    const char *board_services_path, *uikit_services_path;
    uint32_t framebuffer_width, framebuffer_height, framebuffer_scale;
    int fresh_provider_namespace;
    /* Return zero and copy the frozen independently observed kernel token.
     * The owner must check its real still-owned Linux child PID/lifetime when
     * capturing it, and never obtain it from an RPC dictionary or this peer. */
    int (*read_owned_child_audit)(void *owner, audit_token_t *token);
    /* Existing root-owned dlsym/dladdr/code-byte-pinned 4sim export. Returns
     * its owned send right, or MACH_PORT_NULL. The wrapper never substitutes
     * another endpoint/port when the real library endpoint is unavailable. */
    mach_port_t (*copy_listener_port)(xpc_endpoint_t endpoint);
    void (*record_json)(void *owner, const char *bytes, size_t length);
    void *owner;
    /* Optional same-domain workspace service; all-zero preserves UIS mode.
     * Invoked with no listener monitor held. frontboard_owner is a retained
     * Objective-C bridge object, additionally retained by this listener until
     * deallocation so concurrent close cannot dangle an in-flight callback. */
    int (*frontboard_configure)(void *, void *, const audit_token_t *);
    int (*frontboard_configure_secondary)(void *, void *, const audit_token_t *); /* C123: opt-in top-level app */
    int (*frontboard_authorize_secondary_open)(void *, const audit_token_t *); /* opt-in foreground secondary app view-service open */
    void (*frontboard_close)(void *);
    void *frontboard_owner;
    /* Optional separate-domain HID transport/refusal target. All zero preserves
     * existing UIS/workspace setup. Owner is retained until listener release. */
    int (*hid_configure)(void *, void *, const audit_token_t *);
    void (*hid_close)(void *);
    void *hid_owner;
    /* Optional second service of that SAME HID domain: BKHIDEventDeliveryObserver.
     * Requires the hid_* triple. Its own role target/accept state/close; the
     * genuine BS endpoint must name the Manager's root port in this task or
     * start refuses with the named stage. Owner retained until listener release. */
    int (*hid_observer_configure)(void *, void *, const audit_token_t *);
    void (*hid_observer_close)(void *);
    void *hid_observer_owner;
    /* Optional BKKeyboardService on the SAME HID root. Own registry/peers;
     * requires existing HID triple. Owner retained through listener close. */
    int (*keyboard_configure)(void *, void *, const audit_token_t *);
    void (*keyboard_close)(void *);
    void *keyboard_owner;
    /* lab 2 C18: optional FrontBoard open-application service (com.apple.frontboard.open, FBSOpenApplicationService) in its own
     * process-local domain, for hosted daemons (lsd opens URLs and apps through it). Invoked with the frontboard_owner and the URL
     * text of an open request for the hosted application's own bundle; returns 0 when an open-URL action was sent to its scene.
     * NULL = no open-application listener. */
    int (*frontboard_open_url)(void *, const char *);
    /* Optional URL delivery to the authenticated scene of a hosted application job. */
    int (*frontboard_open_job_url)(void *, long, const char *);
    /* lab 3 v75 (L3-0387): optional. Writes the identifier of the legacy scene the host will create for the next app child
     * (the same string the provider bridge assigns, cv_provider_bridge_scene_identifier) into buf; 0 on success. With it the
     * initialization context carries that scene's identity token as its defaultSceneToken, as FrontBoard's does. NULL = no
     * token (the context as before). Invoked with frontboard_owner and no listener monitor held. */
    int (*default_scene_identifier)(void *, char *buf, size_t size);
};

/* Call after the actual provider bootstrap/CA endpoints are live, before the
 * app is launched. On success retain owner_out until the finite provider ends,
 * and publish send_right_out only under the exact supported bootstrap name.
 * The returned send right is owned by the opaque owner: do not deallocate it.
 * Root owns mode exclusivity and must retire bootstrap admission before stop.
 */
int arm_uis_listener_start(const struct arm_uis_listener_inputs *inputs,
                           void **owner_out, mach_port_t *send_right_out);
void arm_uis_listener_stop(void *owner);
/* Borrowed owner-bound send right; publish ONLY at the exact HID Mach name. */
mach_port_t arm_uis_listener_hid_port(void *owner);
/* +1 genuine endpoint of the same-domain WORKSPACE service listener
 * (com.apple.frontboard.workspace-service), never the UIS endpoint, or NULL
 * when host-scene mode is off/closed. Release with CFRelease. Read-only use:
 * the genuine FBSSceneIdentityToken factory input for HID scene binding. */
void *arm_uis_listener_copy_scene_endpoint(void *owner);
/* Host-scene opt-in only: start defers UIKitServices until domain publication.
 * Invoke after bootstrap admission and before provider_bridge_load/app exec. */
int arm_uis_listener_load_uikit_services(void *owner);
/* lab 2 C18: send right of the open-application listener's root endpoint, or MACH_PORT_NULL. */
mach_port_t arm_uis_listener_open_port(void *owner);
/* lab 2 C64: send right of the view-service UIS listener's endpoint (viewsvc), or MACH_PORT_NULL. */
mach_port_t arm_uis_listener_view_service_port(void *owner);

/* Pure capture helper for the existing registry's successfully decoded exact
 * routine-804 FrontBoard lookup. Pass the actual complete received buffer
 * including the kernel audit trailer and the actual child PID published by
 * linux_child's parent. Freeze the first token per owned-child lifetime;
 * later differing tokens must refuse. Does not read any attached address.
 */
int arm_uis_capture_bootstrap_audit(const void *received, size_t length,
                                   uint32_t decoded_routine, const char *decoded_name,
                                   pid_t actual_owned_child, audit_token_t *token_out);

#ifdef __cplusplus
}
#endif
#endif
