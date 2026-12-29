/* Frostline CPU Liquid Glass (glass-parity phase B). Standalone, no Apple calls.
 *
 * Renders iOS 26 "regular" glass (UIGlassEffect -> CABackdropLayer + glassBackground) in place over an 8-bit
 * premultiplied RGBA/BGRA destination that already holds the backdrop B (everything composited below the glass).
 * Model: glass-parity/spec.md §3-§4 (MEASURED parameters, INFERRED operators); calibration knobs in fg_tuning.
 * Units: device pixels; at Frostline's 1x a point is a pixel.
 */
#ifndef FROSTLINE_GLASS_CPU_H
#define FROSTLINE_GLASS_CPU_H
#include <stddef.h>
#include <stdint.h>

#define FG_MAX_SHAPES 8   /* lab 2 glass phase N: 8 (a 5-element UIKit glass group, MEASURED) */

typedef struct {
    float color[4], height, angle, spread, amount, height_scale, height_offset, spread_scale, spread_offset;
} fg_highlight;

typedef struct {
    int highlight;
    float highlight_curvature;
    fg_highlight lights[2];
    /* Shapes in destination pixel coordinates (x right, y in destination row order); capsules, r = min(w,h)/2. */
    int n;
    float x[FG_MAX_SHAPES], y[FG_MAX_SHAPES], w[FG_MAX_SHAPES], h[FG_MAX_SHAPES];
    float hh;              /* the material's h (glassBackground inputInnerRefractionHeight / 0.25) */
    int flat;              /* glass-4: InnerRefractionHeight 0 (no lens, inner or outer); hh is then the shapes' short side */
    int y_up;              /* 1 when destination row order is bottom-up (screen up = +y) */
    float saturation;      /* inputFaceColorMatrixSaturation read from the filter itself (the default material's saturation when pm = 0) */
    float fill_alpha;      /* 1: the default material has its fill, 0: not (filter saturation > 1.15, the fill-less bar material) */
    int tinted;            /* the group has a backdrop-aware tint (drawn by glass_ca.c through fg_tint_over; log only here) */
    int bgra;              /* channel order of the destination */
    /* lab 2 phase I: per-shape, per-corner radii read from the app's layers (glass_hint.m "S ... tl tr bl br cont"),
     * order top-left, top-right, bottom-left, bottom-right in destination rows (y down). All four <= 0: capsule
     * (r = half the short side; the pre-phase-I behaviour, so a zeroed shape is unchanged); one <= 0 while another is
     * > 0: a square corner (maskedCorners). ccont: 1 = cornerCurve continuous (Apple's smooth corner, drawn as a p-norm
     * corner over 1.5287 r). */
    float cr[FG_MAX_SHAPES][4];
    unsigned char ccont[FG_MAX_SHAPES];
    /* np1 2a: a contents-mode SDF element's own distance grid (sdf_grid.h), drawn over the shape's rect instead of the capsule;
     * NULL for rect and capsule shapes. Owned by glass_ca.c's grid cache, valid for the render call. */
    const struct fg_grid *grid[FG_MAX_SHAPES];
    /* lab 2 glass phase K: the plain vibrantColorMatrix of the group's "SDF" layer (rows r, g, b, a; columns r, g, b, a, bias),
     * read from the app's layer (glass_hint.m flag 2). sdfm = 0: none known. style: the scene's userInterfaceStyle (1 light,
     * 2 dark, 0 unknown): only picks the default material when the app's filter inputs are unknown (pm = 0). */
    int sdfm, style;
    float M[20];
    /* lab 2 glass phase M: smooth = the union CASDFLayer's smoothness (glass_hint.m "K"; GlassEffectContainer merges neighbouring
     * shapes with it: smooth-min union of the shape SDFs, 0 = the hard union of phases B-L) */
    float smooth;
    /* lab 2 glass phase N: the material, always the group's own glassBackground inputs (glass_hint.m "P", KVC on the app's
     * filter): FaceColorMatrixBlack / White / Saturation, FaceColorMatrixFillColor (r, g, b, a), BlurRadius, RefractionOpacity.
     * pm = 0: not known (no hint matched); fg_render then uses the default material of the scene's appearance (glass_cpu.c). */
    int pm;
    float pm_black, pm_white, pm_sat, pm_fill[4], pm_blur, pm_refr;
    float pm_tone, pm_clamp;   /* lab 2 t137: the material's SDRHoldingToneWhite and Clamp (0 = not given) */
    /* lab 2 t128: the group's own shadow inputs (glassBackground inputSDRShadowOpacity, inputShadowRadius; glass_hint.m "P"). 0 = not
     * known: fg_tuning shadow_opacity and a 24 pt radius (the values every UIKit and SwiftUI glass reported on 26.5, MEASURED t128). */
    float pm_shadow, pm_shadow_r;
    /* the blur's own ramp (glassBackground inputBlurOpacity0/1 at inputBlurDistance0/1, points, negative inside) and the px per point of the
     * backdrop Core Animation captures for this glass on the real screen (the layer's scale x 3); 0 = not known: fg_render's own values */
    float pm_bo0, pm_bo1, pm_bd0, pm_bd1, pm_cell;
    /* iOS 27, glassBackground inputBlurFill*: a second, much softer picture of the page is laid into what the lens reads, before the face takes its
     * levels: the lighter of the two at pm_fill_light, the darker at pm_fill_dark, then the soft one itself at pm_fill_norm. That is what keeps the
     * page's text from being read through a bar whose own BlurRadius is 0. All 0 (iOS 26.5 has no such inputs): none. */
    float pm_fill_blur, pm_fill_light, pm_fill_dark, pm_fill_norm;
    /* iOS 27, inputFaceColorMatrixMaxLumaSDR: what a white page comes to before the face takes its levels, brighter places grow greyer on the
     * way; 1 or 0 (not told): no limit */
    float pm_max_luma;
    /* iOS 27, glassBackground inputRingShadow*: a thin dark line along the edge, black at pm_ring_op from the edge pm_ring_width points inwards,
     * softened with a Gaussian of pm_ring_blur points, moved pm_ring_off points down; it lies over the face and under the highlight. pm_ring_mask:
     * how much of what the softening carries out of the glass is left away (1: all). pm_ring_op 0 (iOS 26.5 has no such inputs): none. */
    float pm_ring_op, pm_ring_blur, pm_ring_width, pm_ring_off, pm_ring_mask;
    /* glass-3: the inner lens, glassBackground inputInnerRefractionAmount and inputInnerRefractionHeight (points, glass_hint.m "P").
     * 0 = not known: -0.8 h over 0.25 h (the values UIKit glass reports: Backyard Birds' tab bar, h 62, -49.6 over 15.5). */
    float pm_in_amt, pm_in_h;
    /* parityfix-B r15: the group's backdrop layer rect (glass_hint.m "G x y w h"), in the shapes' units; cap = 0: not known. The backdrop
     * the glass samples ends there: what lies beyond it in the capture region (the margin fg_render adds for the outer lens) is not
     * the layer's backdrop, so taps past the rect read it mirrored at its edge (MEASURED Moonlight: the glass at the top of the landscape
     * navigation bar took the black band above it into its rim, a 7 px dark ramp the Mac does not have; Backyard Birds: the Mac
     * mirrors, the edge pixel drew a flat band). */
    int cap; float capx, capy, capw, caph;
} fg_shape;

typedef struct {
    float blur_k;          /* the blur's radius for a BlurRadius of 1 (glass_cpu.c fg_blur_level) */
    float inner_scale;     /* multiplies the inner lens displacement (the material's InnerRefractionAmount; 1 = as the app gives it) */
    float outer_scale;     /* multiplies the outer lens displacement 0.2h*0.3 */
    float rim_intensity;   /* specular lobe peak (additive, SDR) */
    float rim_band_pt;     /* specular band width inside the edge */
    float rim_color_mix;   /* 0 = white lobes, 1 = backdrop-coloured rim */
    float shadow_opacity;  /* inputSDRShadowOpacity when the app's is not known (pm_shadow = 0) */
    /* lab 2 t128: the shadow is the shape's alpha, offset shadow_off_pt down and Gaussian-blurred, at opacity shadow_gain x the app's
     * SDRShadowOpacity, sigma shadow_sigk x its ShadowRadius (points); approximated per pixel as 0.5 erfc(d / (sqrt2 sigma)) of the
     * offset shape's SDF d, and drawn out to 2.4 sigma beyond the capture region (fg_shadow_box). Fit to the iOS 26.5 sim (ParityProbe
     * back button, 44 pt, light, white page, mac-b1-pinned): A 0.067 at SDR 0.08 (see shadow_pow), sigma 16 pt of 24, 8 pt down, rms 0.89 levels
     * (MEASURED). shadow_model 0 = the phase B/N shadow (1 - op exp(-d^2 / 2 12^2), faded over the region's outer 0.2h): it drew a grey
     * box around every glass on a light page (Wikipedia, t128). */
    float shadow_model, shadow_gain, shadow_sigk, shadow_off_pt;
    /* lab 2 t128: A = shadow_gain x SDRShadowOpacity ^ shadow_pow. Two materials (MEASURED, iOS 26.5 sim, light): the 44 pt back button
     * (SDR 0.08) A 0.067 and the medium-detent sheet (SDR 0.24, ParityProbe sheets-01-open: 4.4 % at 1.3 pt, 2.9 % at 8 pt beside it,
     * 5.9 % below) A 0.094, both sigma 16 pt, 8 pt down: gain 0.146, pow 0.308 (INFERRED in between and beyond) */
    float shadow_pow;
    float bgra;       /* >= 0.5: the destination is BGRA (DisplayHost's SW surfaces, MEASURED phase L); applied by glass_ca.c */
    /* phase L cost: panels (short side > h) shade their interior from a face grid (half resolution) beyond half_band_pt inside the
     * edge; the rim band stays at full resolution */
    float half_res, half_band_pt;
    /* lab 2 glass phase M: tint_on (>= 0.5) applies the group's tint matrix (SwiftUI "T", UIKit's backdrop-aware tint in the G line);
     * smooth_on merges a group's shapes with its CASDFLayer smoothness x smooth_scale */
    float tint_on, smooth_on, smooth_scale;
    float morph_match, devout_on, smooth_lattice;   /* glass_ca.c: morph/moving-panel hint matches, device-space draw of unlifted outputs */
    /* lab 2 glass phase N: ONE material model for every glass (glass_cpu.c fg_material). Global model parameters, fit jointly to the
     * iOS 26.5 sim parity probe ground truth (v1 + v2, light + dark); nothing here is per app, per class or per capture.
     *  ad_*: the luma adaptation UIKit/SwiftUI apply to the face inputs from the backdrop layer's currentLuma (spec 3.3; on Linux that
     *  feedback does not reach the app, so the app reports its unadapted inputs and the adaptation is applied here from the measured
     *  backdrop luma La = min(L, ad_lmax), ad_lmax_l for the light-range face) as an envelope: the app's own value stands unless the adapted level is beyond it.
     *  Dark-range face (white < 0.75): white = max(white, ad_w0 + ad_w La), black = max(black, white - ad_span),
     *  fill alpha = max(fill alpha, ad_f0 + ad_f La). Light-range face (black > 0.4): black = min(black, ad_lb0 - ad_bl La),
     *  fill alpha = max(fill alpha, ad_lf0 + ad_fl La). A fill-less face (alpha 0: .clear, the bar material) keeps no fill.
     *  ad_rel / ad_rel_l (0..1) move each base level (ad_w0, ad_f0 / ad_lb0, ad_lf0) toward the app's own input value (1 = relative).
     *  pm_mk: mix of the group's SDF-layer matrix M over the face (0 = the face alone). */
    float ad_lmax, ad_w, ad_span, ad_f, ad_bl, ad_fl, pm_mk, ad_w0, ad_f0, ad_lb0, ad_lf0, ad_lmax_l, ad_rel, ad_rel_l;
    /* lab 2 t125: the light-range adaptation applies to materials whose white is at least ad_lwmin (the regular light glass it was fit
     * on: white 0.97-1.03). The keyboard's material (black 0.45, white 0.9, fill 0.91,0.93,0.98 at 0.3) is outside that range: adapted,
     * its fill alpha went 0.3 -> 0.73 and the keyboard drew (233,237,245) where Apple's is (226,228,232) (MEASURED Ice Cubes, t123/t125);
     * as the app gives it, over the 240 page, the face is (225,227,231). File key "adlwmin"; 0 = the adaptation for every light material. */
    float ad_lwmin;
    /* lab 2 t137: UIKit's glass materials carry SDRHoldingToneWhite (0.97 on the light materials) and Clamp (1.07): the face is
     * computed in extended range (white 1.03) and held to SDR white. tone_mode 0 = off (the face clips at 1, as before), 1 = the face
     * times the holding tone, 2 = a knee: linear to the holding tone, then (tone..clamp) compressed onto (tone..1).
     * The tone applies only to materials outside the light-range fit (that fit, made against the sim's output, already holds it).
     * ad_lbmin: the light-range adaptation applies to materials whose black is above it (it was fit on the regular light glass,
     * black 0.8-0.85; 0.4 until t137 also took the 0.5-black menu platter and raised its fill 0.4 -> 0.65). File keys "tonemode",
     * "adlbmin". */
    float tone_mode, ad_lbmin;
    float pm_chan;   /* levels: 0 = on the luma with the chroma following (spec 3.3), 1 = per channel; blended */
    /* the light-range face's own chan / mk (the dark-range face uses pm_chan / pm_mk) */
    float pm_chan_l, pm_mk_l;
    /* the neutral-range face (neither: black <= 0.4 and white >= 0.75: SwiftUI .clear, and the regular light glass of iOS 27) has its own
     * chan; below 0 the chroma is kept as it is and only the luma takes the levels, which is Core Animation's own rule. MEASURED on Apple's
     * simulator, iOS 27.2, black 0.4 white 1.03 fill 0.2, nine colours of a page under a glass: off by 4 of 255 in the middle and 8 at most;
     * per channel (1, the default) by 16 and 45, a glass over a coloured page came out pale. So iOS 27.2 has -1 (glass_ca.c fg_builds) and
     * iOS 26.5, where nobody has asked it of .clear, keeps 1. */
    float pm_chan_n;
    /* lab 2 t138: QuartzCore's gaussianBlur filter (a CABackdropLayer's blur, e.g. the selected tab pill: gaussianBlur 2 + its colour
     * matrix) is drawn here (fg_gauss_rect) instead of by CA's software blur, whose output spreads colour ~20 pt past an edge as a flat
     * cast (MEASURED, an RN app home pill over a purple poster: right half R-G 6, Apple 1). gauss_self < 0.5 hands it back to CA;
     * gauss_k scales sigma (sigma = gauss_k x inputRadius). File keys "gaussself", "gaussk". */
    float gauss_self, gauss_k;
    /* lab 2 glass phase P: cap on the chroma gain of the face's luma lift (0 = off). The lift (levels on the luma, chroma following)
     * multiplies the backdrop chroma by Y'/Y, about x3 over a near-black backdrop, where the content-matched iOS 26.5 sim draws
     * near-neutral glass (MEASURED: an RN app's discs R-B +1 over a +3 page; phase N +5/+6). Over the parity probe's bright
     * backdrops the sim does keep chroma gains up to about 2 (cap 1 costs +0.24 mean, cap 2 0.00 on the 90 fit cases). */
    float ch_cap;
    float native_highlight;   /* Phase Q: 0 restores legacy rim for paired P/Q captures. */
    float native_face;   /* Phase Q: native affine YCC face; 0 restores the N/P lift for diagnostics. */
} fg_tuning;

typedef struct {
    /* per-instance state: luma adaptation (4 Hz, eased) and the reuse cache */
    float L_target, L_cur;
    uint64_t last_luma_ns, last_ease_ns;
    uint64_t last_hash;
    int cache_w, cache_h, cache_x, cache_y;
    uint8_t *cache;        /* last output tile (region), reused when backdrop + params unchanged */
    size_t cache_cap;
    uint32_t key;          /* geometry key */
    int used;
    float L_pending;       /* lab 3 0185: last quantized luma measured; adopted as L_target only when measured twice in a row */
    int64_t luma_bucket;   /* lab 3 v185: the fg_cpu_luma_bucket of the last measurement (grid mode) */
    /* lab 2 t128: the shadow outside the capture region (fg_shadow_box minus the region): 16-bit darkening per pixel, rebuilt when the
     * shapes move relative to the box or the box changes */
    uint32_t ring_key; int ring_x, ring_y, ring_w, ring_h, ring_rx, ring_ry, ring_rw, ring_rh;
    uint16_t *ring; size_t ring_cap;
} fg_state;

typedef struct {
    double capture_ms, blur_ms, shade_ms;
    int region_px, reused;
} fg_stats;

/* lab 2 SHOWCASE-1 x-ray (diagnostic, off by default). When the caller sets fg_xray_req for one fg_render call, that call skips
 * the reuse cache (the cached tile is the same bytes) and copies its real intermediate buffers here; nothing it draws changes.
 * Float RGBA in r, g, b, a order (whatever the destination's byte order), region-local, row-major. The per-pixel planes refr ..
 * out are written by the fused shade loop at the points where each value exists; a = 0 where the loop never produced it. */
typedef struct {
    int rx, ry, rw, rh;          /* region in destination pixels */
    int gw, gh; float gs;        /* blur grid size and its px/pt */
    int fast;                    /* 1: large-panel fast path (only backdrop, blur and out are recorded) */
    float sigma, L, black, white, fill[4], sat, refr_op, outer_px;
    float *backdrop;             /* rw*rh: the sharp capture (pass 1) */
    float *blur;                 /* gw*gh: the blurred grid (pass 2), as fg_blur left it */
    float *refr;                 /* rw*rh: the lens-sampled colour before the face (inner: blurred tap [+ sharp mix]; outer ring: sharp tap) */
    float *face;                 /* rw*rh: after fg_face (levels, saturation, fill, SDF matrix mix) */
    float *hl;                   /* rw*rh: the key/fill highlight on its own, premultiplied (a = its coverage) */
    float *rim;                  /* rw*rh: the face with the highlight composited */
    float *edge;                 /* rw*rh: after the coverage blend with the outer lens tap (before the shadow) */
    float *out;                  /* rw*rh: the region fg_render wrote (after the shadow) */
} fg_xray;
extern fg_xray *fg_xray_req;

void fg_default_tuning(fg_tuning *t);
/* lab 4 L4-0086: nonzero = luma sampling and easing are held (a same-frame comparison render: the damage verifier) */
extern int fg_cpu_freeze;
/* lab 3 v185: >= 0 = the caller's device-time luma bucket (one measurement per bucket: the first render in a new one); -1 = the
 * old rule (the first render 250 ms after the previous measurement, a phase carried over from the slot's first draw). */
extern int64_t fg_cpu_luma_bucket;
/* lab 3 v185: nonzero = one "frostline-glass-luma" stderr line per measurement (capped), with fg_cpu_luma_dev_ns (the caller's device ns) */
extern int fg_cpu_luma_log;
extern uint64_t fg_cpu_luma_dev_ns;
/* lab 2 t128: the shadow's extent in destination pixels (the shapes' union grown by the shadow's reach), for the caller's sample area
 * and native window */
void fg_shadow_box(const fg_shape *s, const fg_tuning *t, float *x0, float *y0, float *x1, float *y1);
/* lab 2 t128: set by the caller when the destination rect handed to fg_render is a window into a larger output (not the output's
 * own edges): the shadow then fades out over 0.2h inside any window edge that cuts it, instead of ending in a hard step */
extern int fg_shadow_soft_clip;
/* lab 2 t128: the screen in the destination's pixels (set by the caller; 0 = unknown): a window edge on it is the screen's own edge,
 * where the shadow simply leaves the screen (no fade) */
extern int fg_screen_w, fg_screen_h;
/* lab 2 t129: destination pixels per point for the next fg_render calls (1 = every presented frame; 3 = `screenshot --native` at 3x).
 * fg_render then takes the shapes in points and shades at that resolution (see fg_scale_inputs). Set by the caller around the call. */
extern float fg_pxpt;
/* dst points at destination pixel (dx0, dy0); stride may be negative. clip = writable destination rect. */
void fg_render(uint8_t *dst, ptrdiff_t stride, int dx0, int dy0, int dw, int dh,
               const fg_shape *s, const fg_tuning *t, fg_state *st, uint64_t now_ns, fg_stats *stats);
/* progressive (variable) blur over a device rect: sigma(row) = sigma_max * mask(row), mask = 1 at the top edge
 * falling to 0 at the bottom edge with a smoothstep (the app's VariableBlurView header); four blur levels,
 * interpolated per row. Reads and writes dst in place. */
void fg_vblur(uint8_t *dst, ptrdiff_t stride, int dx0, int dy0, int dw, int dh,
              float x, float y, float w, float h, float sigma_max, float mask_start, fg_stats *stats);
/* lab 2 t138: gaussian blur (sigma px) of the rect x, y, w, h of a premultiplied BGRA destination, in place, then the optional
 * CA::ColorMatrix m (4x5 row-major: rows r g b a, columns r g b a bias; bias x alpha keeps it premultiplied) */
void fg_gauss_rect(uint8_t *dst, ptrdiff_t stride, int dx0, int dy0, int dw, int dh, int x, int y, int w, int h, float sigma, const float *m);
/* selected-tab lens (spec §4 item 8, diagnostics only: CA draws the lens's own backdrop filters): blur + lift inside a capsule */
void fg_lens(uint8_t *dst, ptrdiff_t stride, int dx0, int dy0, int dw, int dh,
             float x, float y, float w, float h, float sigma, float sat, float bias, fg_stats *stats);
/* lab 2 glass phase M: SwiftUI's backdrop-aware tint (glass_hint.m "T"): every pixel the shapes cover (AA coverage x opacity) is
 * replaced by clamp(Mt [c 1]) of what is under it (the glass just drawn); Mt rows r g b a, columns r g b a bias, as CAColorMatrix */
void fg_tint_over(uint8_t *dst, ptrdiff_t stride, int dx0, int dy0, int dw, int dh, const fg_shape *s, const float Mt[20], float opacity, fg_stats *stats);
/* signed distance (px) and outward normal of the union of s's shapes (smooth-min when s->smooth > 0) */
float fg_union_sdf(const fg_shape *s, float px, float py, float *nx, float *ny);
/* signed distance (px) and outward normal of shape i of s (capsule or rounded rectangle, see fg_shape.cr) */
float fg_shape_sdf(const fg_shape *s, int i, float px, float py, float *nx, float *ny);
/* lab 2 glass phase N: the adapted face levels of a material (see fg_tuning ad_*), exposed for tests */
void fg_material(const fg_shape *s, const fg_tuning *t, float L, float *black, float *white, float fill[4]);
#endif
