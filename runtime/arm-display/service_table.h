/* The table of iOS's own services (ui-runtime-inputs/service_table.py writes it from the runtime's launch lists), as DisplayHost reads it.
 * launcher.c opens it when an app asks for a name that nobody on the phone serves. It is a text that lies on the disk: a head line with the
 * place and the length of the names, a line for each job, and the names in the order of their bytes, each with the place of its job's line.
 * A name is found by halving, so some dozen pieces of the file are read and nothing of it is kept.
 * Plain C, no Mach: tests/test_service_table.py builds it with the host's compiler against the table that the Python side writes. */
#ifndef FL_SERVICE_TABLE_H
#define FL_SERVICE_TABLE_H
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define SERVICE_HEAD "frostline-services 1 "
#define SERVICE_HEAD_BYTES (sizeof(SERVICE_HEAD) - 1 + 22)   /* two numbers of ten digits, a space and a new line */

/* a job's fields, divided by tabs; "-": empty */
enum { SVC_KIND, SVC_LABEL, SVC_TAG, SVC_PROGRAM, SVC_NAMES, SVC_ARGUMENTS, SVC_ENV, SVC_REACHED, SVC_WHY, SVC_FIELDS };

struct service_table { const char *text; size_t size, names, names_end; };
struct service_job { const char *field[SVC_FIELDS]; size_t bytes[SVC_FIELDS]; };

/* 0: TEXT is such a table and T reads it; -1: it is not */
static int service_table_open(struct service_table *t, const char *text, size_t size) {
    char number[24];
    if (!text || size < SERVICE_HEAD_BYTES || memcmp(text, SERVICE_HEAD, sizeof(SERVICE_HEAD) - 1) || text[SERVICE_HEAD_BYTES - 1] != '\n') return -1;
    memcpy(number, text + sizeof(SERVICE_HEAD) - 1, 21);
    number[21] = 0;
    char *second = NULL, *end = NULL;
    unsigned long names = strtoul(number, &second, 10), length = second ? strtoul(second, &end, 10) : 0;
    if (names < SERVICE_HEAD_BYTES || names > size || length != size - names || text[size - 1] != '\n') return -1;
    t->text = text;
    t->size = size;
    t->names = names;
    t->names_end = size;
    return 0;
}

/* The job's line that has NAME, or NULL. *QUIET is 1 for a name that starts nothing (launchd's non-launching names, and those that the start of
 * every app asks for): it is served while its job runs. */
static const char *service_table_find(const struct service_table *t, const char *name, int *quiet) {
    size_t low = t->names, high = t->names_end, length = strlen(name);
    if (quiet) *quiet = 0;
    while (low < high) {
        size_t at = low + (high - low) / 2;
        while (at > low && t->text[at - 1] != '\n') at--;   /* the line that the middle lies in */
        const char *line = t->text + at, *end = memchr(line, '\n', t->names_end - at), *tab = end ? memchr(line, '\t', (size_t)(end - line)) : NULL;
        if (!tab) return NULL;
        size_t have = (size_t)(tab - line), least = have < length ? have : length;
        int order = memcmp(name, line, least);
        if (!order) order = length < have ? -1 : length > have;
        if (!order) {
            unsigned long place = strtoul(tab + 1, NULL, 10);
            if (quiet) *quiet = end[-1] == 'q';
            return place >= SERVICE_HEAD_BYTES && place < t->names ? t->text + place : NULL;
        }
        if (order < 0) high = at;
        else low = (size_t)(end - t->text) + 1;
    }
    return NULL;
}

/* 0 with the fields of LINE, or -1 */
static int service_job_read(const struct service_table *t, const char *line, struct service_job *job) {
    const char *end = line ? memchr(line, '\n', (size_t)(t->text + t->names - line)) : NULL;
    if (!end) return -1;
    for (int i = 0; i < SVC_FIELDS; i++) {
        const char *tab = i + 1 < SVC_FIELDS ? memchr(line, '\t', (size_t)(end - line)) : end;
        if (!tab) return -1;
        job->field[i] = line;
        job->bytes[i] = (size_t)(tab - line);
        if (job->bytes[i] == 1 && *line == '-') job->bytes[i] = 0;
        line = tab + 1;
    }
    return job->bytes[SVC_KIND] == 5 && job->bytes[SVC_LABEL] && job->bytes[SVC_TAG] ? 0 : -1;
}

/* the field as a C string in OUT; -1 when it does not fit */
static int service_field(const struct service_job *job, int field, char *out, size_t size) {
    if (job->bytes[field] >= size) return -1;
    memcpy(out, job->field[field], job->bytes[field]);
    out[job->bytes[field]] = 0;
    return 0;
}
#endif
