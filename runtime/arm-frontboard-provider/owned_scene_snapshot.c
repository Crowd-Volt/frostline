#include "owned_scene_snapshot.h"
#include <string.h>

static int affine_equal(CVGCASceneAffine a, CVGCASceneAffine b) {
    return a.a==b.a && a.b==b.b && a.c==b.c && a.d==b.d && a.tx==b.tx && a.ty==b.ty;
}
static int rect_equal(CVGCASceneRect a, CVGCASceneRect b) {
    return a.x==b.x && a.y==b.y && a.width==b.width && a.height==b.height;
}
int cv_owned_scene_snapshots_equal(const CVOwnedSceneSnapshot *a, const CVOwnedSceneSnapshot *b) {
    if(!a || !b || a->epoch!=b->epoch || a->count!=b->count ||
       a->count>CVGCAOwnedPortraitMaxLayers)return 0;
    const CVGCAOwnedPortraitGeometry *x=&a->geometry, *y=&b->geometry;
    if(x->policy!=y->policy || x->flags!=y->flags || x->settings_epoch!=y->settings_epoch ||
       !rect_equal(x->scene_frame,y->scene_frame) || !rect_equal(x->scene_bounds,y->scene_bounds) ||
       x->interface_orientation!=y->interface_orientation || x->scale!=y->scale ||
       !affine_equal(x->scene_to_display,y->scene_to_display))return 0;
    for(size_t i=0;i<a->count;i++) {
        const CVGCAOwnedPortraitLayer *p=&a->layers[i], *q=&b->layers[i];
        if(p->context_id!=q->context_id || p->render_id!=q->render_id || p->level!=q->level ||
           p->ordinal!=q->ordinal || p->type_raw!=q->type_raw || p->alignment_raw!=q->alignment_raw ||
           p->is_ca_context!=q->is_ca_context || p->is_keyboard!=q->is_keyboard || p->flags!=q->flags ||
           !affine_equal(p->transform,q->transform))return 0;
    }
    return 1;
}
int cv_owned_scene_init(CVOwnedSceneAuthority *a, uint32_t width, uint32_t height) {
    if(!a || !width || !height || width>4096 || height>4096)return EINVAL;
    memset(a,0,sizeof(*a));
    int e=pthread_mutex_init(&a->mutex,NULL);
    if(e)return e;
    a->width=width; a->height=height; a->epoch=1; a->live=1;
    return 0;
}
int cv_owned_scene_begin_update(CVOwnedSceneAuthority *a, uint64_t *epoch) {
    if(!a || !epoch)return EINVAL;
    *epoch=0;
    int e=pthread_mutex_lock(&a->mutex); if(e)return e;
    if(!a->live)e=ESTALE;
    else if(a->epoch==UINT64_MAX) {
        a->live=0; a->has_snapshot=0; e=EOVERFLOW;
    } else {
        ++a->epoch; a->has_snapshot=0; *epoch=a->epoch;
    }
    pthread_mutex_unlock(&a->mutex); return e;
}
int cv_owned_scene_screen(CVOwnedSceneAuthority *a, uint32_t width, uint32_t height) {
    if(!a || !width || !height || width>4096 || height>4096)return EINVAL;
    int e=pthread_mutex_lock(&a->mutex); if(e)return e;
    if(!a->live)e=ESTALE;
    else { a->width=width; a->height=height; a->has_snapshot=0; }
    pthread_mutex_unlock(&a->mutex); return e;
}
int cv_owned_scene_epoch(CVOwnedSceneAuthority *a, uint64_t *epoch) {
    if(!a || !epoch)return EINVAL;
    *epoch=0;
    int e=pthread_mutex_lock(&a->mutex); if(e)return e;
    if(!a->live)e=ESTALE; else *epoch=a->epoch;
    pthread_mutex_unlock(&a->mutex); return e;
}
static int validate(const CVOwnedSceneAuthority *a, const CVOwnedSceneSnapshot *s) {
    /* lab 2 C90: the validator admits interface orientations 1..4 (the app's launch orientation), identity transforms only.
     * (Headers are not prebuilt-key inputs: this line also makes an installed kit recompile this file with the policy.) */
    return CVGCAOwnedPortraitValidate(&s->geometry,s->epoch,s->layers,s->count,a->width,a->height);
}
int cv_owned_scene_publish(CVOwnedSceneAuthority *a, const CVOwnedSceneSnapshot *s) {
    if(!a || !s || s==&a->snapshot)return EINVAL;
    int e=pthread_mutex_lock(&a->mutex); if(e)return e;
    if(!a->live || s->epoch!=a->epoch)e=ESTALE;
    else if((e=validate(a,s))!=0) {
        /* New unsupported observation cannot leave earlier render authority. */
        if(a->has_snapshot) { a->live=0; e=ESTALE; }
        a->has_snapshot=0;
    } else if(a->has_snapshot && !cv_owned_scene_snapshots_equal(&a->snapshot,s)) {
        /* Settings changed without the required epoch. Fail closed permanently. */
        a->live=0; a->has_snapshot=0; e=ESTALE;
    } else { a->snapshot=*s; a->has_snapshot=1; }
    pthread_mutex_unlock(&a->mutex); return e;
}
int cv_owned_scene_read(CVOwnedSceneAuthority *a, CVOwnedSceneSnapshot *s) {
    if(!a || !s || s==&a->snapshot)return EINVAL;
    int e=pthread_mutex_lock(&a->mutex); if(e)return e;
    if(!a->live)e=ESTALE;
    else if(!a->has_snapshot)e=ENODATA;
    else *s=a->snapshot;
    pthread_mutex_unlock(&a->mutex); return e;
}
void cv_owned_scene_retire(CVOwnedSceneAuthority *a) {
    if(!a || pthread_mutex_lock(&a->mutex))return;
    a->live=0; a->has_snapshot=0;
    if(a->epoch!=UINT64_MAX)++a->epoch;
    pthread_mutex_unlock(&a->mutex);
}
int cv_owned_scene_with_snapshot(CVOwnedSceneAuthority *a, const CVOwnedSceneSnapshot *s,
                                int (*copy)(void *), void *context) {
    if(!a || !s || !copy || s==&a->snapshot)return EINVAL;
    int e=pthread_mutex_lock(&a->mutex); if(e)return e;
    if(a->live && s->epoch<a->epoch)e=EAGAIN;   /* superseded while the frame rendered: drop it, the next frame renders the new epoch */
    else if(!a->live || !a->has_snapshot || s->epoch!=a->epoch ||
       !cv_owned_scene_snapshots_equal(&a->snapshot,s))e=ESTALE;
    else if((e=validate(a,s))==0)e=copy(context);
    pthread_mutex_unlock(&a->mutex); return e;
}
int cv_owned_scene_destroy_quiescent(CVOwnedSceneAuthority *a) {
    if(!a)return EINVAL;
    int e=pthread_mutex_lock(&a->mutex); if(e)return e;
    int live=a->live;
    pthread_mutex_unlock(&a->mutex);
    return live ? EBUSY : pthread_mutex_destroy(&a->mutex);
}
