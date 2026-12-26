/* The scene feed's word about each glass: what this phone drew of it (../arm-display/glass/glass_said.h). It goes with the sdf group of the glass's own
 * backdrop node, which no backdrop uses otherwise, with the shape name "drawn"; a reader that does not know the name leaves it alone:
 *   n       shapes; 0: the phone left the backdrop plain
 *   odd     what these words leave out: 1 a shape by its own grid, 4 the SDF layer's matrix, 8 its lights (2: a material nobody knows, no longer sent)
 *   s0..s7  x, y, w, h, radii (top left, top right, bottom left, bottom right), continuous corners, in points on the screen
 *   m       h, flat, smoothness, then the material in glass_said.h's order, then its clamp
 *   c       the backdrop's rect
 *   t       the tint's 20 numbers, its opacity, the shapes it goes over (a bit each)
 *   v       in the place of all of these: a soft edge: x, y, w, h, the blur's sigma (glass_cpu.c fg_vblur: whole at the top, none at the bottom)
 *   l       the brightness it was drawn for, the one it moves towards, and when that was (whole seconds of the media clock, and the rest)
 * Sent after the render that drew it, stamped with that render's time, and only when something of it is other than a reader works out itself. */
#ifndef FROSTLINE_SCENE_GLASS_H
#define FROSTLINE_SCENE_GLASS_H

#include "scene_tap.h"
#include "../arm-display/glass/glass_said.h"

#define STG_BACKDROP 6u           /* FLS1 node kind */
#define STG_LUMA_OFF 0.004f       /* a level of 255: more than this off the told line, and the line is told again */

typedef struct { uint64_t layer; float from, to; double at; } stg_line;   /* the brightness as it was last told */
typedef struct { stg_line line[FG_SAID_MAX]; uint64_t told, bytes; } stg_state;

static inline void stg_floats(st_buf *b, const char *name, const float *v, unsigned n) {
    st_str(b, name, strlen(name)); st_u8(b, 1); st_u8(b, n);
    for (unsigned i = 0; i < n; i++) st_f32(b, v[i]);
}
static inline void stg_float(st_buf *b, const char *name, float v) { st_str(b, name, strlen(name)); st_u8(b, 0); st_f32(b, v); }

/* the brightness's line for this glass, told again only when the one before does not hold any more */
static inline const stg_line *stg_luma(stg_state *s, unsigned i, const fg_said *g, double media) {
    stg_line *l = &s->line[i];
    float is = l->layer == g->layer && media >= l->at ? fg_said_luma(l->from, l->to, media - l->at) : -1;
    if (l->layer != g->layer || l->to != g->luma_to || !(fabsf(is - g->luma) <= STG_LUMA_OFF)) *l = (stg_line){g->layer, g->luma, g->luma_to, media};
    return l;
}
/* the group's bytes */
static inline void stg_encode(st_buf *b, const fg_said *g, const stg_line *l) {
    st_str(b, "drawn", 5);
    if (g->drawn != 1) { st_u8(b, g->drawn ? 2 : 1); stg_float(b, "n", 0); if (g->drawn) stg_floats(b, "v", g->soft, 5); return; }
    unsigned n = g->n < 0 ? 0 : g->n > FG_SAID_SHAPES ? FG_SAID_SHAPES : (unsigned)g->n;
    st_u8(b, 3 + n + (g->odd != 0) + (g->has_cap != 0) + (g->has_tint != 0));
    stg_float(b, "n", (float)n);
    if (g->odd) stg_float(b, "odd", (float)g->odd);
    for (unsigned q = 0; q < n; q++) { char name[3] = {'s', (char)('0' + q), 0}; stg_floats(b, name, g->shape[q], 9); }
    float m[3 + FG_SAID_FACE + 1] = {g->hh, (float)g->flat, g->smooth};
    memcpy(m + 3, g->face, sizeof g->face); m[3 + FG_SAID_FACE] = g->clamp;
    stg_floats(b, "m", m, 3 + FG_SAID_FACE + 1);
    if (g->has_cap) stg_floats(b, "c", g->cap, 4);
    if (g->has_tint) { float t[FG_SAID_TINT + 1]; memcpy(t, g->tint, sizeof g->tint); t[FG_SAID_TINT] = (float)g->tinted; stg_floats(b, "t", t, FG_SAID_TINT + 1); }
    /* the moment as two floats, whole seconds and the rest: one float holds a tenth of a second at best after some days */
    const double whole = floor(l->at); const float e[4] = {l->from, l->to, (float)whole, (float)(l->at - whole)};
    stg_floats(b, "l", e, 4);
}
/* one COMMIT with what changed of the glasses the stream knows. 1: *out holds it; 0: nothing to say; -1: refused (the next commit is a SNAPSHOT).
 * Never the first word of a stream: without a SNAPSHOT before it there is no node to say it of. */
static inline int stg_commit(stg_state *s, st_tap *t, const fg_said_table *g, double media, uint32_t display_ctx, st_buf *out) {
    if (t->snapshot || !t->count || t->next_id > ST_MAX_ID / 2 || !(media > 0) || media < t->media) return 0;
    st_commit_begin(t, media);
    for (unsigned i = 0; i < FG_SAID_MAX; i++) {
        const fg_said *q = &g->said[i];
        if (!q->layer) continue;
        for (unsigned c = 0; c < t->nctx; c++) {
            uint32_t at = st_find(t, t->ctxs[c].ctx, q->layer);
            /* a glass that is gone leaves its word in the table, and its layer's address to another layer: one without such a filter is not it */
            if (!at || t->nodes[at - 1].kind != STG_BACKDROP || !t->nodes[at - 1].glass) continue;
            t->gset = 0;
            st_buf *b = st_group(t, ST_G_SDF);
            stg_encode(b, q, stg_luma(s, i, q, media));
            const uint32_t before = t->nops; const size_t bytes = t->ops.n;
            st_send_groups(t, &t->nodes[at - 1]);
            s->told += t->nops - before; s->bytes += t->ops.n - bytes;
            break;
        }
    }
    return st_commit_end(t, display_ctx, out);
}
#endif
