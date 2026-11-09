#include "keyboard_store.h"
#include <assert.h>
#include <errno.h>
#include <string.h>
static void *read_until_closed(void *p) {
    struct cv_keyboard_store *s=p;struct cv_keyboard_view v;uint32_t a[8]={1,2,3,4,5,66,7,8};
    for(unsigned i=0;i<10000;i++) {
        int e=cv_keyboard_store_read(s,a,9,&v);
        assert(e==0 || e==ECANCELED);
        if(!e)assert(!v.registered_sources && !v.registration_enabled);
    }
    return NULL;
}
int main(void) {
    struct cv_keyboard_store s;struct cv_keyboard_view v;
    uint32_t a[8]={1,2,3,4,5,66,7,8},b[8];memcpy(b,a,sizeof(a));
    assert(!cv_keyboard_store_init(&s));
    assert(cv_keyboard_store_read(&s,a,0,&v)==EINVAL);
    assert(!cv_keyboard_store_read(&s,a,9,&v));
    assert(v.registered_sources==0 && v.registration_enabled==0 && v.revision==1);
    for(unsigned i=0;i<8;i++){memcpy(b,a,sizeof(a));b[i]++;assert(cv_keyboard_store_read(&s,b,9,&v)==ESTALE);}
    assert(cv_keyboard_store_read(&s,a,10,&v)==ESTALE);
    assert(!cv_keyboard_store_read(&s,a,9,&v));
    pthread_t readers[4];for(unsigned i=0;i<4;i++)assert(!pthread_create(&readers[i],NULL,read_until_closed,&s));
    cv_keyboard_store_close(&s);
    for(unsigned i=0;i<4;i++)assert(!pthread_join(readers[i],NULL));
    assert(cv_keyboard_store_read(&s,a,9,&v)==ECANCELED);
    cv_keyboard_store_destroy(&s);
    /* The qualified model must refuse unsupported future registry contents. */
    assert(!cv_keyboard_store_init(&s));s.registered_sources=1;
    assert(cv_keyboard_store_read(&s,a,9,&v)==ENOTSUP);s.registered_sources=0;s.registration_enabled=1;
    assert(cv_keyboard_store_read(&s,a,9,&v)==ENOTSUP);cv_keyboard_store_destroy(&s);
    return 0;
}
