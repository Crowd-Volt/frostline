/* New provider policy/test input. No UIKit/SpringBoard policy inheritance claim.
 * Portable C validation: no Apple calls, allocations, render or copy. */
#ifndef CV_GCA_OWNED_PORTRAIT_POLICY_H
#define CV_GCA_OWNED_PORTRAIT_POLICY_H
#include <stddef.h>
#include <stdint.h>
#include <errno.h>
#include <math.h>
#define CVGCA_OWNED_PORTRAIT_POLICY_NAME "owned_portrait_identity_v1"
/* lab 2 t139 (census row 13): 64 scene layers (was 8, sized for one app with one window; the settings consumer allows 64) */
enum { CVGCAOwnedPortraitIdentityV1=1, CVGCAOwnedPortraitMaxLayers=64 };
typedef struct { double x,y,width,height; } CVGCASceneRect;
typedef struct { double a,b,c,d,tx,ty; } CVGCASceneAffine;
typedef struct {
    uint32_t policy;           /* Exactly CVGCAOwnedPortraitIdentityV1. */
    uint32_t flags;            /* v1: exactly zero; no imported policy flags. */
    uint64_t settings_epoch;   /* Owner's CURRENT actual scene/settings epoch. */
    CVGCASceneRect scene_frame,scene_bounds;
    int64_t interface_orientation; /* 1..4, genuinely observed for app use (lab 2 C90: the app's launch orientation;
                                    * UIKit draws in the rotated bounds and the compositor rotates the scene onto the display). */
    double scale;             /* Exactly 1, positive fixed owned LCD. */
    CVGCASceneAffine scene_to_display; /* Explicit identity. */
} CVGCAOwnedPortraitGeometry;
typedef struct {
    uint32_t context_id;
    uint64_t render_id;       /* Full64 provenance only; never a seed/fence. */
    double level;            /* Retained, finite; composition order by level (lab 2 C42), never zPosition. */
    uint32_t ordinal;         /* Actual received order, exactly index 0..count-1. */
    int64_t type_raw,alignment_raw;
    uint8_t is_ca_context,is_keyboard; /* Exact 1/0, not truthiness. */
    uint32_t flags;           /* v1: zero, no per-layer policy extensions. */
    CVGCASceneAffine transform; /* Explicit identity, no missing/default transform. */
} CVGCAOwnedPortraitLayer;
static inline int CVGCASceneIdentity(CVGCASceneAffine t) {
    return t.a==1 && t.b==0 && t.c==0 && t.d==1 && t.tx==0 && t.ty==0;
}
static inline int CVGCASceneRectMatches(CVGCASceneRect r,uint32_t w,uint32_t h) {
    return r.x==0 && r.y==0 && r.width==w && r.height==h;
}
static inline int CVGCAOwnedPortraitValidate(const CVGCAOwnedPortraitGeometry *g,uint64_t epoch,
    const CVGCAOwnedPortraitLayer *layers,size_t count,uint32_t w,uint32_t h) {
    if(!g || !w || !h || w>4096 || h>4096 || !epoch || g->settings_epoch!=epoch ||
        g->policy!=CVGCAOwnedPortraitIdentityV1 || g->flags || g->interface_orientation<1 || g->interface_orientation>4 || g->scale!=1 ||
        !CVGCASceneRectMatches(g->scene_frame,w,h) ||
        !(CVGCASceneRectMatches(g->scene_bounds,w,h) || (g->interface_orientation>=3 && CVGCASceneRectMatches(g->scene_bounds,h,w))) ||
        !CVGCASceneIdentity(g->scene_to_display))return ENOTSUP;
    if(!count)return ENODATA;
    if(count>CVGCAOwnedPortraitMaxLayers || !layers)return ENOTSUP;
    for(size_t i=0;i<count;i++) {
        const CVGCAOwnedPortraitLayer *r=&layers[i];
        if(!r->context_id || !isfinite(r->level) || r->ordinal!=i || r->type_raw!=1 ||
            r->alignment_raw!=0 || r->is_ca_context!=1 || r->is_keyboard!=0 || r->flags ||
            !CVGCASceneIdentity(r->transform))return ENOTSUP;
    }
    return 0;
}
static inline int CVGCAOwnedPortraitLayersEqual(const CVGCAOwnedPortraitLayer *a,
    const CVGCAOwnedPortraitLayer *b,size_t count) {
    /* No memcmp on structs: padding is not scene identity. Transforms are
     * already validated identity by the only caller storing/admitting records. */
    for(size_t i=0;i<count;i++)if(a[i].context_id!=b[i].context_id || a[i].render_id!=b[i].render_id ||
        a[i].level!=b[i].level || a[i].ordinal!=b[i].ordinal || a[i].type_raw!=b[i].type_raw ||
        a[i].alignment_raw!=b[i].alignment_raw || a[i].is_ca_context!=b[i].is_ca_context ||
        a[i].is_keyboard!=b[i].is_keyboard || a[i].flags!=b[i].flags)return 0;
    return 1;
}
#endif
