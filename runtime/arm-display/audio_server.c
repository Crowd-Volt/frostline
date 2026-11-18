/* lab 2 C78: com.apple.audio.audiohald in DisplayHost, the HAL server the simulator's CoreAudio client talks to.
 *
 * On a Mac, the simulator's CoreAudio (HALC_ProxySystem / HALC_ShellPlugIn) is a MIG client of the host's coreaudiod
 * (bootstrap_look_up2("com.apple.audio.audiohald", flags 8)). Frostline served nothing: no default device, AudioQueue
 * failed (AQMEIO -66680), AVPlayer items with audio failed -11800/-12746.
 *
 * This file answers that MIG protocol (subsystem 1010000, request ids 1010000..1010071) with one output device and one
 * input device. Wire formats are MEASURED from the 23F77 client stubs (msgh_id, sizes, descriptor checks), not copied
 * code; see INTEGRATE.md. Output goes to the device capture (C109, below: one mixed WAV on the device clock per launch,
 * LINUX_DISPLAY_AUDIO_CAPTURE), else a null sink (frames counted); LINUX_DISPLAY_AUDIO_SINK adds a raw float WAV per IO
 * session. Input delivers silence.
 *
 * STATUS (lab 2 t30, C79): the IO cycle runs. AudioQueue, AVAudioPlayer and AVPlayer (H.264 + AAC) render at 48 kHz; the
 * null sink counts the samples and the `audiowav` sink writes them as a float WAV (a generated 440 Hz tone comes back exact).
 * Input delivers silence. Needs Darling D123 (MAP_MEM_NAMED_CREATE) for AudioQueue buffers.
 *
 * C81 (lab 2 t32, EXPERIMENT, FROSTLINE_CHILD_ENV_FL_AUDIO_NOTIFY=1): server -> client property-change notifications. System_Open (1010037) hands over the client's notification
 * port (its first port descriptor, made send); the server sends Object_PropertyListener (1010500, the client's
 * HALC_HALB_MIGClient subsystem 1010500..1010506, MEASURED from its stub) when a device starts or stops running ('goin',
 * 'gone'), when the aggregate is created or destroyed (system 'dev#', the aggregate's 'livn') and when a client sets a default
 * device ('dOut', 'sOut', 'dIn '). */
#include <CoreFoundation/CoreFoundation.h>
#include <mach/mach.h>
#include <pthread.h>
#include <stdio.h>
#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <time.h>
#include <mach/mach_time.h>
#include <unistd.h>
#include <fcntl.h>
#include <sys/mman.h>
#include <mach/ndr.h>
#include <math.h>
#include <sys/stat.h>

#define LOGMAX 3000
static unsigned nlog;
#define LOG(...) do { if (nlog++ < LOGMAX) fprintf(stderr, "linux-display audiohald " __VA_ARGS__); } while (0)
#define FCC(a,b,c,d) ((uint32_t)(a)<<24|(uint32_t)(b)<<16|(uint32_t)(c)<<8|(uint32_t)(d))
static const char *fcc(uint32_t v, char *b) { for (int i = 0; i < 4; i++) { char c = (char)(v >> (24 - 8 * i)); b[i] = c >= 32 && c < 127 ? c : '.'; } b[4] = 0; return b; }

#define ERR_UNKNOWN_PROP FCC('w','h','o','?')
#define ERR_BAD_OBJECT   0x216f626a   /* '!obj' */
#define ERR_BAD_SIZE     FCC('!','s','i','z')
#define ERR_UNSUPPORTED  FCC('u','n','o','p')

static mach_port_t srv;

/* ---- object model ---- */
enum { T_U32 = 1, T_F64, T_AU32, T_AF64, T_STR, T_RAW, T_PLIST };
enum { OBJ_SYS = 1, OBJ_OUT = 2, OBJ_OUT_STREAM = 3, OBJ_IN = 4, OBJ_IN_STREAM = 5, OBJ_AGG = 6, OBJ_AGG_OUT = 7, OBJ_AGG_IN = 8, OBJ_SUB_OUT = 9, OBJ_SUB_IN = 10 };
#define S_GLOB FCC('g','l','o','b')
#define S_INPT FCC('i','n','p','t')
#define S_OUTP FCC('o','u','t','p')
#define S_ANY  0
struct prop { uint32_t sel, scope; int type; uint32_t n; const void *p; double f; uint32_t u; const char *s; };
static double rate = 48000.0;
static int no_input;   /* lab: FROSTLINE_CHILD_ENV_FL_AUDIO_NO_INPUT=1 hides the default input device */
static uint32_t frame_size = 512;
static uint32_t running_out, running_in;
static int notify_on;   /* C81 EXPERIMENT switch (below) */
static uint32_t def_out = 2, def_sys = 2, def_in = 4;   /* OBJ_OUT, OBJ_OUT, OBJ_IN (enum below); C81: settable, notified */

struct asbd { double rate; uint32_t fmt, flags, bpp, fpp, bpf, ch, bits, res; };
struct ranged { struct asbd f; double lo, hi; };
static struct asbd fmt_out = { 48000.0, FCC('l','p','c','m'), 9, 8, 1, 8, 2, 32, 0 };
static struct asbd fmt_in = { 48000.0, FCC('l','p','c','m'), 9, 4, 1, 4, 1, 32, 0 };
static struct ranged fmts_out[2], fmts_in[2];
static uint32_t devs[3] = { OBJ_OUT, OBJ_IN, OBJ_AGG }, ndevs = 2; static const uint32_t empty_list[1] = { 0 };
static const uint32_t agg_owned[] = { OBJ_AGG_OUT, OBJ_AGG_IN, OBJ_SUB_OUT, OBJ_SUB_IN }, agg_subs[] = { OBJ_SUB_OUT, OBJ_SUB_IN };
static const uint32_t agg_streams[] = { OBJ_AGG_OUT, OBJ_AGG_IN }, agg_out_streams[] = { OBJ_AGG_OUT }, agg_in_streams[] = { OBJ_AGG_IN };
static char agg_uid[128] = "FrostlineAggregate"; static int agg_live, agg_has_in = 1; static CFDataRef agg_comp;
static const uint32_t out_streams[] = { OBJ_OUT_STREAM }, in_streams[] = { OBJ_IN_STREAM };
static const double rates[] = { 44100.0, 44100.0, 48000.0, 48000.0 };
static const double fsz_range[] = { 14.0, 4096.0 };
static const uint32_t stereo[] = { 1, 2 };
struct abl1 { uint32_t n, pad; uint32_t ch, size; uint64_t data; };
static const struct abl1 cfg_out2 = { 1, 0, 2, 0, 0 }, cfg_in1 = { 1, 0, 1, 0, 0 };
static const uint32_t cfg_none[2] = { 0, 0 };
struct acl { uint32_t tag, bitmap, ndesc; };
static const struct acl layout_stereo = { (101u << 16) | 2, 0, 0 }, layout_mono = { (100u << 16) | 1, 0, 0 };

#define U(sel, sc, v) { sel, sc, T_U32, 0, 0, 0, v, 0 }
#define F(sel, sc, v) { sel, sc, T_F64, 0, 0, v, 0, 0 }
#define A(sel, sc, arr, cnt) { sel, sc, T_AU32, cnt, arr, 0, 0, 0 }
#define AF(sel, sc, arr, cnt) { sel, sc, T_AF64, cnt, arr, 0, 0, 0 }
#define S(sel, sc, str) { sel, sc, T_STR, 0, 0, 0, 0, str }
#define R(sel, sc, ptr, len) { sel, sc, T_RAW, len, ptr, 0, 0, 0 }
#define END { 0, 0, 0, 0, 0, 0, 0, 0 }

static struct prop sys_props[] = {
    U('clas', S_ANY, 'asys'), U('bcls', S_ANY, 'aobj'), U('stdv', S_ANY, 0), S('lnam', S_ANY, "Frostline Audio"), S('lmak', S_ANY, "Frostline"),
    A('dev#', S_ANY, devs, 2) /* count: ndevs */, A('ownd', S_ANY, devs, 2),
    U('dOut', S_ANY, OBJ_OUT), U('sOut', S_ANY, OBJ_OUT), U('dIn ', S_ANY, OBJ_IN),
    A('plg#', S_ANY, empty_list, 0), A('box#', S_ANY, empty_list, 0), A('clk#', S_ANY, empty_list, 0), A('tps#', S_ANY, empty_list, 0),
    A('prs#', S_ANY, empty_list, 0),
    U('vers', S_ANY, 1) /* server version: the client trusts server default devices only when it is non-zero */,
    U('powh', S_ANY, 0), U('inot', S_ANY, 0), U('slep', S_ANY, 0), U('mstm', S_ANY, 0), U('hdmt', S_ANY, 0), U('unld', S_ANY, 0),
    END };
#define DEVICE_COMMON(name, uid) \
    U('clas', S_ANY, 'adev'), U('bcls', S_ANY, 'aobj'), U('stdv', S_ANY, OBJ_SYS), S('lnam', S_ANY, name), S('name', S_ANY, name), \
    S('lmak', S_ANY, "Frostline"), S('uid ', S_ANY, uid), S('muid', S_ANY, uid ".model"), U('tran', S_ANY, 'virt'), \
    U('livn', S_ANY, 1), U('gone', S_ANY, 0), U('hidn', S_ANY, 0), U('clkd', S_ANY, 0), U('hogp', S_ANY, 0xffffffffu), U('ltnc', S_ANY, 0), \
    U('saft', S_ANY, 0), U('nsrt', S_ANY, 0) /* replaced: F64 below */, AF('nsr#', S_ANY, rates, 4), AF('fsz#', S_ANY, fsz_range, 2), \
    U('fsiz', S_ANY, 0) /* dynamic */, U('dflt', S_ANY, 1), U('sflt', S_ANY, 1), U('rclc', S_ANY, 0), U('mute', S_ANY, 0), \
    U('cnfp', S_ANY, 0), A('ctrl', S_ANY, empty_list, 0), { 'ioct', S_ANY, T_PLIST, 0, 0, 0, 0, 0 }
static struct prop out_props[] = {
    DEVICE_COMMON("Frostline Output", "FrostlineOutput"),
    A('stm#', S_OUTP, out_streams, 1), A('stm#', S_INPT, empty_list, 0), A('stm#', S_GLOB, out_streams, 1), A('ownd', S_ANY, out_streams, 1),
    R('cnfg', S_OUTP, &cfg_out2, sizeof cfg_out2), R('cnfg', S_INPT, cfg_none, 8), R('cnfg', S_GLOB, &cfg_out2, sizeof cfg_out2),
    A('dch2', S_ANY, stereo, 2), R('srnd', S_ANY, &layout_stereo, sizeof layout_stereo),
    END };
static struct prop in_props[] = {
    DEVICE_COMMON("Frostline Input", "FrostlineInput"),
    A('stm#', S_INPT, in_streams, 1), A('stm#', S_OUTP, empty_list, 0), A('stm#', S_GLOB, in_streams, 1), A('ownd', S_ANY, in_streams, 1),
    R('cnfg', S_INPT, &cfg_in1, sizeof cfg_in1), R('cnfg', S_OUTP, cfg_none, 8), R('cnfg', S_GLOB, &cfg_in1, sizeof cfg_in1),
    A('dch2', S_ANY, stereo, 2), R('srnd', S_ANY, &layout_mono, sizeof layout_mono),
    END };
#define STREAM_COMMON(owner) U('clas', S_ANY, 'astr'), U('bcls', S_ANY, 'aobj'), U('stdv', S_ANY, owner), U('schn', S_ANY, 1), \
    U('ltnc', S_ANY, 0), U('sact', S_ANY, 1), A('ownd', S_ANY, empty_list, 0)
static struct prop agg_props[] = {
    DEVICE_COMMON("Frostline Aggregate", "FrostlineAggregate"),
    A('stm#', S_OUTP, agg_out_streams, 1), A('stm#', S_INPT, agg_in_streams, 1), A('stm#', S_GLOB, agg_streams, 2), A('ownd', S_ANY, agg_owned, 4), A('agrp', S_ANY, agg_subs, 2), U('amst', S_ANY, 0), { 'acom', S_ANY, T_PLIST, 0, 0, 0, 0, 0 },
    R('cnfg', S_OUTP, &cfg_out2, sizeof cfg_out2), R('cnfg', S_INPT, &cfg_in1, sizeof cfg_in1), R('cnfg', S_GLOB, &cfg_out2, sizeof cfg_out2),
    A('dch2', S_ANY, stereo, 2), R('srnd', S_INPT, &layout_mono, sizeof layout_mono), R('srnd', S_ANY, &layout_stereo, sizeof layout_stereo), A('gdv#', S_ANY, devs, 2),
    END };
static struct prop out_stream_props[] = {
    STREAM_COMMON(OBJ_OUT), U('sdir', S_ANY, 0), U('tstp', S_ANY, 'spkr'), S('lnam', S_ANY, "Frostline Output Stream"),
    R('sfmt', S_ANY, &fmt_out, sizeof fmt_out), R('pft ', S_ANY, &fmt_out, sizeof fmt_out),
    R('sfma', S_ANY, fmts_out, sizeof fmts_out), R('pfta', S_ANY, fmts_out, sizeof fmts_out),
    END };
#define SUB_COMMON(name, uid) U('clas', S_ANY, 'asub'), U('bcls', S_ANY, 'adev'), U('stdv', S_ANY, OBJ_AGG), S('lnam', S_ANY, name), \
    S('uid ', S_ANY, uid), U('xltc', S_ANY, 0), U('xlto', S_ANY, 0), U('drft', S_ANY, 0), U('drfq', S_ANY, 0), U('livn', S_ANY, 1), \
    U('nsrt', S_ANY, 0), AF('nsr#', S_ANY, rates, 4), U('ltnc', S_ANY, 0), U('saft', S_ANY, 0), A('ctrl', S_ANY, empty_list, 0), A('ownd', S_ANY, empty_list, 0)
static struct prop sub_out_props[] = { SUB_COMMON("Frostline Output", "FrostlineOutput"), A('stm#', S_OUTP, agg_out_streams, 1), A('stm#', S_INPT, empty_list, 0),
    A('stm#', S_GLOB, agg_out_streams, 1), END };
static struct prop sub_in_props[] = { SUB_COMMON("Frostline Input", "FrostlineInput"), A('stm#', S_INPT, agg_in_streams, 1), A('stm#', S_OUTP, empty_list, 0),
    A('stm#', S_GLOB, agg_in_streams, 1), END };
static struct prop agg_out_stream_props[] = {
    STREAM_COMMON(OBJ_AGG), U('sdir', S_ANY, 0), U('tstp', S_ANY, 'spkr'), S('lnam', S_ANY, "Frostline Aggregate Output"),
    R('sfmt', S_ANY, &fmt_out, sizeof fmt_out), R('pft ', S_ANY, &fmt_out, sizeof fmt_out),
    R('sfma', S_ANY, fmts_out, sizeof fmts_out), R('pfta', S_ANY, fmts_out, sizeof fmts_out),
    END };
static struct prop agg_in_stream_props[] = {
    STREAM_COMMON(OBJ_AGG), U('sdir', S_ANY, 1), U('tstp', S_ANY, 'micr'), S('lnam', S_ANY, "Frostline Aggregate Input"),
    R('sfmt', S_ANY, &fmt_in, sizeof fmt_in), R('pft ', S_ANY, &fmt_in, sizeof fmt_in),
    R('sfma', S_ANY, fmts_in, sizeof fmts_in), R('pfta', S_ANY, fmts_in, sizeof fmts_in),
    END };
static struct prop in_stream_props[] = {
    STREAM_COMMON(OBJ_IN), U('sdir', S_ANY, 1), U('tstp', S_ANY, 'micr'), S('lnam', S_ANY, "Frostline Input Stream"),
    R('sfmt', S_ANY, &fmt_in, sizeof fmt_in), R('pft ', S_ANY, &fmt_in, sizeof fmt_in),
    R('sfma', S_ANY, fmts_in, sizeof fmts_in), R('pfta', S_ANY, fmts_in, sizeof fmts_in),
    END };

/* IO contexts (one per CreateIOContext), ids from 100 */
#define IOCTX_BASE 100
#define IOCTX_MAX 32
struct ioctx { int used; uint32_t dev, wire; char desc[512];
    mach_port_t client_port, work_port, mem_entry, control_port, wg_port; vm_address_t mem; vm_size_t mem_size; uint32_t ring_frames;
    volatile int run; pthread_t thr; uint64_t cycles, frames, nonzero, late; FILE *wav; uint64_t wav_bytes;
    uint64_t dbg_t0, dbg_s0, dbg_c0, dbg_max_late; };   /* lab 2 C83: audio-clock diagnostic */
static struct ioctx ioctxs[IOCTX_MAX];
static struct prop ioctx_props[] = {
    U('clas', S_ANY, 'ioct'), U('bcls', S_ANY, 'aobj'), U('stdv', S_ANY, OBJ_SYS), A('ownd', S_ANY, empty_list, 0), A('ctrl', S_ANY, empty_list, 0),
    U('fsiz', S_ANY, 0) /* dynamic */, U('nsrt', S_ANY, 0) /* dynamic F64 */, AF('fsz#', S_ANY, fsz_range, 2), U('ltnc', S_ANY, 0), U('saft', S_ANY, 0),
    U('goin', S_ANY, 0),
    END };
/* Aggregate objects get fresh wire ids per aggregate (MEASURED lab 2 t30: the client caches an object's class and lists by id;
 * when PlayAndRecord built a second aggregate (input + output) under the first one's id, its cached output-only shape never
 * matched the new composition, the client destroyed and rebuilt it 10 times, and AudioQueueStart failed -66680). Internally
 * the aggregate is still OBJ_AGG..OBJ_SUB_IN; wire ids are AGG_WIRE + 8 * generation + offset; an older generation's ids are
 * dead objects. */
#define AGG_WIRE 1000u
static uint32_t agg_gen;
static uint32_t wire_id(uint32_t i) { return i >= OBJ_AGG && i <= OBJ_SUB_IN ? AGG_WIRE + 8 * agg_gen + (i - OBJ_AGG) : i; }
static uint32_t unwire_id(uint32_t w) {
    if (w < AGG_WIRE || w >= AGG_WIRE + 8 * 4096) return w;   /* idempotent: internal ids pass (the wire never carries 6..10) */
    uint32_t g = (w - AGG_WIRE) / 8, k = (w - AGG_WIRE) % 8;
    return g == agg_gen && k <= OBJ_SUB_IN - OBJ_AGG ? OBJ_AGG + k : 0xffffff00u;
}
/* lab 2 t126: context ids are never reused. coreaudiod hands out a fresh object id per CreateIOContext; the client keys its
 * HALC_ProxyIOContext objects by id and still holds the destroyed one for a while. When this server gave a new context the id
 * of one the client had just destroyed (slot reuse: Delta's AVAudioSession deactivation destroys 103 and creates "102" again),
 * the client never called the AudioQueue's IOProc on the new context (MEASURED: no AllocateWorkgroup, 1408 cycles answered),
 * and AQMEIO_HAL::HandleDefaultDeviceChange -> StartIO_Sync -> AwaitIOCycle waited out its fixed 15 s timeout on the main
 * thread. Slots are still reused; wire ids skip the aggregate range (AGG_WIRE..). */
static uint32_t ioctx_next = IOCTX_BASE;
static struct ioctx *ioctx_of(uint32_t obj) {
    for (int i = 0; i < IOCTX_MAX; i++) if (ioctxs[i].used && ioctxs[i].wire == obj) return &ioctxs[i];
    return NULL;
}
static int is_ioctx(uint32_t obj) { return obj >= IOCTX_BASE && ioctx_of(obj) != NULL; }
static struct prop *obj_props(uint32_t obj) {
    obj = unwire_id(obj);
    if (is_ioctx(obj)) return ioctx_props;
    switch (obj) { case OBJ_SYS: return sys_props; case OBJ_OUT: return out_props; case OBJ_IN: return in_props;
    case OBJ_OUT_STREAM: return out_stream_props; case OBJ_IN_STREAM: return in_stream_props;
    case OBJ_AGG: return agg_live ? agg_props : NULL; case OBJ_AGG_OUT: return agg_live ? agg_out_stream_props : NULL; case OBJ_AGG_IN: return agg_live && agg_has_in ? agg_in_stream_props : NULL;
    case OBJ_SUB_OUT: return agg_live ? sub_out_props : NULL; case OBJ_SUB_IN: return agg_live && agg_has_in ? sub_in_props : NULL; } return NULL;
}
static uint32_t obj_class(uint32_t obj) {
    obj = unwire_id(obj);
    switch (obj) { case OBJ_SYS: return 'asys'; case OBJ_OUT: case OBJ_IN: return 'adev'; case OBJ_OUT_STREAM: case OBJ_IN_STREAM: return 'astr';
    case OBJ_AGG: return agg_live ? 'aagg' : 0; case OBJ_AGG_OUT: case OBJ_AGG_IN: return agg_live ? 'astr' : 0; case OBJ_SUB_OUT: case OBJ_SUB_IN: return agg_live ? 'asub' : 0; } return is_ioctx(obj) ? 'ioct' : 0;
}

/* a property value, resolved (dynamic ones filled in) */
struct val { int type; uint32_t u; double f; const void *p; uint32_t n; const char *s; };
static int grid_lookup(uint32_t obj, uint32_t scope, struct val *v);
static int lookup(uint32_t obj, uint32_t sel, uint32_t scope, struct val *v) {
    obj = unwire_id(obj);
    struct prop *t = obj_props(obj);
    if (!t) return ERR_BAD_OBJECT;
    if (sel == 'grid' && is_ioctx(obj)) return grid_lookup(obj, scope, v);
    struct prop *hit = NULL;
    for (struct prop *p = t; p->sel; p++) if (p->sel == sel && (p->scope == S_ANY || p->scope == scope || scope == FCC('*','*','*','*'))) { hit = p; break; }
    if (!hit) return ERR_UNKNOWN_PROP;
    memset(v, 0, sizeof *v); v->type = hit->type; v->u = hit->u; v->f = hit->f; v->p = hit->p; v->n = hit->n; v->s = hit->s;
    if (sel == 'nsrt') { v->type = T_F64; v->f = rate; }
    if (sel == 'fsiz') v->u = frame_size;
    if (sel == 'gone' && !notify_on) return ERR_UNKNOWN_PROP;
    if (sel == 'goin' || sel == 'gone') v->u = is_ioctx(obj) ? (uint32_t)ioctx_of(obj)->run : obj == OBJ_IN ? running_in : running_out;
    if (obj == OBJ_SYS && (sel == 'dOut' || sel == 'sOut' || sel == 'dIn ')) v->u = wire_id(sel == 'dOut' ? def_out : sel == 'sOut' ? def_sys : def_in);
    if ((sel == 'dev#' || sel == 'ownd') && obj == OBJ_SYS) v->n = ndevs;
    if (sel == 'dIn ' && obj == OBJ_SYS && no_input) v->u = 0;
    if (sel == 'uid ' && obj == OBJ_AGG) v->s = agg_uid;
    if (obj == OBJ_AGG && !agg_has_in) {   /* output-only composition: drop the input stream and sub-device */
        static const uint32_t out_owned[] = { OBJ_AGG_OUT, OBJ_SUB_OUT };
        if (sel == 'stm#' && scope == S_INPT) v->n = 0;
        else if (sel == 'stm#') { v->p = agg_out_streams; v->n = 1; }
        else if (sel == 'ownd') { v->p = out_owned; v->n = 2; }
        else if (sel == 'agrp') v->n = 1;
        else if (sel == 'cnfg' && scope == S_INPT) { v->p = cfg_none; v->n = 8; }
    }
    if (sel == 'stdv' && v->type == T_U32) v->u = wire_id(v->u);
    if ((sel == 'dev#' || sel == 'ownd' || sel == 'stm#' || sel == 'agrp') && v->type == T_AU32 && v->n) {   /* object lists on the wire */
        static uint32_t ids[16]; uint32_t n = v->n < 16 ? v->n : 16;
        for (uint32_t i = 0; i < n; i++) ids[i] = wire_id(((const uint32_t *)v->p)[i]);
        v->p = ids; v->n = n;
    }
    return 0;
}
/* 'grid' on an IO context: one 56-byte record per stream of the scope: {stream id, 1, start channel, 0} + the ASBD */
struct grid_rec { uint32_t stream, active, start_ch, pad; struct asbd f; };
static struct grid_rec grid_out, grid_in;
static int grid_lookup(uint32_t obj, uint32_t scope, struct val *v) {
    uint32_t dev = ioctx_of(obj)->dev; memset(v, 0, sizeof *v); v->type = T_RAW;
    grid_out = (struct grid_rec){ OBJ_OUT_STREAM, 1, 1, 0, fmt_out }; grid_in = (struct grid_rec){ OBJ_IN_STREAM, 1, 1, 0, fmt_in };
    if (dev == OBJ_AGG) { grid_out.stream = wire_id(OBJ_AGG_OUT); grid_in.stream = wire_id(OBJ_AGG_IN); }
    if (scope == S_OUTP && (dev == OBJ_OUT || dev == OBJ_AGG)) { v->p = &grid_out; v->n = sizeof grid_out; }
    else if (scope == S_INPT && (dev == OBJ_IN || (dev == OBJ_AGG && agg_has_in))) { v->p = &grid_in; v->n = sizeof grid_in; }
    else { v->p = empty_list; v->n = 0; }
    return 0;
}

/* ---- MIG plumbing ---- */
#pragma pack(push, 4)
typedef struct { mach_msg_header_t h; NDR_record_t ndr; kern_return_t ret; } r_ret;
typedef struct { mach_msg_header_t h; NDR_record_t ndr; kern_return_t ret; uint32_t v; } r_u32;
typedef struct { mach_msg_header_t h; NDR_record_t ndr; kern_return_t ret; double v; } r_f64;
typedef struct { mach_msg_header_t h; mach_msg_body_t b; mach_msg_ool_descriptor_t d; NDR_record_t ndr; uint32_t cnt; } r_ool;
typedef struct { mach_msg_header_t h; mach_msg_body_t b; mach_msg_port_descriptor_t d; NDR_record_t ndr; uint32_t cls, base; } r_info;
typedef struct { mach_msg_header_t h; NDR_record_t ndr; uint32_t obj, sel, scope, elem; } q_addr;   /* simple property request */
#pragma pack(pop)

static void send_reply(mach_msg_header_t *in, mach_msg_header_t *r, mach_msg_size_t size, int complex) {
    if (!MACH_PORT_VALID(in->msgh_remote_port)) return;   /* no reply port: nothing to answer */
    r->msgh_bits = MACH_MSGH_BITS(MACH_MSGH_BITS_REMOTE(in->msgh_bits), 0) | (complex ? MACH_MSGH_BITS_COMPLEX : 0);
    r->msgh_remote_port = in->msgh_remote_port; r->msgh_local_port = MACH_PORT_NULL; r->msgh_size = size; r->msgh_id = in->msgh_id + 100;
    r->msgh_voucher_port = MACH_PORT_NULL;
    kern_return_t kr = mach_msg(r, MACH_SEND_MSG | MACH_SEND_TIMEOUT, size, 0, MACH_PORT_NULL, 2000, MACH_PORT_NULL);
    if (kr) LOG("send id=%d kr=%#x\n", r->msgh_id, kr);
    in->msgh_remote_port = MACH_PORT_NULL;
}
static void reply_ret(mach_msg_header_t *in, kern_return_t ret) {
    r_ret r; memset(&r, 0, sizeof r); r.ndr = NDR_record; r.ret = ret; send_reply(in, &r.h, sizeof r, 0);
}
static void reply_u32(mach_msg_header_t *in, uint32_t v) {
    r_u32 r; memset(&r, 0, sizeof r); r.ndr = NDR_record; r.v = v; send_reply(in, &r.h, sizeof r, 0);
}
static void reply_f64(mach_msg_header_t *in, double v) {
    r_f64 r; memset(&r, 0, sizeof r); r.ndr = NDR_record; r.v = v; send_reply(in, &r.h, sizeof r, 0);
}
static void reply_ool(mach_msg_header_t *in, const void *p, uint32_t len, uint32_t cnt) {
    static const char z[16]; r_ool r; memset(&r, 0, sizeof r);
    r.b.msgh_descriptor_count = 1;
    r.d.address = (void *)(len ? p : z); r.d.size = len; r.d.deallocate = 0; r.d.copy = MACH_MSG_VIRTUAL_COPY; r.d.type = MACH_MSG_OOL_DESCRIPTOR;
    r.ndr = NDR_record; r.cnt = cnt; send_reply(in, &r.h, sizeof r, 1);
}
static void reply_info(mach_msg_header_t *in, uint32_t cls, uint32_t base) {
    r_info r; memset(&r, 0, sizeof r);
    r.b.msgh_descriptor_count = 1;
    r.d.name = srv; r.d.disposition = MACH_MSG_TYPE_MAKE_SEND; r.d.type = MACH_MSG_PORT_DESCRIPTOR;
    r.ndr = NDR_record; r.cls = cls; r.base = base; send_reply(in, &r.h, sizeof r, 1);
}

static UniChar *utf16(const char *s, uint32_t *n) {
    size_t l = strlen(s); UniChar *u = calloc(l + 1, sizeof(UniChar));
    for (size_t i = 0; i < l; i++) u[i] = (unsigned char)s[i];
    *n = (uint32_t)l; return u;
}

static void prop_log(const char *what, const q_addr *q, int err) {
    char a[5], b[5]; LOG("%s obj=%u sel=%s scope=%s elem=%u -> %s%d\n", what, q->obj, fcc(q->sel, a), fcc(q->scope, b), q->elem,
                        err ? "err " : "ok ", err);
}

/* ---- C81: server -> client notifications ---- */
static mach_port_t notify_port;   /* send right to the client's HALB_MIGClient port, from System_Open */
/* EXPERIMENT (lab 2 t32): opt-in with FROSTLINE_CHILD_ENV_FL_AUDIO_NOTIFY=1. With it on, CompatProbe services'
 * quicklook.preview-controller timed out in 3 of 4 chains (0 of 4 off); cause not found. Off = the C79 behaviour. */
static pthread_mutex_t notify_lock = PTHREAD_MUTEX_INITIALIZER;
static unsigned long notify_sent, notify_failed;
struct paddr { uint32_t sel, scope, elem; };
/* Object_PropertyListener (1010500): complex, one OOL descriptor of n AudioObjectPropertyAddress (12 bytes each), NDR, object id,
 * n; msgh_size 60 (the client stub checks size 0x3c, the descriptor type and n == size / 12). A simpleroutine: no reply. */
static void notify(uint32_t obj, const struct paddr *a, uint32_t n) {
    pthread_mutex_lock(&notify_lock);
    kern_return_t kr = MACH_SEND_INVALID_DEST;
    if (notify_port) {
        #pragma pack(push, 4)
        struct { mach_msg_header_t h; mach_msg_body_t b; mach_msg_ool_descriptor_t d; NDR_record_t ndr; uint32_t obj, n; } m;
        #pragma pack(pop)
        memset(&m, 0, sizeof m);
        m.h.msgh_bits = MACH_MSGH_BITS_COMPLEX | MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND, 0); m.h.msgh_size = sizeof m;
        m.h.msgh_remote_port = notify_port; m.h.msgh_id = 1010500; m.b.msgh_descriptor_count = 1;
        m.d.address = (void *)a; m.d.size = n * (uint32_t)sizeof *a; m.d.deallocate = 0; m.d.copy = MACH_MSG_VIRTUAL_COPY; m.d.type = MACH_MSG_OOL_DESCRIPTOR;
        m.ndr = NDR_record; m.obj = wire_id(obj); m.n = n;
        kr = mach_msg(&m.h, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof m, 0, MACH_PORT_NULL, 100, MACH_PORT_NULL);
        if (kr == MACH_SEND_INVALID_DEST || kr == MACH_SEND_INVALID_RIGHT) { mach_port_deallocate(mach_task_self(), notify_port); notify_port = MACH_PORT_NULL; }
    }
    if (kr) notify_failed++; else notify_sent++;
    pthread_mutex_unlock(&notify_lock);
    char a4[5]; LOG("notify obj=%u sel=%s n=%u kr=%#x sent=%lu failed=%lu\n", wire_id(obj), fcc(a[0].sel, a4), n, kr, notify_sent, notify_failed);
}
static void notify1(uint32_t obj, uint32_t sel) { struct paddr a = { sel, S_GLOB, 0 }; notify(obj, &a, 1); }
static void notify_running(uint32_t dev) {   /* 'goin' and 'gone' of a device whose running state changed */
    struct paddr a[2] = { { 'goin', S_GLOB, 0 }, { 'gone', S_GLOB, 0 } }; notify(dev, a, 2);
}

static void handle_get(mach_msg_header_t *in, int id) {
    const q_addr *q = (const q_addr *)in;
    struct val v; int err = lookup(q->obj, q->sel, q->scope, &v);
    static const char *names[] = { [16] = "get-u32", [17] = "get-u32-q", [18] = "get-u32-qstr", [19] = "get-au32", [21] = "get-str",
        [22] = "get-str-q", [23] = "get-f32", [24] = "get-f32-q", [25] = "get-f64", [26] = "get-af64", [27] = "get-plist", [28] = "get-url", [55] = "get-ai64" };
    int k = id - 1010000;
    if (in->msgh_id == 1010020 || in->msgh_id == 1010022 && 0) {   /* DAI32 with an array qualifier (OOL): fields shifted by the descriptor */
        const uint8_t *b = (const uint8_t *)in; q_addr q2; memcpy(&q2.obj, b + 52, 16); q = &q2;
        const mach_msg_ool_descriptor_t *d = (const mach_msg_ool_descriptor_t *)(b + 28);
        uint32_t qual[16] = {0}, nq = d->size / 4; if (nq > 16) nq = 16; if (d->address) memcpy(qual, d->address, nq * 4);
        err = lookup(q->obj, q->sel, q->scope, &v);
        char a[5], c[5]; LOG("get-au32-qau32 obj=%u sel=%s q0=%s n=%u -> %d\n", q->obj, fcc(q->sel, a), fcc(qual[0], c), nq, err);
        if (err) { reply_ret(in, err); return; }
        if (q->sel == 'ownd' && nq) {   /* owned objects filtered by class */
            uint32_t outv[8], n = 0;
            for (uint32_t i = 0; v.type == T_AU32 && i < v.n && n < 8; i++) { uint32_t o = ((const uint32_t *)v.p)[i], cl = obj_class(o);
                for (uint32_t j = 0; j < nq; j++) if (qual[j] == cl || (qual[j] == 'astr' && cl == 'astr')) { outv[n++] = o; break; } }
            reply_ool(in, outv, n * 4, n); return;
        }
        if (v.type == T_AU32) reply_ool(in, v.p, v.n * 4, v.n); else reply_ret(in, ERR_BAD_SIZE);
        return;
    }
    if (in->msgh_id == 1010018) {   /* qualifier = CFString (OOL utf16): obj fields shifted by the descriptor */
        const uint8_t *b = (const uint8_t *)in; q_addr q2; memcpy(&q2.obj, b + 52, 16); q = &q2;
        const mach_msg_ool_descriptor_t *d = (const mach_msg_ool_descriptor_t *)(b + 28);
        char uid[128] = ""; const UniChar *u = d->address; uint32_t n = d->size / 2; if (n > 127) n = 127;
        for (uint32_t i = 0; u && i < n; i++) uid[i] = (char)u[i];
        uint32_t found = 0;
        if (q->sel == 'uidd' || q->sel == 'duid') { if (!strcmp(uid, "FrostlineOutput")) found = OBJ_OUT; else if (!strcmp(uid, "FrostlineInput")) found = OBJ_IN; else if (agg_live && !strcmp(uid, agg_uid)) found = wire_id(OBJ_AGG); }
        char a[5]; LOG("get-u32-qstr obj=%u sel=%s uid=%s -> %u\n", q->obj, fcc(q->sel, a), uid, found);
        if (found || q->sel == 'uidd' || q->sel == 'duid') reply_u32(in, found); else reply_ret(in, ERR_UNKNOWN_PROP);
        return;
    }
    prop_log(names[k] ? names[k] : "get", q, err);
    if (err) { reply_ret(in, err); return; }
    switch (k) {
    case 16: case 17:
        if (v.type == T_U32) reply_u32(in, v.u);
        else if (v.type == T_RAW && v.n == 4) reply_u32(in, *(const uint32_t *)v.p);
        else reply_ret(in, ERR_BAD_SIZE);
        return;
    case 23: case 24: { float f = (float)(v.type == T_F64 ? v.f : v.u); uint32_t w; memcpy(&w, &f, 4); reply_u32(in, w); return; }
    case 25: reply_f64(in, v.type == T_F64 ? v.f : v.u); return;
    case 19: if (v.type == T_AU32) reply_ool(in, v.p, v.n * 4, v.n); else if (v.type == T_U32) reply_ool(in, &v.u, 4, 1); else reply_ret(in, ERR_BAD_SIZE); return;
    case 26: if (v.type == T_AF64) reply_ool(in, v.p, v.n * 8, v.n); else if (v.type == T_F64) reply_ool(in, &v.f, 8, 1); else reply_ret(in, ERR_BAD_SIZE); return;
    case 21: case 22: case 28:
        if (v.type == T_STR) { uint32_t n; UniChar *u = utf16(v.s, &n); reply_ool(in, u, n * 2, n); free(u); }
        else reply_ret(in, ERR_BAD_SIZE);
        return;
    case 27: if (q->sel == 'acom' && agg_comp) { reply_ool(in, CFDataGetBytePtr(agg_comp), (uint32_t)CFDataGetLength(agg_comp), (uint32_t)CFDataGetLength(agg_comp)); return; }
    {   /* plist: a device's 'ioct' = its IO context description, sent back by CreateIOContext */
        const void *k[1] = { CFSTR("device") }; CFStringRef au = CFStringCreateWithCString(NULL, agg_uid, kCFStringEncodingUTF8);
        uint32_t qo = unwire_id(q->obj);
        const void *vv[1] = { qo == OBJ_IN ? CFSTR("FrostlineInput") : qo == OBJ_AGG ? au : CFSTR("FrostlineOutput") };
        CFDictionaryRef d = CFDictionaryCreate(NULL, k, vv, qo == OBJ_IN || qo == OBJ_OUT || qo == OBJ_AGG ? 1 : 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
        CFDataRef data = CFPropertyListCreateData(NULL, d, kCFPropertyListBinaryFormat_v1_0, 0, NULL);
        reply_ool(in, CFDataGetBytePtr(data), (uint32_t)CFDataGetLength(data), (uint32_t)CFDataGetLength(data)); CFRelease(data); CFRelease(d); CFRelease(au); return;
    }
    }
    reply_ret(in, ERR_UNSUPPORTED);
}

static void handle_get_raw(mach_msg_header_t *in) {   /* 1010015: OOL in/out buffer, NDR, obj, sel, scope, elem, size */
    const uint8_t *b = (const uint8_t *)in; q_addr q; memcpy(&q.obj, b + 52, 16); uint32_t want; memcpy(&want, b + 68, 4);
    struct val v; int err = lookup(q.obj, q.sel, q.scope, &v);
    prop_log("get-raw", &q, err);
    if (err) { reply_ret(in, err); return; }
    uint8_t buf[256]; uint32_t n = 0;
    if (v.type == T_RAW) { n = v.n; memcpy(buf, v.p, n < sizeof buf ? n : sizeof buf); }
    else if (v.type == T_U32) { n = 4; memcpy(buf, &v.u, 4); }
    else if (v.type == T_F64) { n = 8; memcpy(buf, &v.f, 8); }
    else if (v.type == T_AU32 || v.type == T_AF64) { n = v.n * (v.type == T_AU32 ? 4 : 8); if (n > sizeof buf) n = sizeof buf; memcpy(buf, v.p, n); }
    if (want && n > want) n = want;
    reply_ool(in, buf, n, n);
}

/* C81: a client sets a default device (system 'dOut', 'sOut', 'dIn '). Returns 1 when it replied. */
static int set_default(mach_msg_header_t *in, uint32_t obj, uint32_t sel, uint32_t v) {
    if (!notify_on || unwire_id(obj) != OBJ_SYS || (sel != 'dOut' && sel != 'sOut' && sel != 'dIn ')) return 0;
    uint32_t d = unwire_id(v), *slot = sel == 'dOut' ? &def_out : sel == 'sOut' ? &def_sys : &def_in;
    int ok = sel == 'dIn ' ? (d == OBJ_IN || (d == OBJ_AGG && agg_live && agg_has_in)) : (d == OBJ_OUT || (d == OBJ_AGG && agg_live));
    char a[5]; LOG("set-default sel=%s dev=%u ok=%d changed=%d\n", fcc(sel, a), v, ok, ok && *slot != d);
    if (!ok) { reply_ret(in, ERR_BAD_OBJECT); return 1; }
    int changed = *slot != d; *slot = d; reply_ret(in, 0);
    if (changed) notify1(OBJ_SYS, sel);
    return 1;
}
static void handle_set(mach_msg_header_t *in) {
    const q_addr *q = (const q_addr *)in; char a[5];
    if (in->msgh_id == 1010030) {   /* set u32: obj sel scope elem value */
        uint32_t v; memcpy(&v, (const uint8_t *)in + 48, 4);
        if (q->sel == 'fsiz' && v >= 14 && v <= 4096) frame_size = v;
        LOG("set-u32 obj=%u sel=%s v=%u\n", q->obj, fcc(q->sel, a), v);
        if (set_default(in, q->obj, q->sel, v)) return;
    } else if (in->msgh_id == 1010032) {
        double d; memcpy(&d, (const uint8_t *)in + 48, 8);
        LOG("set-f64 obj=%u sel=%s v=%g\n", q->obj, fcc(q->sel, a), d);
    } else if (in->msgh_id == 1010046) {   /* set with OOL data: obj sel scope elem after the descriptor (e.g. 'guse' stream usage) */
        const uint8_t *b = (const uint8_t *)in; uint32_t f[4]; memcpy(f, b + 52, 16); const mach_msg_ool_descriptor_t *d = (const mach_msg_ool_descriptor_t *)(b + 28);
        char c4[5], s4[5]; LOG("set-raw obj=%u sel=%s scope=%s size=%u\n", f[0], fcc(f[1], c4), fcc(f[2], s4), d->size);
    } else if (in->msgh_id == 1010029 && in->msgh_size >= 92) {   /* C81: generic set (MEASURED stub layout): OOL qualifier at 28, OOL data
         * at 44 (size at 56), NDR, obj 68, selector 72, scope 76, element 80, qualifier size 84, data size 88 */
        const uint8_t *b = (const uint8_t *)in; uint32_t f[3]; memcpy(f, b + 68, 12);
        const mach_msg_ool_descriptor_t *d = (const mach_msg_ool_descriptor_t *)(b + 44);
        char c4[5]; LOG("set obj=%u sel=%s data=%u\n", f[0], fcc(f[1], c4), d->size);
        uint32_t v; if (d->size == 4 && d->address) { memcpy(&v, d->address, 4); if (set_default(in, f[0], f[1], v)) return; }
    } else LOG("set id=%d size=%u\n", in->msgh_id, in->msgh_size);
    reply_ret(in, 0);
}


/* ---- IO: the port-message cycle (System_Open 1010037 protocol) ----
 * Shared memory (POSIX shm "AudioIO%X", mapped by the client): page 0 = the status page (below); page 1 = buffer table
 * {u32 n_out, n_out sizes, u32 n_in, n_in sizes}; then the stream IO buffers (output first). The client renders each cycle
 * into the start of its stream buffer. */
#define SHM_PAGE 0x4000
static const char *sink_dir;
static uint64_t ns_now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return (uint64_t)t.tv_sec * 1000000000ull + (uint64_t)t.tv_nsec; }
static void wav_header(FILE *f, uint32_t ch, uint32_t rate_hz, uint32_t data_bytes) {
    uint32_t v; uint16_t h; fseek(f, 0, SEEK_SET);
    fwrite("RIFF", 1, 4, f); v = 36 + data_bytes; fwrite(&v, 4, 1, f); fwrite("WAVEfmt ", 1, 8, f); v = 16; fwrite(&v, 4, 1, f);
    h = 3; fwrite(&h, 2, 1, f); h = (uint16_t)ch; fwrite(&h, 2, 1, f); v = rate_hz; fwrite(&v, 4, 1, f); v = rate_hz * ch * 4; fwrite(&v, 4, 1, f);
    h = (uint16_t)(ch * 4); fwrite(&h, 2, 1, f); h = 32; fwrite(&h, 2, 1, f); fwrite("data", 1, 4, f); v = data_bytes; fwrite(&v, 4, 1, f);
    fseek(f, 0, SEEK_END);
}
/* ---- lab 2 C109: the device's mixed output, on the device clock (default on; LINUX_DISPLAY_AUDIO_CAPTURE = a directory) ----
 * One 16-bit stereo WAV per launch, `<dir>/device.wav`, and a sidecar `<dir>/device.json`. File frame n is device frame n:
 * device time = (mach_absolute_time - epoch) at the device rate, with the epoch taken at the first output StartIO. Each
 * completed client cycle is mixed in at its OUTPUT sample time (the +0xe0 AudioTimeStamp the client rendered for: the
 * context's anchor host time maps that sample to a host time, so a sound an app schedules at host time T lands at file frame
 * (T - epoch) * rate). Contexts that run at once (AudioQueue's aggregate + AURemoteIO) add into one ring; frames older than
 * the device's now minus MIX_HOLD are written out (silence where nothing played: the timeline stays exact).
 *   - A cycle the client returns more than 10 periods late makes the server skip its sample clock ahead; the skipped
 *     frames are silence in the file and are counted as underruns (frames + events) in the sidecar.
 *   - Clocks: the IO cycle paces and stamps on mach_absolute_time / CLOCK_MONOTONIC inside the device, so under a scaled
 *     device clock (`--time-scale N`, lab 3) the cycle runs on app time and the file still plays back at app speed (I).
 *   - The sidecar records the epoch on the device clocks (mach, CLOCK_MONOTONIC, CLOCK_REALTIME) so a recording stamped on
 *     any of them can be muxed; it is rewritten about once a second, the WAV header too (a killed session stays readable).
 *   - Size: 192 kB/s; LINUX_DISPLAY_AUDIO_CAPTURE_MAX_S (default 3600) stops writing after that many seconds. */
#define MIX_RING 131072u    /* frames (2.7 s at 48 kHz); power of two */
#define MIX_HOLD 0.25       /* seconds behind the device's now before a frame is final */
#define MIX_CTXLOG 32
static struct mixer {
    pthread_mutex_t mu; const char *dir; int failed; FILE *f; double rate; uint64_t max_frames;
    uint64_t epoch, epoch_mono_ns, epoch_real_ns; mach_timebase_info_data_t tb;
    float ring[MIX_RING * 2]; uint64_t base, hi;   /* ring holds device frames [base, base + MIX_RING); base = frames in the file */
    uint64_t underruns, underrun_frames, dropped_late_frames, clipped, nonzero_frames, last_meta_ns;
    struct { int ctx; uint64_t first, last, cycles, skips; } ctxlog[MIX_CTXLOG]; int nctx, active;
} mix = { .mu = PTHREAD_MUTEX_INITIALIZER };
static void wav16_header(FILE *f, uint32_t rate_hz, uint64_t frames) {
    uint32_t data = (uint32_t)(frames * 4 > 0xffffff00ull ? 0xffffff00ull : frames * 4), v; uint16_t h; fseek(f, 0, SEEK_SET);
    fwrite("RIFF", 1, 4, f); v = 36 + data; fwrite(&v, 4, 1, f); fwrite("WAVEfmt ", 1, 8, f); v = 16; fwrite(&v, 4, 1, f);
    h = 1; fwrite(&h, 2, 1, f); h = 2; fwrite(&h, 2, 1, f); v = rate_hz; fwrite(&v, 4, 1, f); v = rate_hz * 4; fwrite(&v, 4, 1, f);
    h = 4; fwrite(&h, 2, 1, f); h = 16; fwrite(&h, 2, 1, f); fwrite("data", 1, 4, f); fwrite(&data, 4, 1, f);
    fseek(f, 0, SEEK_END);
}
static uint64_t mix_now_frame(void) {   /* the device's current frame on the capture timeline */
    uint64_t t = mach_absolute_time(); if (t < mix.epoch) return 0;
    return (uint64_t)((double)(t - mix.epoch) * mix.tb.numer / mix.tb.denom * mix.rate / 1e9);
}
static void mix_meta(int final) {   /* caller holds mu */
    char path[300], tmp[310]; snprintf(path, sizeof path, "%s/device.json", mix.dir); snprintf(tmp, sizeof tmp, "%s.tmp", path);
    FILE *j = fopen(tmp, "w"); if (!j) return;
    fprintf(j, "{\"format\": \"s16le\", \"rate\": %.0f, \"channels\": 2, \"file\": \"device.wav\", \"frames\": %llu, \"seconds\": %.3f, \"complete\": %s,\n",
            mix.rate, (unsigned long long)mix.base, mix.base / mix.rate, final ? "true" : "false");
    fprintf(j, " \"clock\": \"device\", \"epoch\": {\"mach\": %llu, \"timebase\": [%u, %u], \"monotonic_ns\": %llu, \"realtime_ns\": %llu},\n",
            (unsigned long long)mix.epoch, mix.tb.numer, mix.tb.denom, (unsigned long long)mix.epoch_mono_ns, (unsigned long long)mix.epoch_real_ns);
    fprintf(j, " \"underruns\": %llu, \"underrun_frames\": %llu, \"dropped_late_frames\": %llu, \"clipped_samples\": %llu, \"nonzero_frames\": %llu, \"max_frames\": %llu,\n",
            (unsigned long long)mix.underruns, (unsigned long long)mix.underrun_frames, (unsigned long long)mix.dropped_late_frames,
            (unsigned long long)mix.clipped, (unsigned long long)mix.nonzero_frames, (unsigned long long)mix.max_frames);
    fprintf(j, " \"io_sessions\": [");
    for (int i = 0; i < mix.nctx && i < MIX_CTXLOG; i++)
        fprintf(j, "%s{\"ctx\": %d, \"first_frame\": %llu, \"last_frame\": %llu, \"cycles\": %llu, \"skips\": %llu}", i ? ", " : "", mix.ctxlog[i].ctx,
                (unsigned long long)mix.ctxlog[i].first, (unsigned long long)mix.ctxlog[i].last, (unsigned long long)mix.ctxlog[i].cycles, (unsigned long long)mix.ctxlog[i].skips);
    fprintf(j, "]}\n"); fclose(j); rename(tmp, path);
}
static void mix_flush_to(uint64_t upto) {   /* caller holds mu: write device frames [base, upto) and free their ring slots */
    if (!mix.f) return;
    if (upto > mix.max_frames) upto = mix.max_frames;
    int16_t out[1024 * 2];
    while (mix.base < upto) {
        uint32_t n = 0;
        while (n < 1024 && mix.base + n < upto) {
            uint32_t s = (uint32_t)((mix.base + n) & (MIX_RING - 1)); int nz = 0;
            for (int ch = 0; ch < 2; ch++) {
                float x = mix.ring[2 * s + ch]; mix.ring[2 * s + ch] = 0.0f; if (x != 0.0f) nz = 1;
                if (x > 1.0f) { x = 1.0f; mix.clipped++; } else if (x < -1.0f) { x = -1.0f; mix.clipped++; }
                out[2 * n + ch] = (int16_t)lrintf(x * 32767.0f);
            }
            mix.nonzero_frames += nz; n++;
        }
        fwrite(out, 4, n, mix.f); mix.base += n;
    }
    uint64_t now = ns_now();
    if (now - mix.last_meta_ns >= 1000000000ull) { mix.last_meta_ns = now; wav16_header(mix.f, (uint32_t)mix.rate, mix.base); fflush(mix.f); mix_meta(0); }
}
static int mix_open(void) {   /* caller holds mu; the first output StartIO */
    if (mix.f) return 1;
    if (!mix.dir || mix.failed) return 0;
    char path[300]; mkdir(mix.dir, 0755); snprintf(path, sizeof path, "%s/device.wav", mix.dir);
    mix.f = fopen(path, "wb+"); if (!mix.f) { mix.failed = 1; LOG("capture %s errno=%d\n", path, errno); return 0; }
    struct timespec m, r; mach_timebase_info(&mix.tb); mix.epoch = mach_absolute_time();
    clock_gettime(CLOCK_MONOTONIC, &m); clock_gettime(CLOCK_REALTIME, &r);
    mix.epoch_mono_ns = (uint64_t)m.tv_sec * 1000000000ull + (uint64_t)m.tv_nsec; mix.epoch_real_ns = (uint64_t)r.tv_sec * 1000000000ull + (uint64_t)r.tv_nsec;
    mix.rate = rate; mix.base = mix.hi = 0; memset(mix.ring, 0, sizeof mix.ring); wav16_header(mix.f, (uint32_t)mix.rate, 0);
    { const char *e = getenv("LINUX_DISPLAY_AUDIO_CAPTURE_MAX_S"); double s = e && *e ? atof(e) : 3600.0; mix.max_frames = (uint64_t)((s > 0 ? s : 3600.0) * mix.rate); }
    mix.last_meta_ns = 0; mix_meta(0);
    LOG("capture %s rate=%.0f epoch_mach=%llu mono_ns=%llu\n", path, mix.rate, (unsigned long long)mix.epoch, (unsigned long long)mix.epoch_mono_ns);
    return 1;
}
/* the context's device-frame origin: its anchor host time on the capture timeline (frames; may be negative before the epoch) */
static int64_t mix_origin(uint64_t anchor) {
    double ns = ((double)anchor - (double)mix.epoch) * mix.tb.numer / mix.tb.denom; return (int64_t)llround(ns * mix.rate / 1e9);
}
static int mix_begin(int ctx) {   /* an output context starts IO: its io-session slot (-1: no capture) */
    pthread_mutex_lock(&mix.mu); int k = -1;
    if (mix_open()) { mix.active++; k = mix.nctx < MIX_CTXLOG ? mix.nctx++ : MIX_CTXLOG - 1;
        mix.ctxlog[k].ctx = ctx; mix.ctxlog[k].first = mix.ctxlog[k].last = mix_now_frame(); mix.ctxlog[k].cycles = mix.ctxlog[k].skips = 0; }
    pthread_mutex_unlock(&mix.mu); return k;
}
static void mix_add(int k, int64_t pos, const float *p, uint32_t fr, uint32_t ch) {   /* fr frames of ch-channel float at device frame pos */
    pthread_mutex_lock(&mix.mu);
    if (mix.f && k >= 0 && ch >= 1) {
        uint64_t now = mix_now_frame(), hold = (uint64_t)(MIX_HOLD * mix.rate);
        if (pos + (int64_t)fr > (int64_t)(mix.base + MIX_RING)) mix_flush_to((uint64_t)(pos + fr) - MIX_RING);   /* far ahead: make room */
        for (uint32_t i = 0; i < fr; i++) {
            int64_t d = pos + i; if (d < (int64_t)mix.base || d >= (int64_t)(mix.base + MIX_RING)) { mix.dropped_late_frames++; continue; }
            uint32_t s = (uint32_t)((uint64_t)d & (MIX_RING - 1));
            float l = p[i * ch], r = ch > 1 ? p[i * ch + 1] : l; mix.ring[2 * s] += l; mix.ring[2 * s + 1] += r;
        }
        if (pos + (int64_t)fr > (int64_t)mix.hi) mix.hi = (uint64_t)(pos + fr);
        mix.ctxlog[k].last = pos + (int64_t)fr > 0 ? (uint64_t)(pos + fr) : 0; mix.ctxlog[k].cycles++;
        if (now > hold) mix_flush_to(now - hold);
    }
    pthread_mutex_unlock(&mix.mu);
}
static void mix_underrun(int k, uint64_t frames) {
    pthread_mutex_lock(&mix.mu);
    if (mix.f && k >= 0) { mix.underruns++; mix.underrun_frames += frames; mix.ctxlog[k].skips++; }
    pthread_mutex_unlock(&mix.mu);
}
static void mix_end(int k) {   /* an output context stopped IO; with none left, write all it gave (the timeline resumes at the next start) */
    pthread_mutex_lock(&mix.mu);
    if (mix.f && k >= 0) { if (mix.active > 0) mix.active--;
        if (!mix.active) mix_flush_to(mix.hi);
        wav16_header(mix.f, (uint32_t)mix.rate, mix.base); fflush(mix.f); mix_meta(0); }
    pthread_mutex_unlock(&mix.mu);
}
/* The status page (page 0 of the IO shared memory), MEASURED from HALC_ProxyIOContext::IOWorkLoop, GetCurrentTimeInfo,
 * GetCurrentTime and ConfigureThreadForRealtimePriority:
 *   +0x00 f64 host ticks per frame        (period = this * frames; 0 = the client's default)
 *   +0x08 f64 frames per host tick        (GetCurrentTime: sample = anchor sample + floor((now - anchor host) * this))
 *   +0x10 f64 rate scalar
 *   +0x18 u32 frames this cycle           (must not exceed a stream's buffer frame size)
 *   +0x20 f64 anchor sample time, +0x28 u64 anchor host time (the zero time stamp)
 *   +0x60 / +0xa0 / +0xe0 AudioTimeStamp now / input time / output time, passed to the IOProcs as-is (AudioQueue asserts
 *         that the output time has valid sample and host times)
 *   +0x120 semaphore-cycle fields, +0x124 the client's cycle number, +0x12c = 1 asks the client to stop. */
struct ats { double sample; uint64_t host; double rate; uint64_t word; uint8_t smpte[24]; uint32_t flags, reserved; };
_Static_assert(sizeof(struct ats) == 64, "AudioTimeStamp");
static void ats_set(uint8_t *p, double sample, uint64_t host) {
    struct ats t; memset(&t, 0, sizeof t); t.sample = sample; t.host = host; t.rate = 1.0; t.flags = 7;   /* sample, host, rate valid */
    memcpy(p, &t, sizeof t);
}
static void status_write(uint8_t *base, uint64_t sample, uint32_t fr, uint64_t anchor, double tpf) {
    uint64_t host = anchor + (uint64_t)(sample * tpf);
    *(double *)base = tpf; *(double *)(base + 0x08) = 1.0 / tpf; *(double *)(base + 0x10) = 1.0; *(uint32_t *)(base + 0x18) = fr;
    *(double *)(base + 0x20) = (double)sample; *(uint64_t *)(base + 0x28) = host;
    ats_set(base + 0x60, (double)sample, host);
    ats_set(base + 0xa0, (double)sample - fr, (uint64_t)((int64_t)anchor + (int64_t)(((double)sample - fr) * tpf)));
    ats_set(base + 0xe0, (double)(sample + fr), anchor + (uint64_t)((sample + fr) * tpf));
}
/* The cycle is client-driven (MEASURED, HALC_ProxyIOContext::IOWorkLoop): after StartIO the client sends a header-only
 * message with id k (its cycle counter, 0 first) to the work port and waits on its own port for id k+1, with a 32-byte
 * receive buffer (24-byte header + the 8-byte minimum trailer), so the server's message must be header-only. Any other id,
 * id 0, or a receive error makes the client stop IO. Before each message the server writes the status page; the client
 * snapshots {f64 +0x00 sample time, u64 +0x08 host time, f64 +0x10 rate scalar, u32 +0x18 frames, f64 +0x20, u64 +0x28}
 * and writes its cycle number to +0x124; +0x12c == 1 asks the client to stop. */
static void *io_thread(void *arg) {
    struct ioctx *c = arg; uint8_t *base = (uint8_t *)c->mem; int out = c->dev != OBJ_IN;
    const struct asbd *f = out ? &fmt_out : &fmt_in; uint32_t bpf = f->bpf;
    uint8_t *ring = base + 2 * SHM_PAGE; uint32_t ring_bytes = c->ring_frames * bpf;
    mach_timebase_info_data_t tb; mach_timebase_info(&tb);
    double ticks_per_frame = 1e9 / rate * tb.denom / tb.numer;
    uint64_t period = (uint64_t)(frame_size * 1e9 / rate), next = 0, sample = 0, anchor = 0;
    struct { mach_msg_header_t h; } msg; struct { mach_msg_header_t h; uint8_t pad[64]; } in;
    uint64_t nz_a = 0;
    int ms = out ? mix_begin((int)c->wire) : -1; int64_t origin = 0; uint64_t pend_out = 0;   /* lab 2 C109 */
    uint32_t was_out = running_out, was_in = running_in;
    if (out) running_out = 1; if (c->dev != OBJ_OUT) running_in = 1;
    if (running_out != was_out) { notify_running(OBJ_OUT); if (c->dev == OBJ_AGG) notify_running(OBJ_AGG); }   /* C81 */
    if (running_in != was_in) notify_running(OBJ_IN);
    LOG("io-start ctx=%d dev=%u frames=%u period_ns=%llu ring=%u\n", (int)c->wire, c->dev, frame_size, (unsigned long long)period, c->ring_frames);
    anchor = mach_absolute_time(); next = ns_now(); status_write(base, 0, frame_size, anchor, ticks_per_frame);
    if (ms >= 0) { pthread_mutex_lock(&mix.mu); origin = mix_origin(anchor); pthread_mutex_unlock(&mix.mu); }
    pend_out = frame_size;   /* C109: the output sample time of the cycle the client renders next */
    c->dbg_t0 = 0; c->dbg_max_late = 0;   /* lab 2 C83 */
    while (c->run) {
        memset(&in, 0, sizeof in);
        kern_return_t kr = mach_msg(&in.h, MACH_RCV_MSG | MACH_RCV_TIMEOUT | MACH_RCV_LARGE, 0, sizeof in, c->work_port, 100, MACH_PORT_NULL);
        if (kr == MACH_RCV_TIMED_OUT) continue;
        if (kr) { if (c->late++ < 10) LOG("io recv kr=%#x\n", kr); continue; }
        uint32_t k = (uint32_t)in.h.msgh_id; mach_msg_destroy(&in.h);
        uint32_t fr = frame_size;
        if (c->cycles && out) {   /* the client has rendered cycle k into the start of the stream's IO buffer (MEASURED: the
                                    * IOProc's AudioBufferList points at the buffer start each cycle; it is not a ring): the sink takes it */
            uint32_t len = fr * bpf; if (len > ring_bytes) len = ring_bytes;
            for (uint32_t i = 0; i < len; i += 4) { float x; memcpy(&x, ring + i, 4); if (x != 0.0f) nz_a++; }
            if (c->wav) { fwrite(ring, 1, len, c->wav); c->wav_bytes += len;   /* header kept valid as it grows: a session may end without StopIO */
                if (c->cycles % 100 == 0) { wav_header(c->wav, f->ch, (uint32_t)rate, (uint32_t)c->wav_bytes); fflush(c->wav); } }
            c->frames += fr; c->nonzero = nz_a;
            if (ms >= 0) mix_add(ms, origin + (int64_t)pend_out, (const float *)ring, len / bpf, f->ch);   /* C109 */
        }
        if (c->cycles < 3) LOG("io cycle k=%u\n", k);
        /* pace: one buffer per period */
        uint64_t now = ns_now();
        if (next > now) { struct timespec ts = { (time_t)((next - now) / 1000000000ull), (long)((next - now) % 1000000000ull) }; nanosleep(&ts, NULL); }
        else if (now - next > 10 * period) { uint64_t skip = (now - next) / period; next += skip * period; sample += skip * fr; c->late++; mix_underrun(ms, skip * fr); }
        { /* lab 2 C83 (diagnostic, 1 Hz): the device clock against the wall clock. The device's sample time advances one
           * buffer per completed client cycle; a client cycle that comes back late shows here as clock frames < wall frames */
          uint64_t lat = now > next ? now - next : 0; if (lat > c->dbg_max_late) c->dbg_max_late = lat;
          if (!c->dbg_t0) { c->dbg_t0 = now; c->dbg_s0 = sample; c->dbg_c0 = c->cycles; }
          else if (now - c->dbg_t0 >= 1000000000ull) {
              double wall = (now - c->dbg_t0) * rate / 1e9;
              LOG("audio-clock ctx=%d wall_frames=%.0f clock_frames=%llu ratio=%.3f cycles=%llu max_late_ms=%.1f late_total=%llu\n", (int)c->wire,
                  wall, (unsigned long long)(sample - c->dbg_s0), wall > 0 ? (sample - c->dbg_s0) / wall : 0, (unsigned long long)(c->cycles - c->dbg_c0),
                  c->dbg_max_late / 1e6, (unsigned long long)c->late);
              c->dbg_t0 = now; c->dbg_s0 = sample; c->dbg_c0 = c->cycles; c->dbg_max_late = 0;
          } }
        next += period;
        status_write(base, sample, fr, anchor, ticks_per_frame); pend_out = sample + fr;
        __sync_synchronize();
        memset(&msg, 0, sizeof msg); msg.h.msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND, 0); msg.h.msgh_size = sizeof msg;
        msg.h.msgh_remote_port = c->client_port; msg.h.msgh_id = (mach_msg_id_t)(k + 1);
        kr = mach_msg(&msg.h, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof msg, 0, MACH_PORT_NULL, 200, MACH_PORT_NULL);
        if (kr == MACH_SEND_INVALID_DEST || kr == MACH_SEND_INVALID_RIGHT) { LOG("io client port gone kr=%#x\n", kr); break; }
        if (kr && c->late++ < 10) LOG("io send k=%u kr=%#x\n", k + 1, kr);
        c->cycles++; sample += fr;
        if (c->cycles % 500 == 0) LOG("io ctx=%d cycles=%llu frames=%llu nonzero_samples=%llu late=%llu\n", (int)c->wire,
                                      (unsigned long long)c->cycles, (unsigned long long)c->frames, (unsigned long long)nz_a, (unsigned long long)c->late);
    }
    { uint32_t was_out = running_out, was_in = running_in;
      if (out) running_out = 0; if (c->dev != OBJ_OUT) running_in = 0;
      if (running_out != was_out) { notify_running(OBJ_OUT); if (c->dev == OBJ_AGG) notify_running(OBJ_AGG); }   /* C81 */
      if (running_in != was_in) notify_running(OBJ_IN); }
    LOG("io-stop ctx=%d cycles=%llu frames=%llu nonzero_samples=%llu late=%llu client_cycle=%u\n", (int)c->wire, (unsigned long long)c->cycles,
        (unsigned long long)c->frames, (unsigned long long)nz_a, (unsigned long long)c->late,
        *(uint32_t *)(base + 0x124));
    if (c->wav) { wav_header(c->wav, f->ch, (uint32_t)rate, (uint32_t)c->wav_bytes); fclose(c->wav); c->wav = NULL; }
    if (ms >= 0) mix_end(ms);   /* C109 */
    return NULL;
}
static void io_stop(struct ioctx *c) {
    if (!c->run) return;
    c->run = 0; pthread_join(c->thr, NULL);
    if (c->client_port) mach_port_deallocate(mach_task_self(), c->client_port);
    c->client_port = MACH_PORT_NULL;
}
static void handle_start_io(mach_msg_header_t *in) {   /* 1010011: client work port, ioctx id -> work port, memory entry, size */
    uint8_t *b = (uint8_t *)in; mach_msg_port_descriptor_t *pd = (mach_msg_port_descriptor_t *)(b + 28); uint32_t id; memcpy(&id, b + 48, 4);
    if (!is_ioctx(id)) { LOG("start-io bad ctx=%u\n", id); reply_ret(in, ERR_BAD_OBJECT); return; }
    struct ioctx *c = ioctx_of(id); io_stop(c);
    c->client_port = pd->name; pd->name = MACH_PORT_NULL;   /* keep the send right */
    const struct asbd *f = c->dev != OBJ_IN ? &fmt_out : &fmt_in; kern_return_t kr = 0;
    if (!c->mem) {
        c->ring_frames = 16384;
        uint32_t ring_bytes = c->ring_frames * f->bpf, in_bytes = c->ring_frames * fmt_in.bpf;
        c->mem_size = 2 * SHM_PAGE + ((ring_bytes + in_bytes + SHM_PAGE - 1) & ~(SHM_PAGE - 1));
        /* the client maps POSIX shm "AudioIO%X" (%X = the context id) when the StartIO reply carries only the work port:
         * its receive buffer for this reply is 48 bytes (MEASURED), too small for the two-port form */
        char name[32]; snprintf(name, sizeof name, "AudioIO%X", id);
        shm_unlink(name);
        int fd = shm_open(name, O_CREAT | O_RDWR, 0666);
        if (fd < 0 || ftruncate(fd, (off_t)c->mem_size)) { LOG("start-io shm %s errno=%d\n", name, errno); if (fd >= 0) close(fd); reply_ret(in, ERR_UNSUPPORTED); return; }
        void *m = mmap(NULL, c->mem_size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0); close(fd);
        if (m == MAP_FAILED) { LOG("start-io mmap errno=%d\n", errno); reply_ret(in, ERR_UNSUPPORTED); return; }
        c->mem = (vm_address_t)m; memset(m, 0, c->mem_size);
        if (!c->work_port) {
            kr = mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &c->work_port);
            if (!kr) kr = mach_port_insert_right(mach_task_self(), c->work_port, c->work_port, MACH_MSG_TYPE_MAKE_SEND);
        }
        if (kr) { LOG("start-io port kr=%#x\n", kr); reply_ret(in, ERR_UNSUPPORTED); return; }
        uint32_t *tab = (uint32_t *)((uint8_t *)c->mem + SHM_PAGE);
        if (c->dev == OBJ_OUT) { tab[0] = 1; tab[1] = ring_bytes; tab[2] = 0; } else if (c->dev == OBJ_IN) { tab[0] = 0; tab[1] = 1; tab[2] = in_bytes; }
        else if (agg_has_in) { tab[0] = 1; tab[1] = ring_bytes; tab[2] = 1; tab[3] = in_bytes; } else { tab[0] = 1; tab[1] = ring_bytes; tab[2] = 0; }
    }
    if (sink_dir && c->dev != OBJ_IN && !c->wav) {
        char path[256]; static int nwav; snprintf(path, sizeof path, "%s/frostline-audio-%d.wav", sink_dir, ++nwav);
        c->wav = fopen(path, "wb+"); if (!c->wav) LOG("wav %s errno=%d\n", path, errno); if (c->wav) { wav_header(c->wav, f->ch, (uint32_t)rate, 0); c->wav_bytes = 0; LOG("wav %s\n", path); }
    }
    LOG("start-io ctx=%u client_port=%#x work=%#x mem=%#llx size=%llu\n", id, c->client_port, c->work_port, (unsigned long long)c->mem, (unsigned long long)c->mem_size);
    #pragma pack(push, 4)
    struct { mach_msg_header_t h; mach_msg_body_t b; mach_msg_port_descriptor_t work; } r;   /* 40 bytes: the work port only */
    #pragma pack(pop)
    memset(&r, 0, sizeof r); r.b.msgh_descriptor_count = 1;
    r.work.name = c->work_port; r.work.disposition = MACH_MSG_TYPE_MAKE_SEND; r.work.type = MACH_MSG_PORT_DESCRIPTOR;
    send_reply(in, &r.h, sizeof r, 1);
    c->run = 1; c->cycles = c->frames = c->nonzero = c->late = 0;
    if (pthread_create(&c->thr, NULL, io_thread, c)) { c->run = 0; LOG("start-io thread failed\n"); }
}

static void dump(const mach_msg_header_t *m) {
    const uint8_t *b = (const uint8_t *)m; uint32_t n = m->msgh_size; char line[3 * 200 + 1]; int o = 0;
    for (uint32_t i = sizeof(*m); i < n && i < sizeof(*m) + 200; i++) o += snprintf(line + o, sizeof line - o, "%02x", b[i]);
    LOG("req id=%d size=%u bits=%#x body=%s\n", m->msgh_id, n, m->msgh_bits, line);
}

static void dispatch(mach_msg_header_t *in) {
    int id = in->msgh_id;
    switch (id) {
    case 1010071: case 1010066: case 1010062:   /* newer System_Open variants: decline, the client falls back (the port-message IO cycle) */
        LOG("open id=%d declined\n", id); reply_ret(in, MIG_BAD_ID); return;
    case 1010037: {   /* System_Open: port descriptor 0 (offset 28, made send) is the client's notification port (C81) */
        mach_msg_port_descriptor_t *pd = (mach_msg_port_descriptor_t *)((uint8_t *)in + 28);
        int has = (in->msgh_bits & MACH_MSGH_BITS_COMPLEX) && ((mach_msg_body_t *)(in + 1))->msgh_descriptor_count >= 1 && pd->type == MACH_MSG_PORT_DESCRIPTOR;
        pthread_mutex_lock(&notify_lock);
        if (notify_on && has && pd->name) { if (notify_port) mach_port_deallocate(mach_task_self(), notify_port); notify_port = pd->name; pd->name = MACH_PORT_NULL; }
        pthread_mutex_unlock(&notify_lock);
        LOG("open id=%d ok notify_port=%#x\n", id, notify_port); reply_ret(in, 0); return; }
    case 1010002: {
        uint32_t obj; memcpy(&obj, (const uint8_t *)in + 32, 4); uint32_t c = obj_class(obj);
        LOG("object-info obj=%u class=%#x\n", obj, c);
        if (c) reply_info(in, c, c == 'aagg' || c == 'asub' ? 'adev' : 'aobj'); else reply_ret(in, ERR_BAD_OBJECT);
        return;
    }
    case 1010013: case 1010014: {
        const q_addr *q = (const q_addr *)in; struct val v; int err = lookup(q->obj, q->sel, q->scope, &v);
        int settable = !err && (q->sel == 'fsiz' || q->sel == 'nsrt' || q->sel == 'sfmt' || q->sel == 'pft ' || q->sel == 'hogp');
        prop_log(id == 1010013 ? "has" : "settable", q, err);
        if (q->obj && !obj_props(q->obj)) { reply_ret(in, ERR_BAD_OBJECT); return; }
        reply_u32(in, id == 1010013 ? !err : settable); return;
    }
    case 1010015: handle_get_raw(in); return;
    case 1010016: case 1010017: case 1010018: case 1010019: case 1010020: case 1010021: case 1010022: case 1010023: case 1010024:
    case 1010025: case 1010026: case 1010027: case 1010028: case 1010055:
        handle_get(in, id); return;
    case 1010029: case 1010030: case 1010031: case 1010032: case 1010033: case 1010034: case 1010046:
        handle_set(in); return;
    case 1010003: {   /* CreateIOContext(description plist OOL) -> context object id */
        const uint8_t *b = (const uint8_t *)in; const mach_msg_ool_descriptor_t *d = (const mach_msg_ool_descriptor_t *)(b + 28);
        int i; for (i = 0; i < IOCTX_MAX && ioctxs[i].used; i++) ;
        if (i == IOCTX_MAX) { reply_ret(in, ERR_UNSUPPORTED); return; }
        struct ioctx *c = &ioctxs[i]; memset(c, 0, sizeof *c); c->used = 1;   /* a destroyed slot's memory is leaked on purpose (the client may still map it) */
        if (ioctx_next == AGG_WIRE) ioctx_next = AGG_WIRE + 8 * 4096;   /* above the aggregate wire ids */
        c->wire = ioctx_next++;
        CFDataRef data = CFDataCreate(NULL, d->address, d->size);
        CFPropertyListRef pl = data ? CFPropertyListCreateWithData(NULL, data, 0, NULL, NULL) : NULL;
        if (pl) { CFStringRef desc = CFCopyDescription(pl); CFStringGetCString(desc, c->desc, sizeof c->desc, kCFStringEncodingUTF8); CFRelease(desc); CFRelease(pl); }
        if (data) CFRelease(data);
        c->dev = agg_live && strstr(c->desc, agg_uid) ? OBJ_AGG : strstr(c->desc, "FrostlineInput") ? OBJ_IN : OBJ_OUT;
        for (char *p = c->desc; *p; p++) if (*p == '\n') *p = ' ';
        LOG("create-ioctx id=%u slot=%d dev=%u desc=%.400s\n", c->wire, i, c->dev, c->desc);
        reply_u32(in, c->wire); return;
    }
    case 1010005: {   /* CreateAggregateDevice(description plist) -> device id. One aggregate (input + output of the defaults) at a time */
        const uint8_t *b = (const uint8_t *)in; const mach_msg_ool_descriptor_t *d = (const mach_msg_ool_descriptor_t *)(b + 28);
        CFDataRef data = CFDataCreate(NULL, d->address, d->size);
        CFPropertyListRef pl = data ? CFPropertyListCreateWithData(NULL, data, 0, NULL, NULL) : NULL;
        if (pl && CFGetTypeID(pl) == CFDictionaryGetTypeID()) {
            CFStringRef u = CFDictionaryGetValue(pl, CFSTR("uid"));
            if (u && CFGetTypeID(u) == CFStringGetTypeID()) CFStringGetCString(u, agg_uid, sizeof agg_uid, kCFStringEncodingUTF8);
            agg_has_in = 0;   /* the aggregate follows its composition: an input stream only when a sub-device brings input */
            CFArrayRef subs = CFDictionaryGetValue(pl, CFSTR("subdevices"));
            for (CFIndex i = 0; subs && CFGetTypeID(subs) == CFArrayGetTypeID() && i < CFArrayGetCount(subs); i++) {
                CFDictionaryRef sd = CFArrayGetValueAtIndex(subs, i); CFStringRef su = CFGetTypeID(sd) == CFDictionaryGetTypeID() ? CFDictionaryGetValue(sd, CFSTR("uid")) : NULL;
                if (su && CFGetTypeID(su) == CFStringGetTypeID() && CFStringCompare(su, CFSTR("FrostlineInput"), 0) == kCFCompareEqualTo) agg_has_in = 1;
            }
        }
        if (pl) CFRelease(pl);
        if (agg_comp) CFRelease(agg_comp);
        agg_comp = data;   /* the composition, answered as 'acom' */
        if (agg_live) agg_gen++;   /* a new aggregate is a new object (fresh wire ids) */
        agg_live = 1; ndevs = 3;
        { char desc[700] = ""; CFPropertyListRef p2 = data ? CFPropertyListCreateWithData(NULL, data, 0, NULL, NULL) : NULL;
          if (p2) { CFStringRef ds = CFCopyDescription(p2); CFStringGetCString(ds, desc, sizeof desc, kCFStringEncodingUTF8); CFRelease(ds); CFRelease(p2); }
          for (char *p = desc; *p; p++) if (*p == '\n') *p = ' ';
          static int nagg; if (nagg++ < 2) LOG("create-aggregate composition=%.600s\n", desc); }
        LOG("create-aggregate id=%u uid=%s\n", wire_id(OBJ_AGG), agg_uid);
        reply_u32(in, wire_id(OBJ_AGG)); notify1(OBJ_SYS, 'dev#'); return;
    }
    case 1010006: { uint32_t obj; memcpy(&obj, (const uint8_t *)in + 32, 4); LOG("destroy-aggregate id=%u\n", obj);
        int gone = agg_live && unwire_id(obj) == OBJ_AGG;
        if (gone) { agg_live = 0; ndevs = 2;   /* the current aggregate goes; an older one is already gone */
            if (def_out == OBJ_AGG) def_out = OBJ_OUT; if (def_sys == OBJ_AGG) def_sys = OBJ_OUT; if (def_in == OBJ_AGG) def_in = OBJ_IN; }
        reply_ret(in, 0);
        if (gone) { notify1(OBJ_AGG, 'livn'); notify1(OBJ_SYS, 'dev#'); }   /* C81: the device died (its properties now answer '!obj') */
        return; }
    case 1010004: { uint32_t obj; memcpy(&obj, (const uint8_t *)in + 32, 4); LOG("destroy-ioctx id=%u\n", obj);
        if (is_ioctx(obj)) { io_stop(ioctx_of(obj)); ioctx_of(obj)->used = 0; } reply_ret(in, 0); return; }
    case 1010011: handle_start_io(in); return;
    case 1010059: {   /* AllocateWorkgroup(ctx) -> one port (MEASURED: HALC_ProxyIOContext::AllocateWorkgroup, called by the IO thread before
         * its loop, needs a complex 40-byte reply with one send right and throws 'what' otherwise, which ends IO). On a Mac the port is a
         * work-interval port for os_workgroup; Darling has no work intervals, so the port is a plain one: the client's
         * os_workgroup_managed::make() yields no workgroup, join is skipped (logged) and the IO thread runs without one. */
        uint32_t obj; memcpy(&obj, (const uint8_t *)in + 32, 4);
        struct ioctx *c = is_ioctx(obj) ? ioctx_of(obj) : NULL;
        if (!c) { LOG("workgroup bad ctx=%u\n", obj); reply_ret(in, ERR_BAD_OBJECT); return; }
        if (!c->wg_port && mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &c->wg_port)) { reply_ret(in, ERR_UNSUPPORTED); return; }
        #pragma pack(push, 4)
        struct { mach_msg_header_t h; mach_msg_body_t b; mach_msg_port_descriptor_t wg; } r;
        #pragma pack(pop)
        memset(&r, 0, sizeof r); r.b.msgh_descriptor_count = 1;
        r.wg.name = c->wg_port; r.wg.disposition = MACH_MSG_TYPE_MAKE_SEND; r.wg.type = MACH_MSG_PORT_DESCRIPTOR;
        LOG("workgroup ctx=%u port=%#x\n", obj, c->wg_port);
        send_reply(in, &r.h, sizeof r, 1); return; }
    case 1010010: {   /* SetClientControlPort: port, ioctx id (the client's control port; kept, unused by the null device) */
        uint8_t *b = (uint8_t *)in; mach_msg_port_descriptor_t *pd = (mach_msg_port_descriptor_t *)(b + 28); uint32_t id; memcpy(&id, b + 48, 4);
        LOG("control-port ctx=%u port=%#x\n", id, pd->name);
        if (is_ioctx(id)) { struct ioctx *c = ioctx_of(id); if (c->control_port) mach_port_deallocate(mach_task_self(), c->control_port); c->control_port = pd->name; pd->name = MACH_PORT_NULL; }
        reply_ret(in, 0); return;
    }
    case 1010012: { uint32_t obj; memcpy(&obj, (const uint8_t *)in + 32, 4); LOG("stop-io ctx=%u size=%u\n", obj, in->msgh_size);
        if (is_ioctx(obj)) io_stop(ioctx_of(obj)); dump(in); reply_ret(in, 0); return; }
    case 1010035: case 1010036: { const q_addr *q = (const q_addr *)in; char a[5]; LOG("listener %s obj=%u sel=%s\n", id == 1010035 ? "add" : "remove", q->obj, fcc(q->sel, a)); return; }
    }
    dump(in);
    reply_ret(in, MIG_BAD_ID);
}

static void *loop(void *arg) {
    (void)arg;
    size_t cap = 64 * 1024; mach_msg_header_t *in = malloc(cap);
    for (;;) {
        memset(in, 0, sizeof(*in));
        kern_return_t kr = mach_msg(in, MACH_RCV_MSG | MACH_RCV_LARGE, 0, (mach_msg_size_t)cap, srv, MACH_MSG_TIMEOUT_NONE, MACH_PORT_NULL);
        if (kr == MACH_RCV_TOO_LARGE) { cap = in->msgh_size + 1024; in = realloc(in, cap); continue; }
        if (kr) { LOG("recv kr=%#x\n", kr); continue; }
        dispatch(in);
        in->msgh_remote_port = MACH_PORT_NULL; in->msgh_local_port = MACH_PORT_NULL;
        mach_msg_destroy(in);   /* request descriptors (OOL memory, ports), voucher */
    }
    return NULL;
}

int cv_audio_server_start(mach_port_t *out) {
    sink_dir = getenv("LINUX_DISPLAY_AUDIO_SINK");
    { const char *e = getenv("LINUX_DISPLAY_AUDIO_CAPTURE"); mix.dir = e && *e == '/' ? strdup(e) : NULL; }   /* lab 2 C109 (a copy: DisplayHost edits its environment later) */
    no_input = getenv("FROSTLINE_CHILD_ENV_FL_AUDIO_NO_INPUT") != NULL;
    { const char *e = getenv("FROSTLINE_CHILD_ENV_FL_AUDIO_NOTIFY"); notify_on = e && *e == '1'; }
    fmts_out[0].f = fmt_out; fmts_out[0].f.rate = 44100.0; fmts_out[0].lo = fmts_out[0].hi = 44100.0;
    fmts_out[1].f = fmt_out; fmts_out[1].lo = fmts_out[1].hi = 48000.0;
    fmts_in[0].f = fmt_in; fmts_in[0].f.rate = 44100.0; fmts_in[0].lo = fmts_in[0].hi = 44100.0;
    fmts_in[1].f = fmt_in; fmts_in[1].lo = fmts_in[1].hi = 48000.0;
    if (mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &srv)) return -1;
    if (mach_port_insert_right(mach_task_self(), srv, srv, MACH_MSG_TYPE_MAKE_SEND)) return -2;
    pthread_t t; if (pthread_create(&t, NULL, loop, NULL)) return -3;
    pthread_detach(t); *out = srv; LOG("started port=%#x\n", srv); return 0;
}
