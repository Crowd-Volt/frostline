/* fl_log_objects.h: a log object of its own for each subsystem and category while the system log is off.
 *
 * On a device os_log_create gives one object per pair, and the same one for the same pair. With OS_ACTIVITY_MODE=disable, as every app
 * here runs unless its log was asked for, Apple's libsystem_trace answers its one OS_LOG_DISABLED for every pair (iOS 26.5; MEASURED:
 * two categories of OSLog(subsystem:category:) are the same object). An app that keys a table by its log objects then has the same key
 * many times, and a Swift dictionary literal with a key twice stops the app.
 *
 * Each pair gets a copy of the disabled object. os_log_type_enabled and os_signpost_enabled ask the mode before they look at the object,
 * so a log call costs what it did: nothing is formatted and nothing is sent. The copies are never freed, as Apple's own are not (both
 * counts at INT_MAX mean that to libdispatch), and there are no more pairs than Apple's own table takes.
 * User: log_objects.m. Host test: canon/stack/runner/tests/test_log_objects.py. */
#ifndef FL_LOG_OBJECTS_H
#define FL_LOG_OBJECTS_H
#include <pthread.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

enum {
    FL_LOG_OBJECT = 64, /* the bytes of a log object: what os_log_create allocates, and the disabled one's in the library's data */
    FL_LOG_ROOM = 128,  /* allocated: the rest is zero, should a later iOS have more fields */
    FL_LOG_PAIRS = 4000,
    FL_LOG_ROWS = 64,
};

struct fl_log_pair {
    struct fl_log_pair *next;
    void *object;
    size_t split; /* names: the subsystem, a zero byte, then the category */
    char names[];
};
static struct fl_log_pair *fl_log_rows[FL_LOG_ROWS];
static unsigned fl_log_pairs;
static pthread_mutex_t fl_log_lock = PTHREAD_MUTEX_INITIALIZER;

static inline unsigned fl_log_row(const char *subsystem, const char *category) {
    uint32_t h = 2166136261u;
    for (const char *p = subsystem; *p; p++) h = (h ^ (uint8_t)*p) * 16777619u;
    for (const char *p = category; *p; p++) h = (h ^ (uint8_t)*p) * 16777619u;
    return h % FL_LOG_ROWS;
}

/* The pair's object, made at its first use from DISABLED. NULL (the caller answers DISABLED, as before) without a name, when the object
 * is not the kind that is never freed, when there is no memory, or when all pairs are taken. */
static inline void *fl_log_object(const void *disabled, const char *subsystem, const char *category) {
    int32_t counts[2];
    memcpy(counts, (const char *)disabled + 8, sizeof counts);
    if (!subsystem || !category || counts[0] != INT32_MAX || counts[1] != INT32_MAX) return NULL;
    struct fl_log_pair **row = &fl_log_rows[fl_log_row(subsystem, category)], *pair;
    pthread_mutex_lock(&fl_log_lock);
    for (pair = *row; pair; pair = pair->next)
        if (!strcmp(pair->names, subsystem) && !strcmp(pair->names + pair->split, category)) break;
    if (!pair && fl_log_pairs < FL_LOG_PAIRS) {
        size_t split = strlen(subsystem) + 1, rest = strlen(category) + 1;
        void *object = calloc(1, FL_LOG_ROOM);
        pair = object ? malloc(sizeof *pair + split + rest) : NULL;
        if (pair) {
            memcpy(object, disabled, FL_LOG_OBJECT);
            memcpy(pair->names, subsystem, split);
            memcpy(pair->names + split, category, rest);
            pair->object = object;
            pair->split = split;
            pair->next = *row;
            *row = pair;
            fl_log_pairs++;
        } else {
            free(object);
        }
    }
    pthread_mutex_unlock(&fl_log_lock);
    return pair ? pair->object : NULL;
}
#endif
