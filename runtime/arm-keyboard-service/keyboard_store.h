#ifndef CV_KEYBOARD_STORE_H
#define CV_KEYBOARD_STORE_H
#include <pthread.h>
#include <stddef.h>
#include <stdint.h>
/* Owned registry authority, with registration explicitly disabled. There are
 * zero source slots and no registration API. Future source registration must
 * replace this model, supply genuine typed properties, and deliver changes. */
struct cv_keyboard_store {
    pthread_mutex_t lock;
    uint32_t child[8];
    uint64_t generation, revision;
    size_t registered_sources;
    int registration_enabled, bound, closed;
};
struct cv_keyboard_view { uint64_t revision; size_t registered_sources; int registration_enabled; };
int cv_keyboard_store_init(struct cv_keyboard_store *);
int cv_keyboard_store_read(struct cv_keyboard_store *, const uint32_t child[8], uint64_t, struct cv_keyboard_view *);
void cv_keyboard_store_close(struct cv_keyboard_store *);
void cv_keyboard_store_destroy(struct cv_keyboard_store *);
#endif
