#ifndef CV_GENUINE_CA_STARTUP_H
#define CV_GENUINE_CA_STARTUP_H
#include <mach/mach.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/* All descriptor values come from actual registered virtual-display getters.
 * server_port is a BORROWED send+receive name: bootstrap transfers COPY_SEND;
 * the genuine server alone receives. No synthetic mode pointer/UUID supplied. */
struct cv_gca_startup_result {
    mach_port_t server_port;
    uint32_t display_id,width,height;
    double scale,bounds[4]; /* x,y,w,h in real virtual-display coordinates */
    char name[128];
};
/* Fresh provider, exclusive CA init, BEFORE UIS/UIKit context initialization
 * and before any app exists. *retained_owner must start NULL. Success means
 * receiver running + real virtual display registered + scoped local flag gone.
 * It allocates NO provider host context/buffer and requires NO FBS consumer.
 * Owner holds returned opaque retain until process exit; no receiver teardown.
 * Any failure is fatal to this fresh provider, never fallback to ca_main.
 * App launch MUST fresh-exec with CA_FORCE_LOCAL_SERVER ABSENT; fork-only
 * inherits provider-local CA cache even after the environment flag is removed.
 * This function does NOT publish: caller assigns ca=result.server_port and
 * invokes existing bootstrap_admit_carender_server(ca) before app admission. */
int cv_gca_provider_startup(const char *pinned_quartzcore_path,
    uint32_t width,uint32_t height,void **retained_owner,
    struct cv_gca_startup_result *result);
#ifdef __cplusplus
}
#endif
#endif
