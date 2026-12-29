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
 *   layer +0x10 background colour f32 RGBA, +0x23 colour flag, +0x24 opacity u8 (/255), +0x25 shadowOpacity u8 (/255),
 *   +0x26 contentsScale u8, +0x29 hi nibble contentsGravity (CA order), +0x2c.0 continuous corners, +0x2d.0 masksToBounds,
 *   +0x2f.5 allowsEdgeAntialiasing, +0x29 lo nibble edgeAntialiasingMask (READ in Layer::show +0x44264, bits 61 and 8 to 11 of the word at +0x28;
 *   Renderer::alloc_layer +0x6a7fc reads the first from the same byte),
 *   +0x2d.2 hidden, +0x30.2 allowsGroupOpacity, +0x32.6 anchor (0, 0) when there is no extension (else (0.5, 0.5)),
 *   +0x38 position f64 x2, +0x48 bounds f64 x4, +0x68 contents, +0x70 sublayers (+0xd.5: a single layer, else an array:
 *   count u32 +0x10, items +0x18), +0x78 mask, +0x80 name, +0x88 extension, +0x90 animations (an array: count u32 +0x10,
 *   items +0x18).
 *   extension +0x0 subclass object, +0x10 transform object (f64 4x4 at +0x18), +0x28 contentsRect, +0x30 contentsCenter (both
 *   Vectors of corners, stq_corners), +0x48 cornerRadii object (4 x f64 rx, ry at +0x18),
 *   +0x58 compositingFilter (stq_compositing), +0x60 filters, +0x68 backgroundFilters, +0x70 meshTransform (MEASURED 12-17:
 *   Wikipedia's screen containers spring from and back to the object here, nil at rest), +0x78 shadowPath (a path object,
 *   stq_path), +0xa8 anchor f64 x2, +0xc0 zPosition f64, +0xc8 shadowColor f32 RGBA premultiplied (INFERRED, as the other
 *   colours), +0xdc shadowOffset f32 x2, +0xe4 shadowRadius f32 (the shadow MEASURED 12-17 on 79 Wikipedia feed cards: the
 *   36 whose app-side layers say shadowOpacity 0.13, radius 10 and a path hold 0x21 at layer +0x25, 10 at +0xe4 and a path
 *   object at +0x78; the 43 without hold 0, the CALayer defaults (0, -3) and 3, and nil. Layer +0x31.2, which an older
 *   reader took for a shadow, is set on 221 window layers whose app-side layers have none), +0xe8 cornerRadius f32 (stq_corner),
 *   +0xf0 borderWidth f32, +0xf4 borderColor f32 RGBA premultiplied (MEASURED: the AnimProbe 4 pt border; the high byte of
 *   the width is what an older reader took for a border flag), +0x11c contentsMultiplyColor f32 RGBA premultiplied
 *   (MEASURED: SF Symbol tints and status bar glyphs live here), +0x130 contentsScale f32,
 *   +0x15c contentsSwizzle u8 (1 = AAAA; 72/72 against 0/442).
 *   image +0xc flags (bit 0x4000: a padded backing store), +0x10 w u32, +0x14 h u32, +0x1c that store's padding (u16
 *   columns, u16 rows above them: MEASURED 12-17 on Wikipedia, 30 of 30 flagged images are their layer's bounds x scale once
 *   it is taken off, and 162 unflagged ones hold 0), +0x48 tint f32 RGBA premultiplied (A8; INFERRED from the rest, every one measured has
 *   alpha 1: a translucent label or button colour is in the coverage), +0x70 pixels, +0xa8 format (low byte), +0xb0 rowbytes.
 *   layer-host subclass +0x1c hosted context id. Gradient subclass: stq_gradient. Contents may be a CA::Render::Surface
 *   (IOSurface-backed, decoded photos: +0x10 w, +0x14 h, +0x7c format, +0x80 the IOSurface): not read yet, tiled.
 *   shape-layer subclass +0x10 path object (null: no path), +0x18 fillColor f32 RGBA, +0x38 strokeColor f32 RGBA, +0x60 strokeEnd
 *   f64, +0x68 lineWidth f64, +0x70 miterLimit f64; +0x50..0x60 and +0x78..0xa0 zero in every shape seen (76: no dashes, caps,
 *   joins, fill rule or strokeStart), so anything there is a property this reader does not ship. Path object +0x14 element count
 *   u32, +0x18 point count u32, +0x20 points (f64 x, y), +0x28 element codes u8 (1 move, 2 line, 3 quad (INFERRED), 4 curve,
 *   0 close).
 * Colours are stored premultiplied.
 * Animations (read from QuartzCore's own decoders and its reverse serializer CAReverseSerialization, then MEASURED on the
 *   AnimProbe fixture, whose every parameter is known): +0xc u8 kind (5 basic, 0x35 spring, 0x1b keyframe) | flags << 8
 *   (bit 1 additive, 2 cumulative, 3 removedOnCompletion, 9 invalidated: QuartzCore no longer evaluates it, set when it
 *   finishes on its layer's clock or is replaced or removed; keyframe 17/18 rotationMode auto/autoReverse), +0x28 timing,
 *   +0x30 timing function (a Vector c1x c1y c2x c2y; none: linear), +0x40 hash of the key's name, +0x60 key path (bit 0 set:
 *   atoms inline, low word >> 1 then the high word; else a pointer to {u32 n, u32 atoms[n]}, bit 30 = an index).
 *   Timing +0xc flags << 8 (bit 0 autoreverses, 1 fill forwards, 2 fill backwards, 3: +0x18 is repeatDuration), +0x10 speed
 *   f32, +0x18 repeatCount (or repeatDuration) f64, +0x20 duration f64, +0x28 beginTime f64 (in the layer's time: equal to
 *   DisplayHost's media time only when no ancestor changes the clock; a parent at speed 0.1 gives 0.1 x media time),
 *   +0x30 timeOffset f64.
 *   Basic/spring +0x70 from, +0x78 to, +0x80 by (Vectors: count u32 +0x10, f64 +0x18; colours r g b a + one more).
 *   Spring +0x98 mass, +0xa0 stiffness, +0xa8 damping, +0xb0 initialVelocity (f64), +0xb8 allowsOverdamping u8.
 *   Keyframe +0x70 values (an array of Vectors), +0x78 keyTimes, +0x80 timing functions (4 values each), +0x88 path,
 *   +0x90 calculationMode u8 (0 discrete, 1 linear, 2 paced, 3 cubic, 4 cubicPaced), +0x98/+0xa0/+0xa8 tension/continuity/bias.
 * Sources (glass B, MEASURED 23F77 disassembly and printers; SEC-glassB-prenote): a portal (subclass PortalLayer, 0x40 bytes) names
 *   its source by +0x20 render id (u64) and +0x28 context id (u32), with +0xc flags << 8 (bit 0 hidesSourceLayer, 1 matchesOpacity,
 *   2 matchesPosition, 3 matchesTransform, 4 allowsBackdropGroups, 5 crossDisplay, 7 allowedInContextTransform, 8
 *   hidesSourceLayerInOtherPortals) and +0x2c sourceLayerOpacityScale (u8, 255 = 1). Match animations (MatchMoveAnimation 0x90
 *   bytes, MatchPropertyAnimation 0x88) name theirs by +0x68 render id and +0x70 context id; +0x78 a key path; a move's
 *   +0x88 source points (a Vector of x, y pairs) and its flags in +0xc (bit 25 appliesX, 26 appliesY, 27 appliesScale, 28
 *   appliesRotation, 29 targetsSuperlayer, 30 usesNormalizedCoordinates: the client's encoder, -[CAMatchMoveAnimation
 *   _setCARenderAnimation:layer:]). Core Animation finds a source as Handle::Dependence::retain_source_handle does: under the
 *   context's lock (+0x48), its ResourceTable (+0x88 buckets, +0x90 u32 count, +0x94 mask, +0x98 log2) holds chains of
 *   {+0x0 next, +0x8 render id ^ 1 << 63, +0x10 object}; a Render::Handle (type byte +0xc 0x16, refcount u32 +0x8) holds the
 *   source's current Render::Layer at +0x10. Every table edit holds that lock and a Handle is released only after it is
 *   unlinked (MEASURED on lab 5, the C22 probe: 0 of 15,927 edits outside it on a reachable context, Wikipedia).
 * Presentation modifiers (READ in 23F77: Updater::prepare_layer0 +0xd7390 and +0xd7acc, PresentationModifier's decoder and printer, and the app's
 *   side, -[CAPresentationModifier write] and -[CAPresentationModifierGroup flushWithTargetTime:]): how UIKit moves the pages of a push, a pop and
 *   a zoom and its menus, with no animation and no commit. Extension +0x88 holds an array (count u32 +0x10, items +0x18) of PresentationModifier:
 *   +0xd bit 0 additive, +0x10 a Shmem (+0x10 size, +0x18 its bytes, shared with the app), +0x18 the value's place u64, +0x20 key path. The bytes:
 *   +0x0 u32, bit 0 the half the app wrote last; +0x8 u32 the render that last took the values, 0 none yet; +0xc u32 how many values; from +0x28
 *   the values; at the end, backwards, a u32 count n and a u32 offset for each place. A value is three times {u16 enabled, u16, u32, n f64 value,
 *   n f64 velocity}: the app's two halves, and the copy the render took and drew.
 * Viewer tiling by reason: "shadow" tiles only the ring outside the node's bounds (the node itself draws), "cornerRadii"
 * (non-uniform) only its four corner squares; every other reason tiles the node's subtree. */
#ifndef FL_SCENE_TAP_QC_H
#define FL_SCENE_TAP_QC_H
#include <ctype.h>
#include <math.h>
#include <stddef.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>
#include "scene_tap.h"

/* QuartzCore's static key-path atoms (its built-in atom table: {s16 name offset, u16 atom} x 0x989 at +0x2d1758, names at
 * +0x2d3d7c; decoded offline from the build's QuartzCore, and the 7 atoms seen on the device name the key paths the fixture set;
 * `xy` named on the device by CAAtomGetString, 12-17: UIKit's transform.scale.xy on tab icons) */
typedef struct { uint16_t atom; const char *name; } stq_atom;
static const stq_atom stq_atoms_23F77[] = {
    {0x21, "anchorPoint"}, {0x3e, "backgroundColor"}, {0x4a, "borderColor"}, {0x4d, "borderWidth"}, {0x52, "bounds"},
    {0x5b, "center"}, {0x83, "contents"}, {0x86, "contentsCenter"}, {0x96, "contentsRect"}, {0xa2, "cornerCurve"}, {0xa3, "cornerRadii"}, {0xa4, "cornerRadius"},
    {0xf6, "fillColor"}, {0x10a, "frame"}, {0x127, "height"}, {0x128, "hidden"}, {0x1e3, "lineWidth"}, {0x203, "meshTransform"}, {0x21b, "opacity"},
    {0x223, "origin"}, {0x22a, "path"}, {0x239, "position"}, {0x268, "rotation"}, {0x26d, "scale"}, {0x27e, "shadowColor"},
    {0x283, "shadowOffset"}, {0x284, "shadowOpacity"}, {0x287, "shadowRadius"}, {0x28e, "size"}, {0x2b1, "strokeColor"},
    {0x2b2, "strokeEnd"}, {0x2b3, "strokeStart"}, {0x2b5, "sublayerTransform"}, {0x2cc, "transform"}, {0x2d0, "translation"},
    {0x2f1, "width"}, {0x2f4, "x"}, {0x2f7, "xy"}, {0x2f8, "y"}, {0x2fa, "z"}, {0x2fc, "zPosition"}};
/* compositing filters the reader ships (FLS1 5.3 type names = Core Animation's): Porter-Duff operators and the separable
 * blend modes. normalBlendMode is source-over, the default: it ships as no filter. Atoms from the same table. */
static const stq_atom stq_blends_23F77[] = {
    {0x215, "normalBlendMode"}, {0x29d, "sourceOver"}, {0x298, "sourceIn"}, {0x29c, "sourceOut"}, {0x296, "sourceAtop"},
    {0xbe, "destOver"}, {0xba, "destIn"}, {0xbc, "destOut"}, {0xb9, "destAtop"}, {0x2f6, "xor"}, {0x9e, "copy"}, {0x63, "clear"},
    {0x232, "plusD"}, {0x234, "plusL"}, {0x20d, "multiplyBlendMode"}, {0x271, "screenBlendMode"}, {0x225, "overlayBlendMode"},
    {0xb3, "darkenBlendMode"}, {0x1db, "lightenBlendMode"}, {0x6b, "colorDodgeBlendMode"}, {0x69, "colorBurnBlendMode"},
    {0x293, "softLightBlendMode"}, {0x125, "hardLightBlendMode"}, {0xbf, "differenceBlendMode"}, {0xf0, "exclusionBlendMode"}};
/* filters the reader ships (FLS1 5.3), each with the parameters it may carry: key atom, value count, 1 when it travels
 * (0: the reader checks it, its count and its range like any other, then leaves it out: glassBackground carries ~40
 * inputs and the viewer draws from 12), CA input name. Every parameter value is a Vector of f64 (KeyValueArray's getters
 * read them so). A filter with any other parameter, or another type, is not shipped (the node is tiled). Absent parameters
 * take Core Animation's defaults in the viewer. A type lists at most STQ_FPARAMS parameters (one bit each in `seen`). */
#define STQ_N(a) (unsigned)(sizeof a / sizeof a[0])
typedef struct { uint16_t key; uint8_t n, ship; const char *name; } stq_fparam;
typedef struct { uint16_t type; const char *name; uint8_t np; const stq_fparam *p; uint8_t srcname; } stq_fdef;   /* srcname: it may name a source sublayer */
enum { STQ_FPARAMS = 64, STQ_FSHIP = 12 };   /* parameters a type may list; parameters one filter may ship (FLS1 5.3) */
static const stq_fparam stq_fp_blur[] = {{0x190, 1, 1, "inputRadius"}, {0x188, 1, 1, "inputNormalizeEdges"}, {0x16e, 1, 1, "inputDither"}};
static const stq_fparam stq_fp_amount[] = {{0x145, 1, 1, "inputAmount"}};
static const stq_fparam stq_fp_matrix[] = {{0x16c, 20, 1, "inputColorMatrix"}};
static const stq_fparam stq_fp_vibrant[] = {{0x16c, 20, 1, "inputColorMatrix"}, {0x166, 1, 1, "inputClamp"},
                                            {0x167, 1, 1, "inputClampPreserveHue"}, {0x14b, 1, 1, "inputBackdropAware"}};
/* glassBackground (UIKit's and SwiftUI's Liquid Glass: a backdrop over SDF shapes): every input the render tree carries,
 * MEASURED on lab 7 (probe on .47: Bluesky, Ice Cubes and Settings, 4 filters, 54 inputs each), atom = the static table's
 * index. The 12 that ship are what the viewer's glass model reads (review/live/scene/compose.js GLASS_PARAMS); the rest are
 * checked and left out. Colours are 5 values (r, g, b, a premultiplied, then 0). inputSourceSublayerName (n 0) is a String:
 * the SDF layer the glass is cut to (flag bit 3); checked, never shipped. */
static const stq_fparam stq_fp_glass[] = {
    {0x14d, 1, 0, "inputBleedAmount"}, {0x14e, 1, 0, "inputBleedBlurRadius"}, {0x14f, 1, 0, "inputBleedColorMatrixBlack"},
    {0x151, 1, 0, "inputBleedColorMatrixSaturation"}, {0x152, 1, 0, "inputBleedColorMatrixWhite"},
    {0x153, 1, 0, "inputBleedDarkenBlend"}, {0x154, 1, 0, "inputBleedDistance0"}, {0x155, 1, 0, "inputBleedDistance1"},
    {0x156, 1, 0, "inputBleedHeight"}, {0x157, 1, 0, "inputBleedOpacity"}, {0x15a, 1, 0, "inputBlurDistance0"},
    {0x15b, 1, 0, "inputBlurDistance1"}, {0x15c, 1, 0, "inputBlurDistance2"}, {0x15d, 1, 0, "inputBlurDistance3"},
    {0x15e, 1, 0, "inputBlurDistance4"}, {0x15f, 1, 0, "inputBlurOpacity0"}, {0x160, 1, 0, "inputBlurOpacity1"},
    {0x161, 1, 0, "inputBlurOpacity2"}, {0x162, 1, 0, "inputBlurOpacity3"}, {0x163, 1, 0, "inputBlurOpacity4"},
    {0x164, 1, 1, "inputBlurRadius"}, {0x166, 1, 1, "inputClamp"}, {0x167, 1, 0, "inputClampPreserveHue"},
    {0x176, 1, 1, "inputFaceColorMatrixBlack"}, {0x177, 5, 1, "inputFaceColorMatrixFillColor"},
    {0x178, 1, 1, "inputFaceColorMatrixSaturation"}, {0x179, 1, 1, "inputFaceColorMatrixWhite"},
    {0x17a, 1, 0, "inputFaceOpacity"}, {0x182, 1, 1, "inputInnerRefractionAmount"},
    {0x183, 1, 1, "inputInnerRefractionHeight"}, {0x187, 1, 0, "inputMaxHeadroom"},
    {0x18b, 1, 0, "inputOuterRefractionAmount"}, {0x18c, 1, 0, "inputOuterRefractionHeight"},
    {0x195, 1, 0, "inputRefractionDistance0"}, {0x196, 1, 0, "inputRefractionDistance1"},
    {0x199, 1, 1, "inputRefractionOpacity"}, {0x19b, 1, 0, "inputSDRGradientDistance0"},
    {0x19c, 1, 0, "inputSDRGradientDistance1"}, {0x19d, 1, 0, "inputSDRHoldingToneEnabled"},
    {0x19e, 1, 1, "inputSDRHoldingToneWhite"}, {0x19f, 1, 1, "inputSDRShadowOpacity"}, {0x1a1, 1, 0, "inputShadowAmount"},
    {0x1a2, 1, 0, "inputShadowBlurRadius"}, {0x1a5, 1, 0, "inputShadowColorMatrixBlack"},
    {0x1a6, 5, 0, "inputShadowColorMatrixFillColor"}, {0x1a7, 1, 0, "inputShadowColorMatrixSaturation"},
    {0x1a8, 1, 0, "inputShadowColorMatrixWhite"}, {0x1a9, 1, 0, "inputShadowDistanceOffset"},
    {0x1aa, 1, 0, "inputShadowHeight"}, {0x1ab, 2, 0, "inputShadowOffset"}, {0x1ac, 1, 0, "inputShadowOpacity"},
    {0x1ad, 1, 1, "inputShadowRadius"}, {0x1ae, 1, 0, "inputShadowVibrancyContribution"},
    {0x1af, 0, 0, "inputSourceSublayerName"}};
#define STQ_FD(t, nm, ps) {t, nm, STQ_N(ps), ps, 0}
static const stq_fdef stq_fdefs_23F77[] = {
    STQ_FD(0x118, "gaussianBlur", stq_fp_blur), STQ_FD(0x75, "colorSaturate", stq_fp_amount),
    STQ_FD(0x68, "colorBrightness", stq_fp_amount), STQ_FD(0x71, "colorMatrix", stq_fp_matrix),
    STQ_FD(0x2e5, "vibrantColorMatrix", stq_fp_vibrant), {0x11b, "glassBackground", STQ_N(stq_fp_glass), stq_fp_glass, 1}};
#undef STQ_FD
/* layer subclasses the reader does not ship, by name (the viewer tiles them; the name says which feature is missing) */
typedef struct { int64_t vt; const char *why; } stq_sub;
static const stq_sub stq_subs_23F77[] = {
    {0x5608, "backdrop"}, {0xc920, "sdf"}, {0xca28, "sdfElement"}, {0x15058, "portal"}, {-0x528, "replicator"},
    {0xc160, "emitter"}, {0x1a90, "media"}, {0x11c18, "gainMap"}, {0x122e8, "distanceField"}, {0xeb78, "cloningTerminator"}};
/* CA::Render::TransitionAnimation's type and subtype atoms this reader ships (FLS1 5.4 kind 4), named by the static table
 * above (decoded offline, 23F77). DemoApp's root carries a fade, subtype none, 0 -> 1 (MEASURED 12-19, lab 4) */
static const stq_atom stq_trans_23F77[] = {{0xf1, "fade"}, {0x20b, "moveIn"}, {0x24a, "push"}, {0x262, "reveal"}};
static const stq_atom stq_trans_sub_23F77[] = {{0x10f, "fromBottom"}, {0x110, "fromLeft"}, {0x111, "fromRight"}, {0x112, "fromTop"}};
typedef struct {
    const char *build;
    /* vtable deltas from the layer vtable (stable within one runtime build) */
    int64_t image_vt, layer_host_vt, radii_vt, shape_vt, path_vt;
    int64_t basic_vt, spring_vt, keyframe_vt, timing_vt, array_vt;   /* animations; radii_vt is CA::Render::Vector */
    const stq_atom *atoms; unsigned natoms;
    int64_t gradient_vt, filter_vt, surface_vt, backdrop_vt, keyvalue_vt, string_vt;   /* surface: IOSurface-backed contents (stq_surface) */
    const stq_atom *blends; unsigned nblends;
    const stq_sub *subs; unsigned nsubs;
    const stq_fdef *fdefs; unsigned nfdefs;
    uint32_t mesh_atom;   /* meshTransform's atom (stq_anim_spent) */
    uint32_t filters_atom, effect_atom;   /* the first atoms of a filter's and of a glass effect's inputs (stq_mods_over) */
    uint32_t margin_atom;                 /* marginWidth: how far past its bounds a backdrop takes its picture; not in the feed, no page draws from it */
    uint32_t glass_atom, soft_atom;       /* the filters glassBackground and variableBlur (stq_own_drawn) */
    int64_t handle_vt, portal_vt, match_move_vt, match_prop_vt;   /* glass B: Render::Handle, PortalLayer and the match animations */
    int64_t subtexture_vt;    /* CA::Render::Subtexture: a part of another texture (stq_texture); 0: none read */
    int64_t slot_vt;          /* CA::Render::DeferredImageSlot: a texture that comes later, a snapshot's (stq_texture); 0: none read */
    int64_t queue_vt;         /* CA::Render::ImageQueue: the frames of a video or of a Metal layer (stq_queue); 0: none read */
    int64_t sdf_vt, sdf_element_vt;   /* glass C: SDFLayer and SDFElementLayer, shipped as FLS1 kinds 8 and 9 by the vtable alone */
    int64_t transition_vt;   /* CA::Render::TransitionAnimation (stq_transition) */
    const stq_atom *trans; unsigned ntrans; const stq_atom *trans_sub; unsigned ntrans_sub;
    int64_t modifier_vt, shmem_vt;   /* CA::Render::PresentationModifier and the Shmem its values are in (stq_mod_read); 0: none read */
    int64_t mesh_vt;          /* CA::Render::MeshTransform (stq_mesh) */
    uint8_t uuid[16];         /* LC_UUID of the build's QuartzCore (stq_pins_for) */
} stq_pins;
static const stq_pins stq_pins_23F77 = {"23F77", -0x1018, 0x2ce0, 0x13858, 0x1940, 0x9960, 0x13e68, 0x13bc0, 0x13c88, 0x10f20, 0x14220,
                                        stq_atoms_23F77, STQ_N(stq_atoms_23F77), 0x15698, 0x3c8, 0x10dd8, 0x5608, 0x141b0, 0xbe90,
                                        stq_blends_23F77, STQ_N(stq_blends_23F77), stq_subs_23F77, STQ_N(stq_subs_23F77),
                                        stq_fdefs_23F77, STQ_N(stq_fdefs_23F77), 0x203, 0x100, 0xd9, 0x1f6, 0x11b, 0x2e1, 0x98f0, 0x15058, 0x10590, 0x10648, 0x14408, 0x1c88, -0xde0,
                                        0xc920, 0xca28, 0x13d50, stq_trans_23F77, STQ_N(stq_trans_23F77),
                                        stq_trans_sub_23F77, STQ_N(stq_trans_sub_23F77), 0x14020, -0x370, 0x10ca8,
                                        {0x8b, 0xe3, 0x60, 0xdf, 0xf6, 0x8a, 0x37, 0xc7, 0x99, 0xee, 0xdd, 0xaf, 0x3d, 0xa9, 0xa9, 0x9f}};
/* the numbers of the QuartzCore with this LC_UUID, or NULL: then the feed stays off and a page shows the device's pictures. The root's own check
 * (stq_check) is no proof of the build: on iOS 27.2 the base of a layer lies as on 26.5, but every class has another vtable and pictures, surfaces
 * and glass shapes other fields (READ), so the reader found the status bar's clock and took it for the whole screen */
static inline const stq_pins *stq_pins_for(const uint8_t *uuid) {
    return uuid && !memcmp(uuid, stq_pins_23F77.uuid, 16) ? &stq_pins_23F77 : NULL;
}

/* glass B's caps: per commit, at most STQ_RES_LOOKUPS table lookups and STQ_RES_NODES chain
 * nodes read; per lookup, STQ_RES_CHAIN chain nodes and STQ_RES_PROBES probes of the visited map; STQ_RES_REQ sources queued per
 * context walk. A lookup past a cap is a miss, counted. No lookup reads another context's table (C14-C17: none is locked) */
#define STQ_RES_LOOKUPS 512
#define STQ_RES_NODES 8192
#define STQ_RES_CHAIN 64
#define STQ_RES_PROBES 64
#define STQ_RES_REQ 512
/* a match-move source point's bound (points, either sign), checked as the f64 the core holds before it travels as an f32
 * */
#define STQ_POINT_MAX 1.0e6
/* the portal refusals counted per reason (stq_portal_why): flag bits 5 crossDisplay, 6 (unnamed), 7 allowedInContextTransform,
 * 8 hidesSourceLayerInOtherPortals without hidesSourceLayer (with it: FLS1 flag 32), any bit from 9 up, and a sourceLayerOpacityScale other than 255. Bits 2 matchesPosition
 * and 4 allowsBackdropGroups travel as FLS1 flags 8 and 16 (they were reasons 0 and 1 until the page drew them) */
#define STQ_FWHY 6
/* presentation modifiers: layers remembered, modifiers a layer, numbers a modifier, key paths named in the log */
#define STQ_MOD_LAYERS 256
#define STQ_MOD_EACH 64   /* UIKit moves every input of a bar's glass at once, more than sixteen: past this a layer is told as not said */
#define STQ_MOD_MAX 16
#define STQ_MOD_NAMES 64
#define STQ_DASHES 16   /* of a stroke's pattern */
/* a portal's flags as FLS1 group 27 names them: 1 hidesSourceLayer, 2 matchesOpacity, 4 matchesTransform, 8 matchesPosition,
 * 16 allowsBackdropGroups (CA bits 0, 1, 3, 2, 4), 32 hides it in other portals' copies too (CA bit 8, READ in Updater::prepare_portal
 * +0xdd88c: only together with bit 0; UIKit's zoom into a picture moves both screens by such portals). An older page cuts a portal with it */
static inline uint8_t stq_portal_fls1(uint32_t pf) {
    return (uint8_t)((pf & 1) | (pf >> 1 & 1) << 1 | (pf >> 3 & 1) << 2 | (pf >> 2 & 1) << 3 | (pf >> 4 & 1) << 4 | ((pf & 0x101) == 0x101) << 5);
}
/* CA's contentsGravity order -> FLS1 5.2's */
static const uint8_t stq_gravity[12] = {3, 4, 5, 6, 7, 8, 9, 10, 11, 0, 1, 2};

typedef struct { uintptr_t obj; uint64_t key; uint8_t hash[16]; uint32_t w, h; uint8_t format; uint32_t epoch;
                 uint32_t seed; double moved, checked; uint64_t refused; int fresh;
                 uint64_t dig, words; double dug; uint32_t turn, same; } stq_img;   /* dig: an image's pixels as last read (stq_digest), at
                 * media time dug and its context's change `turn`, under the change words `words`; same: how often in a row it was
                 * what it had been. seed, moved: a surface's last IOSurface seed and when it moved; refused: the key of surface pixels refused (no lock, or its format, size or rows), tiled until
                 * they change; fresh: its seed is still the one it was first seen with */
#define STQ_WAITS 16   /* the levels of a waiting image (stq_level) */
#define STQ_SURF_FIRST (1536u << 10)   /* pixel bytes of a surface that may be read at first sight, */
#define STQ_SURF_FIRSTS (6u << 20)     /* and of all of them in one second (stq_surf_first) */
/* a locked surface as IOSurface reports it: its pixels, rows, the bytes its memory holds, its size, format and planes */
typedef struct { const uint8_t *base; size_t rb, alloc; uint32_t w, h, fourcc, planes; struct { const uint8_t *px; size_t rb; uint32_t w, h; } plane[2]; } stq_surf_px;   /* plane: of a surface with two */
typedef struct {
    const stq_pins *pins;
    /* the form of the feed all readers know (st_demand_form). In form 2 a word of the `unsupported` list that begins with a plus
     * names something an older reader cannot draw and this one is told: names and values of animated inputs, the mesh, every
     * filter, the picture that is waited for. In form 1 (0 as well) the same things are what they were: the plain word alone */
    int form;
    /* a key atom's name as Core Animation has it (CAAtomGetString), for those the tables above do not list: its length, 0 none */
    size_t (*atom)(uint32_t a, char *out, size_t cap);
    stq_img old;                /* a picture named again by its hash alone (stq_shown) */
    const void *above[129];     /* the layer being described and those above it, by depth (stq_layer) */
#define STQ_SHOWN_UP 4
#define STQ_SHOWN_FROM (128u * 128u)   /* pixels: a picture smaller than this is there in a moment */
    struct { uint8_t hash[16]; uint64_t where; uint32_t ctx, w, h, by, epoch; double since, at; } shown[32];   /* the pictures that large layers had last: of
                                 * w x h pixels, made smaller by so much, in which epoch, since when not what the layer shows (0: it is) */
    stq_img *waits; double waits_scale;   /* the picture the node being described waits for, or one that stands in (group 29) */
    struct { uint32_t w, h; double at; } slots[8];   /* the last slot pictures read (stq_stand_in) */
    double queue_due;           /* when the first of the moving pictures of the context being walked is looked at again; 0: it has none (stq_queue) */
    uintptr_t layer_vt;
    int ok;                     /* 1 checked, -1 refused (off for good) */
    void *(*byId)(uint32_t); void (*release)(void *); void (*lock)(void *), (*unlock)(void *); void *(*root)(void *);
    /* image cache (open addressing on the image object) */
    stq_img *imgs; uint32_t icap, icount; uint32_t epoch;
    /* each RAWIMAGE goes out at once, before the commit that names it: emit returns 0 when it is in the ring */
    int (*emit)(void *, const uint8_t *, size_t); void *emit_ctx;
    /* whether the ring takes a RAWIMAGE of that many bytes now, beside so many bytes of older images still to come: 0 leaves the
     * image for the next commit, as a full budget does. NULL: always */
    int (*room)(void *, size_t, size_t); uint64_t ring_waits;
    size_t img_out, path_out, anim_out, grad_out, filt_out, surf_out; uint32_t surf_locks;   /* bytes this commit (ST_IMAGE_BUDGET, ST_PATH_BUDGET,
                                                                         * ST_ANIM_BUDGET, ST_GRADIENT_BUDGET, ST_FILTER_BUDGET, ST_SURFACE_BUDGET) */
    uint64_t early;             /* nodes tiled at once because their budget was spent (not built: SEC-3271 F2) */
    uint8_t salt[16];           /* per stream epoch: backdrop group ids are keyed with it */
    uint8_t dsalt[16]; int dsalted;   /* per lease: images' digests are keyed with it, so a stream that starts over knows its images' hashes */
    int retry;                  /* the node being described could not ship something now: describe it again next commit */
    uint32_t nretry;            /* nodes left for the next commit (their context is walked again even if it did not move) */
    /* images left over, by how many commits in a row their node waited (stq_level): the older ones get the budget first. The wait
     * is the node's (st_node iwait), not the image object's, so a layer whose contents become a new object keeps its place.
     * wbytes: left over by the last commit, wseen: of those, met so far in this one, wnext: left over by this one. A waiter
     * that is gone holds its room for one commit at most: wbytes is rebuilt from wnext every commit. cgen counts commits. */
    size_t wbytes[STQ_WAITS], wseen[STQ_WAITS], wnext[STQ_WAITS]; uint32_t cgen;
    /* layers visited this commit (a layer listed twice is walked once), and the commit's visit budget */
    uintptr_t *vis; uint32_t *vis_gen; uint32_t vis_cap, vis_n, gen; int overflow;
    /* contexts reached through host links during this walk */
    uint32_t hosted[ST_MAX_CTX]; unsigned nhosted;
    /* per context: the changed and commit seeds of the last walk and the contexts its host links reached then */
    struct { uint32_t ctx, seed, cseed, reached; uint32_t hosted[32]; uint8_t nh, again, surf; double walked, queue; uint32_t turn; } seen[ST_MAX_CTX]; unsigned nseen;
    uint32_t turn, turns;       /* the walked context's last change, a number of its own, and the changes so far (stq_image_digest) */
    double first_at; size_t first_out, first_most;   /* bytes of surfaces read at first sight since media time first_at, and the most of them in a second (stq_surf_first) */
    /* reached: the commit (cgen) that last reached the context, walked or skipped; again: a node was left over; surf: the
     * walk met Surface contents, whose pixels change in place without moving the context's seed (contents set again to the
     * same IOSurface: MEASURED lab 11, SEC-3280 F3), so such a context is walked again once STQ_SURF_RECHECK has passed since
     * `walked` (its media time), and the surface's seed in the node's signature (brought up to date by a lock) says whether it
     * changed */
    uint32_t (*changed)(void *);
    /* the commit seed (CARenderContextGetCommitSeed: Context +0x28). A commit's layers are in under the context's lock, and
     * CA::Render::Context::did_commit writes this seed before it unlocks; the changed seed (+0x2c) moves after the unlock, in
     * mark_changed (MEASURED, 23F77 disassembly). A walk that tests the changed seed alone can find a new tree under an old
     * seed and skip it (#3372: 18 of 18 frames whose stream was one commit behind the render, Wikipedia feed swipes). */
    uint32_t (*commit)(void *);
    /* one render's walks (the walk next to it and its settle walks, stq_render_begin .. stq_render_end) share one visit and
     * one digest budget: each walk starts from what the render's earlier walks spent */
    int rnd; uint32_t rnd_vis; size_t rnd_dig;
    /* stats */
    uint64_t skipped_ctx, layers, img_new, img_bytes, img_ns, walk_ns, unsupported;
    uint64_t radii_per, radii_ellip;   /* layers walked with per-corner radii shipped, and with an elliptical corner (tiled) */
    /* IOSurface contents (Surface objects): the host lends a surface read-only. surf_seed says whether it changed without a
     * lock; surf_lock fills its pixels and holds it until surf_unlock. Unset (a host without IOSurface): surfaces are tiled */
    uint32_t (*surf_seed)(uintptr_t ref);
    int (*surf_lock)(uintptr_t ref, stq_surf_px *px, int own);   /* 0 = locked (then surf_unlock), else not locked: refused. own:
                                                           * the display server made it itself, for a slot (stq_stand_in) */
    void (*surf_unlock)(uintptr_t ref);
    uint64_t surf_reads, surf_hits, surf_ns, surf_bytes, surf_other, surf_wait, surf_spent, surf_seeds, surf_checks;   /* surfaces read, unchanged, CPU ns
                                * reading, bytes, refused pixels, tiled while moving, tiled because the commit's locks or reads were
                                * spent, seeds read for node signatures, locks to bring a read surface's seed up to date */
    size_t dig_out; uint64_t dig_bytes, dig_ns, dig_late;   /* image pixels digested this commit and in all, CPU ns, put off to a later walk */
    double media;               /* this commit's media time (a surface is read once it has held still: STQ_SURF_SETTLE) */
    uint8_t *scratch; size_t scratch_cap;
    /* glass B: portal and match-animation sources, resolved to node ids. vis_ctx/vis_id: the context and
     * node of each layer visited this commit (C10); req: the sources met in the context being walked, resolved after its walk
     * and before its unlock (C9); res 1 on, 0 off (the host), -1 off for the lease (C23: res_off 1 a pin is missing, 2 a table
     * header failed). res_fwhy: refused portal descriptions by reason, res_fsole: those refused for that reason alone. */
    uint32_t *vis_ctx, *vis_id, vis_at;
    struct stq_req { uint64_t key, rid; uint32_t holder, sctx, prov; uint8_t flags; } *req; uint32_t nreq;
    int res, res_off; uint32_t res_lookups, res_nodes;   /* this commit's table lookups and chain nodes read (C21) */
    uint64_t res_hit, res_miss, res_xctx, res_cap, res_cycle, res_moved, res_bad, res_flags;
    uint64_t res_fwhy[STQ_FWHY], res_fsole[STQ_FWHY];
    uint32_t hold[4096]; uint64_t nhold;   /* each walked context's lock hold, ns (the last 4096: C21) */
    /* the layers with presentation modifiers as each context's last walk met them: read again after every render (stq_mods_commit) */
    struct stq_modrec { uint32_t ctx; uintptr_t layer; } mods[STQ_MOD_LAYERS]; unsigned nmods;
    struct { uint32_t name, key; unsigned n; int add; double v[STQ_MOD_MAX]; } fin[STQ_MOD_EACH];   /* form 2: the inputs of filters that the modifiers of the layer at hand move (stq_place.nin of them) */
    uint64_t mod_said, mod_odd, mod_full; uint32_t mod_names[STQ_MOD_NAMES][5]; unsigned nmod_names;   /* the key paths met, for the log */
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
    q->first_most = STQ_SURF_FIRSTS;
    q->pins = pins; q->byId = byId; q->release = release; q->lock = lock; q->unlock = unlock; q->root = root;
    q->icap = 1024; q->imgs = (stq_img *)calloc(q->icap, sizeof(stq_img));
    q->vis_cap = 1u << 18; q->vis = (uintptr_t *)calloc(q->vis_cap, sizeof(uintptr_t)); q->vis_gen = (uint32_t *)calloc(q->vis_cap, sizeof(uint32_t));
    q->vis_ctx = (uint32_t *)calloc(q->vis_cap, sizeof(uint32_t)); q->vis_id = (uint32_t *)calloc(q->vis_cap, sizeof(uint32_t));
    q->req = (struct stq_req *)calloc(STQ_RES_REQ, sizeof(struct stq_req));
    q->res = pins && pins->handle_vt && pins->portal_vt && pins->match_move_vt && pins->match_prop_vt ? 1 : -1;   /* no pin: off (C23) */
    if (q->res < 0) q->res_off = 1;
    return q->imgs && q->vis && q->vis_gen && q->vis_ctx && q->vis_id && q->req && byId && release && lock && unlock && root ? 0 : -1;
}
/* the lease ended: everything the reader holds goes (stq_init starts it again) */
static inline void stq_free(stq *q) {
    free(q->imgs); free(q->scratch); free(q->vis); free(q->vis_gen); free(q->vis_ctx); free(q->vis_id); free(q->req); memset(q, 0, sizeof *q);
}
/* 1 the first time this commit sees the layer, 0 after (or when the commit's visit budget is spent: overflow) */
static inline int stq_visit(stq *q, uintptr_t l, uint32_t ctx) {
    if (++q->vis_n > ST_VISIT_BUDGET) { q->overflow = 1; return 0; }
    uint32_t m = q->vis_cap - 1, i = (uint32_t)((l >> 4) * 0x9e3779b1u) & m;
    while (q->vis_gen[i] == q->gen && q->vis[i] != l) i = (i + 1) & m;
    if (q->vis_gen[i] == q->gen) return 0;
    q->vis[i] = l; q->vis_gen[i] = q->gen; q->vis_ctx[i] = ctx; q->vis_id[i] = 0; q->vis_at = i;   /* its node: stq_layer, once it has one */
    return 1;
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

/* every colour the reader sends goes through here: Core Animation holds colours premultiplied (MEASURED for backgrounds,
 * shape fill and stroke, animation values and contentsMultiplyColor: (1, 0.5, 0, 0.5) reads (0.5, 0.25, 0, 0.5)); FLS1's are
 * straight sRGB. Extended values (a Display P3 colour can read (0.98, 0.23, -0.10)) are clamped to sRGB, as the device's
 * frame is (MEASURED: that P3 probe's blue reads 127 on the device, not 114). */
static inline float stq_unit(float v) { return v > 0 ? (v < 1 ? v : 1) : 0; }   /* NaN -> 0 */
static inline void stq_color(st_buf *b, float r, float g, float bl, float a) {
    a = stq_unit(a);
    if (a > 0 && a < 1) { r /= a; g /= a; bl /= a; }
    st_color(b, 0, stq_unit(r), stq_unit(g), stq_unit(bl), a);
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

/* the level of a wait of so many commits: each its own up to 7, then one for each doubling (8 to 15, 16 to 31, ..). An image that
 * goes out and changes again starts at 0, and by the time it has waited as long as another one had, that one is a level on: with
 * a slow reader, when what waits needs more than 7 commits, the first images of the walk still cannot hold back the later ones */
static inline unsigned stq_level(unsigned waited) {
    unsigned l = waited;
    if (waited > 7) for (l = 5; waited >>= 1;) l++;
    return l < STQ_WAITS ? l : STQ_WAITS - 1;
}
/* whether the last commit left images over: they come only as ticks go on, also on a screen that stands still */
static inline int stq_waits(const stq *q) { for (unsigned l = 0; l < STQ_WAITS; l++) if (q->wnext[l]) return 1; return 0; }
/* the commits the node has waited up to the last one: its reserved room is paid back now, whatever its contents are this time */
static inline unsigned stq_iwait(stq *q, st_node *nd) {
    unsigned waited = nd && nd->iwgen && nd->iwgen == q->cgen - 1 ? nd->iwait : 0;
    if (waited) q->wseen[stq_level(waited)] += nd->iwn;
    if (nd) { nd->iwait = 0; nd->iwgen = 0; nd->iwn = 0; }
    return waited;
}
/* whether n more image bytes fit this commit, and the ring (q->room: its slowest reader). Both keep room for images that have
 * waited longer than this one and are not met yet, so an image that keeps changing early in the walk can never hold back one
 * later in it for good. The ring also keeps room for those that this walk has met and left over: it does not start empty at the
 * next commit, as the budget does, so a large image early in the walk would find it filled by the later ones each time. When
 * they do not fit, the node waits one more commit (its wait level goes up) and is described again then. */
static inline int stq_room(stq *q, st_node *nd, unsigned waited, size_t n) {
    size_t keep = 0; for (unsigned l = stq_level(waited) + 1; l < STQ_WAITS; l++) keep += q->wbytes[l] > q->wseen[l] ? q->wbytes[l] - q->wseen[l] : 0;
    if (q->img_out + n + keep <= ST_IMAGE_BUDGET) {
        size_t left = 0; for (unsigned l = stq_level(waited + 1) + 1; l < STQ_WAITS; l++) left += q->wnext[l];
        if (!q->room || q->room(q->emit_ctx, n + 64, keep + left)) return 1;   /* 64: a RAWIMAGE's own words, at most */
        q->ring_waits++;
    }
    waited += waited < 0xffff; q->wnext[stq_level(waited)] += n; q->retry = 1;   /* this commit's images are full: next commit */
    if (nd) { nd->iwait = (uint16_t)waited; nd->iwgen = q->cgen; nd->iwn = (uint32_t)n; }
    return 0;
}
/* pixels (w x h, format f, rows rb apart) -> converted, hashed and queued as a RAWIMAGE, then the slot remembers key.
 * Returns 1 when the slot holds this content's hash, 0 when it is not sent now (the node is tiled; retried when room ran out). */
static inline int stq_send(stq *q, st_node *nd, stq_img *s, uint64_t key, unsigned waited, const uint8_t *px, size_t rb, uint32_t w,
                           uint32_t h, unsigned f, int alpha_only) {
    size_t cw = f == 9 || alpha_only ? 1 : 4, n = (size_t)w * h * cw;
    if (n + 64 > ST_MAX_MSG) return 0;                               /* never one message: tiled, nothing converted */
    if (!stq_room(q, nd, waited, n)) return 0;
    if (n > q->scratch_cap) { uint8_t *p = (uint8_t *)realloc(q->scratch, n); if (!p) return 0; q->scratch = p; q->scratch_cap = n; }
    unsigned of;
    if (stq_convert(px, rb, w, h, f, alpha_only, q->scratch, &of)) return 0;
    uint8_t hash[16];
    if (s->key != key) {
        st_image_hash(of, w, h, q->scratch, n, hash);
        if (s->key && s->epoch == q->epoch && !memcmp(hash, s->hash, 16) && s->format == of) { s->key = key; return 1; }   /* the same content: the stream has it */
        q->img_new++;
    } else memcpy(hash, s->hash, 16);
    /* to the ring now, before the commit that names it; a hash is named only once its pixels are out */
    st_buf m = {0};
    int sent = !st_msg_rawimage(&m, hash, of, w, h, q->scratch) && q->emit && !q->emit(q->emit_ctx, m.p, m.n);
    if (sent) { q->img_out += m.n; q->img_bytes += m.n; }
    free(m.p);
    if (!sent) { s->key = 0; s->epoch = 0; q->retry = 1; return 0; }
    memcpy(s->hash, hash, 16); s->key = key; s->w = w; s->h = h; s->format = (uint8_t)of; s->epoch = q->epoch;
    return 1;
}
/* FLS1 5.2 `contents` of an image in slot s */
static inline void stq_contents(const stq_img *s, double scale, unsigned gravity, const float rect[4], const float center[4], st_buf *b) {
    st_u8(b, 1); st_raw(b, s->hash, 16); st_vu(b, s->w); st_vu(b, s->h); st_u8(b, s->format);
    st_f32(b, scale); st_rect(b, rect[0], rect[1], rect[2], rect[3]); st_rect(b, center[0], center[1], center[2], center[3]);
    st_u8(b, gravity < 12 ? stq_gravity[gravity] : 0); st_u8(b, 0); st_u8(b, 0); st_u8(b, 0);
}

static inline uint64_t stq_mono_ns(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts); return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}
static inline uint64_t stq_cpu_ns(void) {
    struct timespec ts; return clock_gettime(CLOCK_THREAD_CPUTIME_ID, &ts) ? 0 : (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}
static inline int stq_is(const stq *q, uintptr_t o, int64_t vt) {
    return o && stq_plausible(o) && stq_ptr((const void *)o, 0) == (uintptr_t)((intptr_t)q->layer_vt + vt);
}
/* ---------- is this image what it was ----------
 * An app that draws into a buffer it has used before leaves every word of the image object as it was (a label counting in
 * ParityLab's glass-overlap: three buffers in turn, each with its old address, header and generation: MEASURED lab 5), so
 * only the pixels tell. Each image on a walk is digested, and the digest is part of its node's signature and of its cache
 * key: pixels that changed are described and sent, whatever the words say. A context that did not move is not walked, so a
 * still screen costs nothing.
 * Not cryptographic, so it is keyed with a random salt drawn once a lease: an app cannot choose pixels that keep a digest. */
#define STQ_DIGEST_SMALL (1u << 20)    /* pixel bytes of an image looked at on every walk: a label, a row, an icon */
#define STQ_DIGEST_EVERY 0.1           /* one past that at most this often (media s): its change is sent that late at most */
#define STQ_DIGEST_QUIET 0.04          /* and a small one that was the same STQ_DIGEST_SAME times in a row this often: a list of rows */
#define STQ_DIGEST_SAME 8              /* that moves digested every one of them in every frame (40 % of DisplayHost: MEASURED 12-24) */
#define STQ_DIGEST_BUDGET (16u << 20)  /* pixel bytes looked at in one commit (the context is locked meanwhile; about 1 ms). Past
                                        * half of it the small ones take turns too, so the last of many is never left out for good */
#define STQ_ROTL(x, r) ((x) << (r) | (x) >> (64 - (r)))
static inline uint64_t stq_digest(const uint8_t *px, size_t rb, size_t row, uint32_t h, const uint8_t salt[16]) {
    const uint64_t P1 = 0x9e3779b185ebca87ull, P2 = 0xc2b2ae3d27d4eb4full, P3 = 0x165667b19e3779f9ull;
    uint64_t k[2]; memcpy(k, salt, 16);
    uint64_t a = k[0] + P1, b = k[1] + P2, c = k[0] ^ P3, d = k[1] - P1;
    for (uint32_t y = 0; y < h; y++, px += rb) {
        size_t x = 0; uint64_t v[4];
        for (; x + 32 <= row; x += 32) {
            uint64_t e, f, g, i; memcpy(&e, px + x, 8); memcpy(&f, px + x + 8, 8); memcpy(&g, px + x + 16, 8); memcpy(&i, px + x + 24, 8);
            a = STQ_ROTL(a + e * P2, 31) * P1; b = STQ_ROTL(b + f * P2, 31) * P1;
            c = STQ_ROTL(c + g * P2, 31) * P1; d = STQ_ROTL(d + i * P2, 31) * P1;
        }
        if (x < row) { memset(v, 0, sizeof v); memcpy(v, px + x, row - x);
            a = STQ_ROTL(a + v[0] * P2, 29) * P1; b = STQ_ROTL(b + v[1] * P2, 29) * P1;
            c = STQ_ROTL(c + v[2] * P2, 29) * P1; d = STQ_ROTL(d + v[3] * P2, 29) * P1; }
    }
    uint64_t z = STQ_ROTL(a, 1) + STQ_ROTL(b, 7) + STQ_ROTL(c, 12) + STQ_ROTL(d, 18) + k[0];
    const uint64_t l[4] = {a, b, c, d};
    for (int i = 0; i < 4; i++) z = (z ^ STQ_ROTL(l[i] * P2, 31) * P1) * P1 + P3;
    z ^= z >> 33; z *= P2; z ^= z >> 29; z *= P3; z ^= z >> 32;
    return z;
}
/* A layer's contents -> the texture it shows and the part of it. Two classes only point at another one at +0x10 (READ, 23F77:
 * their texture_cast): a DeferredImageSlot (+0x18, +0x1c its size), which a snapshot fills later and which holds nothing until
 * then, and a Subtexture (+0x18 x, y, w, h in i32: decode_bounds), a part of an Image or a Surface that others share: Wikipedia's
 * symbols and photos. Core Animation draws that part alone, so nothing else of the texture is read or sent. Nothing past an
 * object's first word is read until its vtable is one of these, and what is found is then checked like any contents. */
typedef struct { uintptr_t obj, tex; int surf, whole, slot; uint32_t x, y, w, h; int queue; } stq_tex;   /* queue: 1 a queue to read, 2 an empty one. tex: the Image or Surface, 0 none this reader reads. obj: the contents, whose cache slot it is. whole: no part named. slot: a slot holds it */
/* An ImageQueue that shows nothing: no frame taken (+0x18, +0x20) and none in it. MapKit's layer has such a one while its frames are the
 * contents of a layer below (MEASURED: Wikipedia's map, two thirds of the screen named for nothing). READ, its decode and
 * GetUnconsumedImageCount: +0x40 how many places, +0x10 the shared memory (+0x10 its size, +0x18 where it is mapped), in which
 * the places begin at 0x1d8, 0xa0 bytes each, with a word at +0x44 that is not 0 while one is taken */
static inline int stq_queue_empty(uintptr_t queue) {
    const void *o = (const void *)queue; const uintptr_t sh = stq_ptr(o, 0x10); const uint32_t n = stq_u32(o, 0x40);
    if (stq_ptr(o, 0x18) || stq_ptr(o, 0x20) || !stq_plausible(sh) || !n || n > 64 || stq_ptr((const void *)sh, 0x10) < 0x1d8 + 0xa0 * (uint64_t)n) return 0;
    const uintptr_t at = stq_ptr((const void *)sh, 0x18); if (!stq_plausible(at)) return 0;
    for (uint32_t i = 0; i < n; i++) if (stq_u32((const void *)at, 0x21c + 0xa0 * (size_t)i)) return 0;
    return 1;
}
static inline stq_tex stq_texture(const stq *q, uintptr_t con) {
    stq_tex t = {con, 0, 0, 1, 0, 0, 0, 0, 0, 0}; uintptr_t o = con;
    if (q->pins->queue_vt && stq_is(q, o, q->pins->queue_vt)) { t.queue = stq_queue_empty(o) ? 2 : q->form == 2; return t; }   /* what it shows changes with no commit: stq_queue reads it */
    if (q->pins->slot_vt && stq_is(q, o, q->pins->slot_vt)) { t.slot = 1; o = stq_ptr((const void *)o, 0x10); }
    if (q->pins->subtexture_vt && stq_is(q, o, q->pins->subtexture_vt)) {
        const void *u = (const void *)o; int32_t r[4]; for (int i = 0; i < 4; i++) r[i] = (int32_t)stq_u32(u, 0x18 + 4 * (size_t)i);
        if (r[0] < 0 || r[1] < 0 || r[2] <= 0 || r[3] <= 0) return t;
        t.whole = 0; t.x = (uint32_t)r[0]; t.y = (uint32_t)r[1]; t.w = (uint32_t)r[2]; t.h = (uint32_t)r[3]; o = stq_ptr(u, 0x10);
    }
    if (stq_is(q, o, q->pins->surface_vt)) { t.tex = o; t.surf = 1; }
    else if (stq_is(q, o, q->pins->image_vt)) t.tex = o;
    return t;
}
/* the contents are a slot that holds nothing yet: whether filling it moves the context's seed is not known, so its layer is
 * looked at again on the next ticks, for STQ_SLOT_WAIT at most (a slot that stays empty costs a still screen nothing) */
#define STQ_SLOT_WAIT 2.0
static inline void stq_slot_wait(stq *q, uintptr_t con) {
    if (!q->pins->slot_vt || !stq_is(q, con, q->pins->slot_vt) || stq_ptr((const void *)con, 0x10)) return;
    stq_img *s = stq_img_slot(q, con); if (!s) return;
    if (!s->dug) s->dug = q->media > 0 ? q->media : 1e-9;
    if (q->media - s->dug < STQ_SLOT_WAIT) q->retry = 1;
}
/* the part of a w x h texture that is shown: 0 when it does not lie inside */
static inline int stq_part(const stq_tex *t, uint32_t w, uint32_t h, uint32_t r[4]) {
    if (t->whole) { r[0] = r[1] = 0; r[2] = w; r[3] = h; return 1; }
    r[0] = t->x; r[1] = t->y; r[2] = t->w; r[3] = t->h;
    return t->w <= w && t->h <= h && t->x <= w - t->w && t->y <= h - t->h;
}
typedef struct { uint32_t w, h; unsigned f, bpp; const uint8_t *px; size_t rb; uint64_t words; } stq_pix;
/* an image object's pixels as it names them; 0: not read (the caller tiles the node), nor when they are too many to look at
 * in one commit: whether those changed would not be known */
static inline int stq_pixels(const stq *q, const stq_tex *t, stq_pix *p) {
    if (!t->tex || t->surf || !stq_is(q, t->tex, q->pins->image_vt)) return 0;
    const void *img = (const void *)t->tex;
    uint32_t w = stq_u32(img, 0x10), h = stq_u32(img, 0x14);
    unsigned f = stq_u8(img, 0xa8), bpp = stq_fmt_bpp(f);
    uintptr_t px = stq_ptr(img, 0x70); uint64_t rb = stq_ptr(img, 0xb0);
    if (!bpp || !w || !h || w > ST_MAX_IMAGE_SIDE || h > ST_MAX_IMAGE_SIDE || !px || rb < (uint64_t)w * bpp || rb > (uint64_t)w * bpp + 256) return 0;
    /* a backing store is allocated rounded up (to 32 px columns, MEASURED) and Core Animation draws only its valid part: the
     * rest was never drawn (an opaque label showed it black). Only that part is sent; rows keep their stride, so the reads
     * only shrink. Padding as large as the image is not believed: the image is sent whole. */
    if (stq_u32(img, 0xc) & 0x4000) {
        uint32_t pad = stq_u32(img, 0x1c), pw = pad & 0xffffu, ph = pad >> 16;
        if (pw < w && ph < h) { w -= pw; h -= ph; }
    }
    uint32_t r[4]; if (!stq_part(t, w, h, r) || (size_t)r[2] * bpp * r[3] > STQ_DIGEST_BUDGET) return 0;
    w = r[2]; h = r[3]; px += rb * r[1] + (uint64_t)r[0] * bpp;
    *p = (stq_pix){w, h, f, bpp, (const uint8_t *)px, (size_t)rb,
        /* the object's header word and +0x28 (a QuartzCore generation; INFERRED), the pixel pointer and the size */
        stq_ptr(img, 0x8) ^ (stq_ptr(img, 0x28) * 0x9e3779b97f4a7c15ull) ^ px ^ ((uint64_t)w << 32 | h)};
    return 1;
}
/* the digest of an image's pixels, for its node's signature; 0 when it is not read. One looked at since its context last changed
 * is not looked at again. One put off (a large or a quiet one looked at just now, or the commit's budget is spent) keeps its last
 * digest, and its context is walked again until it is looked at. */
static inline uint64_t stq_image_digest(stq *q, const stq_tex *t) {
    stq_pix p; if (!stq_pixels(q, t, &p)) return 0;
    size_t row = (size_t)p.w * p.bpp, n = row * p.h;
    stq_img *s = stq_img_slot(q, t->obj);
    if (!s) return 0;
    int fresh = !s->dig || s->words != p.words;
    if (!fresh && s->turn == q->turn) return s->dig;
    double every = n > STQ_DIGEST_SMALL || q->dig_out > STQ_DIGEST_BUDGET / 2 ? STQ_DIGEST_EVERY : s->same >= STQ_DIGEST_SAME ? STQ_DIGEST_QUIET : 0;
    if ((!fresh && q->media - s->dug < every && q->media >= s->dug) ||
        (q->dig_out && q->dig_out + n > STQ_DIGEST_BUDGET)) { q->nretry++; q->dig_late++; return s->dig; }
    uint64_t t0 = stq_cpu_ns();
    uint64_t dig = stq_digest(p.px, p.rb, row, p.h, q->dsalt) | 1;
    s->same = !fresh && dig == s->dig ? s->same + 1 : 0; s->dig = dig; s->words = p.words; s->dug = q->media; s->turn = q->turn;
    q->dig_out += n; q->dig_bytes += n; q->dig_ns += stq_cpu_ns() - t0;
    return s->dig;
}

/* one image: from the cache when its words and its pixels' digest are the same, else read, converted, hashed and queued.
 * Returns 1 with the CONTENTS bytes written to b, 0 when the image is not read (the caller marks the node unsupported). */
static inline int stq_image(stq *q, st_node *nd, const stq_tex *t, double scale, unsigned gravity, int alpha_only,
                            const float rect[4], const float center[4], st_buf *b, float tint[4], int *a8) {
    unsigned waited = stq_iwait(q, nd);
    stq_pix p; if (!stq_pixels(q, t, &p)) return 0;
    stq_img *s = stq_img_slot(q, t->obj);
    if (!s) return 0;
    uint64_t key = p.words ^ s->dig ^ (alpha_only ? 0xa5a5u : 0);
    const unsigned f = p.f;
    if ((s->key != key || s->epoch != q->epoch) && !stq_send(q, nd, s, key, waited, p.px, p.rb, p.w, p.h, p.f, alpha_only)) {
        if (s->key != key) return 0;
        q->waits = s; q->waits_scale = scale;   /* its hash is known: these pixels went out before the stream started over */
    } else stq_contents(s, scale, gravity, rect, center, b);
    *a8 = s->format == 1;
    if (f == 9) for (int k = 0; k < 4; k++) tint[k] = stq_f32((const void *)t->tex, 0x48 + 4 * (size_t)k);   /* A8: its tint lives on the image */
    return !q->waits;
}

/* IOSurface contents (a CA::Render::Surface: +0x10 width, +0x14 height i32, +0x80 its IOSurfaceRef; Surface::opacity_at reads
 * the pixels so, under IOSurfaceLock read-only: MEASURED in its code). Read only while a viewer holds the scene lease (the tap
 * runs only then), and only once the surface's seed has held still for STQ_SURF_SETTLE: a decoded photo is read once, a surface
 * that keeps changing (video, a camera preview, a game's frames) stays a tile. Reading one every frame cost as much as the
 * whole tile path (a 1170x658 surface at 30 fps: 13.5 ms a read, 0.71 cores, 90 MB/s into the ring, against 0.73 cores for
 * the live frame stream: MEASURED lab 11), so a tile is the cheaper picture of a moving surface. An unchanged surface costs
 * one seed read. The IOSurface must be the Surface's size, BGRA or RGBA, or LA08, grey and alpha (premultiplied, as Core
 * Animation composites them; LA08 is the soft edge under iOS 26's bars and its grey symbols: MEASURED 12-24, every surface
 * Wikipedia and Ice Cubes were refused); anything else is tiled. */
#define STQ_SURF_SETTLE 0.25
/* A surface that has just come is read at once, and does not leave a hole for its first quarter of a second: what Core Animation
 * shows now is what it holds now, and if it is still being drawn into its seed moves and it is read again as above. In Wikipedia
 * that was every symbol of a page and every photo (60 layers after a tab: MEASURED 12-24). A video can bring each frame as a new
 * surface, so this has a bound for one and one for a second, which is less than a tenth of what reading all of them cost. */
static inline int stq_surf_first(stq *q, const stq_img *s, size_t rd) {
    if (!s->fresh || rd > STQ_SURF_FIRST) return 0;
    if (!(q->media - q->first_at < 1) || q->media < q->first_at) { q->first_at = q->media; q->first_out = 0; }
    return q->first_out + rd <= q->first_most;
}
/* DisplayHost's IOSurface client learns a surface's seed only from the server's replies (a lock: MEASURED lab 11, its seed
 * stayed put while the app rewrote the surface in place), so a read surface is locked again at most once per
 * STQ_SURF_RECHECK while watched, which brings its seed up to date */
#define STQ_SURF_RECHECK 1.0
/* a w x h surface can never be sent: its pixels (4 bytes each as read) are past one message, so past one commit's reads too
 * (ST_MAX_MSG < ST_SURFACE_BUDGET). Refused for good, never locked, its seed never watched */
static inline int stq_surf_big(int32_t w, int32_t h) {
    return w <= 0 || h <= 0 || w > (int32_t)ST_MAX_IMAGE_SIDE || h > (int32_t)ST_MAX_IMAGE_SIDE || (size_t)w * (size_t)h * 4 + 64 > ST_MAX_MSG;
}
/* each k x k pixels of 4 bytes -> their mean, rounded; the last column and row take what is left */
static inline void stq_shrink(const uint8_t *px, size_t rb, uint32_t w, uint32_t h, unsigned k, uint8_t *to) {
    for (uint32_t y = 0; y < h; y += k) {
        unsigned kh = h - y < k ? h - y : k;
        for (uint32_t x = 0; x < w; x += k, to += 4) {
            unsigned kw = w - x < k ? w - x : k, n = kw * kh, c[4] = {n / 2, n / 2, n / 2, n / 2};
            for (unsigned j = 0; j < kh; j++) { const uint8_t *s = px + rb * (y + j) + 4 * (size_t)x;
                for (unsigned i = 0; i < kw; i++, s += 4) { c[0] += s[0]; c[1] += s[1]; c[2] += s[2]; c[3] += s[3]; } }
            for (int i = 0; i < 4; i++) to[i] = (uint8_t)(c[i] / n);
        }
    }
}
/* a surface's bytes per pixel and its QuartzCore format code; 0: not read. 'BGRA', 'RGBA', 'LA08' */
static inline unsigned stq_fourcc(uint32_t c, unsigned *f) {
    *f = c == 0x42475241u ? 1 : c == 0x52474241u ? 11 : c == 0x4c413038u ? 18 : 0;
    return *f ? stq_fmt_bpp(*f) : 0;
}
/* A slot's surface: a picture of the app's own layers that the display server makes for a snapshot, of a whole page as a rule
 * (Wikipedia: 1206 x 2622 pixels as an article opens, 1206 x 1713 for a map). Its 12 MB would hold the render thread for a
 * tenth of a second and a slow line for seconds, for a picture that moves for half a second. So form 2 gets one that stands
 * in: the mean of each scale x scale pixels, one a point, in group 29 and with the word `+contentsSmall`, which says that it is
 * not what the device shows at rest. It is complete when the slot has it (the server drew it, on this thread), so the first one is read at
 * once; one that changes afterwards once it has held still, as any surface. At most one of a size in STQ_SLOT_GAP: a map that
 * moves makes a new one each frame. No guest holds the surface and none can name it (a slot is no object a commit can carry a
 * surface in: only its own server fills it), so `own` is asked for and the rule for surfaces looked up by id stays as it is */
#define STQ_SLOT_GAP 0.5
/* the key of a surface's part: its pixels are the same while its seed is */
static inline uint64_t stq_surf_key(const stq_tex *t, uintptr_t ref, uint32_t seed, uint32_t w, uint32_t h, const uint32_t r[4], int alpha_only) {
    uint64_t key = ((uint64_t)seed * 0x9e3779b97f4a7c15ull) ^ ref ^ ((uint64_t)w << 32 | h) ^ (alpha_only ? 0xa5a5u : 0);
    return t->whole ? key : st_fnv(key, r, 4 * sizeof r[0]);
}
/* A surface is locked for the first time: only the lock brings its seed (STQ_SURF_RECHECK), and what is read now is what goes
 * with that one. Taken for a change, it made a hole of 0.25 s right after the picture had been shown (MEASURED 12-24). Whether
 * it keeps changing is asked once more after STQ_SURF_AGAIN. Returns 1 for a first lock */
#define STQ_SURF_AGAIN 0.1
static inline int stq_surf_met(stq *q, stq_img *s, uintptr_t ref) {
    if (!s->fresh || s->checked) return 0;
    s->seed = q->surf_seed(ref); return 1;
}
static inline int stq_stand_in(stq *q, st_node *nd, stq_img *s, const stq_tex *t, uintptr_t ref, uint64_t key, unsigned waited, const uint32_t r[4], double scale, int *a8) {
    const void *sf = (const void *)t->tex;
    if (q->form != 2 || s->refused == key) return 0;
    unsigned k = scale >= 1 && scale <= 8 ? (unsigned)(scale + 0.5) : 1;
    uint32_t w = (r[2] + k - 1) / k, h = (r[3] + k - 1) / k; size_t n = (size_t)w * h * 4, i = 0;
    if (!(s->key == key && s->epoch == q->epoch)) {
        if (stq_surf_big((int32_t)w, (int32_t)h)) { s->refused = key; return 0; }
        if (!s->fresh && q->media - s->moved < STQ_SURF_SETTLE) { q->surf_wait++; q->retry = 1; return 0; }
        while (i < STQ_N(q->slots) && !(q->slots[i].w == w && q->slots[i].h == h)) i++;
        if (i == STQ_N(q->slots)) for (size_t j = i = 0; j < STQ_N(q->slots); j++) if (q->slots[j].at < q->slots[i].at) i = j;
        if (q->slots[i].w == w && q->slots[i].h == h && q->slots[i].at > 0 && q->media >= q->slots[i].at && q->media - q->slots[i].at < STQ_SLOT_GAP) { q->surf_wait++; q->retry = 1; return 0; }
        if (q->surf_locks >= ST_SURFACE_LOCKS) { q->surf_spent++; q->retry = 1; return 0; }
        if (!stq_room(q, nd, waited, n)) return 0;
        q->surf_locks++; uint64_t t0 = stq_cpu_ns(); stq_surf_px px = {0};
        if (q->surf_lock(ref, &px, t->slot)) { q->surf_other++; s->refused = key; return 0; }
        unsigned f, bpp = stq_fourcc(px.fourcc, &f); uint32_t sw = stq_u32(sf, 0x10), sh = stq_u32(sf, 0x14);
        int met = stq_surf_met(q, s, ref); if (met) key = stq_surf_key(t, ref, s->seed, sw, sh, r, 0);
        int ok = bpp == 4 && px.base && !px.planes && px.w == sw && px.h == sh && px.rb >= (size_t)sw * 4 && px.rb <= (size_t)sw * 4 + 256 &&
                 px.alloc >= px.rb * ((size_t)sh - 1) + (size_t)sw * 4;
        uint8_t *small = ok ? (uint8_t *)malloc(n) : NULL;
        if (small) stq_shrink(px.base + px.rb * r[1] + 4 * (size_t)r[0], px.rb, r[2], r[3], k, small);
        q->surf_unlock(ref);
        q->surf_reads++; q->surf_ns += stq_cpu_ns() - t0;
        if (!small) { if (!ok) { q->surf_other++; s->refused = key; } return 0; }
        ok = stq_send(q, nd, s, key, waited, small, (size_t)w * 4, w, h, f, 0);
        free(small);
        if (!ok) return 0;
        q->slots[i].w = w; q->slots[i].h = h; q->slots[i].at = q->media; q->surf_bytes += n; s->checked = met ? q->media - STQ_SURF_RECHECK + STQ_SURF_AGAIN : q->media;
    } else q->surf_hits++;
    q->waits = s; q->waits_scale = scale / k; *a8 = 0;
    return 0;
}
/* ---- moving pictures: a video, a map, a game ----
 * Their layer's contents are an ImageQueue: the app puts frames into it with no commit, and the renderer, on this thread, takes the
 * one that is due and keeps it at +0x18 (READ: texture_cast gives it; update_image_sample). The frames themselves are the live
 * picture's work. But while the layer moves, in a list or as its page comes, a page needs something to move: form 2 gets one a
 * point in group 29 with the word `+contentsSmall`, as for a snapshot's slot, which says that it is not what the device shows
 * at rest. The first comes as soon as there is one, the next ones after 0.5, 1, 2, 4 seconds and so on, for a line has other
 * things to carry; a layer that comes to life again after STQ_QUEUE_REST starts over. BGRA, RGBA, and the two planes of a
 * video, '420v' and '420f'. The surface is a guest's, so it is locked by the rule for all surfaces. */
#define STQ_QUEUE_LOOK 0.1
#define STQ_QUEUE_REST 3.0
#define STQ_QUEUE_SHRINK 16
static inline int stq_queue_has(const stq *q, const stq_img *s) { return s->key && s->epoch == q->epoch; }
static inline double stq_queue_due(const stq *q, const stq_img *s) {
    const double shown = s->checked - s->dug;
    if (!s->checked || s->checked > q->media) return 0;
    return s->checked + (stq_queue_has(q, s) ? shown > STQ_SLOT_GAP ? shown : STQ_SLOT_GAP : shown / 4 > STQ_QUEUE_LOOK ? shown / 4 : STQ_QUEUE_LOOK);
}
static inline void stq_queue_next(stq *q, double at) { if (!q->queue_due || at < q->queue_due) q->queue_due = at; }
/* the queue's part of its layer's signature: described when its next picture is due, and once after */
static inline uint64_t stq_queue_sig(stq *q, uint64_t sig, const stq_tex *t) {
    if (t->queue == 2) { stq_queue_next(q, q->media + STQ_QUEUE_LOOK); return sig ^ (uint64_t)1 << 41; }   /* empty: looked at again */
    stq_img *s = stq_img_slot(q, t->obj); if (!s) return sig;
    if (!s->dug || s->turn != q->turn) {   /* its context has changed */
        if (!s->dug || q->media < s->moved || q->media - s->moved > STQ_QUEUE_REST) s->dug = q->media > 0 ? q->media : 1e-9;
        s->moved = q->media; s->turn = q->turn; }
    const double next = stq_queue_due(q, s); const int due = q->media >= next;
    if (!due) stq_queue_next(q, next);   /* else stq_queue says when */
    return st_fnv(sig, &s->checked, sizeof s->checked) ^ (uint64_t)due << 40;
}
/* the mean of each k x k pixels of a video's frame as BGRA, one chroma sample each: BT.709 from 720 rows on, else BT.601 */
static inline void stq_shrink_yuv(const stq_surf_px *px, int full, unsigned k, uint8_t *to) {
    const int hd = px->h >= 720; const float rv = hd ? 1.5748f : 1.402f, gu = hd ? 0.1873f : 0.3441f, gv = hd ? 0.4681f : 0.7141f, bu = hd ? 1.8556f : 1.772f;
    for (uint32_t y = 0; y < px->h; y += k) for (uint32_t x = 0; x < px->w; x += k, to += 4) {
        const unsigned kh = px->h - y < k ? px->h - y : k, kw = px->w - x < k ? px->w - x : k; unsigned sum = 0;
        for (unsigned j = 0; j < kh; j++) for (unsigned i = 0; i < kw; i++) sum += px->plane[0].px[px->plane[0].rb * (y + j) + x + i];
        const uint8_t *c = px->plane[1].px + px->plane[1].rb * ((y + kh / 2) / 2 < px->plane[1].h ? (y + kh / 2) / 2 : px->plane[1].h - 1) + 2 * (size_t)((x + kw / 2) / 2 < px->plane[1].w ? (x + kw / 2) / 2 : px->plane[1].w - 1);
        const float l = ((float)sum / (float)(kw * kh) - (full ? 0 : 16)) * (full ? 1 : 255.0f / 219), u = ((float)c[0] - 128) * (full ? 1 : 255.0f / 224), v = ((float)c[1] - 128) * (full ? 1 : 255.0f / 224);
        const float o[3] = {l + bu * u, l - gu * u - gv * v, l + rv * v};
        for (int i = 0; i < 3; i++) to[i] = o[i] <= 0 ? 0 : o[i] >= 255 ? 255 : (uint8_t)(o[i] + 0.5f);
        to[3] = 255;
    }
}
/* a plane lies in the surface's memory, with rows of at least so many bytes */
static inline int stq_plane_in(const stq_surf_px *px, int i, size_t row) {
    const uint8_t *p = px->plane[i].px; const size_t rb = px->plane[i].rb;
    if (!p || !px->plane[i].h || p < px->base || rb < row || rb > row + 65536 || (size_t)(p - px->base) > px->alloc) return 0;
    return px->alloc - (size_t)(p - px->base) >= rb * ((size_t)px->plane[i].h - 1) + row;
}
/* the queue's picture for a layer of W x H points, into group 29 when there is one (stq.waits); 0 always: it is never `contents` */
static inline int stq_queue(stq *q, st_node *nd, const stq_tex *t, double scale, double W, double H) {
    const unsigned waited = stq_iwait(q, nd);
    stq_img *s = stq_img_slot(q, t->obj); if (!s) return 0;
    if (q->media >= stq_queue_due(q, s)) {
        const double was = s->checked; s->checked = q->media > 0 ? q->media : 1e-9;
        const uintptr_t sf = stq_ptr((const void *)t->obj, 0x18), ref = stq_is(q, sf, q->pins->surface_vt) ? stq_ptr((const void *)sf, 0x80) : 0;
        const uint32_t sw = ref ? stq_u32((const void *)sf, 0x10) : 0, sh = ref ? stq_u32((const void *)sf, 0x14) : 0;
        if (q->surf_seed && q->surf_lock && q->surf_unlock && stq_plausible(ref) && sw && sh && sw <= ST_MAX_IMAGE_SIDE && sh <= ST_MAX_IMAGE_SIDE && W >= 1 && H >= 1) {
            double e = sw / W < sh / H ? sw / W : sh / H; if (e < scale) e = scale;
            const unsigned k = e >= STQ_QUEUE_SHRINK ? STQ_QUEUE_SHRINK : e > 1 ? (unsigned)(e + 0.5) : 1;
            const uint32_t w = (sw + k - 1) / k, h = (sh + k - 1) / k; const size_t n = (size_t)w * h * 4;
            uint64_t key = (stq_surf_key(t, ref, q->surf_seed(ref), sw, sh, NULL, 0) ^ k) | 1;
            if ((key == s->key && stq_queue_has(q, s)) || key == s->refused || stq_surf_big((int32_t)w, (int32_t)h)) ;
            else if (q->surf_locks >= ST_SURFACE_LOCKS) { q->surf_spent++; q->retry = 1; s->checked = was; }
            else if (!stq_room(q, nd, waited, n)) s->checked = was;
            else {
                const uint64_t t0 = stq_cpu_ns(); stq_surf_px px = {0}; int ok = 0; q->surf_locks++;
                if (q->surf_lock(ref, &px, 0)) { q->surf_other++; s->refused = key; }
                else {
                    unsigned f; const unsigned bpp = stq_fourcc(px.fourcc, &f), video = px.fourcc == 0x34323076u ? 1 : px.fourcc == 0x34323066u ? 2 : 0;
                    ok = px.base && px.w == sw && px.h == sh && (video
                        ? px.planes == 2 && px.plane[0].w == sw && px.plane[0].h == sh && px.plane[1].w >= sw / 2 && px.plane[1].w && stq_plane_in(&px, 0, sw) && stq_plane_in(&px, 1, 2 * (size_t)px.plane[1].w)
                        : bpp == 4 && !px.planes && px.rb >= (size_t)sw * 4 && px.rb <= (size_t)sw * 4 + 65536 && px.alloc >= px.rb * ((size_t)sh - 1) + (size_t)sw * 4);
                    uint8_t *small = ok ? (uint8_t *)malloc(n) : NULL;
                    if (small && video) { f = 1; stq_shrink_yuv(&px, video == 2, k, small); } else if (small) stq_shrink(px.base, px.rb, sw, sh, k, small);
                    q->surf_unlock(ref); q->surf_reads++;
                    if (!ok) { q->surf_other++; s->refused = key; }
                    if (small && stq_send(q, nd, s, key, waited, small, (size_t)w * 4, w, h, f, 0)) { q->surf_bytes += n; s->same = k; }
                    free(small);
                }
                q->surf_ns += stq_cpu_ns() - t0;
            }
        }
    }
    stq_queue_next(q, stq_queue_due(q, s));
    if (stq_queue_has(q, s) && s->same) { q->waits = s; q->waits_scale = (scale > 0 ? scale : 1) / s->same; }
    return 0;
}
static inline int stq_surface(stq *q, st_node *nd, const stq_tex *t, double scale, unsigned gravity, int alpha_only,
                              const float rect[4], const float center[4], st_buf *b, int *a8) {
    unsigned waited = stq_iwait(q, nd);
    if (!q->surf_seed || !q->surf_lock || !q->surf_unlock || !t->surf || !stq_is(q, t->tex, q->pins->surface_vt)) return 0;
    const void *sf = (const void *)t->tex;
    int32_t w = (int32_t)stq_u32(sf, 0x10), h = (int32_t)stq_u32(sf, 0x14);
    uintptr_t ref = stq_ptr(sf, 0x80);
    /* the ref passes the pointer check every other CA pointer passes before the host calls anything on it */
    if (!stq_plausible(ref) || w <= 0 || h <= 0 || w > (int32_t)ST_MAX_IMAGE_SIDE || h > (int32_t)ST_MAX_IMAGE_SIDE) return 0;   /* before any call */
    uint32_t r[4]; if (!stq_part(t, (uint32_t)w, (uint32_t)h, r)) return 0;
    uint32_t seed = q->surf_seed(ref);
    uint64_t key = stq_surf_key(t, ref, seed, (uint32_t)w, (uint32_t)h, r, t->slot ? 0 : alpha_only);
    stq_img *s = stq_img_slot(q, t->obj);
    if (!s) return 0;
    if (s->seed != seed || !s->moved) { s->fresh = !s->moved; s->seed = seed; s->moved = q->media > 0 ? q->media : 1e-9; }
    if (t->slot) return stq_stand_in(q, nd, s, t, ref, key, waited, r, scale, a8);
    size_t rd = (size_t)r[2] * (size_t)r[3] * 4, n = (size_t)r[2] * (size_t)r[3] * (alpha_only ? 1 : 4);
    if (s->key == key && s->epoch == q->epoch) q->surf_hits++;
    else if (s->refused == key) return 0;   /* these pixels were refused: tiled, not locked again until they change */
    else if (stq_surf_big((int32_t)r[2], (int32_t)r[3])) { q->surf_other++; s->refused = key; return 0; }   /* never sent: refused, costs no walk (F2) */
    else if (q->media - s->moved < STQ_SURF_SETTLE && !stq_surf_first(q, s, rd)) { q->surf_wait++; q->retry = 1; return 0; }   /* moving: a tile; looked at again */
    else if (q->surf_locks >= ST_SURFACE_LOCKS || q->surf_out + rd > ST_SURFACE_BUDGET) {   /* this commit's locks or reads are */
        q->surf_spent++; q->retry = 1; q->surf_out = ST_SURFACE_BUDGET; return 0;            /* spent: tiled now, not locked (F4) */
    }
    else if (!stq_room(q, nd, waited, n)) return 0;   /* this commit's images are full: not locked either (F6); next commit */
    else {
        q->surf_out += rd; q->surf_locks++; if (q->media - s->moved < STQ_SURF_SETTLE) q->first_out += rd;
        uint64_t t0 = stq_cpu_ns();
        stq_surf_px px = {0};
        if (q->surf_lock(ref, &px, 0)) { q->surf_other++; s->refused = key; return 0; }   /* not locked: not unlocked */
        unsigned f, bpp = stq_fourcc(px.fourcc, &f);
        int met = stq_surf_met(q, s, ref); if (met) key = stq_surf_key(t, ref, s->seed, (uint32_t)w, (uint32_t)h, r, alpha_only);
        /* one plane, the size the object says, rows of at least w pixels, and memory that holds every row: the copy reads
         * at most rb * (h - 1) + bpp * w bytes, and the allocation is the guest's to choose */
        int ok = f && px.base && !px.planes && px.w == (uint32_t)w && px.h == (uint32_t)h && px.rb >= (size_t)w * bpp &&
                 px.rb <= (size_t)w * bpp + 256 && px.alloc >= px.rb * ((size_t)h - 1) + (size_t)w * bpp;
        if (!ok) { q->surf_other++; s->refused = key; }
        if (ok) ok = stq_send(q, nd, s, key, waited, px.base + px.rb * r[1] + (size_t)r[0] * bpp, px.rb, r[2], r[3], f, alpha_only);
        q->surf_unlock(ref);
        q->surf_reads++; q->surf_ns += stq_cpu_ns() - t0;
        if (!ok) return 0;
        q->surf_bytes += rd; s->checked = met && q->media - s->moved < STQ_SURF_SETTLE ? q->media - STQ_SURF_RECHECK + STQ_SURF_AGAIN : q->media;
    }
    stq_contents(s, scale, gravity, rect, center, b);
    *a8 = s->format == 1;
    return 1;
}

/* A surface that is being drawn into is not read before it has held still, an image not while the ring is full, and their layer was
 * a hole until then. Form 2 names the picture that stood at the same place last, when it was of the same size, for STQ_SHOWN seconds:
 * the stream has it already. A layer that had none gets one a point of a surface that is too large to be read at first sight, as a
 * snapshot's slot does. The word `+contentsSmall` says for both that this is not what the device shows. A map that is moved has a new
 * surface each frame, and new layer objects from it up with it (Core Animation replaces what changes), so the place is what a layer is
 * known by: its position and bounds and those of the STQ_SHOWN_UP layers above it, which tells the rows of a list apart */
#define STQ_SHOWN 2.0
static inline uint64_t stq_where(const stq *q, unsigned depth) {
    uint64_t h = ST_FNV0;
    for (unsigned i = 0; i <= STQ_SHOWN_UP && i <= depth; i++) h = st_fnv(h, (const char *)q->above[depth - i] + 0x38, 0x30);
    return h;
}
static inline void stq_shown(stq *q, st_node *nd, unsigned depth, const stq_tex *x, double scale, int ok) {
    const void *sf = (const void *)x->tex; uint32_t r[4]; stq_pix im; uintptr_t ref = 0; uint32_t sw = 0, sh = 0;
    if (q->form != 2 || q->waits || depth >= STQ_N(q->above)) return;
    if (x->surf) {
        sw = stq_u32(sf, 0x10); sh = stq_u32(sf, 0x14); ref = stq_ptr(sf, 0x80);
        if (!q->surf_seed || !sw || !sh || sw > ST_MAX_IMAGE_SIDE || sh > ST_MAX_IMAGE_SIDE || !stq_plausible(ref) || !stq_part(x, sw, sh, r)) return;
    } else if (stq_pixels(q, x, &im)) { r[2] = im.w; r[3] = im.h; } else return;
    if ((size_t)r[2] * r[3] < STQ_SHOWN_FROM) return;
    const uint64_t where = stq_where(q, depth); size_t i = 0, old = 0;
    while (i < STQ_N(q->shown) && !(q->shown[i].ctx == nd->ctx && q->shown[i].where == where && q->shown[i].w == r[2] && q->shown[i].h == r[3])) { if (q->shown[i].at < q->shown[old].at) old = i; i++; }
    const int known = i < STQ_N(q->shown) && q->shown[i].epoch == q->epoch; if (i == STQ_N(q->shown)) i = old;
    stq_img *s = stq_img_slot(q, x->obj); if (!s) return;
    if (ok) {
        if (s->format) { if (known) q->shown[i].epoch = 0; return; }
        q->shown[i].by = 1; memcpy(q->shown[i].hash, s->hash, 16);
    } else if (!known) {
        if (!x->surf || !s->fresh || s->refused || (size_t)r[2] * r[3] * 4 <= STQ_SURF_FIRST) return;
        stq_img *small = stq_img_slot(q, x->obj | 1); int a8;   /* no object's address: the small picture's own place */
        if (!small || !(s = stq_img_slot(q, x->obj))) return;
        if (!small->key) { small->fresh = 1; small->checked = s->checked; small->moved = s->moved; }
        stq_stand_in(q, nd, small, x, ref, stq_surf_key(x, ref, q->surf_seed(ref), sw, sh, r, 0), 0, r, scale, &a8);
        if (small->checked && !s->checked) { s->seed = q->surf_seed(ref); s->checked = small->checked; }   /* its first lock was this one */
        if (!q->waits) return;
        q->shown[i].by = scale >= 1 && scale <= 8 ? (uint32_t)(scale + 0.5) : 1; memcpy(q->shown[i].hash, small->hash, 16);
    }
    if (ok || !known) { q->shown[i].ctx = nd->ctx; q->shown[i].where = where; q->shown[i].w = r[2]; q->shown[i].h = r[3]; q->shown[i].epoch = q->epoch; q->shown[i].since = 0; }
    q->shown[i].at = q->media;
    if (ok) return;
    if (!q->shown[i].since || q->shown[i].since > q->media) q->shown[i].since = q->media > 0 ? q->media : 1e-9;
    if (q->media - q->shown[i].since > STQ_SHOWN) { q->waits = NULL; return; }
    const uint32_t k = q->shown[i].by;
    memset(&q->old, 0, sizeof q->old); memcpy(q->old.hash, q->shown[i].hash, 16); q->old.w = (r[2] + k - 1) / k; q->old.h = (r[3] + k - 1) / k;
    q->waits = &q->old; q->waits_scale = scale / k;
}

/* ---- a shape that is a picture ----
 * SwiftUI gives some shapes of glass (a popover with its arrow, `.glassEffect(in:)`) as a picture of distances: the contents of an
 * SDF element with mode 1 (+0x10), whose first channel v means zero (+0x14) + (one (+0x18) - zero) * v points, below 0 inside
 * (READ, SDFElementLayer::show; that DisplayHost's own glass takes it so and stands on the Mac's edge: sdf_grid.h). Seen so far as
 * four half floats a pixel (format 17). No viewer can take such a picture, so form 2 gets the distances themselves, one a point,
 * as the element's `contents`: an A8 whose 0 is STQ_FAR points outside and whose 255 as far inside, with group 28 `contents` that
 * says so in the same words and the word `+shape`, for a viewer that knows no such shape */
#define STQ_FAR 32
static inline float stq_half(const uint8_t *p) {
    const unsigned h = p[0] | (unsigned)p[1] << 8, e = h >> 10 & 31, m = h & 1023;
    const float f = e == 31 ? NAN : e ? ldexpf((float)(m | 1024), (int)e - 25) : ldexpf((float)m, -24);
    return h >> 15 ? -f : f;
}
static inline int stq_shape_far(stq *q, st_node *nd, const stq_tex *t, const void *element, double scale, unsigned gravity, const float rect[4], const float center[4], st_buf *b) {
    const unsigned waited = stq_iwait(q, nd);
    if (stq_u8(element, 0x10) != 1 || !t->tex || t->surf || !t->whole || !stq_is(q, t->tex, q->pins->image_vt)) return 0;
    const void *img = (const void *)t->tex; const uint8_t *px = (const uint8_t *)stq_ptr(img, 0x70);
    const uint32_t w = stq_u32(img, 0x10), h = stq_u32(img, 0x14); const uint64_t rb = stq_ptr(img, 0xb0);
    const float zero = stq_f32(element, 0x14), one = stq_f32(element, 0x18);
    if (stq_u8(img, 0xa8) != 17 || !px || !w || !h || w > ST_MAX_IMAGE_SIDE || h > ST_MAX_IMAGE_SIDE || rb < (uint64_t)w * 8 || rb > (uint64_t)w * 8 + 256 ||
        !(fabsf(zero) < 1e5f) || !(fabsf(one) < 1e5f)) return 0;
    const unsigned k = scale >= 1 && scale <= 8 ? (unsigned)(scale + 0.5) : 1; const uint32_t W = (w + k - 1) / k, H = (h + k - 1) / k;
    stq_img *s = stq_img_slot(q, t->obj); if (!s) return 0;
    uint64_t key = st_fnv(st_fnv(ST_FNV0, (const char *)img + 0x8, 0x28), (const char *)element + 0x14, 8) ^ (uintptr_t)px ^ k;
    if (s->key != key || s->epoch != q->epoch) {
        if (!stq_room(q, nd, waited, (size_t)W * H)) return 0;
        uint8_t *far = (uint8_t *)malloc((size_t)W * H); if (!far) return 0;
        for (uint32_t y = 0; y < H; y++) for (uint32_t x = 0; x < W; x++) {
            const uint32_t X = x * k + k / 2 < w ? x * k + k / 2 : w - 1, Y = y * k + k / 2 < h ? y * k + k / 2 : h - 1;   /* the pixel in the middle */
            const float in = (STQ_FAR - (zero + (one - zero) * stq_half(px + rb * Y + 8 * (size_t)X))) * (255.0f / (2 * STQ_FAR));
            far[(size_t)y * W + x] = in > 0 ? in < 255 ? (uint8_t)(in + 0.5f) : 255 : 0;   /* NaN: outside */
        }
        const int sent = stq_send(q, nd, s, key, waited, far, W, W, H, 9, 0);
        free(far); if (!sent) return 0;
    }
    stq_contents(s, scale / k, gravity, rect, center, b);
    return 1;
}

/* a path object -> a PATH op in this commit (once per stream epoch per content); hash = SHA-256 over "FLP1" and the op body
 * after the hash, first 16 bytes. Returns 1 (hash written), 0 when the path cannot be read (the node is tiled). */
static inline int stq_path(stq *q, st_tap *t, const void *path, uint8_t hash[16]) {
    static const uint8_t verb[5] = {4, 0, 1, 2, 3}, takes[5] = {0, 1, 1, 2, 3};   /* CA code -> FLS1 verb, points it takes */
    if (stq_ptr(path, 0) != (uintptr_t)((intptr_t)q->layer_vt + q->pins->path_vt)) return 0;
    uint32_t ne = stq_u32(path, 0x14), np = stq_u32(path, 0x18);
    uintptr_t pts = stq_ptr(path, 0x20), codes = stq_ptr(path, 0x28);
    if (ne > 65536 || np > 3 * 65536 || (ne && (!stq_plausible(codes & ~(uintptr_t)7) || !codes)) || (np && !stq_plausible(pts))) return 0;
    /* the body's exact size, from the counts alone: refused against the limits before any code or point is read */
    size_t need = (size_t)ne + 8 * (size_t)np;
    for (uint64_t v = ne; ; v >>= 7) { need++; if (v < 0x80) break; }
    for (uint64_t v = 2 * (uint64_t)np; ; v >>= 7) { need++; if (v < 0x80) break; }
    if (need > (256u << 10) || q->path_out + need > ST_PATH_BUDGET) return 0;   /* tiled */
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

/* ---------- animations ---------- */
#define STQ_FOREVER 1.0e38   /* FLS1 refuses infinities: a repeat that never ends travels as this */
static inline int stq_fin(double v) { return v == v && v < 1.0e30 && v > -1.0e30; }
/* an atom's own name, when it is a plain one: only in form 2 (stq.form). 0: none */
static inline size_t stq_atom_name(const stq *q, uint32_t a, char *out, size_t cap) {
    size_t m = q->form == 2 && q->atom && !(a & 0x40000000u) ? q->atom(a, out, cap) : 0;
    if (!m || m >= cap) return 0;
    for (size_t k = 0; k < m; k++) if (!((out[k] >= 'a' && out[k] <= 'z') || (out[k] >= 'A' && out[k] <= 'Z') || (out[k] >= '0' && out[k] <= '9') || out[k] == '_')) return 0;
    out[m] = 0; return m;
}
/* a key path -> its text ("transform.rotation.z"); 0 when an atom is not one this build names (or is an index). In form 2 an atom
 * the table does not have goes by Core Animation's own name, and *say tells that an older reader does not know it (stq_keypath: none) */
static inline size_t stq_keypath_own(const stq *q, uintptr_t kp, char *out, size_t cap, const char **say) {
    uint32_t a[4]; unsigned n = 0; char own[64];
    if (!kp) return 0;
    if (kp & 1) { a[n++] = (uint32_t)kp >> 1; if (kp >> 32) a[n++] = (uint32_t)(kp >> 32); }
    else {
        if (!stq_plausible(kp)) return 0;
        uint32_t c = stq_u32((const void *)kp, 0);
        if (!c || c > 4) return 0;
        for (unsigned i = 0; i < c; i++) a[n++] = stq_u32((const void *)kp, 4 + 4 * (size_t)i);
    }
    size_t len = 0;
    for (unsigned i = 0; i < n; i++) {
        const char *name = NULL;
        if (!(a[i] & 0x40000000u)) for (unsigned k = 0; k < q->pins->natoms && !name; k++) if (q->pins->atoms[k].atom == a[i]) name = q->pins->atoms[k].name;
        if (!name && say && stq_atom_name(q, a[i], own, sizeof own)) { name = own; *say = "+anim-keypath"; }   /* the inputs of a filter, a glass's effect */
        if (!name) return 0;
        size_t l = strlen(name);
        if (len + l + 2 > cap) return 0;
        if (i) out[len++] = '.';
        memcpy(out + len, name, l); len += l;
    }
    out[len] = 0;
    return len;
}
static inline size_t stq_keypath(const stq *q, uintptr_t kp, char *out, size_t cap) { return stq_keypath_own(q, kp, out, cap, NULL); }
/* a mesh that only moves the lines of a grid: CA::Render::MeshTransform, +0x18 and +0x20 the first and past the last vertex (8 f32:
 * from x, y, 0, 0, to x, y, z, 1), +0x30 and +0x38 the same of its faces (4 u32 vertex numbers). UIKit's tab change is one of
 * 4 x 4 lines that moves the inner ones by 0.4 to 1.5 pt (MEASURED 12-24, Wikipedia and ParityLab). f gets nx, ny, then from
 * and to of each line across, then of each line down, in the layer's unit square; returns how many numbers, 0 for any other
 * mesh: its rows not the same lines, lines that do not begin at 0, end at 1 and go up, depth, or faces that are not the grid's */
enum { STQ_MESH_LINES = 8, STQ_MESH_NUMBERS = 2 + 4 * STQ_MESH_LINES };
static inline unsigned stq_mesh(const stq *q, uintptr_t m, float f[STQ_MESH_NUMBERS]) {
    if (!q->pins->mesh_vt || !stq_is(q, m, q->pins->mesh_vt)) return 0;
    uintptr_t v0 = stq_ptr((const void *)m, 0x18), v1 = stq_ptr((const void *)m, 0x20), f0 = stq_ptr((const void *)m, 0x30), f1 = stq_ptr((const void *)m, 0x38);
    if (!stq_plausible(v0) || !stq_plausible(f0) || v1 <= v0 || f1 <= f0 || v1 - v0 > 32 * STQ_MESH_LINES * STQ_MESH_LINES || (v1 - v0) % 32) return 0;
    unsigned n = (unsigned)((v1 - v0) / 32), nx = 0;
    const void *V = (const void *)v0, *F = (const void *)f0;
    while (nx < n && stq_f32(V, 32 * (size_t)nx + 4) == stq_f32(V, 4)) nx++;
    unsigned ny = nx ? n / nx : 0;
    if (nx < 2 || ny < 2 || nx > STQ_MESH_LINES || ny > STQ_MESH_LINES || nx * ny != n || f1 - f0 != 16 * (uintptr_t)(nx - 1) * (ny - 1)) return 0;
    float *X = f + 2, *Y = X + 2 * nx;
    for (unsigned i = 0; i < nx; i++) { X[2 * i] = stq_f32(V, 32 * (size_t)i); X[2 * i + 1] = stq_f32(V, 32 * (size_t)i + 16); }
    for (unsigned j = 0; j < ny; j++) { Y[2 * j] = stq_f32(V, 32 * (size_t)j * nx + 4); Y[2 * j + 1] = stq_f32(V, 32 * (size_t)j * nx + 20); }
    for (unsigned a = 0; a < 2; a++) {
        const float *L = a ? Y : X; unsigned k = a ? ny : nx;
        for (unsigned e = 0; e < 2; e++) {
            if (L[e] != 0 || L[2 * k - 2 + e] != 1) return 0;
            for (unsigned i = 1; i < k; i++) if (!(L[2 * i + e] >= L[2 * i - 2 + e])) return 0;   /* NaN fails */
        }
    }
    for (unsigned j = 0; j < ny; j++) for (unsigned i = 0; i < nx; i++) {
        size_t o = 32 * ((size_t)j * nx + i);
        if (stq_f32(V, o) != X[2 * i] || stq_f32(V, o + 4) != Y[2 * j] || stq_f32(V, o + 16) != X[2 * i + 1] || stq_f32(V, o + 20) != Y[2 * j + 1] ||
            stq_f32(V, o + 24) != 0 || stq_f32(V, o + 28) != 1) return 0;
        if (i + 1 < nx && j + 1 < ny) {
            size_t c = 16 * ((size_t)j * (nx - 1) + i); uint32_t at = j * nx + i;
            if (stq_u32(F, c) != at || stq_u32(F, c + 4) != at + 1 || stq_u32(F, c + 8) != at + nx + 1 || stq_u32(F, c + 12) != at + nx) return 0;
        }
    }
    f[0] = (float)nx; f[1] = (float)ny;
    return 2 + 2 * nx + 2 * ny;
}
/* one animated value (a Vector) as FLS1's aval; colour key paths as colours, 4x4 transforms as mat; in form 2 also up to 20
 * numbers (a colour matrix) and a mesh (stq_mesh), and *say tells that an older reader does not take them */
static inline int stq_aval(const stq *q, uintptr_t v, const char *kp, size_t kpl, st_buf *b, const char **say) {
    enum { MOST = 20 };
    if (q->form == 2 && !strcmp(kp, "meshTransform")) {
        float m[STQ_MESH_NUMBERS]; unsigned n = stq_mesh(q, v, m); if (!n) return 0;
        st_u8(b, 1); st_u8(b, (uint8_t)n); for (unsigned i = 0; i < n; i++) st_f32(b, m[i]);
        *say = "+anim-value"; return 1;
    }
    if (!stq_is(q, v, q->pins->radii_vt)) return 0;
    uint32_t n = stq_u32((const void *)v, 0x10);
    if (!n || n > (q->form == 2 ? MOST : 16)) return 0;
    if (n > 16 && !*say) *say = "+anim-value";
    double f[MOST];
    for (uint32_t i = 0; i < n; i++) { f[i] = stq_f64((const void *)v, 0x18 + 8 * (size_t)i); if (!stq_fin(f[i])) return 0; }
    if (kpl >= 5 && !memcmp(kp + kpl - 5, "Color", 5)) {   /* r g b a premultiplied (MEASURED), sent straight */
        if (n < 4) return 0;
        st_u8(b, 2); stq_color(b, (float)f[0], (float)f[1], (float)f[2], (float)f[3]); return 1;
    }
    if (n == 16 && (!strcmp(kp, "transform") || !strcmp(kp, "sublayerTransform"))) { st_u8(b, 3); st_mat(b, f); return 1; }
    if (!strcmp(kp, "cornerRadii")) {   /* 4 x (rx, ry) as group 8 has them (stq_radii): FLS1's corner order, circular only */
        if (n != 8) return 0;
        for (int c = 0; c < 4; c++) if (f[2 * c] != f[2 * c + 1] || !(f[2 * c] >= 0 && f[2 * c] < 1e5)) return 0;
        st_u8(b, 1); st_u8(b, 8);
        for (int i = 0; i < 4; i++) { st_f32(b, f[2 * (3 - i)]); st_f32(b, f[2 * (3 - i)]); }
        return 1;
    }
    if (n == 1) { st_u8(b, 0); st_f32(b, f[0]); return 1; }
    st_u8(b, 1); st_u8(b, (uint8_t)n); for (uint32_t i = 0; i < n; i++) st_f32(b, f[i]);
    return 1;
}
/* FLS1 timing: linear, or the cubic's control points; o is a 4-value Vector at the given float offset (none: linear) */
/* a value as the f32 the viewer gets: 1 when it is a normal float above 0 (not 0, subnormal, negative or past f32) */
static inline int stq_pos32(double v) { float f = (float)v; return f >= 1.17549435e-38f && f <= 3.4e38f; }
static inline int stq_timing_fn(const stq *q, uintptr_t o, uint32_t first, st_buf *b) {
    if (!o) { st_u8(b, 0); return 1; }
    if (!stq_is(q, o, q->pins->radii_vt) || stq_u32((const void *)o, 0x10) < first + 4) return 0;
    double c[4]; for (int i = 0; i < 4; i++) { c[i] = stq_f64((const void *)o, 0x18 + 8 * (size_t)(first + i)); if (!stq_fin(c[i])) return 0; }
    for (int i = 0; i < 4; i += 2) c[i] = c[i] < 0 ? 0 : c[i] > 1 ? 1 : c[i];   /* a cubic's x is time: [0, 1], as CA clamps it */
    if (c[0] == 0 && c[1] == 0 && c[2] == 1 && c[3] == 1) { st_u8(b, 0); return 1; }
    st_u8(b, 1); for (int i = 0; i < 4; i++) st_f32(b, c[i]);
    return 1;
}
/* a match animation (glass B, only while the resolver is on): FLS1 kind 6 match-move or 5 match-property, 0 otherwise */
static inline unsigned stq_match_kind(const stq *q, const void *o) {
    if (q->res != 1) return 0;
    uintptr_t vt = stq_ptr(o, 0) - q->layer_vt;
    return vt == (uintptr_t)q->pins->match_move_vt ? 6 : vt == (uintptr_t)q->pins->match_prop_vt ? 5 : 0;
}
/* a transition's type or subtype atom -> its name; 0 when this reader does not name it */
static inline const char *stq_trans_name(const stq_atom *t, unsigned n, uint32_t a) {
    for (unsigned i = 0; i < n; i++) if (t[i].atom == a) return t[i].name;
    return 0;
}
/* one animation -> FLS1's `anim` bytes in b; 0 with *why when this reader cannot express it (the node is then tiled). 1 with *why
 * set (form 2, a word that begins with a plus): it is said, and an older reader could not take it.
 * src: a match animation's source node as last resolved (stq_resolve); its render id never leaves the process (C19) */
static inline int stq_anim1(const stq *q, const void *o, uint32_t src, st_buf *b, const char **why) {
    const char *say = NULL;
    uintptr_t vt = stq_ptr(o, 0) - q->layer_vt;
    unsigned match = stq_match_kind(q, o);
    unsigned kind = vt == (uintptr_t)q->pins->basic_vt ? 0 : vt == (uintptr_t)q->pins->spring_vt ? 2 : vt == (uintptr_t)q->pins->keyframe_vt ? 1 : match ? match :
                    q->pins->transition_vt && vt == (uintptr_t)q->pins->transition_vt ? 4 : 9;
    if (kind == 9) { *why = "anim-kind"; return 0; }
    uint32_t fl = stq_u32(o, 0xc) >> 8;
    uintptr_t tm = stq_ptr(o, 0x28);
    if (!stq_is(q, tm, q->pins->timing_vt)) { *why = "anim-timing"; return 0; }
    const void *T = (const void *)tm;
    uint32_t tf = stq_u32(T, 0xc) >> 8;
    double speed = stq_f32(T, 0x10), rep = stq_f64(T, 0x18), dur = stq_f64(T, 0x20), begin = stq_f64(T, 0x28), off = stq_f64(T, 0x30);
    double rc = tf & 8 ? 0 : rep, rd = tf & 8 ? rep : 0;
    if (rc > 1e30) rc = STQ_FOREVER;
    if (rd > 1e30) rd = STQ_FOREVER;
    /* a duration past 1e30 (HUGE_VAL, an infinite one, among them; past FLT_MAX one would be inf as the wire's f32) never
     * leaves its start: it travels as forever, as an endless repeat does. Every anim-timing refusal on Wikipedia and Ice Cubes
     * was an infinite one (MEASURED 12-18, lab 5). Not a spring's: its settling is this */
    if (dur > 1e30) dur = kind == 2 ? -1 : STQ_FOREVER;
    if (!stq_fin(speed) || !(dur >= 0) || !stq_fin(begin) || !stq_fin(off) || !(rc >= 0) || !(rd >= 0)) { *why = "anim-timing"; return 0; }
    char kp[96]; size_t kpl;
    if (kind == 4) {   /* TransitionAnimation (its decoder, 23F77): +0x60 u32 type atom, +0x64 u32 subtype atom (0: none), +0x68 and
                        * +0x6c start and end progress (f32), +0x70 a filter, +0x78 an array of filters. No key path: it changes the
                        * whole layer. Only a named type and subtype, progress within [0, 1] and no filter go: anything else is tiled */
        const char *ty = stq_trans_name(q->pins->trans, q->pins->ntrans, stq_u32(o, 0x60));
        uint32_t sa = stq_u32(o, 0x64);
        const char *sub = sa ? stq_trans_name(q->pins->trans_sub, q->pins->ntrans_sub, sa) : "";
        if (!ty || !sub) { *why = "anim-transition"; return 0; }
        if (stq_ptr(o, 0x70) || stq_ptr(o, 0x78)) { *why = "anim-filter"; return 0; }
        double p0 = stq_f32(o, 0x68), p1 = stq_f32(o, 0x6c);
        if (!(p0 >= 0 && p0 <= 1) || !(p1 >= 0 && p1 <= 1)) { *why = "anim-value"; return 0; }
        st_u8(b, 4); st_f64(b, begin); st_f32(b, dur); st_f32(b, speed); st_f64(b, off); st_f32(b, rc); st_f32(b, rd);
        st_u8(b, (uint8_t)((tf & 1) | (fl & 2) | (fl & 4) | (fl & 8))); st_u8(b, (uint8_t)(tf >> 1 & 3)); st_str(b, "", 0);
        st_str(b, ty, strlen(ty)); st_str(b, sub, strlen(sub)); st_f32(b, p0); st_f32(b, p1); st_u8(b, 0);
        return 1;
    }
    if (match) {   /* +0x60 is not a key path here: the matched key path is at +0x78 (a property's), none in the header */
        kpl = match == 5 ? stq_keypath_own(q, stq_ptr(o, 0x78), kp, sizeof kp, &say) : 1;
        if (!kpl) { *why = "anim-keypath"; return 0; }
        st_u8(b, (uint8_t)kind); st_f64(b, begin); st_f32(b, dur); st_f32(b, speed); st_f64(b, off); st_f32(b, rc); st_f32(b, rd);
        st_u8(b, (uint8_t)((tf & 1) | (fl & 2) | (fl & 4) | (fl & 8))); st_u8(b, (uint8_t)(tf >> 1 & 3)); st_str(b, "", 0);
        st_vu(b, src); st_vu(b, stq_u32(o, 0x70));   /* the source context id goes out as CTX ops already do */
        if (match == 5) { st_u8(b, 1); st_str(b, kp, kpl); st_u8(b, 0); *why = say; return 1; }
        uintptr_t pv = stq_ptr(o, 0x88);   /* source points: a Vector of x, y pairs */
        uint32_t np = stq_is(q, pv, q->pins->radii_vt) ? stq_u32((const void *)pv, 0x10) : 1;
        if ((np & 1) || np > 128) { *why = "anim-value"; return 0; }
        st_vu(b, np / 2);
        for (uint32_t i = 0; i < np; i++) { double v = stq_f64((const void *)pv, 0x18 + 8 * (size_t)i);
            if (!stq_fin(v) || v > STQ_POINT_MAX || v < -STQ_POINT_MAX) { *why = "anim-value"; return 0; } st_f32(b, v); }
        uint32_t w = stq_u32(o, 0xc);
        st_u8(b, (uint8_t)((w >> 25 & 1) | (w >> 26 & 1) << 1 | (w >> 27 & 1) << 2 | (w >> 28 & 1) << 3 | (w >> 30 & 1) << 4 | (w >> 29 & 1) << 5));
        return 1;
    }
    kpl = stq_keypath_own(q, stq_ptr(o, 0x60), kp, sizeof kp, &say);
    if (!kpl) { *why = "anim-keypath"; return 0; }
    st_u8(b, (uint8_t)kind); st_f64(b, begin); st_f32(b, dur); st_f32(b, speed); st_f64(b, off); st_f32(b, rc); st_f32(b, rd);
    st_u8(b, (uint8_t)((tf & 1) | (fl & 2) | (fl & 4) | (fl & 8))); st_u8(b, (uint8_t)(tf >> 1 & 3));
    st_str(b, kp, kpl);
    if (kind != 1) {   /* basic and spring */
        uintptr_t v[3] = {stq_ptr(o, 0x70), stq_ptr(o, 0x78), stq_ptr(o, 0x80)};
        st_u8(b, (uint8_t)((v[0] ? 1 : 0) | (v[1] ? 2 : 0) | (v[2] ? 4 : 0)));
        for (int i = 0; i < 3; i++) if (v[i] && !stq_aval(q, v[i], kp, kpl, b, &say)) { *why = "anim-value"; return 0; }
        if (!stq_timing_fn(q, stq_ptr(o, 0x30), 0, b)) { *why = "anim-timing"; return 0; }
        if (kind == 2) {
            double m = stq_f64(o, 0x98), k = stq_f64(o, 0xa0), c = stq_f64(o, 0xa8), v0 = stq_f64(o, 0xb0);
            /* checked as the f32s the viewer gets: mass and stiffness normal and above 0, a sane ratio, damping 0 or normal */
            if (!stq_fin(c) || !stq_fin(v0) || !stq_pos32(m) || !stq_pos32(k) || c < 0 || (c > 0 && !stq_pos32(c)) ||
                !((float)k / (float)m >= 1e-6f && (float)k / (float)m <= 1e8f)) { *why = "anim-spring"; return 0; }
            st_f32(b, m); st_f32(b, k); st_f32(b, c); st_f32(b, v0); st_u8(b, stq_u8(o, 0xb8) ? 1 : 0); st_f32(b, dur);
        }
        *why = say;
        return 1;
    }
    /* keyframe */
    if (stq_ptr(o, 0x88)) { *why = "anim-path"; return 0; }
    if (stq_ptr(o, 0x98) || stq_ptr(o, 0xa0) || stq_ptr(o, 0xa8)) { *why = "anim-cubic"; return 0; }
    static const uint8_t calc[5] = {1, 0, 2, 3, 4};   /* QuartzCore's order -> FLS1's */
    unsigned cm = stq_u8(o, 0x90);
    if (cm > 4) { *why = "anim-calc"; return 0; }
    st_u8(b, calc[cm]);
    uintptr_t vals = stq_ptr(o, 0x70);
    if (!stq_is(q, vals, q->pins->array_vt)) { *why = "anim-value"; return 0; }
    uint32_t nv = stq_u32((const void *)vals, 0x10);
    if (!nv || nv > 64) { *why = "anim-value"; return 0; }
    st_vu(b, nv);
    for (uint32_t i = 0; i < nv; i++) if (!stq_aval(q, stq_ptr((const void *)vals, 0x18 + 8 * (size_t)i), kp, kpl, b, &say)) { *why = "anim-value"; return 0; }
    uintptr_t kt = stq_ptr(o, 0x78);
    uint32_t nt = kt ? (stq_is(q, kt, q->pins->radii_vt) ? stq_u32((const void *)kt, 0x10) : 65) : 0;
    if (nt > 64) { *why = "anim-value"; return 0; }
    st_vu(b, nt);
    float last = 0;   /* key times: in [0, 1] and never going back */
    for (uint32_t i = 0; i < nt; i++) {
        double x = stq_f64((const void *)kt, 0x18 + 8 * (size_t)i);
        if (!(x >= 0 && x <= 1) || (float)x < last) { *why = "anim-timing"; return 0; }
        last = (float)x; st_f32(b, x);
    }
    uintptr_t tfs = stq_ptr(o, 0x80);
    uint32_t ntf = tfs ? (stq_is(q, tfs, q->pins->radii_vt) ? stq_u32((const void *)tfs, 0x10) : 1) : 0;
    if (ntf % 4 || ntf > 256) { *why = "anim-timing"; return 0; }
    st_vu(b, ntf / 4);
    for (uint32_t i = 0; i < ntf / 4; i++) if (!stq_timing_fn(q, tfs, 4 * i, b)) { *why = "anim-timing"; return 0; }
    uint8_t zero[16] = {0}; st_raw(b, zero, 16);
    st_u8(b, (uint8_t)(fl >> 17 & 1 ? 1 : fl >> 18 & 1 ? 2 : 0));
    *why = say;
    return 1;
}
/* a meshTransform animation that Core Animation no longer evaluates, holding the layer's own meshTransform, which is nil: it
 * changes no pixel, so it is left out rather than tiling the node (FLS1 5.4). UIKit leaves such a spring (its `from` only,
 * removed on completion, one pass) on each screen container of Wikipedia after a screen change (MEASURED 12-17, lab 11).
 * No longer evaluated: flags bit 9 (0x200), which QuartzCore's evaluator skips (AnimationEvaluator::first_pass, over this same
 * array; SEC-3329 delta, static, 23F77). The bit is set when the animation is invalidated: when it finishes on the layer's
 * own clock, ancestors included (MEASURED 12-17 on a fixture: 0.52 s after a 0.5 s start under a normal parent, 5.02 s under
 * a parent at speed 0.1, 3.52 s under a parent beginning 3 s later, and not while the parent is paused, then 0.52 s after it
 * resumes), and also when it is replaced by key or removed; a commit may carry it already set. Either way the device does not
 * draw it, so the browser need not. The animation's beginTime is in that layer's time, not media time, so the tap never
 * decides "ended" itself. 1 left out; 2 not invalidated, tiled and described again next commit (while it may still end soon
 * on the media clock, for at most an hour-long pass); 3 not invalidated, tiled; 0 anything else, which goes on to stq_anim1.
 * Never a key path just because it is unknown. */
static inline int stq_anim_spent(const stq *q, const void *o, uintptr_t ext) {
    uintptr_t vt = stq_ptr(o, 0) - q->layer_vt;   /* the type first: nothing past the common header of another kind is read */
    if (vt != (uintptr_t)q->pins->basic_vt && vt != (uintptr_t)q->pins->spring_vt) return 0;
    if (stq_ptr(o, 0x60) != ((uintptr_t)q->pins->mesh_atom << 1 | 1)) return 0;   /* exactly `meshTransform` */
    uint32_t fl = stq_u32(o, 0xc) >> 8;
    if ((fl & 6) || !(fl & 8)) return 0;                 /* additive, cumulative, or kept on completion: not this case */
    if (stq_ptr(o, 0x78) || stq_ptr(o, 0x80)) return 0;  /* a `to` or `by`: it would hold a value of its own */
    if (ext && stq_ptr((const void *)ext, 0x70)) return 0;   /* it ends on the layer's meshTransform: only nil passes */
    uintptr_t tm = stq_ptr(o, 0x28);
    if (!stq_is(q, tm, q->pins->timing_vt)) return 0;
    const void *T = (const void *)tm;
    uint32_t tf = stq_u32(T, 0xc) >> 8;
    double speed = stq_f32(T, 0x10), rep = stq_f64(T, 0x18), dur = stq_f64(T, 0x20), begin = stq_f64(T, 0x28), off = stq_f64(T, 0x30);
    /* one forward pass: positive duration, no autoreverse, no repeat count or duration, speed above 0, no offset */
    if ((tf & 9) || rep != 0 || !stq_fin(dur) || !(dur > 0) || !stq_fin(speed) || !(speed > 0) || !stq_fin(begin) || off != 0)
        return 0;
    if (fl & 0x200) return 1;
    double left = begin + dur / speed + 1.0 - q->media;   /* a second past its end, were the layer's time the media time */
    return stq_fin(q->media) && dur / speed < 3600 && left > 0 && left < dur / speed + 2.0 ? 2 : 3;   /* bounded retries */
}
/* an animation's key for the core: the CA key's name hash (+0x40, stable across commits) as 'k' + 16 hex, or its place i */
static inline void stq_anim_key(const void *o, uint32_t i, char key[18]) {
    uint64_t kh = stq_ptr(o, 0x40);
    if (!kh) kh = i;
    key[0] = kh == i ? 'i' : 'k';
    for (int d = 0; d < 16; d++) key[1 + d] = "0123456789abcdef"[kh >> (60 - 4 * d) & 15];
    key[17] = 0;
}
/* the source the current node's animation `key` carried after the last commit (0: none) */
static inline uint32_t stq_anim_src(const st_tap *t, uint64_t key) {
    const st_node *n = t->cur ? &t->nodes[t->cur - 1] : NULL;
    if (n) for (unsigned k = 0; k < n->nanim; k++) if (n->anims[k].key == key) return n->anims[k].src;
    return 0;
}
/* every animation of the layer to the core (st_anim); 0 with *why when any cannot be expressed: then none is sent.
 * 1 with *why set: all are sent, and one of them is only for readers of form 2 */
static inline int stq_anims(stq *q, st_tap *t, uintptr_t list, uintptr_t ext, const char **why) {
    if (t->ops.bad || q->overflow) { *why = "animations"; return 0; }   /* the commit is refused anyway: parse nothing more */
    if (!stq_is(q, list, q->pins->array_vt)) { *why = "animations"; return 0; }
    uint32_t n = stq_u32((const void *)list, 0x10);
    if (n > ST_MAX_ANIMS) { *why = "animations"; return 0; }
    st_buf b = {0}; int ok = 1; size_t used = 0; const char *say = NULL;
    for (uint32_t i = 0; i < n && ok; i++) {
        uintptr_t o = stq_ptr((const void *)list, 0x18 + 8 * (size_t)i);
        b.n = 0; b.bad = 0;
        int spent = o && stq_plausible(o) ? stq_anim_spent(q, (const void *)o, ext) : 0;
        if (spent == 1) continue;
        if (spent > 1 && q->form != 2) { ok = 0; *why = "meshTransform"; q->retry |= spent == 2; break; }   /* it may warp the layer still */
        char key[18]; uint32_t src = 0; const char *w = NULL;
        if (o && stq_plausible(o)) { stq_anim_key((const void *)o, i, key);
            if (stq_match_kind(q, (const void *)o)) src = stq_anim_src(t, st_fnv(ST_FNV0, key, 17) | 1); }
        ok = o && stq_plausible(o) && stq_anim1(q, (const void *)o, src, &b, &w) && !b.bad;
        if (!ok && spent > 1) { *why = "meshTransform"; q->retry |= spent == 2; break; }
        if (!ok) { *why = w && *w != '+' ? w : "animations"; break; }
        if (w && !say) say = w;
        used += b.n + 18;
        if (q->anim_out + used > ST_ANIM_BUDGET) {   /* this commit's animation bytes are spent: tiled now, retried next commit */
            ok = 0; *why = "animations"; q->retry = 1; break;
        }
        st_buf *a = st_anim(t, key, 17);
        if (!a) { ok = 0; *why = "animations"; break; }
        st_raw(a, b.p, b.n); st_anim_done(t); t->asrc[t->nak - 1] = src;
    }
    free(b.p);
    if (!ok) { t->nak = 0; t->abuf.n = 0; }   /* all or nothing: a tiled node carries no animations */
    else { q->anim_out += used; *why = say; }
    return ok;
}

/* a layer's own clock (extension +0x8, a Timing as an animation's: READ in Updater::prepare_layer0): all below it, its animations
 * too, are at (media - begin) * speed + timeOffset. 0: none, or one that changes nothing; 1: v holds begin, speed, timeOffset;
 * -1: one that ends, repeats or turns round, which this reader does not say */
static inline int stq_clock(const stq *q, uintptr_t ext, double v[3]) {
    const uintptr_t tm = ext ? stq_ptr((const void *)ext, 0x8) : 0;
    if (!tm) return 0;
    if (!stq_is(q, tm, q->pins->timing_vt)) return -1;
    const void *T = (const void *)tm;
    const double rep = stq_f64(T, 0x18), dur = stq_f64(T, 0x20);
    v[0] = stq_f64(T, 0x28); v[1] = stq_f32(T, 0x10); v[2] = stq_f64(T, 0x30);
    if (!stq_fin(v[0]) || !stq_fin(v[1]) || !stq_fin(v[2]) || rep != 0 || !(dur > 1e30)) return -1;
    return v[0] != 0 || v[1] != 1 || v[2] != 0;
}

/* sublayerTransform (extension +0x18: READ in 23F77, Layer::set_sublayer_transform +0x48fc0, one word after the layer's own): a Vector of
 * 16 f64 over everything the layer holds, about its anchor. UIKit's zoom into a picture lays the scale of a portal's copy there. 0: none, 1:
 * its numbers in m, -1 when it cannot be said */
static inline int stq_sublayers_moved(const stq *q, uintptr_t v, double m[16]) {
    if (!v) return 0;
    if (!stq_is(q, v, q->pins->radii_vt) || stq_u32((const void *)v, 0x10) != 16) return -1;
    for (int k = 0; k < 16; k++) { m[k] = stq_f64((const void *)v, 0x18 + 8 * (size_t)k); if (!stq_fin(m[k])) return -1; }
    return 1;
}
/* contentsTransform (extension +0x20, Layer::append_contents_transform): a Vector of 6 f64, an affine transform of the contents
 * inside the layer: UIKit places a symbol, whose picture is cut to its ink, in its layer with it. 0 when there is none or it is
 * the identity but for a rounding, 1 with its numbers in m, -1 when it cannot be said */
static inline int stq_contents_moved(const stq *q, uintptr_t v, float m[6]) {
    if (!v) return 0;
    if (!stq_is(q, v, q->pins->radii_vt)) return -1;
    if (stq_u32((const void *)v, 0x10) < 6) return 0;   /* as its reader takes it */
    int moved = 0;
    for (int k = 0; k < 6; k++) {
        const double x = stq_f64((const void *)v, 0x18 + 8 * (size_t)k);
        if (!stq_fin(x) || x > STQ_POINT_MAX || x < -STQ_POINT_MAX) return -1;
        m[k] = (float)x;
        moved |= !(fabs(x - (k == 0 || k == 3)) < (k < 4 ? 1e-6 : 1e-4));   /* less than a thousandth of a point is a rounding, not a move:
                                                                           * a photo that fills its view has 2.8e-14 here (MEASURED) */
    }
    return moved;
}

/* contentsRect (extension +0x28) and contentsCenter (+0x30): a Vector of 4 f64 corners x0, y0, x1, y1 (MEASURED: a
 * resizable image with insets 10 of 30 px reads 0.35 0.35 0.65 0.65), sent as FLS1's x, y, w, h. unit: every corner in
 * [0, 1] (contentsCenter). Returns 0 with [0 0 1 1] when there is none, 1 when read, -1 when not read (the node is tiled). */
static inline int stq_corners(const stq *q, uintptr_t v, int unit, float out[4]) {
    out[0] = out[1] = 0; out[2] = out[3] = 1;
    if (!v) return 0;
    if (!stq_is(q, v, q->pins->radii_vt) || stq_u32((const void *)v, 0x10) != 4) return -1;
    double c[4];
    for (int k = 0; k < 4; k++) {
        c[k] = stq_f64((const void *)v, 0x18 + 8 * (size_t)k);
        if (!(c[k] >= (unit ? 0 : -1e4) && c[k] <= (unit ? 1 : 1e4))) return -1;   /* NaN fails too */
    }
    if (!(c[2] - c[0] >= 1e-6) || !(c[3] - c[1] >= 1e-6)) return -1;   /* inverted or (near) zero-size: tiled */
    out[0] = (float)c[0]; out[1] = (float)c[1]; out[2] = (float)(c[2] - c[0]); out[3] = (float)(c[3] - c[1]);
    return 1;
}

/* compositingFilter (extension +0x58), a CA::Render::Filter: +0xc u8 0x11 | flags << 8 (+0xe bit 0: a shared filter, made
 * from its type alone; QuartzCore's Filter::encode then writes the type and nothing else), +0x18 type atom, +0x20 name,
 * +0x28 parameters. Ships when it has no parameters and its type is in pins->blends; *name is NULL for source-over (sent as
 * no filter, the default). Returns 0 when not shipped (the node is tiled). */
static inline int stq_compositing(const stq *q, uintptr_t f, const char **name) {
    *name = NULL;
    if (!stq_is(q, f, q->pins->filter_vt)) return 0;
    uint32_t kf = stq_u32((const void *)f, 0xc);
    if ((kf & 0xff) != 0x11 || (kf >> 8 & 0xff) != 1 || kf >> 17) return 0;   /* every one seen: 0x10111 or 0x111 */
    if (!(kf >> 16 & 1) && stq_ptr((const void *)f, 0x28)) return 0;          /* it has parameters */
    uint32_t a = stq_u32((const void *)f, 0x18);
    for (unsigned i = 0; i < q->pins->nblends; i++)
        if (q->pins->blends[i].atom == a) { if (i > 1) *name = q->pins->blends[i].name; return 1; }   /* 0, 1: source-over */
    return 0;
}

/* a cornerRadii Vector (radii_vt): +0x10 count u32 (8), +0x18 4 x (f64 rx, f64 ry), corners in CACornerRadii's order (minXMaxY,
 * maxXMaxY, maxXMinY, minXMinY: bottom-left, bottom-right, top-right, top-left here, y down). Every value in [0, 1e5) (NaN fails).
 * All eight equal: uniform, *cr (FLS1 corners mode 0). Else, when every corner is circular (rx == ry), *per = 1 and pc holds them
 * top-left, top-right, bottom-right, bottom-left (mode 1). An elliptical corner is not shipped: 0, so group 8 keeps the
 * layer's own cornerRadius (mode 0, *cr untouched) and the viewer fills the four corner squares from the frame ("cornerRadii"),
 * as it does for a Vector it cannot read. */
static inline int stq_radii(stq *q, const void *rad, float *cr, float pc[4], int *per) {
    if (!stq_plausible((uintptr_t)rad) || stq_ptr(rad, 0) != (uintptr_t)((intptr_t)q->layer_vt + q->pins->radii_vt) ||
        stq_u32(rad, 0x10) != 8) return 0;
    double v[8];
    for (int i = 0; i < 8; i++) { v[i] = stq_f64(rad, 0x18 + 8 * (size_t)i); if (!(v[i] >= 0 && v[i] < 1e5)) return 0; }
    int uniform = 1;
    for (int i = 1; i < 8; i++) uniform &= v[i] == v[0];
    if (uniform) { *cr = (float)v[0]; return 1; }
    for (int c = 0; c < 4; c++) if (v[2 * c] != v[2 * c + 1]) { q->radii_ellip++; return 0; }
    for (int i = 0; i < 4; i++) pc[i] = (float)v[2 * (3 - i)];   /* top-left is the Vector's last corner, bottom-left its first */
    *per = 1; q->radii_per++;
    return 1;
}
/* a gradient layer: its subclass object holds a CA::Render::Gradient at +0x10, so (from the object) +0x1d flags (bit 1:
 * locations, bit 2: interpolation functions, bit 3: every stop opaque), +0x20 stops (u64), +0x28 components per stop (5:
 * r g b a, straight, and a fifth that Gradient::set_colors takes from the CGColor apart from its components; 0 on every
 * stop seen), +0x30 values (f32), +0x38 locations (f32); +0x48 startPoint, +0x58 endPoint (f64 x, y, unit space of the
 * bounds), +0x68 type atom (axial 0x3a, radial 0x24b, conic 0x80), +0x6c f32 (1 on every gradient seen; anything else is
 * not shipped), +0x70 / +0x78 colour maps QuartzCore caches from the stops, unless +0xd bit 3 is set: then +0x70 is a colour
 * map the app gave (not shipped). Read from GradientLayer's decoder, is_valid and color_map; MEASURED on the AnimProbe
 * fixture's axial, radial and conic gradients. Writes FLS1 group 19; returns 0 when not read (the node is tiled). */
/* the gradient's stop arrays, checked before anything reads them (the signature and stq_gradient both come here):
 * n <= ST_MAX_STOPS, 5 components a stop, a plausible values array when there are stops, and the locations only when the
 * locations flag says they are there (*locs 0 otherwise: evenly spaced). Returns 0 when they cannot be read. */
static inline int stq_gradient_arrays(const void *g, uint64_t *n, uintptr_t *vals, uintptr_t *locs) {
    *n = stq_ptr(g, 0x20); *vals = stq_ptr(g, 0x30); *locs = stq_u8(g, 0x1d) & 2 ? stq_ptr(g, 0x38) : 0;
    if (*n > ST_MAX_STOPS || stq_u32(g, 0x28) != 5) return 0;
    if (*n && (!stq_plausible(*vals) || ((stq_u8(g, 0x1d) & 2) && !stq_plausible(*locs)))) return 0;
    return 1;
}
static inline int stq_gradient(const void *g, st_buf *b, const char **why) {
    uint64_t n; uintptr_t vals, locs; uint8_t fl = stq_u8(g, 0x1d);
    int arrays = stq_gradient_arrays(g, &n, &vals, &locs);
    uint32_t ty = stq_u32(g, 0x68);
    unsigned type = ty == 0x3a ? 0 : ty == 0x24b ? 1 : ty == 0x80 ? 2 : 9;
    /* radial: sent as a picture, not as its stops (a centred one showed two blobs in the device's frame: our own area filter,
     * mended in sw_minify.h; nobody has compared the viewer's own radial drawing with the frame since). Conic: centred
     * on startPoint, its 0 at endPoint's angle, clockwise in this y-down space (the viewer's sweep gradient) */
    *why = type == 1 ? "gradient-radial" : type == 2 ? "gradient-conic" : "gradient";
    if (type == 1 || type > 2 || !arrays || (fl & 4) || (stq_u8(g, 0xd) & 8) || stq_f32(g, 0x6c) != 1) return 0;
    double pt[4];
    for (int k = 0; k < 4; k++) { pt[k] = stq_f64(g, 0x48 + 8 * (size_t)k); if (!(pt[k] >= -1e4 && pt[k] <= 1e4)) return 0; }
    st_u8(b, type); st_u8(b, (uint8_t)n);
    float prev = 0;
    for (uint64_t i = 0; i < n; i++) {
        const void *c = (const void *)(vals + 20 * (size_t)i);
        float loc = locs ? stq_f32((const void *)locs, 4 * (size_t)i) : n > 1 ? (float)i / (float)(n - 1) : 0;
        if (!(loc >= prev && loc <= 1)) return 0;   /* in [0, 1] and non-decreasing (NaN fails) */
        prev = loc;
        /* straight (MEASURED: a stop of blue at alpha 0.5 reads 0 0 1 0.5), unlike the layer's premultiplied colours */
        st_color(b, 0, stq_unit(stq_f32(c, 0)), stq_unit(stq_f32(c, 4)), stq_unit(stq_f32(c, 8)), stq_unit(stq_f32(c, 12))); st_f32(b, loc);
    }
    for (int k = 0; k < 4; k++) st_f32(b, (float)pt[k]);
    return 1;
}

/* random bytes for the group-id key: arc4random_buf on Darwin (the iOS SDK has no getentropy header; it cannot fail),
 * getentropy elsewhere (the host tests) and on its failure the clock (still different per stream, only guessable) */
static inline void stq_random(uint8_t *p, size_t n) {
#ifdef __APPLE__
    arc4random_buf(p, n);
#else
    if (!getentropy(p, n)) return;
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts); uint64_t x = (uint64_t)ts.tv_nsec ^ (uint64_t)ts.tv_sec << 32;
    for (size_t i = 0; i < n; i++) { x ^= x << 13; x ^= x >> 7; x ^= x << 17; p[i] = (uint8_t)x; }
#endif
}
/* 1 when group g's bytes in b differ from what the current node last sent: st_node_end sends them, so a budget is charged
 * only then (an unchanged group described again costs nothing: SEC-3271 F1) */
static inline int stq_unsent(const st_tap *t, unsigned g, const st_buf *b) {
    return !t->cur || (st_fnv(ST_FNV0 ^ g, b->p, b->n) | 1) != t->nodes[t->cur - 1].group[g];
}
/* 1 when the current node never sent group g: a node that waits for a spent budget is tiled without being built (F2) */
static inline int stq_never_sent(const st_tap *t, unsigned g) { return !t->cur || !t->nodes[t->cur - 1].group[g]; }
/* one filter (a CA::Render::Filter): +0xc u8 0x11 | flags << 8: +0xd bit 0 enabled (Filter::show), +0xe bit 0 shared (its
 * type alone), bit 2 identity (Filter::Filter sets it when evaluate_identity holds: no effect), bit 3 it names a source
 * sublayer (inputSourceSublayerName); +0x18 type atom, +0x28 parameters: a KeyValueArray (Array vtable: count +0x10, items
 * +0x18) of KeyValue objects (key atom +0x10, value +0x18). Writes FLS1 5.3's `filter` to b and returns 1; 0 when it has
 * no effect (disabled, identity: nothing written); -1 when it is not shipped. */
static inline int stq_filter(const stq *q, uintptr_t f, st_buf *b) {
    if (!stq_is(q, f, q->pins->filter_vt)) return -1;
    uint32_t kf = stq_u32((const void *)f, 0xc);
    unsigned d = kf >> 8 & 0xff, e = kf >> 16 & 0xff;
    if ((kf & 0xff) != 0x11 || d > 1 || (e & ~13u) || kf >> 24) return -1;   /* bits never seen */
    if (!d || (e & 4)) return 0;                                            /* disabled or an identity: no effect */
    uint32_t a = stq_u32((const void *)f, 0x18);
    const stq_fdef *fd = NULL;
    for (unsigned i = 0; i < q->pins->nfdefs && !fd; i++) if (q->pins->fdefs[i].type == a) fd = &q->pins->fdefs[i];
    if (!fd || ((e & 8) && !fd->srcname)) return -1;   /* a source sublayer: only on a type whose row allows it (glass) */
    uintptr_t kv = e & 1 ? 0 : stq_ptr((const void *)f, 0x28);
    uint32_t np = 0;
    if (fd->np > STQ_FPARAMS) return -1;
    if (kv) { if (!stq_is(q, kv, q->pins->array_vt) || (np = stq_u32((const void *)kv, 0x10)) > fd->np) return -1; }
    uint64_t seen = 0;   /* a key once (a dictionary never repeats one; decoders differ on what a repeat means: SEC-3271 F5) */
    st_str(b, fd->name, strlen(fd->name));
    size_t at = b->n; unsigned shipped = 0;   /* the count is the parameters that travel: written once they are known */
    st_u8(b, 0);
    for (uint32_t i = 0; i < np; i++) {
        uintptr_t it = stq_ptr((const void *)kv, 0x18 + 8 * (size_t)i);
        if (!stq_is(q, it, q->pins->keyvalue_vt)) return -1;
        uint32_t key = stq_u32((const void *)it, 0x10); uintptr_t v = stq_ptr((const void *)it, 0x18);
        const stq_fparam *fp = NULL;
        unsigned pk = 0;
        for (unsigned k = 0; k < fd->np && !fp; k++) if (fd->p[k].key && fd->p[k].key == key) { fp = &fd->p[k]; pk = k; }
        if (!fp || (seen >> pk & 1)) return -1;
        seen |= (uint64_t)1 << pk;
        if (!fp->n) {   /* a String (String::new_string: +0xc u8 0x36, +0x18 length), at most 256 bytes; never read further, never shipped */
            if (!stq_is(q, v, q->pins->string_vt) || stq_u8((const void *)v, 0xc) != 0x36 || stq_u32((const void *)v, 0x18) > 256) return -1;
            continue;
        }
        if (!stq_is(q, v, q->pins->radii_vt) || stq_u32((const void *)v, 0x10) != fp->n) return -1;
        for (unsigned k = 0; k < fp->n; k++) {
            double x = stq_f64((const void *)v, 0x18 + 8 * (size_t)k);
            if (!(x >= -1e4 && x <= 1e4) || (key == 0x190 && !(x >= 0 && x <= 500))) return -1;   /* NaN fails; a blur radius 0..500 */
        }
        if (!fp->ship) continue;
        if (++shipped > STQ_FSHIP) return -1;
        st_str(b, fp->name, strlen(fp->name));
        if (fp->n == 1) st_u8(b, 0); else { st_u8(b, 1); st_u8(b, fp->n); }
        for (unsigned k = 0; k < fp->n; k++) st_f32(b, (float)stq_f64((const void *)v, 0x18 + 8 * (size_t)k));
    }
    if (!b->bad) b->p[at] = (uint8_t)shipped;
    return 1;
}
/* a filter list (an Array of Filters, extension +0x60 filters or +0x68 backgroundFilters) -> FLS1 5.3 `filters` in b.
 * Returns 0 when one of them is not shipped (the node is tiled; b holds an empty list). */
static inline int stq_filters(const stq *q, uintptr_t arr, st_buf *b) {
    b->n = 0;
    if (!stq_is(q, arr, q->pins->array_vt)) { st_u8(b, 0); return 0; }
    uint32_t n = stq_u32((const void *)arr, 0x10);
    st_buf body = {0}; unsigned m = 0; int ok = n <= 8;
    for (uint32_t i = 0; i < n && ok; i++) {
        int r = stq_filter(q, stq_ptr((const void *)arr, 0x18 + 8 * (size_t)i), &body);
        if (r < 0 || body.bad) ok = 0; else m += (unsigned)r;
    }
    if (ok) { st_u8(b, (uint8_t)m); st_raw(b, body.p, body.n); } else st_u8(b, 0);
    free(body.p);
    return ok;
}

/* a parameter's numbers, any count, as FLS1 5.3 writes them; 0: one is out of every range */
static inline int stq_filter_numbers(st_buf *b, uint32_t c, const double *x) {
    if (c == 1) st_u8(b, 0); else { st_u8(b, 1); st_u8(b, (uint8_t)c); }
    for (uint32_t j = 0; j < c; j++) { if (!(x[j] >= -1e6 && x[j] <= 1e6)) return 0; st_f32(b, x[j]); }
    return 1;
}
/* The first filter of the list with that name takes a modifier's number (READ: set_list_property, find_named_object by the name at +0x20,
 * set_object_property: `enabled` is over 0.5 or not; every other key is set in the inputs, or added to what is there, when the filter has any) */
static inline int stq_filter_named(const stq *q, uintptr_t arr, uint32_t n, uint32_t name) {
    if (name & 0x40000000u) return (name & 0xbfffffffu) < n ? (int)(name & 0xbfffffffu) : -1;   /* a place in the list */
    char nm[64]; const size_t l = stq_atom_name(q, name, nm, sizeof nm);
    for (uint32_t i = 0; l && i < n; i++) {
        uintptr_t f = stq_ptr((const void *)arr, 0x18 + 8 * (size_t)i), s = stq_is(q, f, q->pins->filter_vt) ? stq_ptr((const void *)f, 0x20) : 0;
        if (stq_is(q, s, q->pins->string_vt) && stq_u8((const void *)s, 0xc) == 0x36 && stq_u32((const void *)s, 0x18) == l && !memcmp((const char *)s + 0x1c, nm, l)) return (int)i;
    }
    return -1;
}
/* form 2: a list that stq_filters does not ship, in full: every filter that has an effect with its type and every parameter by
 * Core Animation's own names, numbers as they are, a name of a source sublayer as an empty string (app text stays here). The
 * viewer that knows how to draw one of them can; to every other it is the plain word. nin: with the inputs that modifiers move
 * (q->fin) as they are now; such a filter is said also when the app's own numbers leave it without an effect. Returns 0 when one
 * cannot be read */
static inline int stq_filters_full(const stq *q, uintptr_t arr, unsigned nin, st_buf *b) {
    b->n = 0; st_u8(b, 0);
    if (!stq_is(q, arr, q->pins->array_vt)) return 0;
    uint32_t n = stq_u32((const void *)arr, 0x10); unsigned m = 0; char nm[64];
    if (n > 8) return 0;
    int of[STQ_MOD_EACH];
    for (unsigned j = 0; j < nin; j++) of[j] = stq_filter_named(q, arr, n, q->fin[j].name);
    for (uint32_t i = 0; i < n; i++) {
        uintptr_t f = stq_ptr((const void *)arr, 0x18 + 8 * (size_t)i);
        if (!stq_is(q, f, q->pins->filter_vt)) return 0;
        uint32_t kf = stq_u32((const void *)f, 0xc); unsigned e = kf >> 16 & 0xff, on = kf >> 8 & 0xff;
        if ((kf & 0xff) != 0x11 || on > 1 || (e & ~13u) || kf >> 24) return 0;
        uintptr_t kv = e & 1 ? 0 : stq_ptr((const void *)f, 0x28); uint32_t np = 0;
        if (kv && (!stq_is(q, kv, q->pins->array_vt) || (np = stq_u32((const void *)kv, 0x10)) > STQ_FPARAMS)) return 0;
        int moved = 0;
        for (unsigned j = 0; j < nin; j++) if (of[j] == (int)i) {
            if (q->fin[j].key == 0xea && q->fin[j].n == 1) on = q->fin[j].v[0] > 0.5; else if (kv) moved = 1; }
        if (!on || (e & 4 && !moved)) continue;   /* no effect, as in stq_filter */
        size_t l = stq_atom_name(q, stq_u32((const void *)f, 0x18), nm, sizeof nm); if (!l) return 0;
        m++; st_str(b, nm, l); const size_t at = b->n; unsigned said = 0; uint64_t used = 0;
        st_u8(b, 0);
        for (uint32_t k = 0; k < np; k++) {
            uintptr_t it = stq_ptr((const void *)kv, 0x18 + 8 * (size_t)k); if (!stq_is(q, it, q->pins->keyvalue_vt)) return 0;
            uintptr_t v = stq_ptr((const void *)it, 0x18); const uint32_t key = stq_u32((const void *)it, 0x10);
            if (!(l = stq_atom_name(q, key, nm, sizeof nm))) return 0;
            st_str(b, nm, l); said++;
            double x[20]; uint32_t c = 0;
            if (stq_is(q, v, q->pins->radii_vt)) { c = stq_u32((const void *)v, 0x10); if (!c || c > 20) return 0; for (uint32_t j = 0; j < c; j++) x[j] = stq_f64((const void *)v, 0x18 + 8 * (size_t)j); }
            for (unsigned j = 0; j < nin; j++) if (of[j] == (int)i && q->fin[j].key == key) {
                used |= 1ull << j; for (unsigned y = 0; y < q->fin[j].n; y++) x[y] = q->fin[j].v[y] + (q->fin[j].add && y < c ? x[y] : 0);
                c = q->fin[j].n; }
            if (c) { if (!stq_filter_numbers(b, c, x)) return 0; }
            else if (stq_is(q, v, q->pins->string_vt)) { st_u8(b, 4); st_str(b, "", 0); }
            else return 0;
        }
        for (unsigned j = 0; j < nin && kv; j++) if (of[j] == (int)i && !(used >> j & 1) && !(q->fin[j].key == 0xea && q->fin[j].n == 1)) {   /* an input the app did not set: the last word counts */
            unsigned last = j; for (unsigned y = j + 1; y < nin; y++) if (of[y] == (int)i && q->fin[y].key == q->fin[j].key) { last = y; used |= 1ull << y; }
            if (!(l = stq_atom_name(q, q->fin[j].key, nm, sizeof nm)) || said == STQ_FPARAMS) return 0;
            st_str(b, nm, l); said++; if (!stq_filter_numbers(b, q->fin[last].n, q->fin[last].v)) return 0;
        }
        if (!b->bad) b->p[at] = (uint8_t)said;
    }
    if (b->bad) return 0;
    b->p[0] = (uint8_t)m; return 1;
}

/* what a portal puts over its source's own properties (READ 23F77: PortalLayer +0x30, an array of key path and value objects, count +0x10; the
 * path at an object's +0x10, the value at +0x18, a Vector; Updater::prepare_portal sets each on the copy it draws, after its place, its
 * transform and its opacity). MEASURED: UIKit's zoom into a photo makes a cell's photo as large as the page's with it. */
static inline uint32_t stq_overrides(const void *portal) {
    uintptr_t a = stq_ptr(portal, 0x30);
    return stq_plausible(a) ? stq_u32((const void *)a, 0x10) : 0;
}
/* form 2: one entry `portalOverrides` in the list of group 31, its parameters the key paths, a dot as `_`, with their numbers. 0: one is no number */
static inline int stq_overrides_full(const stq *q, const void *portal, st_buf *b) {
    uint32_t n = stq_overrides(portal); uintptr_t a = stq_ptr(portal, 0x30);
    b->n = 0; st_u8(b, 1); st_str(b, "portalOverrides", 15); st_u8(b, (uint8_t)n);
    if (n > STQ_FPARAMS) return 0;
    for (uint32_t i = 0; i < n; i++) {
        uintptr_t o = stq_ptr((const void *)a, 0x18 + 8 * (size_t)i); char kp[96]; const char *own = NULL; double x[20];
        if (!stq_plausible(o)) return 0;
        uintptr_t v = stq_ptr((const void *)o, 0x18);
        size_t l = stq_keypath_own(q, stq_ptr((const void *)o, 0x10), kp, sizeof kp, &own);
        if (!l || l > 63 || !stq_is(q, v, q->pins->radii_vt)) return 0;
        for (size_t j = 0; j < l; j++) if (kp[j] == '.') kp[j] = '_'; else if (!isalnum((unsigned char)kp[j]) && kp[j] != '_') return 0;   /* the plain names the host reads */
        uint32_t c = stq_u32((const void *)v, 0x10);
        if (!c || c > 20) return 0;
        for (uint32_t j = 0; j < c; j++) x[j] = stq_f64((const void *)v, 0x18 + 8 * (size_t)j);
        st_str(b, kp, l);
        if (!stq_filter_numbers(b, c, x)) return 0;
    }
    return !b->bad;
}

/* a backdrop layer (subclass; BackdropLayer::BackdropLayer(Decoder*) and ::show): +0xc u8 3 | flags << 8 (bit 8 enabled,
 * 9 allowsInPlaceFiltering, 10 tracksLuma, 12 captureOnly, 13 reducesCaptureBitDepth, 14 inverseMeshed, 16 ignoresScreenClip,
 * 17 preallocatesScreenArea, 18 allowsFilteredLuma, 20 disableFilterCache), +0x18 groupName (a String or NULL), +0x20 scale
 * f32, +0x24 marginWidth f32, +0x28 zoom f32, +0x60 backdropRect (4 f64); the object ends at +0x90. Ships (FLS1 group 26)
 * when enabled, with only the flags seen on real apps (enabled, captureOnly, and luma tracking, which does not change what
 * is drawn: bits 10, 18, 19), scale in (0, 4], margin within 0..1024 pt (not shipped), and zoom and rect at zero. MEASURED on Ice Cubes' 12 backdrops (lab 11).
 * *place: it allows filtering in place (bit 9, seen once a page is pushed in Ice Cubes: 402 x 812 pt), or it is switched off
 * (bit 8 clear: it takes nothing of what lies below, and the layer is its own colour and sublayers. MEASURED 12-24, the wash
 * under Settings' search field), which only form 2 says: group 26's flag 2 is off.
 * A group name goes out as "g" and 16 hex digits of its FNV-1a hash keyed with a random salt drawn for each stream epoch:
 * backdrops in one group share one capture, and the viewer needs only to tell groups apart within its stream, not the app's
 * text (unkeyed, a short name could be found by trying names: SEC-3271 F7). A String (String::new_string): +0xc u8 0x36, +0x18 u32
 * length, +0x1c the bytes; names past 256 bytes are not shipped. */
static inline int stq_backdrop(const stq *q, const void *bd, st_buf *b, int *place) {
    uint32_t fl = stq_u32(bd, 0xc);
    float sc = stq_f32(bd, 0x20);
    *place = (fl & 0x200) != 0 || !(fl & 0x100);
    if (q->form == 2 && (fl & 0xff) == 3 && !(fl & 0x100)) {   /* nothing else of it matters */
        st_str(b, "", 0); st_f32(b, 1); st_u8(b, 2);
        return 1;
    }
    if ((fl & 0xff) != 3 || !(fl & 0x100) || (fl & ~(q->form == 2 ? 0xc17ffu : 0xc15ffu))) return 0;
    float mw = stq_f32(bd, 0x24);   /* marginWidth: glass backdrops capture 8.8 to 11.6 pt past their bounds (MEASURED lab 7), the lens
                                     * under a tab bar's finger and a menu 70 to 100 (MEASURED 12-24); the viewer does not use
                                     * it, so it is checked and not shipped */
    if (!(sc >= 1.0f / 256 && sc <= 4) || !(mw >= 0 && mw <= 1024) || stq_f32(bd, 0x28) != 0) return 0;   /* no tiny or denormal scale */
    for (int k = 0; k < 4; k++) if (stq_f64(bd, 0x60 + 8 * (size_t)k) != 0) return 0;
    char g[18] = "g"; size_t gl = 0;
    uintptr_t gn = stq_ptr(bd, 0x18);
    if (gn) {
        if (!stq_is(q, gn, q->pins->string_vt) || stq_u8((const void *)gn, 0xc) != 0x36) return 0;
        uint32_t n = stq_u32((const void *)gn, 0x18);
        if (n > 256) return 0;
        uint64_t h = st_fnv(st_fnv(ST_FNV0, q->salt, sizeof q->salt), (const char *)gn + 0x1c, n);   /* keyed per stream */
        for (int k = 0; k < 16; k++) g[1 + k] = "0123456789abcdef"[h >> (60 - 4 * k) & 0xf];
        gl = 17;
    }
    st_str(b, g, gl);
    st_f32(b, sc); st_u8(b, fl & 0x1000 ? 1 : 0);
    return 1;
}

static inline void stq_unsup(st_buf *u, unsigned *n, const char *why) {
    if (*n >= 16) return;
    (*n)++; st_str(u, why, strlen(why));
}

/* A filter list with a glass or a soft edge in it: what this phone draws with its own code, and says by itself (scene_glass.h). */
static inline int stq_own_drawn(const stq *q, uintptr_t fa) {
    if (!stq_is(q, fa, q->pins->array_vt)) return 0;
    uint32_t n = stq_u32((const void *)fa, 0x10);
    for (uint32_t i = 0; i < n && i < 16; i++) {
        uintptr_t f = stq_ptr((const void *)fa, 0x18 + 8 * (size_t)i);
        if (!stq_is(q, f, q->pins->filter_vt)) continue;
        uint32_t a = stq_u32((const void *)f, 0x18);
        if (a == q->pins->glass_atom || a == q->pins->soft_atom) return 1;
    }
    return 0;
}

/* ---- a layer's place, as its own words and its presentation modifiers make it ---- */
typedef struct {
    double b[4], p[2], op, m[16], z; int has_m;   /* bounds, position, opacity, transform, zPosition */
    double bg[4], so, sr, sd[2]; float sc[4];   /* background (premultiplied); the shadow: opacity, radius, offset, colour */
    float cr, pc[4]; int per, radii_ok; unsigned smooth;   /* corners as group 8 has them (stq_radii) */
    unsigned set;    /* the groups a modifier speaks of, a bit each */
    int odd;         /* bit 0: a modifier that is on and that this reader does not follow; bit 1: one of a filter's inputs or of a capture's scale; bit 2 (form 2): inputs of
                      * filters, which the whole list says (stq_filters_full) */
    unsigned nin;    /* how many of those (stq.fin) */
} stq_place;
static inline void stq_place_read(stq *q, const void *l, uintptr_t ext, stq_place *g) {
    static const double ident[16] = {1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1};
    memset(g, 0, sizeof *g);
    for (int i = 0; i < 4; i++) g->b[i] = stq_f64(l, 0x48 + 8 * (size_t)i);
    g->p[0] = stq_f64(l, 0x38); g->p[1] = stq_f64(l, 0x40);
    g->op = stq_u8(l, 0x24) / 255.0; g->smooth = stq_u8(l, 0x2c) & 1; g->radii_ok = 1;
    memcpy(g->m, ident, sizeof ident);
    for (int i = 0; i < 4; i++) g->bg[i] = stq_f32(l, 0x10 + 4 * (size_t)i);
    g->so = stq_u8(l, 0x25) / 255.0; g->sr = 3; g->sd[1] = -3; g->sc[3] = 1;   /* no extension: CALayer's defaults */
    if (!ext) return;
    g->z = stq_f64((const void *)ext, 0xc0); g->sr = stq_f32((const void *)ext, 0xe4); g->sd[0] = stq_f32((const void *)ext, 0xdc); g->sd[1] = stq_f32((const void *)ext, 0xe0);
    for (int i = 0; i < 4; i++) g->sc[i] = stq_f32((const void *)ext, 0xc8 + 4 * (size_t)i);
    uintptr_t tr = stq_ptr((const void *)ext, 0x10), rad = stq_ptr((const void *)ext, 0x48);
    if (stq_plausible(tr)) { g->has_m = 1; for (int i = 0; i < 16; i++) g->m[i] = stq_f64((const void *)tr, 0x18 + 8 * (size_t)i); }
    g->cr = stq_f32((const void *)ext, 0xe8);
    if (rad) g->radii_ok = stq_radii(q, (const void *)rad, &g->cr, g->pc, &g->per);
}
/* The array of a layer's modifiers and how many it holds; 0: none. */
static inline uint32_t stq_mods_of(uintptr_t ext, uintptr_t *arr) {
    *arr = ext ? stq_ptr((const void *)ext, 0x88) : 0;
    if (!stq_plausible(*arr)) return 0;
    return stq_u32((const void *)*arr, 0x10);
}
/* One modifier's numbers: how many (0: not readable), *on whether it counts. drawn: the copy the last render took, else (or when no render has
 * taken one yet) what the app wrote last, which the next render takes. The app writes these bytes while we read: every size and place is taken
 * once and checked before it is used, and the app's half is read again when it turned meanwhile. */
static inline unsigned stq_mod_read(const stq *q, uintptr_t o, int drawn, int *on, double v[STQ_MOD_MAX]) {
    uintptr_t sh = stq_ptr((const void *)o, 0x10);
    if (!stq_is(q, sh, q->pins->shmem_vt)) return 0;
    uint64_t size = stq_ptr((const void *)sh, 0x10), at = stq_ptr((const void *)o, 0x18);
    uintptr_t d = stq_ptr((const void *)sh, 0x18);
    if (!stq_plausible(d) || size < 0x28 || size > 1u << 24 || size & 7 || at >= (size - 0x28) / 8) return 0;
    uint32_t n = stq_u32((const void *)d, size - 8 * at - 8), off = stq_u32((const void *)d, size - 8 * at - 4);
    size_t each = 8 + 16 * (size_t)n;
    if (!n || n > STQ_MOD_MAX || off & 7 || off + 3 * each > size - 0x28) return 0;
    if (drawn && !stq_u32((const void *)d, 0x8)) drawn = 0;
    for (int go = 0; go < 4; go++) {
        uint32_t w = __atomic_load_n((const uint32_t *)d, __ATOMIC_ACQUIRE);
        size_t half = drawn || stq_u32((const void *)d, 0xc) >> 16 ? 2 : w & 1, from = 0x28 + off + half * each;
        uint16_t e; memcpy(&e, (const char *)d + from, 2);
        memcpy(v, (const char *)d + from + 8, 8 * (size_t)n);
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        if (half != 2 && (__atomic_load_n((const uint32_t *)d, __ATOMIC_RELAXED) & 1) != (w & 1)) continue;
        *on = e != 0;
        for (uint32_t i = 0; i < n; i++) if (!stq_fin(v[i])) return 0;
        return n;
    }
    return 0;
}
/* A value put in the place of, or added to, the layer's own. */
static inline void stq_mod_put(double *to, const double *v, unsigned n, int add) { for (unsigned i = 0; i < n; i++) to[i] = add ? to[i] + v[i] : v[i]; }
/* a whole transform that adds is not a sum: it comes after the one that is there (Layer::set_transform_matrix, CATransform3DConcat(m, v)) */
static inline void stq_mod_concat(double m[16], const double v[16]) {
    double r[16];
    for (int i = 0; i < 4; i++) for (int j = 0; j < 4; j++) { double s = 0; for (int k = 0; k < 4; k++) s += m[4 * i + k] * v[4 * k + j]; r[4 * i + j] = s; }
    memcpy(m, r, sizeof r);
}
/* A turn, a size or a shift put into the transform: as Core Animation's own, a matrix taken apart, but only for one that has no turn, skew or depth
 * yet (what UIKit's have). 0: another. */
static inline int stq_mod_turn(stq_place *g, const char *kp, unsigned n, const double *v, int add) {
    double *m = g->m; static const int d[3] = {0, 5, 10};
    for (int i = 0; i < 16; i++) if (i % 5 && i < 12 && m[i] != 0) return 0;
    if (m[15] != 1 || !(m[0] > 0 && m[5] > 0 && m[10] > 0)) return 0;
    if (!strcmp(kp, "scale") && n == 1) for (int i = 0; i < 3; i++) stq_mod_put(m + d[i], v, 1, add);
    else if (!strcmp(kp, "scale.xy") && n == 2) for (int i = 0; i < 2; i++) stq_mod_put(m + d[i], v + i, 1, add);
    else if (!strncmp(kp, "scale.", 6) && kp[6] >= 'x' && kp[6] <= 'z' && !kp[7] && n == 1) stq_mod_put(m + d[kp[6] - 'x'], v, 1, add);
    else if (!strncmp(kp, "translation.", 12) && kp[12] >= 'x' && kp[12] <= 'z' && !kp[13] && n == 1) stq_mod_put(m + 12 + kp[12] - 'x', v, 1, add);
    else if (!strcmp(kp, "translation") && (n == 2 || n == 3)) stq_mod_put(m + 12, v, n, add);
    else if ((!strcmp(kp, "rotation") || !strcmp(kp, "rotation.z")) && n == 1) {
        double c = cos(v[0]), s = sin(v[0]), x = m[0], y = m[5]; m[0] = c * x; m[1] = s * x; m[4] = -s * y; m[5] = c * y; }
    else return 0;
    return 1;
}
/* What one modifier does to the place g: 1 when this reader follows its key path. on 0: only which group it speaks of, so that a modifier that is
 * switched off is said as the layer's own value again. */
static inline int stq_mod_apply(stq_place *g, const char *kp, unsigned n, const double *v, int add, int on) {
    static const struct { const char *kp; unsigned n, group; size_t at; } f[] = {
        {"position", 2, ST_G_POSITION, offsetof(stq_place, p)}, {"position.x", 1, ST_G_POSITION, offsetof(stq_place, p)},
        {"position.y", 1, ST_G_POSITION, offsetof(stq_place, p) + 8}, {"bounds", 4, ST_G_BOUNDS, offsetof(stq_place, b)},
        {"bounds.origin", 2, ST_G_BOUNDS, offsetof(stq_place, b)}, {"bounds.origin.x", 1, ST_G_BOUNDS, offsetof(stq_place, b)},
        {"bounds.origin.y", 1, ST_G_BOUNDS, offsetof(stq_place, b) + 8}, {"bounds.size", 2, ST_G_BOUNDS, offsetof(stq_place, b) + 16},
        {"bounds.size.width", 1, ST_G_BOUNDS, offsetof(stq_place, b) + 16}, {"bounds.size.height", 1, ST_G_BOUNDS, offsetof(stq_place, b) + 24},
        {"opacity", 1, ST_G_OPACITY, offsetof(stq_place, op)}, {"transform", 16, ST_G_TRANSFORM, offsetof(stq_place, m)},
        {"zPosition", 1, ST_G_Z, offsetof(stq_place, z)}, {"backgroundColor", 5, ST_G_BACKGROUND, offsetof(stq_place, bg)},   /* its fifth number is not a colour's */
        {"shadowOpacity", 1, ST_G_SHADOW, offsetof(stq_place, so)}, {"shadowRadius", 1, ST_G_SHADOW, offsetof(stq_place, sr)},
        {"shadowOffset", 2, ST_G_SHADOW, offsetof(stq_place, sd)}, {"shadowOffset.width", 1, ST_G_SHADOW, offsetof(stq_place, sd)},
        {"shadowOffset.height", 1, ST_G_SHADOW, offsetof(stq_place, sd) + 8}};
    for (unsigned i = 0; i < STQ_N(f); i++) {
        if (strcmp(kp, f[i].kp)) continue;
        if (n != f[i].n) return 0;
        g->set |= 1u << f[i].group;
        if (f[i].group == ST_G_TRANSFORM) g->has_m = 1;
        if (on && add && f[i].group == ST_G_TRANSFORM) stq_mod_concat(g->m, v);
        else if (on) stq_mod_put((double *)(void *)((char *)g + f[i].at), v, f[i].group == ST_G_BACKGROUND ? 4 : n, add);
        if (g->op < 0) g->op = 0;
        if (g->op > 1) g->op = 1;
        if (g->so < 0) g->so = 0;
        if (g->so > 1) g->so = 1;
        return 1;
    }
    if (!strncmp(kp, "transform.", 10)) {
        if (on && !stq_mod_turn(g, kp + 10, n, v, add)) return 0;
        g->set |= 1u << ST_G_TRANSFORM; g->has_m = 1; return 1; }
    if (!strcmp(kp, "cornerRadius") && n == 1) {   /* a corner of its own is the Vector's word, not this one's */
        g->set |= 1u << ST_G_CORNERS;
        if (on && !g->per) { double c = g->cr; stq_mod_put(&c, v, 1, add); if (!(c >= 0 && c < 1e5)) return 0; g->cr = (float)c; }
        return !on || !g->per;
    }
    if (!strcmp(kp, "cornerRadii") && n == 8 && !add) {   /* in stq_radii's order */
        g->set |= 1u << ST_G_CORNERS;
        if (!on) return 1;
        for (int c = 0; c < 8; c++) if (!(v[c] >= 0 && v[c] < 1e5) || v[c] != v[c & ~1]) return 0;
        for (int i = 0; i < 4; i++) g->pc[i] = (float)v[2 * (3 - i)];
        g->per = !(g->pc[0] == g->pc[1] && g->pc[0] == g->pc[2] && g->pc[0] == g->pc[3]); g->radii_ok = 1;
        if (!g->per) g->cr = g->pc[0];
        return 1;
    }
    return 0;
}
/* the first atom of the key path at p + off; 0: none */
static inline uint32_t stq_first_atom(const void *p, size_t off) {
    uintptr_t kp = stq_ptr(p, off);
    return kp & 1 ? (uint32_t)kp >> 1 : stq_plausible(kp) && stq_u32((const void *)kp, 0) ? stq_u32((const void *)kp, 4) : 0;
}
/* a key path this reader met, once for the log (its atoms, and how many numbers) */
static inline void stq_mod_name(stq *q, uintptr_t kp, unsigned n) {
    uint32_t a[5] = {n};
    if (kp & 1) { a[1] = (uint32_t)kp >> 1; a[2] = (uint32_t)(kp >> 32); }
    else if (stq_plausible(kp)) { uint32_t c = stq_u32((const void *)kp, 0); for (uint32_t i = 0; i < c && i < 4; i++) a[1 + i] = stq_u32((const void *)kp, 4 + 4 * (size_t)i); }
    for (unsigned i = 0; i < q->nmod_names; i++) if (!memcmp(q->mod_names[i], a, sizeof a)) return;
    if (q->nmod_names == STQ_MOD_NAMES) return;
    memcpy(q->mod_names[q->nmod_names++], a, sizeof a);
    char text[96] = "";
    stq_keypath(q, kp, text, sizeof text);
    fprintf(stderr, "frostline-scene-tap modifier: %s n=%u atoms=%x.%x.%x.%x\n", text[0] ? text : "?", n, a[1], a[2], a[3], a[4]);
}
/* every modifier of a layer over its place; drawn as in stq_mod_read */
static inline void stq_mods_over(stq *q, uintptr_t ext, int drawn, stq_place *g) {
    uintptr_t arr; uint32_t n = stq_mods_of(ext, &arr);
    if (!n) return;
    if (n > STQ_MOD_EACH) { g->odd = 1; n = STQ_MOD_EACH; }
    for (uint32_t i = 0; i < n; i++) {
        uintptr_t o = stq_ptr((const void *)arr, 0x18 + 8 * (size_t)i);
        double v[STQ_MOD_MAX]; int on = 0; unsigned c = 0; char kp[96] = "";
        if (!q->pins->modifier_vt || !stq_is(q, o, q->pins->modifier_vt) || !(c = stq_mod_read(q, o, drawn, &on, v))) { g->odd = 1; continue; }
        stq_mod_name(q, stq_ptr((const void *)o, 0x20), c);
        size_t k = stq_keypath(q, stq_ptr((const void *)o, 0x20), kp, sizeof kp);
        if ((k && stq_mod_apply(g, kp, c, v, stq_u8((const void *)o, 0xd) & 1, on)) || !on) continue;
        const uint32_t first = stq_first_atom((const void *)o, 0x20);   /* `filters.NAME.INPUT`, `effect.INPUT`, a capture's `scale`: how a layer looks, not where it is */
        if (first && first == q->pins->margin_atom) continue;
        const uintptr_t kpo = stq_ptr((const void *)o, 0x20);
        if (q->form == 2 && first && first == q->pins->filters_atom && !(kpo & 1) && stq_u32((const void *)kpo, 0) == 3 && g->nin < STQ_MOD_EACH) {   /* filters.NAME.INPUT */
            q->fin[g->nin].name = stq_u32((const void *)kpo, 8); q->fin[g->nin].key = stq_u32((const void *)kpo, 12); q->fin[g->nin].n = c;
            q->fin[g->nin].add = stq_u8((const void *)o, 0xd) & 1; memcpy(q->fin[g->nin++].v, v, 8 * (size_t)c); g->odd |= 4; continue; }
        g->odd |= (first && (first == q->pins->filters_atom || first == q->pins->effect_atom)) || !strcmp(kp, "scale") ? 2 : 1;
    }
}
/* a glass or a soft edge says itself as it was drawn: its inputs are the word, as in form 1 */
static inline void stq_inputs_own(stq_place *g, int own) { if (own && g->nin) { g->nin = 0; g->odd = (g->odd & ~4) | 2; } }
/* cornerRadius as Core Animation takes it (READ: Updater::corner_clipped_layer_bounds): kCALayerCornerRadiusAutomaticPill, a NaN of
 * its own, is half the shorter side, any other NaN none. A switch's knob has it (MEASURED 12-25) */
static inline float stq_corner(float r, double w, double h) {
    uint32_t u; memcpy(&u, &r, 4);
    return r == r ? r : u == 0x7fe00000u ? (float)((w < h ? w : h) / 2) : 0;
}
/* the groups of `which` (a bit each) as the place has them */
static inline int stq_place_shadow(const stq_place *g) {   /* numbers a shadow can have (NaN fails) */
    return g->sr >= 0 && g->sr <= 1e4 && g->sd[0] >= -1e4 && g->sd[0] <= 1e4 && g->sd[1] >= -1e4 && g->sd[1] <= 1e4;
}
static inline void stq_place_say(st_tap *t, const stq_place *g, unsigned which, const uint8_t *path) {
    st_buf *b;
    if (which >> ST_G_BOUNDS & 1) { b = st_group(t, ST_G_BOUNDS); st_rect(b, g->b[0], g->b[1], g->b[2], g->b[3]); }
    if (which >> ST_G_POSITION & 1) { b = st_group(t, ST_G_POSITION); st_f32(b, g->p[0]); st_f32(b, g->p[1]); }
    if (which >> ST_G_OPACITY & 1) { b = st_group(t, ST_G_OPACITY); st_f32(b, g->op); }
    if (which >> ST_G_TRANSFORM & 1 && g->has_m) { b = st_group(t, ST_G_TRANSFORM); st_mat(b, g->m); }
    if (which >> ST_G_Z & 1) { b = st_group(t, ST_G_Z); st_f32(b, g->z); }
    if (which >> ST_G_BACKGROUND & 1) { b = st_group(t, ST_G_BACKGROUND); stq_color(b, (float)g->bg[0], (float)g->bg[1], (float)g->bg[2], (float)g->bg[3]); }
    if (which >> ST_G_SHADOW & 1 && path) {
        b = st_group(t, ST_G_SHADOW); stq_color(b, g->sc[0], g->sc[1], g->sc[2], g->sc[3]);
        st_f32(b, g->so); st_f32(b, g->sr); st_f32(b, g->sd[0]); st_f32(b, g->sd[1]); st_raw(b, path, 16); }
    if (which >> ST_G_CORNERS & 1) {
        b = st_group(t, ST_G_CORNERS);
        if (g->per) { st_u8(b, 1); for (int i = 0; i < 4; i++) { st_f32(b, g->pc[i]); st_f32(b, g->pc[i]); } }
        else { st_u8(b, 0); st_f32(b, stq_corner(g->cr, g->b[2], g->b[3])); }
        st_u8(b, 15); st_u8(b, g->smooth);
    }
}
/* the layers a walk of ctx met with modifiers: forgotten before the walk, remembered as it meets them */
static inline void stq_mods_forget(stq *q, uint32_t ctx) {
    unsigned k = 0;
    for (unsigned i = 0; i < q->nmods; i++) if (q->mods[i].ctx != ctx) q->mods[k++] = q->mods[i];
    q->nmods = k;
}
static inline int stq_mods_met(stq *q, uint32_t ctx, const void *l) {   /* 0: no room, and then the layer's movement is not said */
    if (q->nmods == STQ_MOD_LAYERS) { q->mod_full++; return 0; }
    q->mods[q->nmods].ctx = ctx; q->mods[q->nmods++].layer = (uintptr_t)l;
    return 1;
}
/* After a render: what it drew of the layers with modifiers, one COMMIT of the groups that are other than last said. The app writes the values
 * with no commit, so no walk sees them move. A layer is read only under its context's lock and only while the context's commit seed is the one of
 * the walk that met it (nothing replaced a layer since); otherwise the next walk meets it again. 1: *out holds a commit, 0: nothing to say,
 * -1: refused (the next commit is a SNAPSHOT). */
static inline int stq_mods_commit(stq *q, st_tap *t, double media, uint32_t display_ctx, st_buf *out) {
    if (q->ok != 1 || !q->nmods || !q->commit || t->snapshot || !t->count || t->next_id > ST_MAX_ID / 2 || !(media > 0) || media < t->media) return 0;
    st_commit_begin(t, media);
    for (unsigned i = 0; i < q->nmods;) {   /* a context's layers stand together */
        uint32_t ctx = q->mods[i].ctx; unsigned e = i, si = 0;
        while (e < q->nmods && q->mods[e].ctx == ctx) e++;
        while (si < q->nseen && q->seen[si].ctx != ctx) si++;
        void *c = si < q->nseen ? q->byId(ctx) : NULL;
        if (c) {
            q->lock(c);
            if (q->commit(c) == q->seen[si].cseed) for (unsigned k = i; k < e; k++) {
                const void *l = (const void *)q->mods[k].layer;
                uint32_t at = st_find(t, ctx, (uint64_t)q->mods[k].layer);
                if (!at || stq_ptr(l, 0) != q->layer_vt) continue;
                uintptr_t ext = stq_ptr(l, 0x88); stq_place g;
                if (!stq_plausible(ext)) continue;
                stq_place_read(q, l, ext, &g); stq_mods_over(q, ext, 1, &g);
                st_node *n = &t->nodes[at - 1];
                stq_inputs_own(&g, n->glass);
                if (g.set >> ST_G_SHADOW & 1 && !stq_place_shadow(&g)) { g.set &= ~(1u << ST_G_SHADOW); g.odd |= 1; }
                if (g.odd != n->mod_odd) { n->sig = 0; q->seen[si].again = 1; }   /* its reasons are other: the next walk describes it */
                const uint32_t before = t->nops;
                t->gset = 0; stq_place_say(t, &g, g.set, n->shadow_path);
                const uintptr_t fa = g.nin && g.odd == n->mod_odd ? stq_ptr((const void *)ext, 0x60) : 0;
                if (fa && !stq_filters_full(q, fa, g.nin, st_group(t, ST_G_FILTERS2))) { t->gset &= ~(1ull << ST_G_FILTERS2); n->sig = 0; q->seen[si].again = 1; }
                st_send_groups(t, n);
                q->mod_said += t->nops - before;
            }
            q->unlock(c); q->release(c);
        }
        i = e;
    }
    return st_commit_end(t, display_ctx, out);
}

/* ---- glass B: a source's render id -> our node id ----
 * Safety comes from the lock, fidelity from the walk: the table is read only under the context's own lock, held by the walk
 * (every edit holds it, and a Handle is freed only after it is unlinked: C1, C2), and a Handle's layer is compared, by value,
 * with the layers this walk visited in this context: it is never dereferenced. A recycled layer address can name another
 * visited layer of the same context: the worst case is a wrong source node for one commit, never a freed read (C11). */
/* ResourceTable's bucket index (lookup_handle 0xad980..0xad9c4; MEASURED on lab 5: 600 of 600 (id, mask, index) triples) */
static inline uint32_t stq_res_hash(uint64_t id) {
    uint64_t x = (id ^ (1ull << 63)) + ~(id << 32);
    x ^= x >> 22; x += ~(x << 13); x ^= x >> 8; x += x << 3; x ^= x >> 15; x += ~(x << 27);
    return (uint32_t)((x >> 31) ^ x);
}
/* one render id in the table of context c, whose lock the caller holds: the Handle's current layer, as a value (0: a miss).
 * *bad: the header failed its checks (the resolver goes off for the lease, C23). The header is read on every lookup, never kept
 * (insert reallocates the buckets, C5); a chain reads at most STQ_RES_CHAIN nodes and only their +0x0, +0x8 and +0x10 (C6); the
 * object must be a live Render::Handle before its +0x10 is read (C7). */
static inline uintptr_t stq_res_lookup(stq *q, const void *c, uint64_t rid, int *bad) {
    uintptr_t bk = stq_ptr(c, 0x88);
    uint32_t cnt = stq_u32(c, 0x90), mask = stq_u32(c, 0x94), lg = stq_u32(c, 0x98);
    /* the count is 1 << log2 (so a power of two, never 0) and at most 1 << 20; the mask is count - 1 (C5) */
    if (lg > 20 || cnt != (1u << lg) || mask != cnt - 1 || !stq_plausible(bk)) {
        *bad = 1; return 0; }
    uintptr_t nd = stq_ptr((const void *)bk, 8 * (size_t)(stq_res_hash(rid) & mask));
    uint64_t key = rid ^ (1ull << 63);
    for (unsigned k = 0; nd && k < STQ_RES_CHAIN; k++) {
        if (q->res_nodes >= STQ_RES_NODES) { q->res_cap++; return 0; }
        if (!stq_plausible(nd)) return 0;
        q->res_nodes++;
        if (stq_ptr((const void *)nd, 0x8) == key) {
            uintptr_t o = stq_ptr((const void *)nd, 0x10);
            if (!stq_is(q, o, q->pins->handle_vt) || stq_u8((const void *)o, 0xc) != 0x16 || !stq_u32((const void *)o, 0x8)) return 0;
            return stq_ptr((const void *)o, 0x10);
        }
        nd = stq_ptr((const void *)nd, 0);
    }
    return 0;
}
/* a layer visited this commit in context ctx -> its node id (0: not visited here, or not in STQ_RES_PROBES probes) (C10) */
static inline uint32_t stq_res_node(const stq *q, uint32_t ctx, uintptr_t l) {
    if (!l) return 0;
    uint32_t m = q->vis_cap - 1, i = (uint32_t)((l >> 4) * 0x9e3779b1u) & m;
    for (unsigned k = 0; k < STQ_RES_PROBES && q->vis_gen[i] == q->gen; k++, i = (i + 1) & m)
        if (q->vis[i] == l) return q->vis_ctx[i] == ctx ? q->vis_id[i] : 0;
    return 0;
}
/* the source is the node itself or one of its ancestors (C13): refused */
static inline int stq_res_cycle(st_tap *t, uint32_t holder, uint32_t src) {
    uint32_t id = holder;
    for (unsigned d = 0; id && d < 256; d++) { if (id == src) return 1; const st_node *n = st_byid(t, id); if (!n) break; id = n->parent; }
    return 0;
}
/* a source met in the walk: resolved by stq_resolve before the context is unlocked. key 0: a portal, else the match animation's
 * key hash. prov: the source the node carries now (the last resolution). flags: a portal's, as FLS1 has them. Past STQ_RES_REQ
 * it is not checked this commit. */
static inline void stq_res_queue(stq *q, uint32_t holder, uint64_t key, uint64_t rid, uint32_t sctx, uint32_t prov, uint8_t flags) {
    if (q->nreq >= STQ_RES_REQ) { q->res_cap++; return; }
    struct stq_req *r = &q->req[q->nreq++]; r->holder = holder; r->key = key; r->rid = rid; r->sctx = sctx; r->prov = prov; r->flags = flags;
}
/* a portal whose source changed says so in the commit that is being written. Its layers are in the message already, the source
 * among them, so nobody draws a commit in which the portal has none. With the source goes, or comes, the reason 'portal'.
 * 0: the node is cut for another reason as well, whose text is not kept. It names its source all the same, and is described
 * again next commit, which puts its list of reasons right */
static inline int stq_portal_late(st_tap *t, st_node *n, uint32_t src, uint8_t flags) {
    t->gset = 0;
    st_buf *u = st_group(t, ST_G_UNSUPPORTED); unsigned nu = 0;
    st_u8(u, 1); stq_unsup(u, &nu, "portal");
    int alone = !n->group[ST_G_UNSUPPORTED] || n->group[ST_G_UNSUPPORTED] == st_group_hash(ST_G_UNSUPPORTED, u->p, u->n);
    if (!alone) t->gset = 0;
    else if (src) { u->n = 0; st_u8(u, 0); }
    st_buf *b = st_group(t, ST_G_PORTAL); st_vu(b, src); st_u8(b, flags);
    st_send_groups(t, n);
    return alone;
}
/* the sources met in context ctx (locked, c), after its walk and before its unlock (C9). A result other than the one a node
 * carries is stored on the node. A portal says it in this commit still (stq_portal_late); a node with a match animation is
 * described again next commit (its context walked again), so an animation's source changes one commit late.
 * A source in another context is a miss: no other table is read and no other context is looked up or locked (C14, C15). */
static inline void stq_resolve(stq *q, st_tap *t, const void *c, uint32_t ctx) {
    for (uint32_t i = 0; i < q->nreq; i++) {
        const struct stq_req *r = &q->req[i];
        uint32_t f = 0;
        if (r->sctx != ctx) q->res_xctx++;
        else if (q->res != 1) {}
        else if (q->res_lookups >= STQ_RES_LOOKUPS) q->res_cap++;
        else {
            int bad = 0; q->res_lookups++;
            uintptr_t l = stq_res_lookup(q, c, r->rid, &bad);
            if (bad) { q->res = -1; q->res_off = 2; q->res_bad++; }
            else if ((f = stq_res_node(q, ctx, l)) && stq_res_cycle(t, r->holder, f)) { f = 0; q->res_cycle++; }
            if (f) q->res_hit++; else q->res_miss++;
        }
        if (f == r->prov) continue;
        st_node *n = st_byid(t, r->holder);
        if (!n) continue;
        if (!r->key) { n->src = f; if (stq_portal_late(t, n, f, r->flags)) { q->res_moved++; continue; } }
        else { int found = 0; for (unsigned k = 0; k < n->nanim && !found; k++) if (n->anims[k].key == r->key) { n->anims[k].src = f; found = 1; }
               if (!found) continue; }
        n->sig = 0; q->nretry++; q->res_moved++;   /* described again next commit, with this source */
    }
    q->nreq = 0;
}

/* why a portal cannot travel: a mask of STQ_FWHY reasons (0: FLS1 carries it, with only the flags it names (stq_portal_fls1:
 * CA bits 0 to 4) at full opacity) */
static inline unsigned stq_portal_why(const void *P) {
    static const unsigned char bit[4] = {5, 6, 7, 8};
    uint32_t pf = stq_u32(P, 0xc) >> 8;
    unsigned w = 0;
    if (pf & 1) pf &= ~0x100u;
    for (unsigned i = 0; i < 4; i++) if (pf >> bit[i] & 1) w |= 1u << i;
    if (pf >> 9) w |= 1u << 4;
    if (stq_u8(P, 0x2c) != 255) w |= 1u << 5;
    return w;
}
static inline int stq_portal_ok(const void *P) { return !stq_portal_why(P); }
/* the sources this node names (its portal, its match animations that the core holds), queued for stq_resolve */
static inline void stq_res_sources(stq *q, st_tap *t, uint32_t id, unsigned kind, uintptr_t sub, uintptr_t al) {
    const st_node *n = st_byid(t, id);
    if (!n) return;
    if (kind == ST_K_PORTAL) {
        const void *P = (const void *)sub;
        if (stq_portal_ok(P)) stq_res_queue(q, id, 0, stq_ptr(P, 0x20), stq_u32(P, 0x28), n->src, (uint8_t)stq_portal_fls1(stq_u32(P, 0xc) >> 8));
    }
    if (!n->nanim || !stq_is(q, al, q->pins->array_vt)) return;
    uint32_t na = stq_u32((const void *)al, 0x10);
    if (na > ST_MAX_ANIMS) return;
    for (uint32_t i = 0; i < na; i++) {
        uintptr_t o = stq_ptr((const void *)al, 0x18 + 8 * (size_t)i);
        if (!o || !stq_plausible(o) || !stq_match_kind(q, (const void *)o)) continue;   /* the class first (C8) */
        char key[18]; stq_anim_key((const void *)o, i, key);
        uint64_t kh = st_fnv(ST_FNV0, key, 17) | 1;
        for (unsigned k = 0; k < n->nanim; k++) if (n->anims[k].key == kh) {
            stq_res_queue(q, id, kh, stq_ptr((const void *)o, 0x68), stq_u32((const void *)o, 0x70), n->anims[k].src, 0); break; }
    }
}

/* one layer and its subtree; returns the node id (0: refused) */
static uint32_t stq_layer(stq *q, st_tap *t, uint32_t ctx, const void *l, unsigned depth) {
    if (t->ops.bad) return 0;   /* the commit is over the cap and will be refused: walk no further */
    if (depth > 128 || !stq_plausible((uintptr_t)l) || stq_ptr(l, 0) != q->layer_vt || !stq_visit(q, (uintptr_t)l, ctx)) return 0;
    uint32_t vslot = q->vis_at; q->above[depth] = l;
    q->layers++;
    /* an invisible layer (hidden, or opacity 0, and no animations) ships no pixels, links no other context, and nothing
     * below it (children, mask) is walked */
    int visible = !(stq_u8(l, 0x2d) & 4) && stq_u8(l, 0x24) != 0;
    if (stq_ptr(l, 0x90)) visible = 1;
    uintptr_t mod_arr, ext0 = stq_ptr(l, 0x88); uint32_t nmod = stq_plausible(ext0) ? stq_mods_of(ext0, &mod_arr) : 0;
    int mod_met = nmod && stq_mods_met(q, ctx, l);
    if (nmod) visible = 1;   /* as with an animation: its own opacity says nothing */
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
    int bad_ext = ext && !stq_plausible(ext);   /* not an extension the reader can read: tiled, never taken for "none" */
    if (bad_ext) ext = 0;
    unsigned kind = ST_K_LAYER; uint32_t host_ctx = 0;
    uintptr_t sub = ext ? stq_ptr((const void *)ext, 0x0) : 0;
    if (sub && stq_plausible(sub) && stq_ptr((const void *)sub, 0) == (uintptr_t)((intptr_t)q->layer_vt + q->pins->layer_host_vt)) {
        kind = ST_K_HOST; host_ctx = visible ? stq_u32((const void *)sub, 0x1c) : 0;
        if (host_ctx && q->nhosted < ST_MAX_CTX) q->hosted[q->nhosted++] = host_ctx;   /* walked even when this node is unchanged */
    } else if (sub && stq_plausible(sub) && stq_ptr((const void *)sub, 0) == (uintptr_t)((intptr_t)q->layer_vt + q->pins->shape_vt)) {
        kind = ST_K_SHAPE;
    } else if (stq_is(q, sub, q->pins->gradient_vt)) {
        kind = ST_K_GRADIENT;
    } else if (stq_is(q, sub, q->pins->backdrop_vt)) {
        kind = ST_K_BACKDROP;
    } else if (q->res == 1 && stq_is(q, sub, q->pins->portal_vt)) {   /* else a subclass not shipped: 'portal' */
        kind = ST_K_PORTAL;
    } else if (q->pins->sdf_vt && stq_is(q, sub, q->pins->sdf_vt)) {
        kind = ST_K_SDF;           /* only the kind of its effect is read, and that for form 2: its shapes are its element sublayers, placed by their match animations */
    } else if (q->pins->sdf_element_vt && stq_is(q, sub, q->pins->sdf_element_vt)) {
        kind = ST_K_SDF_ELEMENT;   /* likewise: an element's own bounds are zero; the viewer places it by its match-bounds source */
    }
    /* the signature: the layer's own words, its extension's words and its contents' change words */
    uint64_t sig = st_fnv(ST_FNV0, (const char *)l + 0x8, 0x98) ^ kind;
    if (ext) sig = st_fnv(sig, (const void *)ext, 0x160);
    if (ext && stq_is(q, stq_ptr((const void *)ext, 0x8), q->pins->timing_vt)) sig = st_fnv(sig, (const char *)stq_ptr((const void *)ext, 0x8) + 0xc, 0x2c);   /* its clock */
    uintptr_t con = stq_ptr(l, 0x68);
    const stq_tex tx = stq_texture(q, con);
    if (tx.queue && visible) sig = stq_queue_sig(q, sig, &tx);
    if (con && tx.tex != con) { sig = st_fnv(sig ^ (uint64_t)con, &tx.tex, sizeof tx.tex); sig = st_fnv(sig, &tx.x, 4 * sizeof tx.x); }   /* a slot filled later, a part of another texture */
    if (tx.tex && !tx.surf) {   /* image words (and tint) only once it is one, and its pixels */
        const void *im = (const void *)tx.tex;
        sig = st_fnv(st_fnv(sig, (const char *)im + 0x8, 0x28), (const char *)im + 0x48, 16) ^ stq_ptr(im, 0x70);
        if (visible) { uint64_t dig = stq_image_digest(q, &tx); sig = st_fnv(sig, &dig, sizeof dig); }
    }
    else if (tx.tex) {
        sig ^= (uint64_t)con;
        /* a Surface's pixels change in place under the same objects (contents set again to the same IOSurface: MEASURED lab
         * 11, SEC-3280 F3): its seed is in the signature, so the node is described again (tiled while it moves, read once still) */
        const void *sfo = (const void *)tx.tex; uint32_t r[4];
        uintptr_t sref = q->surf_seed && stq_part(&tx, stq_u32(sfo, 0x10), stq_u32(sfo, 0x14), r) && !stq_surf_big((int32_t)r[2], (int32_t)r[3]) ? stq_ptr(sfo, 0x80) : 0;
        if (stq_plausible(sref)) {
            stq_img *si = stq_img_slot(q, tx.obj);   /* a surface read before and due: lock and unlock it, its seed comes back */
            if (si && si->key && q->media - si->checked >= STQ_SURF_RECHECK && q->surf_locks < ST_SURFACE_LOCKS) {
                stq_surf_px px = {0}; q->surf_locks++; q->surf_checks++; si->checked = q->media;
                if (!q->surf_lock(sref, &px, tx.slot && q->form == 2)) q->surf_unlock(sref);
            }
            uint32_t seed = q->surf_seed(sref); sig = st_fnv(sig, &seed, sizeof seed); q->surf_seeds++;
        }
    }
    else sig ^= (uint64_t)con;
    if (kind == ST_K_SHAPE) {   /* the shape's words and its path's points (paths may be edited in place: INFERRED) */
        sig = st_fnv(sig, (const char *)sub + 0x8, 0xa0);
        uintptr_t pa = stq_ptr((const void *)sub, 0x10), pp = pa && stq_plausible(pa) ? stq_ptr((const void *)pa, 0x20) : 0;
        uint32_t np = pa && stq_plausible(pa) ? stq_u32((const void *)pa, 0x18) : 0;
        if (pa && stq_plausible(pa)) sig = st_fnv(sig, (const char *)pa + 0x10, 0x20);
        if (pp && stq_plausible(pp) && np <= 4096) sig = st_fnv(sig, (const void *)pp, 16 * (size_t)np);
    }
    if (ext && stq_u8(l, 0x25)) {   /* a shadow's path: its points, as a shape's, once it is a path object (stq_path's test) */
        uintptr_t pa = stq_ptr((const void *)ext, 0x78);
        if (pa && stq_plausible(pa) && stq_ptr((const void *)pa, 0) == (uintptr_t)((intptr_t)q->layer_vt + q->pins->path_vt)) {
            uintptr_t pp = stq_ptr((const void *)pa, 0x20);
            uint32_t np = stq_u32((const void *)pa, 0x18);
            sig = st_fnv(sig, (const char *)pa + 0x10, 0x20);
            if (pp && stq_plausible(pp) && np <= 4096) sig = st_fnv(sig, (const void *)pp, 16 * (size_t)np);
        }
    }
    if (kind == ST_K_BACKDROP) sig = st_fnv(sig, (const char *)sub + 0xc, 0x7c);   /* flags .. backdropRect, not the refcount */
    if (kind == ST_K_SDF && q->form == 2) sig = st_fnv(sig, (const char *)sub + 0x88, 1);   /* its effect */
    if (kind == ST_K_SDF_ELEMENT && q->form == 2) sig = st_fnv(sig, (const char *)sub + 0x10, 0x14);   /* its mode and distances */
    if (kind == ST_K_PORTAL) sig = st_fnv(sig, (const char *)sub + 0xc, 0x2c);    /* flags .. overrides, not the refcount */
    if (kind == ST_K_GRADIENT) {   /* the gradient's words and its stops (edited in place by set_colors: MEASURED in its code) */
        uint64_t gn; uintptr_t gv, gl;
        sig = st_fnv(sig, (const char *)sub + 0xc, 0x64);   /* +0xc..+0x70: not the refcount, not the colour-map caches */
        if (stq_gradient_arrays((const void *)sub, &gn, &gv, &gl)) {   /* only what the reader would read */
            if (gn) sig = st_fnv(sig, (const void *)gv, 20 * (size_t)gn);
            if (gn && gl) sig = st_fnv(sig, (const void *)gl, 4 * (size_t)gn);
        }
    }
    /* the animation list: its items, and each one's timing, should it change under the same object */
    uintptr_t al = stq_ptr(l, 0x90);
    if (stq_is(q, al, q->pins->array_vt)) { uint32_t na = stq_u32((const void *)al, 0x10);
        if (na <= ST_MAX_ANIMS) { sig = st_fnv(sig, (const char *)al + 0x10, 8 + 8 * (size_t)na);
            for (uint32_t i = 0; i < na; i++) {   /* their flag words (the object header): bit 9, no longer evaluated */
                uintptr_t ao = stq_ptr((const void *)al, 0x18 + 8 * (size_t)i);
                if (!ao || !stq_plausible(ao)) continue;
                sig = st_fnv(sig, (const char *)ao + 0xc, 4);
                uintptr_t clock = stq_ptr((const void *)ao, 0x28);
                if (stq_is(q, clock, q->pins->timing_vt)) sig = st_fnv(sig, (const char *)clock + 0xc, 0x2c);   /* flags .. timeOffset */
            } } }
    sig = st_fnv(sig, &mask_id, sizeof mask_id);   /* the same mask layer may be a new node (its kind changed) */
    sig |= 1;
    uint32_t id; int described = 0;
    int began = st_node_begin(t, ctx, (uint64_t)(uintptr_t)l, kind, sig, &id);
    if (id) q->vis_id[vslot] = id;   /* this layer's node, for sources resolved after the walk (C10) */
    if (began) {
        st_buf *b;
        stq_place place;   /* with what its modifiers say now: the next render's */
        stq_place_read(q, l, ext, &place);
        if (nmod) { stq_mods_over(q, ext, 0, &place); place.odd |= !mod_met; }
        if (t->cur) { st_node *n = &t->nodes[t->cur - 1]; n->glass = ext && stq_own_drawn(q, stq_ptr((const void *)ext, 0x60)); stq_inputs_own(&place, n->glass); n->mod_odd = (uint8_t)place.odd; }
        stq_place_say(t, &place, 1u << ST_G_BOUNDS | 1u << ST_G_POSITION | 1u << ST_G_OPACITY | 1u << ST_G_CORNERS | 1u << ST_G_TRANSFORM | 1u << ST_G_BACKGROUND | (ext ? 1u << ST_G_Z : 0), NULL);
        b = st_group(t, ST_G_ANCHOR);
        if (ext) { st_f32(b, stq_f64((const void *)ext, 0xa8)); st_f32(b, stq_f64((const void *)ext, 0xb0)); }
        else if (stq_u8(l, 0x32) & 0x40) { st_f32(b, 0); st_f32(b, 0); }   /* no extension: (0, 0) or the default (0.5, 0.5) */
        else { st_f32(b, 0.5); st_f32(b, 0.5); }
        double below[16]; const int moves = ext ? stq_sublayers_moved(q, stq_ptr((const void *)ext, 0x18), below) : 0;
        if (moves > 0) { b = st_group(t, ST_G_SUBLAYER_TRANSFORM); st_mat(b, below); }
        unsigned flags = 4;
        if (stq_u8(l, 0x2d) & 4) flags |= 1;
        if (stq_u8(l, 0x2d) & 1) flags |= 2;
        if (stq_u8(l, 0x30) & 4) flags |= 16;
        if (stq_u8(l, 0x2f) & 32 && (stq_u8(l, 0x29) & 15) == 15) flags |= 32;   /* allowsEdgeAntialiasing: an edge between two pixels is drawn soft */
        b = st_group(t, ST_G_FLAGS); st_vu(b, flags);
        if (mask_id) { b = st_group(t, ST_G_MASK); st_vu(b, mask_id); }
        if (kind == ST_K_HOST) { b = st_group(t, ST_G_HOST_CTX); st_vu(b, host_ctx); }
        /* what this reader does not ship yet: the viewer tiles the node */
        st_buf u = {0}; unsigned nu = 0;
        if (stq_ptr(l, 0x78) && !mask_id) stq_unsup(&u, &nu, "mask");
        uintptr_t an = stq_ptr(l, 0x90); const char *why = NULL;
        if (moves < 0) stq_unsup(&u, &nu, "sublayerTransform");
        if (bad_ext) stq_unsup(&u, &nu, "extension");
        else if (an && (!stq_anims(q, t, an, ext, &why) || why)) stq_unsup(&u, &nu, why);
        described = 1;
        if (ext) {
            if (sub && kind == ST_K_LAYER) {   /* a subclass not shipped: named when this build knows it */
                const char *sw = "subclass";
                for (unsigned i = 0; i < q->pins->nsubs; i++) if (stq_is(q, sub, q->pins->subs[i].vt)) sw = q->pins->subs[i].why;
                stq_unsup(&u, &nu, sw);
            }
            if (kind == ST_K_PORTAL) {   /* its source node (as last resolved) and the flags FLS1 names; else 'portal' (C20) */
                const void *P = (const void *)sub; uint32_t pf = stq_u32(P, 0xc) >> 8, src = t->nodes[t->cur - 1].src;
                unsigned why = stq_portal_why(P);
                if (why) {   /* counted per reason, and per sole reason: which flag, once expressed, would let it through */
                    q->res_flags++; src = 0;
                    for (unsigned i = 0; i < STQ_FWHY; i++) if (why >> i & 1) { q->res_fwhy[i]++; if (why == 1u << i) q->res_fsole[i]++; }
                }
                b = st_group(t, ST_G_PORTAL); st_vu(b, src); st_u8(b, stq_portal_fls1(pf));
                if (!src) stq_unsup(&u, &nu, "portal");
            }
            if (kind == ST_K_BACKDROP) {
                b = st_group(t, ST_G_BACKDROP);
                int place = 0;
                if (!stq_backdrop(q, (const void *)sub, b, &place)) { b->n = 0; st_str(b, "", 0); st_f32(b, 0); st_u8(b, 0); stq_unsup(&u, &nu, "backdrop"); }
                else if (place) stq_unsup(&u, &nu, "+backdrop");
            }
            if (kind == ST_K_SDF && q->form == 2) {   /* what an SDF layer makes of its shapes (SDFLayer::show, +0x88): `output` is for a filter to read */
                static const char *const fx[] = {"visualize", "output", "fill", "gradient", "gradientContour", "shadow", "glassHighlight", "glassDisplacement", "keyFillHighlight"};
                const unsigned e = stq_u8((const void *)sub, 0x88);
                const char *w = e < sizeof fx / sizeof *fx ? fx[e] : "effect";
                b = st_group(t, ST_G_SDF); st_str(b, w, strlen(w)); st_u8(b, 0);
            }
            if (kind == ST_K_GRADIENT) {
                b = st_group(t, ST_G_GRADIENT);
                const char *gw = "gradient";
                int ok;
                if (q->grad_out >= ST_GRADIENT_BUDGET && stq_never_sent(t, ST_G_GRADIENT)) { ok = 0; q->retry = 1; q->early++; }   /* spent: not built */
                else if ((ok = stq_gradient((const void *)sub, b, &gw)) && stq_unsent(t, ST_G_GRADIENT, b)) {
                    if (q->grad_out + b->n > ST_GRADIENT_BUDGET) { ok = 0; gw = "gradient"; q->retry = 1; q->grad_out = ST_GRADIENT_BUDGET; }   /* tiled now, next commit */
                    else q->grad_out += b->n;
                }
                if (!ok) { b->n = 0; st_u8(b, 0); st_u8(b, 0); for (int k = 0; k < 4; k++) st_f32(b, 0); stq_unsup(&u, &nu, gw); }
            }
            if (kind == ST_K_SHAPE) {
                const void *sp = (const void *)sub; uintptr_t pa = stq_ptr(sp, 0x10); uint8_t ph[16] = {0};
                /* READ, ShapeLayer::show: +0x18 fill, +0x30 a pattern for it, +0x38 stroke, +0x50 a pattern for it, +0x58 strokeStart, +0x60 strokeEnd, +0x68 width, +0x70 miter
                 * limit, +0x78 dash phase, +0x80 dashes, +0x88 u8 even-odd, +0x89 u8 join (1 round, else bevel), +0x8a u8 cap (1 round, else square). +0x90 to +0xa0 are its own cache
                 * of the stroke as a path (stroke_path): nothing of the app's, and once it was drawn with a stroke it is there. What the group below has no place for is told */
                double dash[STQ_DASHES]; const uintptr_t dv = stq_ptr(sp, 0x80); unsigned nd = 0;
                const double from = stq_f64(sp, 0x58), phase = stq_f64(sp, 0x78);
                int extra = stq_ptr(sp, 0x30) || stq_ptr(sp, 0x50) || stq_u8(sp, 0x89) || stq_u8(sp, 0x8a) || !(from >= 0 && from <= 1) || !(fabs(phase) <= 1e4);
                if (dv && !extra) {
                    nd = stq_is(q, dv, q->pins->radii_vt) ? stq_u32((const void *)dv, 0x10) : 0;
                    if (!nd || nd > STQ_DASHES) { nd = 0; extra = 1; }
                    for (unsigned k = 0; k < nd; k++) { dash[k] = stq_f64((const void *)dv, 0x18 + 8 * (size_t)k); if (!(dash[k] >= 0 && dash[k] <= 1e4)) { nd = 0; extra = 1; } }
                }
                if (extra) stq_unsup(&u, &nu, "shapeProps");
                if (pa && (!stq_plausible(pa) || !stq_path(q, t, (const void *)pa, ph))) stq_unsup(&u, &nu, "path");
                b = st_group(t, ST_G_SHAPE); st_raw(b, ph, 16);
                stq_color(b, stq_f32(sp, 0x18), stq_f32(sp, 0x1c), stq_f32(sp, 0x20), stq_f32(sp, 0x24));
                stq_color(b, stq_f32(sp, 0x38), stq_f32(sp, 0x3c), stq_f32(sp, 0x40), stq_f32(sp, 0x44));
                st_f32(b, stq_f64(sp, 0x68)); st_f32(b, extra ? 0 : (float)from); st_f32(b, stq_f64(sp, 0x60));
                st_u8(b, stq_u8(sp, 0x88) ? 1 : 0); st_u8(b, 0); st_u8(b, 0); st_f32(b, stq_f64(sp, 0x70)); st_u8(b, (uint8_t)nd);
                for (unsigned k = 0; k < nd; k++) st_f32(b, dash[k]);
                st_f32(b, extra ? 0 : (float)phase);
            }
            if (place.odd & 1) { stq_unsup(&u, &nu, "modifier"); q->mod_odd++; }   /* UIKit moves something of it that this reader does not follow */
            if (place.odd & 2) stq_unsup(&u, &nu, "filters");   /* what its filters draw is not what the feed says of them */
            if (!place.radii_ok) stq_unsup(&u, &nu, "cornerRadii");
            double ck[3];
            const int clock = stq_clock(q, ext, ck);
            if (clock > 0) { b = st_group(t, ST_G_TIMING); st_f64(b, ck[0]); st_f32(b, ck[1]); st_f64(b, ck[2]); }
            else if (clock) stq_unsup(&u, &nu, "timing");
            uintptr_t cf = stq_ptr((const void *)ext, 0x58); const char *cfn = NULL;
            if (cf && !stq_compositing(q, cf, &cfn)) stq_unsup(&u, &nu, "compositingFilter");
            else if (cfn) { b = st_group(t, ST_G_COMPOSITING_FILTER); st_u8(b, 1); st_str(b, cfn, strlen(cfn)); st_u8(b, 0); }
            uintptr_t fa = stq_ptr((const void *)ext, 0x60);
            if (fa) {   /* filters (FLS1 group 15); filter objects are not edited in place (INFERRED, as images): the extension's
                         * words carry the list's pointer */
                b = st_group(t, ST_G_FILTERS);
                int ok;
                if (place.nin) ok = 0;   /* what a modifier moves goes out in full alone */
                else if (q->filt_out >= ST_FILTER_BUDGET && stq_never_sent(t, ST_G_FILTERS)) { ok = 0; q->retry = 1; q->early++; }   /* spent: not built */
                else if ((ok = stq_filters(q, fa, b)) && stq_unsent(t, ST_G_FILTERS, b)) {
                    if (q->filt_out + b->n > ST_FILTER_BUDGET) { ok = 0; q->retry = 1; q->filt_out = ST_FILTER_BUDGET; }   /* tiled now, next commit */
                    else q->filt_out += b->n;
                }
                if (!ok) {
                    b->n = 0; st_u8(b, 0);
                    int full = 0;
                    if (q->form == 2 && !q->retry) {   /* one it does not ship, not a spent budget */
                        b = st_group(t, ST_G_FILTERS2); full = stq_filters_full(q, fa, place.nin, b) && q->filt_out + b->n <= ST_FILTER_BUDGET;
                        if (!full) { b->n = 0; st_u8(b, 0); } else if (stq_unsent(t, ST_G_FILTERS2, b)) q->filt_out += b->n;
                    }
                    stq_unsup(&u, &nu, full ? "+filters" : "filters");
                }
            }
            if (kind == ST_K_PORTAL && stq_overrides((const void *)sub)) {
                int full = 0;
                if (q->form == 2 && !(t->gset >> ST_G_FILTERS2 & 1)) { b = st_group(t, ST_G_FILTERS2); full = stq_overrides_full(q, (const void *)sub, b); if (!full) { b->n = 0; st_u8(b, 0); } }
                stq_unsup(&u, &nu, full ? "+overrides" : "overrides");
            }
            /* backgroundFilters (MEASURED: Layer::show reads it here): CALayer documents them as unsupported on iOS, so what a
             * viewer would make of them is unknown: tiled */
            if (stq_ptr((const void *)ext, 0x68)) stq_unsup(&u, &nu, "backgroundFilters");
            if (stq_ptr((const void *)ext, 0x70)) {   /* a mesh warps the layer: form 2 says one that is a flat grid (group 30) */
                float m[STQ_MESH_NUMBERS]; unsigned mn = q->form == 2 ? stq_mesh(q, stq_ptr((const void *)ext, 0x70), m) : 0;
                if (mn) { b = st_group(t, ST_G_MESH); st_u8(b, (uint8_t)m[0]); st_u8(b, (uint8_t)m[1]); for (unsigned i = 2; i < mn; i++) st_f32(b, m[i]); }
                stq_unsup(&u, &nu, mn ? "+meshTransform" : "meshTransform");
            }
            /* border: width f32 at +0xf0, colour f32 RGBA premultiplied at +0xf4 (MEASURED on the fixture's 4 pt border) */
            float bw = stq_f32((const void *)ext, 0xf0);
            if (!(bw >= 0 && bw <= 1e4) || (bw > 0 && bw < 1e-6)) stq_unsup(&u, &nu, "border");   /* NaN, huge, denormal */
            else if (bw > 0) { b = st_group(t, ST_G_BORDER); st_f32(b, bw);
                stq_color(b, stq_f32((const void *)ext, 0xf4), stq_f32((const void *)ext, 0xf8), stq_f32((const void *)ext, 0xfc), stq_f32((const void *)ext, 0x100)); }
        }
        /* shadow: shipped when its opacity is above 0, tiled ("shadow": the ring outside the bounds) when a value or the path
         * cannot be read. Its values are only numbers and a path through stq_path's checks: no pixels */
        if (place.so > 0 || place.set >> ST_G_SHADOW & 1) {
            uint8_t sph[16] = {0};
            uintptr_t sp = ext ? stq_ptr((const void *)ext, 0x78) : 0;
            if (!stq_place_shadow(&place) || (sp && !(stq_plausible(sp) && stq_path(q, t, (const void *)sp, sph)))) stq_unsup(&u, &nu, "shadow");
            else { stq_place_say(t, &place, 1u << ST_G_SHADOW, sph); if (t->cur) memcpy(t->nodes[t->cur - 1].shadow_path, sph, 16); }
        }
        if (con && visible) {
            double scale = ext ? stq_f32((const void *)ext, 0x130) : stq_u8(l, 0x26);
            st_buf *cb = st_group(t, ST_G_CONTENTS); float ti[4] = {1, 1, 1, 1}; int a8 = 0;
            unsigned swz = ext ? stq_u8((const void *)ext, 0x15c) : 0;   /* contentsSwizzle: 0 RGBA, 1 AAAA, others not shipped */
            if (swz > 1) stq_unsup(&u, &nu, "contentsSwizzle");
            float crc[4], ccn[4];
            int rr = stq_corners(q, ext ? stq_ptr((const void *)ext, 0x28) : 0, 0, crc), cr2 = stq_corners(q, ext ? stq_ptr((const void *)ext, 0x30) : 0, 1, ccn);
            if (rr < 0) stq_unsup(&u, &nu, "contentsRect");
            if (cr2 < 0) stq_unsup(&u, &nu, "contentsCenter");
            float ct[6];
            const int moved = ext ? stq_contents_moved(q, stq_ptr((const void *)ext, 0x20), ct) : 0;
            if (moved > 0 && q->form == 2) { b = st_group(t, ST_G_CONTENTS_TRANSFORM); for (int k = 0; k < 6; k++) st_f32(b, ct[k]); }
            if (moved) stq_unsup(&u, &nu, moved > 0 && q->form == 2 ? "+contentsTransform" : "contentsTransform");
            st_node *cn = t->cur ? &t->nodes[t->cur - 1] : NULL;
            q->waits = NULL;
            unsigned gv = stq_u8(l, 0x29) >> 4;
            const int shape = kind == ST_K_SDF_ELEMENT && q->form == 2 && stq_plausible(con) && stq_shape_far(q, cn, &tx, (const void *)sub, scale, gv, crc, ccn, cb);
            if (shape) { b = st_group(t, ST_G_SDF); st_str(b, "contents", 8); st_u8(b, 2); st_str(b, "zero", 4); st_u8(b, 0); st_f32(b, STQ_FAR); st_str(b, "one", 3); st_u8(b, 0); st_f32(b, -STQ_FAR); stq_unsup(&u, &nu, "+shape"); }
            int ok = shape || (stq_plausible(con) && tx.queue != 2 && (tx.queue ? stq_queue(q, cn, &tx, scale, stq_f64(l, 0x58), stq_f64(l, 0x60)) : tx.surf ? stq_surface(q, cn, &tx, scale, gv, swz == 1, crc, ccn, cb, &a8)
                                                    : stq_image(q, cn, &tx, scale, gv, swz == 1, crc, ccn, cb, ti, &a8)));
            if (cn && tx.tex && !tx.slot && !shape) stq_shown(q, cn, depth, &tx, scale, ok);
            if (tx.queue == 2) { cb->n = 0; st_u8(cb, 0); }   /* nothing, and nothing to say */
            else if (!ok) {
                cb->n = 0; st_u8(cb, 0);
                int told = q->waits && q->form == 2;   /* form 2: which picture is waited for, or one that stands in for it */
                if (told) { b = st_group(t, ST_G_WAITS); stq_contents(q->waits, q->waits_scale, gv, crc, ccn, b); }
                stq_unsup(&u, &nu, told ? tx.slot || tx.queue || tx.surf || q->waits == &q->old ? "+contentsSmall" : "+contents" : tx.surf ? "contentsSurface" : "contents");
                if (!tx.tex) stq_slot_wait(q, con);
            }
            if (ok || (q->waits && q->form == 2)) {   /* contentsMultiplyColor (extension +0x11c): A8 coverage takes it with the image's tint, RGBA as role 1 */
                float mc[4] = {1, 1, 1, 1};
                if (ext) for (int k = 0; k < 4; k++) mc[k] = stq_f32((const void *)ext, 0x11c + 4 * (size_t)k);
                float c[4]; int white = 1;
                for (int k = 0; k < 4; k++) { c[k] = a8 ? ti[k] * mc[k] : mc[k]; white &= c[k] == 1; }
                if (!white) { b = st_group(t, ST_G_TINT); st_u8(b, 1); st_u8(b, a8 ? 0 : 1); stq_color(b, c[0], c[1], c[2], c[3]); }
            }
        }
        if (q->retry) { t->nodes[t->cur - 1].sig = 0; q->retry = 0; q->nretry++; }   /* described again next commit */
        if (nu) { q->unsupported++; b = st_group(t, ST_G_UNSUPPORTED); st_u8(b, nu); st_raw(b, u.p, u.n); }
        free(u.p);
    }
    st_mask(t, mask_id);
    st_kids(t, kids, nk);
    st_node_end(t, described);
    if (kids != kid_stack) free(kids);
    if (id && q->res == 1) stq_res_sources(q, t, id, kind, sub, al);   /* checked after the walk (C9) */
    return id;
}

/* The contexts the last commit reached whose changed or commit seed moved since: a commit came after the walk, or the walk
 * ran between its layers going in and its changed seed moving (see `commit`). Seeds only: no lock, no layer read. A context
 * the last commit did not reach (a portrait gone, a host link dropped) is not counted: no walk would bring its seeds up to date. */
static inline unsigned stq_moved(const stq *q) {
    unsigned n = 0;
    for (unsigned i = 0; i < q->nseen; i++) {
        if (q->seen[i].reached != q->cgen) continue;
        void *c = q->byId(q->seen[i].ctx);
        if (!c) continue;
        if ((q->changed && q->changed(c) != q->seen[i].seed) || (q->commit && q->commit(c) != q->seen[i].cseed)) n++;
        q->release(c);
    }
    return n;
}
/* A render's walks share one budget: stq_render_begin before the walk next to the render, stq_render_end after its settle. */
static inline void stq_render_begin(stq *q) { q->rnd = 1; q->rnd_vis = 0; q->rnd_dig = 0; }
static inline void stq_render_end(stq *q) { q->rnd = 0; }
/* The walk next to the render, made current (#3372): while a context the stream knows moved, walk(arg) again, at most `most`
 * times (each walk reads only the contexts that moved; the rest are skipped by their seeds). Returns the walks made. A
 * commit that lands after the last check is drawn one walk before the stream has it, as before, in a window of microseconds
 * instead of the walk's milliseconds. Inside a render (stq_render_begin) the walks share its budget: a walk
 * is made only if what the last one spent still fits, so the render's walks together stay within one walk's caps (a walk
 * that spends more than predicted is refused by those caps, as any walk is). */
#define STQ_SETTLE_WALKS 2
static inline unsigned stq_settle(stq *q, void (*walk)(void *), void *arg, unsigned most) {
    unsigned k = 0; uint32_t lv = q->rnd_vis; size_t ld = q->rnd_dig;   /* the render's walk so far: the next costs as much */
    while (k < most && q->ok == 1 && (!q->rnd || ((uint64_t)q->rnd_vis + lv <= ST_VISIT_BUDGET && q->rnd_dig + ld <= STQ_DIGEST_BUDGET))
           && stq_moved(q)) {
        uint32_t v0 = q->rnd_vis; size_t d0 = q->rnd_dig;
        walk(arg); k++;
        lv = q->rnd_vis - v0; ld = q->rnd_dig - d0;
    }
    return k;
}

/* the most a render's media may be (seconds of CLOCK_MONOTONIC, below a century of uptime): the resident worker's and the
 * core's renderMediaMost, live.py's and the page's MEDIA_MOST, which bound the same value on its way */
#define STQ_MEDIA_MOST 3.2e9
/* The media the after-render walk's commit says: the render's own (DisplayHost's cvclk.media, which it also writes as the
 * picture's render_media), never before the stream's last commit; 0 when the render's is not known or out of bounds, and the
 * walk then says its own moment. */
static inline double stq_after_media(double render, double last) {
    if (!(render > 0 && render < STQ_MEDIA_MOST)) return 0;   /* none, NaN, no clock or past the bound */
    return render < last ? last : render;
}
/* The media a tick's commit says: the after walk's (media_at, set only while it runs) or the walk's own moment,
 * and never below the stream's last commit, so the stream's media never goes back. HELLO and CLOCK say the walk's own
 * moment (now_media), the one read with their mono_ns. */
static inline double stq_commit_media(double media_at, double now_media, double last) {
    double m = media_at > 0 ? media_at : now_media;
    return m < last ? last : m;
}
/* The walk after the render runs between the render and the frame's deadline check and copy: it is made only with time left
 * for twice a walk of this window (walk_ns over walks) and STQ_AFTER_SLACK_NS more, so it never costs the frame. */
#define STQ_AFTER_SLACK_NS 2000000ull
static inline int stq_after_time(uint64_t now, uint64_t deadline, uint64_t walk_ns, uint64_t walks) {
    uint64_t need = 2 * (walks ? walk_ns / walks : 0) + STQ_AFTER_SLACK_NS;
    return deadline > now && deadline - now >= need;
}
/* The walk after the render (item I part 2): a context that moved between the walk next to the render and the render itself
 * is in the picture but not in the stream, and the page draws the scene beside that picture at the picture's render time
 * (#3460). One more walk sends it, within what is left of the same render's budget (stq_settle's rule: the walk is made only
 * if what the render's walks spent so far fits once more), its commit stamped through *media_at with stq_after_media(render,
 * last). Call it after stq_render_end; returns the walks made, 0 or 1, and leaves *media_at 0.
 * MEASURED (lab 5, .47, Settings fling, 3 takes an arm): a context moved in 2-6 of ~330 renders; with this walk the replay's
 * worst frame went from 9.39 % wrong to 1.92 %, and frames over 2 % from 1 to 0. */
static inline unsigned stq_after_render(stq *q, double *media_at, double render, double last, void (*walk)(void *), void *arg) {
    int was = q->rnd;
    *media_at = stq_after_media(render, last);
    q->rnd = 1;
    unsigned k = stq_settle(q, walk, arg, 1);
    q->rnd = was;
    *media_at = 0;
    return k;
}

/* one commit: every context in ids (and those their host links reach), walked under its own lock.
 * Images go to the ring before the commit message (out_imgs, then out). */
static inline int stq_commit(stq *q, st_tap *t, const uint32_t *ids, unsigned n, uint32_t display_ctx, double media, st_buf *out) {
    if (q->ok != 1) return -1;
    if (t->next_id > ST_MAX_ID / 2) t->snapshot = 1;   /* the ids restart (st_commit_begin): a full SNAPSHOT, paths too */
    q->media = media;
    if (t->snapshot) { q->epoch++; q->nseen = 0; q->nmods = 0; stq_random(q->salt, sizeof q->salt); }   /* a new stream: every context walked, every image sent again */
    if (!q->dsalted) { q->dsalted = 1; stq_random(q->dsalt, sizeof q->dsalt); }
    if (!++q->cgen) q->cgen = 1;
    memcpy(q->wbytes, q->wnext, sizeof q->wbytes); memset(q->wnext, 0, sizeof q->wnext); memset(q->wseen, 0, sizeof q->wseen);
    q->res_lookups = 0; q->res_nodes = 0; q->nreq = 0;
    q->nhosted = 0; q->img_out = 0; q->path_out = 0; q->anim_out = 0; q->grad_out = 0; q->filt_out = 0; q->surf_out = 0; q->surf_locks = 0; q->dig_out = q->rnd ? q->rnd_dig : 0; q->retry = 0; q->vis_n = q->rnd ? q->rnd_vis : 0; q->overflow = 0;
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
        uint32_t seed = q->changed ? q->changed(c) : 0, cseed = q->commit ? q->commit(c) : 0;
        unsigned si = 0; while (si < q->nseen && q->seen[si].ctx != ctx) si++;
        if (si == q->nseen && q->nseen < ST_MAX_CTX) {
            q->seen[si].ctx = ctx; q->seen[si].seed = seed; q->seen[si].nh = 0; q->seen[si].again = 1;   /* again: walked, seeds set after */
            q->seen[si].surf = 0; q->seen[si].queue = 0; q->seen[si].turn = 0; q->nseen++;
        }
        if (si < q->nseen) q->seen[si].reached = q->cgen;
        int known = si < q->nseen && st_ctx_find(t, ctx);
        if (known && q->changed && q->seen[si].seed == seed && q->seen[si].cseed == cseed && !q->seen[si].again &&
            !(q->seen[si].surf && q->media - q->seen[si].walked >= STQ_SURF_RECHECK) && !(q->seen[si].queue && q->media >= q->seen[si].queue)) {   /* nothing in this context moved: its nodes stay */
            q->release(c); q->skipped_ctx++;
            for (unsigned k = 0; k < q->seen[si].nh && nt < ST_MAX_CTX; k++) todo[nt++] = q->seen[si].hosted[k];
            continue;
        }
        q->lock(c);
        uint64_t held = stq_mono_ns();
        if (q->commit) cseed = q->commit(c);   /* under the lock: the commit whose layers this walk reads */
        const void *root = q->root(c);
        unsigned h0 = q->nhosted; uint32_t r0 = q->nretry; uint64_t sf0 = q->surf_seeds;
        q->nreq = 0; q->queue_due = 0; stq_mods_forget(q, ctx);
        if (si == q->nseen || q->seen[si].turn == 0 || q->seen[si].seed != seed || q->seen[si].cseed != cseed) { if (!++q->turns) q->turns = 1; if (si < q->nseen) q->seen[si].turn = q->turns; q->turn = q->turns; }
        else q->turn = q->seen[si].turn;   /* walked again for what was left over: what it read since it changed is what it was */
        uint32_t rid = root ? stq_layer(q, t, ctx, root, 0) : 0;
        stq_resolve(q, t, c, ctx);   /* before the unlock: nothing read from the table outlives it (C9, C12) */
        held = stq_mono_ns() - held; q->hold[q->nhold++ & 4095] = held > 0xffffffffu ? 0xffffffffu : (uint32_t)held;
        q->unlock(c); q->release(c);
        st_ctx_root(t, ctx, rid);
        if (si < q->nseen) {
            q->seen[si].seed = seed; q->seen[si].cseed = cseed; q->seen[si].again = q->nretry != r0; q->seen[si].nh = 0;   /* a node left over: walk again */
            q->seen[si].surf = q->surf_seeds != sf0; q->seen[si].walked = q->media; q->seen[si].queue = q->queue_due;
            for (unsigned k = h0; k < q->nhosted && q->seen[si].nh < 32; k++) q->seen[si].hosted[q->seen[si].nh++] = q->hosted[k];
        }
        for (unsigned k = h0; k < q->nhosted && nt < ST_MAX_CTX; k++) todo[nt++] = q->hosted[k];
    }
    /* contexts gone from the scene */
    for (unsigned i = 0; i < t->nctx;) {
        int live = 0; for (unsigned k = 0; k < nd && !live; k++) live = done[k] == t->ctxs[i].ctx;
        if (!live) {
            for (unsigned k = 0; k < q->nseen; k++) if (q->seen[k].ctx == t->ctxs[i].ctx) { q->seen[k] = q->seen[--q->nseen]; break; }
            stq_mods_forget(q, t->ctxs[i].ctx);
            st_ctx_drop(t, t->ctxs[i].ctx);
        } else i++;
    }
    if (q->overflow) t->ops.bad = 1;   /* the visit budget was spent: the commit is refused (the caller backs off) */
    if (q->rnd) { q->rnd_vis = q->vis_n > ST_VISIT_BUDGET ? ST_VISIT_BUDGET : q->vis_n; q->rnd_dig = q->dig_out; }
    if (q->scratch_cap > (4u << 20)) { free(q->scratch); q->scratch = NULL; q->scratch_cap = 0; }
    return st_commit_end(t, display_ctx, out);
}
#endif
