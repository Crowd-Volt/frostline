/* scene tap reader (DESIGN-scene-stream phase A): walks QuartzCore's decoded render tree (CA::Render::Layer) inside DisplayHost and
 * describes each layer to the tap core (scene_tap.h). Fields are read by pinned layout, never through QuartzCore's model side (its
 * render-layer -> CALayer conversion and its per-layer printer both kill DisplayHost on real apps, MEASURED 12-15 and 12-16).
 *
 * Pins are per runtime build. Every layer object must carry the layer vtable seen on the owned context's root, and that root must
 * read back as the display (bounds = display points, position = its centre) before anything is walked; any mismatch turns the
 * reader off for the device (the stream says BYE, pixel paths are unaffected). A field the reader cannot read, or a feature it
 * does not ship yet, goes to the node's `unsupported` group: the viewer then draws that node from host pixels (a tile), so the
 * picture is never wrong, only not drawn natively.
 *
 * Layout notes (iOS 26.5 23F77, MEASURED on 1,561 layers of Bluesky, Wikipedia and Ice Cubes against QuartzCore's own printer):
 *   layer +0x10 background colour f32 RGBA, +0x23 colour flag, +0x24 opacity u8 (/255), +0x26 contentsScale u8, +0x29 hi nibble
 *   contentsGravity (CA order), +0x2c.0 continuous corners, +0x2d.0 masksToBounds, +0x2d.2 hidden, +0x30.2 allowsGroupOpacity,
 *   +0x31.2 shadow, +0x32.6 anchor (0, 0) when there is no extension (else (0.5, 0.5)), +0x38 position f64 x2, +0x48 bounds
 *   f64 x4, +0x68 contents, +0x70 sublayers (+0xd.5: a single layer, else an array: count u32 +0x10, items +0x18), +0x78 mask,
 *   +0x80 name, +0x88 extension, +0x90 animations.
 *   extension +0x0 subclass object, +0x10 transform object (f64 4x4 at +0x18), +0x30 contentsCenter, +0x48 cornerRadii object
 *   (4 x f64 rx, ry at +0x18),
 *   +0x58 compositingFilter, +0x60 filters, +0xa8 anchor f64 x2, +0xc0 zPosition f64, +0xe8 cornerRadius f32, +0x130
 *   contentsScale f32, +0x15c contentsSwizzle u8 (1 = AAAA; 72/72 against 0/442).
 *   image +0x10 w u32, +0x14 h u32, +0x48 tint f32 RGBA (A8), +0x70 pixels, +0xa8 format (low byte), +0xb0 rowbytes.
 *   layer-host subclass +0x1c hosted context id.
 *   shape-layer subclass +0x10 path object (null: no path), +0x18 fillColor f32 RGBA, +0x38 strokeColor f32 RGBA, +0x60 strokeEnd
 *   f64, +0x68 lineWidth f64, +0x70 miterLimit f64; +0x50..0x60 and +0x78..0xa0 zero in every shape seen (76: no dashes, caps,
 *   joins, fill rule or strokeStart), so anything there is a property this reader does not ship. Path object +0x14 element count
 *   u32, +0x18 point count u32, +0x20 points (f64 x, y), +0x28 element codes u8 (1 move, 2 line, 3 quad (INFERRED), 4 curve,
 *   0 close).
 * Colours are stored premultiplied.
 * Viewer tiling by reason: "shadow" tiles only the ring outside the node's bounds (the node itself draws), "cornerRadii"
 * (non-uniform) only its four corner squares; every other reason tiles the node's subtree. */
#ifndef FL_SCENE_TAP_QC_H
#define FL_SCENE_TAP_QC_H
#include "scene_tap.h"

typedef struct {
    const char *build;
    /* vtable deltas from the layer vtable (stable within one runtime build) */
    int64_t image_vt, layer_host_vt, radii_vt, shape_vt, path_vt;
} stq_pins;
static const stq_pins stq_pins_23F77 = {"23F77", -0x1018, 0x2ce0, 0x13858, 0x1940, 0x9960};

/* CA's contentsGravity order -> FLS1 5.2's */
static const uint8_t stq_gravity[12] = {3, 4, 5, 6, 7, 8, 9, 10, 11, 0, 1, 2};

typedef struct { uintptr_t obj; uint64_t key; uint8_t hash[16]; uint32_t w, h; uint8_t format; uint32_t epoch; } stq_img;
typedef struct {
    const stq_pins *pins;
    uintptr_t layer_vt;
    int ok;                     /* 1 checked, -1 refused (off for good) */
    void *(*byId)(uint32_t); void (*release)(void *); void (*lock)(void *), (*unlock)(void *); void *(*root)(void *);
    /* image cache (open addressing on the image object) */
    stq_img *imgs; uint32_t icap, icount; uint32_t epoch;
    /* each RAWIMAGE goes out at once, before the commit that names it: emit returns 0 when it is in the ring */
    int (*emit)(void *, const uint8_t *, size_t); void *emit_ctx;
    size_t img_out, path_out;   /* bytes this commit (budgets ST_IMAGE_BUDGET, ST_PATH_BUDGET) */
    int retry;                  /* the node being described could not ship something now: describe it again next commit */
    uint32_t nretry;            /* nodes left for the next commit (their context is walked again even if it did not move) */
    /* images left over, by how many commits in a row their node waited (1..7): the older ones get the budget first. The wait
     * is the node's (st_node iwait), not the image object's, so a layer whose contents become a new object keeps its place.
     * wbytes: left over by the last commit, wseen: of those, met so far in this one, wnext: left over by this one. A waiter
     * that is gone holds its room for one commit at most: wbytes is rebuilt from wnext every commit. cgen counts commits. */
    size_t wbytes[8], wseen[8], wnext[8]; uint32_t cgen;
    /* layers visited this commit (a layer listed twice is walked once), and the commit's visit budget */
    uintptr_t *vis; uint32_t *vis_gen; uint32_t vis_cap, vis_n, gen; int overflow;
    /* contexts reached through host links during this walk */
    uint32_t hosted[ST_MAX_CTX]; unsigned nhosted;
    /* per context: the changed seed of the last walk and the contexts its host links reached then */
    struct { uint32_t ctx, seed; uint32_t hosted[32]; uint8_t nh, again; } seen[ST_MAX_CTX]; unsigned nseen;   /* again: a node was left over */
    uint32_t (*changed)(void *);
    /* stats */
    uint64_t skipped_ctx, layers, img_new, img_bytes, img_ns, walk_ns, unsupported;
    uint8_t *scratch; size_t scratch_cap;
} stq;

static inline int stq_read(const void *p, size_t off, void *out, size_t n) { memcpy(out, (const char *)p + off, n); return 0; }
static inline double stq_f64(const void *p, size_t off) { double v; memcpy(&v, (const char *)p + off, 8); return v; }
static inline float stq_f32(const void *p, size_t off) { float v; memcpy(&v, (const char *)p + off, 4); return v; }
static inline uint32_t stq_u32(const void *p, size_t off) { uint32_t v; memcpy(&v, (const char *)p + off, 4); return v; }
static inline uintptr_t stq_ptr(const void *p, size_t off) { uintptr_t v; memcpy(&v, (const char *)p + off, sizeof v); return v; }
static inline uint8_t stq_u8(const void *p, size_t off) { return ((const uint8_t *)p)[off]; }
static inline int stq_plausible(uintptr_t p) { return p >= 0x100000000ull && p < 0x0001000000000000ull && !(p & 7); }

/* the bytes per pixel of a QuartzCore image format code, 0 = not read (tile) */
static inline unsigned stq_fmt_bpp(unsigned f) {
    switch (f) { case 1: case 3: case 11: case 12: case 15: return 4; case 9: case 10: return 1; case 18: return 2; default: return 0; }
}

/* canonical pixels (FLS1 6): A8 stays A8 (format 1); the rest become RGBA8 premultiplied (format 0) */
static inline int stq_convert(const uint8_t *src, size_t rb, uint32_t w, uint32_t h, unsigned f, int alpha_only, uint8_t *dst,
                              unsigned *outfmt) {
    if (alpha_only && f != 9) {   /* contentsSwizzle AAAA: the alpha channel alone, as A8 coverage (drawn white) */
        unsigned bpp = stq_fmt_bpp(f), ai = f == 1 || f == 11 ? 3 : f == 15 ? 0 : f == 18 ? 1 : 99;
        for (uint32_t y = 0; y < h; y++) {
            const uint8_t *s = src + y * rb; uint8_t *d = dst + (size_t)y * w;
            for (uint32_t x = 0; x < w; x++, s += bpp) d[x] = ai == 99 ? 255 : s[ai];
        }
        *outfmt = 1; return 0;
    }
    if (f == 9) { for (uint32_t y = 0; y < h; y++) memcpy(dst + (size_t)y * w, src + y * rb, w); *outfmt = 1; return 0; }
    *outfmt = 0;
    for (uint32_t y = 0; y < h; y++) {
        const uint8_t *s = src + y * rb; uint8_t *d = dst + (size_t)y * w * 4;
        for (uint32_t x = 0; x < w; x++, d += 4) {
            switch (f) {
            case 1: d[0] = s[2]; d[1] = s[1]; d[2] = s[0]; d[3] = s[3]; s += 4; break;          /* BGRA8888 premultiplied */
            case 3: d[0] = s[2]; d[1] = s[1]; d[2] = s[0]; d[3] = 255; s += 4; break;           /* BGRX8888 */
            case 11: d[0] = s[0]; d[1] = s[1]; d[2] = s[2]; d[3] = s[3]; s += 4; break;         /* RGBA8 premultiplied */
            case 12: d[0] = s[0]; d[1] = s[1]; d[2] = s[2]; d[3] = 255; s += 4; break;          /* RGBX8 */
            case 15: d[0] = s[3]; d[1] = s[2]; d[2] = s[1]; d[3] = s[0]; s += 4; break;         /* ABGR8 */
            case 10: d[0] = d[1] = d[2] = s[0]; d[3] = 255; s += 1; break;                      /* L8 */
            case 18: d[0] = d[1] = d[2] = s[0]; d[3] = s[1]; s += 2; break;                     /* LA8 premultiplied */
            default: return -1;
            }
        }
    }
    return 0;
}

static inline int stq_init(stq *q, const stq_pins *pins, void *(*byId)(uint32_t), void (*release)(void *), void (*lock)(void *),
                           void (*unlock)(void *), void *(*root)(void *)) {
    memset(q, 0, sizeof *q);
    q->pins = pins; q->byId = byId; q->release = release; q->lock = lock; q->unlock = unlock; q->root = root;
    q->icap = 1024; q->imgs = (stq_img *)calloc(q->icap, sizeof(stq_img));
    q->vis_cap = 1u << 18; q->vis = (uintptr_t *)calloc(q->vis_cap, sizeof(uintptr_t)); q->vis_gen = (uint32_t *)calloc(q->vis_cap, sizeof(uint32_t));
    return q->imgs && q->vis && q->vis_gen && byId && release && lock && unlock && root ? 0 : -1;
}
/* the lease ended: everything the reader holds goes (stq_init starts it again) */
static inline void stq_free(stq *q) { free(q->imgs); free(q->scratch); free(q->vis); free(q->vis_gen); memset(q, 0, sizeof *q); }
/* 1 the first time this commit sees the layer, 0 after (or when the commit's visit budget is spent: overflow) */
static inline int stq_visit(stq *q, uintptr_t l) {
    if (++q->vis_n > ST_VISIT_BUDGET) { q->overflow = 1; return 0; }
    uint32_t m = q->vis_cap - 1, i = (uint32_t)((l >> 4) * 0x9e3779b1u) & m;
    while (q->vis_gen[i] == q->gen && q->vis[i] != l) i = (i + 1) & m;
    if (q->vis_gen[i] == q->gen) return 0;
    q->vis[i] = l; q->vis_gen[i] = q->gen; return 1;
}

/* the self-check: the owned context's root is a layer with the display's geometry. Learns the layer vtable. */
static inline int stq_check(stq *q, uint32_t owned_ctx, double w_pt, double h_pt) {
    if (q->ok) return q->ok;
    void *c = q->byId(owned_ctx);
    if (!c) return 0;
    int ok = -1;
    q->lock(c);
    const void *l = q->root(c);
    if (l && stq_plausible((uintptr_t)l)) {
        uintptr_t vt = stq_ptr(l, 0);
        double px = stq_f64(l, 0x38), py = stq_f64(l, 0x40), bw = stq_f64(l, 0x58), bh = stq_f64(l, 0x60);
        if (stq_plausible(vt) && bw == w_pt && bh == h_pt && px == w_pt / 2 && py == h_pt / 2) { q->layer_vt = vt; ok = 1; }
    }
    q->unlock(c); q->release(c);
    q->ok = ok;
    return ok;
}

static inline stq_img *stq_img_slot(stq *q, uintptr_t obj) {
    if (q->icount * 2 >= q->icap) {   /* grow: rehash */
        uint32_t oc = q->icap; stq_img *old = q->imgs; stq_img *nw = (stq_img *)calloc(oc * 2, sizeof(stq_img));
        if (!nw) return NULL;
        q->imgs = nw; q->icap = oc * 2; q->icount = 0;
        for (uint32_t i = 0; i < oc; i++) if (old[i].obj) { stq_img *s = stq_img_slot(q, old[i].obj); if (s) *s = old[i]; }
        free(old);
    }
    uint32_t m = q->icap - 1, j = (uint32_t)((obj >> 4) * 0x9e3779b1u) & m;
    while (q->imgs[j].obj && q->imgs[j].obj != obj) j = (j + 1) & m;
    if (!q->imgs[j].obj) { q->imgs[j].obj = obj; q->icount++; }
    return &q->imgs[j];
}

/* one image: from the cache when the object and its change words are the same, else read, converted, hashed and queued.
 * Returns 1 with the CONTENTS bytes written to b, 0 when the image is not read (the caller marks the node unsupported). */
static inline int stq_image(stq *q, st_node *nd, const void *img, double scale, unsigned gravity, int alpha_only, st_buf *b,
                            st_buf *tint) {
    /* the node's wait from the last commit: its reserved room is paid back now, whatever its contents are this time */
    unsigned lv = nd && nd->iwgen && nd->iwgen == q->cgen - 1 ? nd->iwait : 0;
    if (lv) q->wseen[lv] += nd->iwn;
    if (nd) { nd->iwait = 0; nd->iwgen = 0; nd->iwn = 0; }
    if (stq_ptr(img, 0) != (uintptr_t)((intptr_t)q->layer_vt + q->pins->image_vt)) return 0;
    uint32_t w = stq_u32(img, 0x10), h = stq_u32(img, 0x14);
    unsigned f = stq_u8(img, 0xa8); unsigned bpp = stq_fmt_bpp(f);
    uintptr_t px = stq_ptr(img, 0x70); uint64_t rb = stq_ptr(img, 0xb0);
    if (!bpp || !w || !h || w > ST_MAX_IMAGE_SIDE || h > ST_MAX_IMAGE_SIDE || !px || rb < (uint64_t)w * bpp || rb > (uint64_t)w * bpp + 256) return 0;
    /* change words: the object's header word and +0x28 (a QuartzCore generation; INFERRED), plus the pixel pointer */
    uint64_t key = stq_ptr(img, 0x8) ^ (stq_ptr(img, 0x28) * 0x9e3779b97f4a7c15ull) ^ px ^ ((uint64_t)w << 32 | h) ^ (alpha_only ? 0xa5a5u : 0);
    stq_img *s = stq_img_slot(q, (uintptr_t)img);
    if (!s) return 0;
    if (s->key != key || s->epoch != q->epoch) {
        size_t cw = f == 9 || alpha_only ? 1 : 4, n = (size_t)w * h * cw;
        if (n + 64 > ST_MAX_MSG) return 0;                               /* never one message: tiled, nothing converted */
        /* the budget: room is kept for images that have waited longer than this one and are not met yet, so an image
         * that keeps changing early in the walk can never hold back one later in it for good */
        size_t keep = 0; for (unsigned l = lv + 1; l < 8; l++) keep += q->wbytes[l] > q->wseen[l] ? q->wbytes[l] - q->wseen[l] : 0;
        if (q->img_out + n + keep > ST_IMAGE_BUDGET) {   /* this commit's images are full: next commit */
            unsigned w = lv < 7 ? lv + 1 : 7; q->wnext[w] += n; q->retry = 1;
            if (nd) { nd->iwait = (uint8_t)w; nd->iwgen = q->cgen; nd->iwn = (uint32_t)n; }
            return 0;
        }
        if (n > q->scratch_cap) { uint8_t *p = (uint8_t *)realloc(q->scratch, n); if (!p) return 0; q->scratch = p; q->scratch_cap = n; }
        unsigned of;
        if (stq_convert((const uint8_t *)px, (size_t)rb, w, h, f, alpha_only, q->scratch, &of)) return 0;
        uint8_t hash[16];
        if (s->key != key) { st_image_hash(of, w, h, q->scratch, n, hash); q->img_new++; } else memcpy(hash, s->hash, 16);
        /* to the ring now, before the commit that names it; a hash is named only once its pixels are out */
        st_buf m = {0};
        int sent = !st_msg_rawimage(&m, hash, of, w, h, q->scratch) && q->emit && !q->emit(q->emit_ctx, m.p, m.n);
        if (sent) { q->img_out += m.n; q->img_bytes += m.n; }
        free(m.p);
        if (!sent) { s->key = 0; s->epoch = 0; q->retry = 1; return 0; }
        memcpy(s->hash, hash, 16); s->key = key; s->w = w; s->h = h; s->format = (uint8_t)of; s->epoch = q->epoch;
    }
    st_u8(b, 1); st_raw(b, s->hash, 16); st_vu(b, s->w); st_vu(b, s->h); st_u8(b, s->format);
    st_f32(b, scale); st_rect(b, 0, 0, 1, 1); st_rect(b, 0, 0, 1, 1);
    st_u8(b, gravity < 12 ? stq_gravity[gravity] : 0); st_u8(b, 0); st_u8(b, 0); st_u8(b, 0);
    if (f == 9) {   /* A8: the tint colour lives on the image */
        float r = stq_f32(img, 0x48), g = stq_f32(img, 0x4c), bl = stq_f32(img, 0x50), a = stq_f32(img, 0x54);
        if (!(r == 1 && g == 1 && bl == 1 && a == 1)) { st_u8(tint, 1); st_u8(tint, 0); st_color(tint, 0, r, g, bl, a); }
    }
    return 1;
}

/* a colour stored premultiplied, as FLS1's straight colour */
static inline void stq_color(st_buf *b, float r, float g, float bl, float a) {
    if (a > 0 && a < 1) { r /= a; g /= a; bl /= a; r = r > 1 ? 1 : r; g = g > 1 ? 1 : g; bl = bl > 1 ? 1 : bl; }
    st_color(b, 0, r, g, bl, a);
}

/* a path object -> a PATH op in this commit (once per stream epoch per content); hash = SHA-256 over "FLP1" and the op body
 * after the hash, first 16 bytes. Returns 1 (hash written), 0 when the path cannot be read (the node is tiled). */
static inline int stq_path(stq *q, st_tap *t, const void *path, uint8_t hash[16]) {
    static const uint8_t verb[5] = {4, 0, 1, 2, 3}, takes[5] = {0, 1, 1, 2, 3};   /* CA code -> FLS1 verb, points it takes */
    if (stq_ptr(path, 0) != (uintptr_t)((intptr_t)q->layer_vt + q->pins->path_vt)) return 0;
    uint32_t ne = stq_u32(path, 0x14), np = stq_u32(path, 0x18);
    uintptr_t pts = stq_ptr(path, 0x20), codes = stq_ptr(path, 0x28);
    if (ne > 65536 || np > 3 * 65536 || (ne && (!stq_plausible(codes & ~(uintptr_t)7) || !codes)) || (np && !stq_plausible(pts))) return 0;
    uint32_t want = 0;
    for (uint32_t i = 0; i < ne; i++) { uint8_t c = ((const uint8_t *)codes)[i]; if (c > 4) return 0; want += takes[c]; }
    if (want != np) return 0;
    st_buf body = {0};
    st_vu(&body, ne);
    for (uint32_t i = 0; i < ne; i++) st_u8(&body, verb[((const uint8_t *)codes)[i]]);
    st_vu(&body, 2 * (uint64_t)np);
    for (uint32_t i = 0; i < np; i++) { st_f32(&body, stq_f64((const void *)pts, 16 * (size_t)i)); st_f32(&body, stq_f64((const void *)pts, 16 * (size_t)i + 8)); }
    if (body.bad || body.n > (256u << 10) || q->path_out + body.n > ST_PATH_BUDGET) { free(body.p); return 0; }   /* tiled */
    st_sha sh; st_sha_init(&sh); st_sha_add(&sh, "FLP1", 4); st_sha_add(&sh, body.p, body.n);
    uint8_t d[32]; st_sha_end(&sh, d); memcpy(hash, d, 16);
    /* sent this stream already? (the image table keys path objects too; their hash is the content's) */
    stq_img *s = stq_img_slot(q, (uintptr_t)path);
    if (!s || s->epoch != q->epoch || memcmp(s->hash, hash, 16)) {
        st_u8(&t->pre, ST_OP_PATH); st_raw(&t->pre, hash, 16); st_raw(&t->pre, body.p, body.n); t->nops++; q->path_out += body.n;
        if (s) { memcpy(s->hash, hash, 16); s->epoch = q->epoch; s->key = 0; s->w = s->h = 0; }
    }
    free(body.p);
    return 1;
}

static inline void stq_unsup(st_buf *u, unsigned *n, const char *why) {
    if (*n >= 16) return;
    (*n)++; st_str(u, why, strlen(why));
}

/* one layer and its subtree; returns the node id (0: refused) */
static uint32_t stq_layer(stq *q, st_tap *t, uint32_t ctx, const void *l, unsigned depth) {
    if (depth > 128 || !stq_plausible((uintptr_t)l) || stq_ptr(l, 0) != q->layer_vt || !stq_visit(q, (uintptr_t)l)) return 0;
    q->layers++;
    /* an invisible layer (hidden, or opacity 0, and no animations) ships no pixels, links no other context, and nothing
     * below it (children, mask) is walked */
    int visible = !(stq_u8(l, 0x2d) & 4) && stq_u8(l, 0x24) != 0;
    if (stq_ptr(l, 0x90)) visible = 1;
    /* children first: KIDS needs their ids */
    uintptr_t subs = visible ? stq_ptr(l, 0x70) : 0;
    uint32_t kid_stack[64], *kids = kid_stack, nk = 0, kcap = 64;
    if (subs && stq_plausible(subs)) {
        if (stq_u8(l, 0xd) & 0x20) {
            uint32_t k = stq_layer(q, t, ctx, (const void *)subs, depth + 1); if (k) kids[nk++] = k;
        } else {
            uint32_t cnt = stq_u32((const void *)subs, 0x10);
            if (cnt > ST_MAX_KIDS) cnt = ST_MAX_KIDS;
            for (uint32_t i = 0; i < cnt; i++) {
                if (nk == kcap) { uint32_t *nkp = (uint32_t *)malloc(sizeof(uint32_t) * kcap * 2); if (!nkp) break;
                                  memcpy(nkp, kids, sizeof(uint32_t) * nk); if (kids != kid_stack) free(kids); kids = nkp; kcap *= 2; }
                uint32_t k = stq_layer(q, t, ctx, (const void *)stq_ptr((const void *)subs, 0x18 + 8 * (size_t)i), depth + 1);
                if (k) kids[nk++] = k;
            }
        }
    }
    /* the mask layer: its own node, held by this one (not a child) */
    uintptr_t mk = visible ? stq_ptr(l, 0x78) : 0;
    uint32_t mask_id = mk && stq_plausible(mk) ? stq_layer(q, t, ctx, (const void *)mk, depth + 1) : 0;
    uintptr_t ext = stq_ptr(l, 0x88);
    if (ext && !stq_plausible(ext)) ext = 0;
    unsigned kind = ST_K_LAYER; uint32_t host_ctx = 0;
    uintptr_t sub = ext ? stq_ptr((const void *)ext, 0x0) : 0;
    if (sub && stq_plausible(sub) && stq_ptr((const void *)sub, 0) == (uintptr_t)((intptr_t)q->layer_vt + q->pins->layer_host_vt)) {
        kind = ST_K_HOST; host_ctx = visible ? stq_u32((const void *)sub, 0x1c) : 0;
        if (host_ctx && q->nhosted < ST_MAX_CTX) q->hosted[q->nhosted++] = host_ctx;   /* walked even when this node is unchanged */
    } else if (sub && stq_plausible(sub) && stq_ptr((const void *)sub, 0) == (uintptr_t)((intptr_t)q->layer_vt + q->pins->shape_vt)) {
        kind = ST_K_SHAPE;
    }
    /* the signature: the layer's own words, its extension's words and its contents' change words */
    uint64_t sig = st_fnv(ST_FNV0, (const char *)l + 0x8, 0x98) ^ kind;
    if (ext) sig = st_fnv(sig, (const void *)ext, 0x160);
    uintptr_t con = stq_ptr(l, 0x68);
    if (con && stq_plausible(con) && stq_ptr((const void *)con, 0) == (uintptr_t)((intptr_t)q->layer_vt + q->pins->image_vt))
        sig = st_fnv(sig, (const char *)con + 0x8, 0x28) ^ stq_ptr((const void *)con, 0x70);   /* image words only once it is one */
    else if (con) sig ^= (uint64_t)con;
    if (kind == ST_K_SHAPE) {   /* the shape's words and its path's points (paths may be edited in place: INFERRED) */
        sig = st_fnv(sig, (const char *)sub + 0x8, 0xa0);
        uintptr_t pa = stq_ptr((const void *)sub, 0x10), pp = pa && stq_plausible(pa) ? stq_ptr((const void *)pa, 0x20) : 0;
        uint32_t np = pa && stq_plausible(pa) ? stq_u32((const void *)pa, 0x18) : 0;
        if (pa && stq_plausible(pa)) sig = st_fnv(sig, (const char *)pa + 0x10, 0x20);
        if (pp && stq_plausible(pp) && np <= 4096) sig = st_fnv(sig, (const void *)pp, 16 * (size_t)np);
    }
    sig |= 1;
    uint32_t id;
    if (st_node_begin(t, ctx, (uint64_t)(uintptr_t)l, kind, sig, &id)) {
        st_buf *b;
        double bx = stq_f64(l, 0x48), by = stq_f64(l, 0x50), bw = stq_f64(l, 0x58), bh = stq_f64(l, 0x60);
        b = st_group(t, ST_G_BOUNDS); st_rect(b, bx, by, bw, bh);
        b = st_group(t, ST_G_POSITION); st_f32(b, stq_f64(l, 0x38)); st_f32(b, stq_f64(l, 0x40));
        b = st_group(t, ST_G_ANCHOR);
        if (ext) { st_f32(b, stq_f64((const void *)ext, 0xa8)); st_f32(b, stq_f64((const void *)ext, 0xb0));
                   b = st_group(t, ST_G_Z); st_f32(b, stq_f64((const void *)ext, 0xc0)); }
        else if (stq_u8(l, 0x32) & 0x40) { st_f32(b, 0); st_f32(b, 0); }   /* no extension: (0, 0) or the default (0.5, 0.5) */
        else { st_f32(b, 0.5); st_f32(b, 0.5); }
        b = st_group(t, ST_G_OPACITY); st_f32(b, stq_u8(l, 0x24) / 255.0);
        unsigned flags = 4;
        if (stq_u8(l, 0x2d) & 4) flags |= 1;
        if (stq_u8(l, 0x2d) & 1) flags |= 2;
        if (stq_u8(l, 0x30) & 4) flags |= 16;
        b = st_group(t, ST_G_FLAGS); st_vu(b, flags);
        float cr = ext ? stq_f32((const void *)ext, 0xe8) : 0;
        int radii_ok = 1;
        uintptr_t rad = ext ? stq_ptr((const void *)ext, 0x48) : 0;
        if (rad) {   /* cornerRadii: 4 x (f64 rx, f64 ry) at +0x18; uniform ones ship, others tile their corners */
            radii_ok = 0;
            if (stq_plausible(rad) && stq_ptr((const void *)rad, 0) == (uintptr_t)((intptr_t)q->layer_vt + q->pins->radii_vt)) {
                double r0 = stq_f64((const void *)rad, 0x18); radii_ok = r0 >= 0 && r0 < 1e5;
                for (int i = 1; i < 8 && radii_ok; i++) radii_ok = stq_f64((const void *)rad, 0x18 + 8 * (size_t)i) == r0;
                if (radii_ok) cr = (float)r0;
            }
        }
        b = st_group(t, ST_G_CORNERS); st_u8(b, 0); st_f32(b, cr); st_u8(b, 15); st_u8(b, stq_u8(l, 0x2c) & 1);
        if (mask_id) { b = st_group(t, ST_G_MASK); st_vu(b, mask_id); }
        float r = stq_f32(l, 0x10), g = stq_f32(l, 0x14), bl = stq_f32(l, 0x18), a = stq_f32(l, 0x1c);
        b = st_group(t, ST_G_BACKGROUND); stq_color(b, r, g, bl, a);
        if (kind == ST_K_HOST) { b = st_group(t, ST_G_HOST_CTX); st_vu(b, host_ctx); }
        /* what this reader does not ship yet: the viewer tiles the node */
        st_buf u = {0}; unsigned nu = 0;
        if (stq_u8(l, 0x31) & 4) stq_unsup(&u, &nu, "shadow");
        if (stq_ptr(l, 0x78) && !mask_id) stq_unsup(&u, &nu, "mask");
        if (stq_ptr(l, 0x90)) stq_unsup(&u, &nu, "animations");
        if (ext) {
            if (sub && kind == ST_K_LAYER) stq_unsup(&u, &nu, "subclass");
            if (kind == ST_K_SHAPE) {
                const void *sp = (const void *)sub; uintptr_t pa = stq_ptr(sp, 0x10); uint8_t ph[16] = {0};
                int extra = 0;
                for (size_t o = 0x50; o < 0x60 && !extra; o += 8) extra = stq_ptr(sp, o) != 0;
                for (size_t o = 0x78; o < 0xa0 && !extra; o += 8) extra = stq_ptr(sp, o) != 0;
                if (extra) stq_unsup(&u, &nu, "shapeProps");
                if (pa && (!stq_plausible(pa) || !stq_path(q, t, (const void *)pa, ph))) stq_unsup(&u, &nu, "path");
                b = st_group(t, ST_G_SHAPE); st_raw(b, ph, 16);
                stq_color(b, stq_f32(sp, 0x18), stq_f32(sp, 0x1c), stq_f32(sp, 0x20), stq_f32(sp, 0x24));
                stq_color(b, stq_f32(sp, 0x38), stq_f32(sp, 0x3c), stq_f32(sp, 0x40), stq_f32(sp, 0x44));
                st_f32(b, stq_f64(sp, 0x68)); st_f32(b, 0); st_f32(b, stq_f64(sp, 0x60));
                st_u8(b, 0); st_u8(b, 0); st_u8(b, 0); st_f32(b, stq_f64(sp, 0x70)); st_u8(b, 0); st_f32(b, 0);
            }
            if (stq_ptr((const void *)ext, 0x10)) {
                uintptr_t tr = stq_ptr((const void *)ext, 0x10);
                if (stq_plausible(tr)) { double m[16]; for (int i = 0; i < 16; i++) m[i] = stq_f64((const void *)tr, 0x18 + 8 * (size_t)i);
                    b = st_group(t, ST_G_TRANSFORM); st_mat(b, m); }
            }
            if (stq_ptr((const void *)ext, 0x30)) stq_unsup(&u, &nu, "contentsCenter");
            if (!radii_ok) stq_unsup(&u, &nu, "cornerRadii");
            if (stq_ptr((const void *)ext, 0x58)) stq_unsup(&u, &nu, "compositingFilter");
            if (stq_ptr((const void *)ext, 0x60)) stq_unsup(&u, &nu, "filters");
            if (stq_u8((const void *)ext, 0xf3)) stq_unsup(&u, &nu, "border");
        }
        if (con && visible) {
            double scale = ext ? stq_f32((const void *)ext, 0x130) : stq_u8(l, 0x26);
            st_buf *cb = st_group(t, ST_G_CONTENTS); st_buf tint = {0};
            unsigned swz = ext ? stq_u8((const void *)ext, 0x15c) : 0;   /* contentsSwizzle: 0 RGBA, 1 AAAA, others not shipped */
            if (swz > 1) stq_unsup(&u, &nu, "contentsSwizzle");
            if (!stq_plausible(con) || !stq_image(q, t->cur ? &t->nodes[t->cur - 1] : NULL, (const void *)con, scale, stq_u8(l, 0x29) >> 4, swz == 1, cb, &tint)) {
                cb->n = 0; st_u8(cb, 0); stq_unsup(&u, &nu, "contents");
            } else if (tint.n) { b = st_group(t, ST_G_TINT); st_raw(b, tint.p, tint.n); }
            free(tint.p);
        }
        if (q->retry) { t->nodes[t->cur - 1].sig = 0; q->retry = 0; q->nretry++; }   /* described again next commit */
        if (nu) { q->unsupported++; b = st_group(t, ST_G_UNSUPPORTED); st_u8(b, nu); st_raw(b, u.p, u.n); }
        free(u.p);
    }
    st_mask(t, mask_id);
    st_kids(t, kids, nk);
    st_node_end(t, 0);
    if (kids != kid_stack) free(kids);
    return id;
}

/* one commit: every context in ids (and those their host links reach), walked under its own lock.
 * Images go to the ring before the commit message (out_imgs, then out). */
static inline int stq_commit(stq *q, st_tap *t, const uint32_t *ids, unsigned n, uint32_t display_ctx, double media, st_buf *out) {
    if (q->ok != 1) return -1;
    if (t->next_id > ST_MAX_ID / 2) t->snapshot = 1;   /* the ids restart (st_commit_begin): a full SNAPSHOT, paths too */
    if (t->snapshot) { q->epoch++; q->nseen = 0; }   /* a new stream: every context walked, every image sent again */
    if (!++q->cgen) q->cgen = 1;
    memcpy(q->wbytes, q->wnext, sizeof q->wbytes); memset(q->wnext, 0, sizeof q->wnext); memset(q->wseen, 0, sizeof q->wseen);
    q->nhosted = 0; q->img_out = 0; q->path_out = 0; q->retry = 0; q->vis_n = 0; q->overflow = 0;
    if (!++q->gen) { memset(q->vis_gen, 0, q->vis_cap * sizeof(uint32_t)); q->gen = 1; }
    st_commit_begin(t, media);
    uint32_t done[ST_MAX_CTX]; unsigned nd = 0;
    uint32_t todo[ST_MAX_CTX]; unsigned nt = 0;
    for (unsigned i = 0; i < n && nt < ST_MAX_CTX; i++) if (ids[i]) todo[nt++] = ids[i];
    for (unsigned i = 0; i < nt && nd < ST_MAX_CTX; i++) {
        uint32_t ctx = todo[i]; int dup = 0;
        for (unsigned k = 0; k < nd && !dup; k++) dup = done[k] == ctx;
        if (dup) continue;
        done[nd++] = ctx;
        void *c = q->byId(ctx);
        if (!c) continue;
        uint32_t seed = q->changed ? q->changed(c) : 0;
        unsigned si = 0; while (si < q->nseen && q->seen[si].ctx != ctx) si++;
        if (si == q->nseen && q->nseen < ST_MAX_CTX) { q->seen[si].ctx = ctx; q->seen[si].seed = seed; q->seen[si].nh = 0; q->seen[si].again = 1; q->nseen++; }
        int known = si < q->nseen && st_ctx_find(t, ctx);
        if (known && q->changed && q->seen[si].seed == seed && !q->seen[si].again) {   /* nothing in this context moved: its nodes stay */
            q->release(c); q->skipped_ctx++;
            for (unsigned k = 0; k < q->seen[si].nh && nt < ST_MAX_CTX; k++) todo[nt++] = q->seen[si].hosted[k];
            continue;
        }
        q->lock(c);
        const void *root = q->root(c);
        unsigned h0 = q->nhosted; uint32_t r0 = q->nretry;
        uint32_t rid = root ? stq_layer(q, t, ctx, root, 0) : 0;
        q->unlock(c); q->release(c);
        st_ctx_root(t, ctx, rid);
        if (si < q->nseen) {
            q->seen[si].seed = seed; q->seen[si].again = q->nretry != r0; q->seen[si].nh = 0;   /* a node left over: walk again */
            for (unsigned k = h0; k < q->nhosted && q->seen[si].nh < 32; k++) q->seen[si].hosted[q->seen[si].nh++] = q->hosted[k];
        }
        for (unsigned k = h0; k < q->nhosted && nt < ST_MAX_CTX; k++) todo[nt++] = q->hosted[k];
    }
    /* contexts gone from the scene */
    for (unsigned i = 0; i < t->nctx;) {
        int live = 0; for (unsigned k = 0; k < nd && !live; k++) live = done[k] == t->ctxs[i].ctx;
        if (!live) {
            for (unsigned k = 0; k < q->nseen; k++) if (q->seen[k].ctx == t->ctxs[i].ctx) { q->seen[k] = q->seen[--q->nseen]; break; }
            st_ctx_drop(t, t->ctxs[i].ctx);
        } else i++;
    }
    if (q->overflow) t->ops.bad = 1;   /* the visit budget was spent: the commit is refused (the caller backs off) */
    if (q->scratch_cap > (4u << 20)) { free(q->scratch); q->scratch = NULL; q->scratch_cap = 0; }
    return st_commit_end(t, display_ctx, out);
}
#endif
