#include "keyboard_store.h"
#include <errno.h>
#include <string.h>
int cv_keyboard_store_init(struct cv_keyboard_store *s) {
    if(!s)return EINVAL;
    memset(s,0,sizeof(*s));s->revision=1;
    return pthread_mutex_init(&s->lock,NULL);
}
int cv_keyboard_store_read(struct cv_keyboard_store *s,const uint32_t child[8],uint64_t g,struct cv_keyboard_view *v) {
    if(!s || !child || !v || !g || !child[5] || !child[7])return EINVAL;
    memset(v,0,sizeof(*v));int e=0;
    pthread_mutex_lock(&s->lock);
    if(s->closed)e=ECANCELED;
    else if(s->registration_enabled || s->registered_sources)e=ENOTSUP;
    else if(s->bound && (g!=s->generation || memcmp(child,s->child,sizeof(s->child))))e=ESTALE;
    else {
        if(!s->bound){memcpy(s->child,child,sizeof(s->child));s->generation=g;s->bound=1;}
        *v=(struct cv_keyboard_view){s->revision,s->registered_sources,s->registration_enabled};
    }
    pthread_mutex_unlock(&s->lock);return e;
}
void cv_keyboard_store_close(struct cv_keyboard_store *s) {
    if(!s)return;
    pthread_mutex_lock(&s->lock);s->closed=1;s->revision++;pthread_mutex_unlock(&s->lock);
}
void cv_keyboard_store_destroy(struct cv_keyboard_store *s) {if(s)pthread_mutex_destroy(&s->lock);}
