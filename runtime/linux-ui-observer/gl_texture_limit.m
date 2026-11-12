#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#import <objc/message.h>
#import <OpenGLES/ES2/gl.h>
#import <OpenGLES/ES2/glext.h>
#import <dlfcn.h>
#import <mach-o/dyld.h>
#import <mach-o/loader.h>
#import <mach-o/nlist.h>
#import <pthread.h>
#import <stdatomic.h>
#import <stdio.h>
#import <stdlib.h>
#import <string.h>
#import <sys/mman.h>
#import <unistd.h>

/*
 * lab 3 v59 (L3-0327): OpenGL ES textures above the renderer's size limit are stored at a reduced resolution instead of
 * failing.
 *
 * Without a Metal device the simulator's SpriteKit (Jet's jet_context_OpenGL), GLKit and GLES apps render on the
 * simulator's OpenGL ES, the "Apple Software Renderer", whose GL_MAX_TEXTURE_SIZE is 4096. glTexImage2D of a larger
 * texture fails with GL_INVALID_VALUE and the texture samples black (MEASURED lab 3 v59 glprobe: 331 x 4097 and up ->
 * 0x501, centre 0,0,0,255; Panda Nap's 331 x 4757 'level_tree' sprite is the black band). On a Mac the simulator renders
 * SpriteKit through the host GPU, where 16384 is allowed. Here an upload whose width or height exceeds the limit is
 * box-filtered by an integer factor per axis until it fits, and uploaded at that size; texture coordinates are
 * normalised, so everything that samples it draws the whole image at a lower resolution. Callers keep their own sizes
 * (SKTexture.size etc. are untouched). glTexSubImage2D into such a texture is scaled the same way; glDeleteTextures
 * forgets it. Only 2D targets with uncompressed data are handled; anything else is passed through as before.
 *
 * Mechanism: the importing images' GL symbol pointers are rebound (as the Indium layer rebinds MTLCreateSystemDefaultDevice),
 * in every image including the runtime's frameworks (Jet calls glTexImage2D through its stub).
 * Kill-switch: FROSTLINE_GL_TEXLIMIT=0. One stderr line per process the first time a texture is reduced.
 */

typedef void (*TexImage2D)(GLenum, GLint, GLint, GLsizei, GLsizei, GLint, GLenum, GLenum, const void *);
typedef void (*TexSubImage2D)(GLenum, GLint, GLint, GLint, GLsizei, GLsizei, GLenum, GLenum, const void *);
typedef void (*DeleteTextures)(GLsizei, const GLuint *);
typedef void (*GetIntegerv)(GLenum, GLint *);
typedef void (*PixelStorei)(GLenum, GLint);
static TexImage2D real_teximage; static TexSubImage2D real_subimage; static DeleteTextures real_delete;
static GetIntegerv real_getint; static PixelStorei real_store;
static atomic_int g_logged, g_rebound;

// scaled textures: (sharegroup, name) -> factors. Small table; GL is used from few threads, guarded by a mutex.
struct scaled { void *group; GLuint name; int fx, fy; };
static struct scaled g_scaled[256]; static int g_nscaled;
static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;

static void say(const char *s) { (void)write(STDERR_FILENO, s, strlen(s)); }

// The current EAGL context's share group (textures are shared per group). Looked up at run time: the observer does not
// link OpenGLES, so apps that never use GL do not load it.
static void *current_group(void) {
    static Class eagl; if (!eagl) eagl = objc_getClass("EAGLContext");
    if (!eagl) return NULL;
    id c = ((id (*)(id, SEL))objc_msgSend)(eagl, sel_registerName("currentContext"));
    if (!c) return NULL;
    id g = ((id (*)(id, SEL))objc_msgSend)(c, sel_registerName("sharegroup"));
    return (__bridge void *)(g ?: c);
}
static GLuint bound_2d(void) { GLint n = 0; real_getint(GL_TEXTURE_BINDING_2D, &n); return (GLuint)n; }
static int lookup(void *g, GLuint name, int *fx, int *fy) {
    int hit = 0;
    pthread_mutex_lock(&g_lock);
    for (int i = 0; i < g_nscaled; i++) if (g_scaled[i].group == g && g_scaled[i].name == name) {*fx = g_scaled[i].fx; *fy = g_scaled[i].fy; hit = 1; break;}
    pthread_mutex_unlock(&g_lock);
    return hit;
}
static void forget(void *g, GLuint name) {
    pthread_mutex_lock(&g_lock);
    for (int i = 0; i < g_nscaled; i++) if (g_scaled[i].group == g && g_scaled[i].name == name) {g_scaled[i] = g_scaled[--g_nscaled]; break;}
    pthread_mutex_unlock(&g_lock);
}
static void remember(void *g, GLuint name, int fx, int fy) {
    forget(g, name);
    pthread_mutex_lock(&g_lock);
    if (g_nscaled < (int)(sizeof g_scaled / sizeof g_scaled[0])) g_scaled[g_nscaled++] = (struct scaled){g, name, fx, fy};
    pthread_mutex_unlock(&g_lock);
}

// bytes per pixel of an uncompressed format/type, 0 = not handled
static int bpp(GLenum format, GLenum type) {
    int ch = format == GL_RGBA || format == GL_BGRA_EXT ? 4 : format == GL_RGB ? 3 : format == GL_LUMINANCE_ALPHA ? 2 :
             format == GL_LUMINANCE || format == GL_ALPHA ? 1 : 0;
    if (!ch) return 0;
    if (type == GL_UNSIGNED_BYTE) return ch;
    if (type == GL_UNSIGNED_SHORT_5_6_5 || type == GL_UNSIGNED_SHORT_4_4_4_4 || type == GL_UNSIGNED_SHORT_5_5_5_1) return 2;
    if (type == GL_HALF_FLOAT_OES) return ch * 2;
    if (type == GL_FLOAT) return ch * 4;
    return 0;
}

// Reduce w x h (source rows aligned to `align`) by fx, fy: 8-bit channels are box-averaged, other types take the top-left
// sample of each box. Returns a tightly packed buffer of (w/fx) x (h/fy).
static void *reduce(const uint8_t *src, int w, int h, int px, int align, int byte_channels, int fx, int fy, int *ow, int *oh) {
    int nw = w / fx, nh = h / fy; if (nw < 1) nw = 1; if (nh < 1) nh = 1;
    size_t srow = ((size_t)w * px + align - 1) / align * align;
    uint8_t *out = malloc((size_t)nw * nh * px);
    if (!out) return NULL;
    for (int y = 0; y < nh; y++) for (int x = 0; x < nw; x++) {
        uint8_t *o = out + ((size_t)y * nw + x) * px;
        if (byte_channels) {
            for (int c = 0; c < px; c++) {
                unsigned sum = 0, n = 0;
                for (int dy = 0; dy < fy && y * fy + dy < h; dy++) for (int dx = 0; dx < fx && x * fx + dx < w; dx++) {
                    sum += src[(size_t)(y * fy + dy) * srow + (size_t)(x * fx + dx) * px + c]; n++;
                }
                o[c] = (uint8_t)((sum + n / 2) / (n ? n : 1));
            }
        } else memcpy(o, src + (size_t)(y * fy) * srow + (size_t)(x * fx) * px, px);
    }
    *ow = nw; *oh = nh;
    return out;
}

static GLint max_size(void) {
    static GLint m;
    if (!m) { GLint v = 0; real_getint(GL_MAX_TEXTURE_SIZE, &v); if (v > 0) m = v; }
    return m;
}

static void upload_reduced(int sub, GLenum target, GLint level, GLint internal, GLint xo, GLint yo, GLsizei w, GLsizei h,
                           GLint border, GLenum format, GLenum type, const void *pixels, int fx, int fy) {
    int px = bpp(format, type);
    GLint align = 4; real_getint(GL_UNPACK_ALIGNMENT, &align);
    int nw = w / fx > 0 ? w / fx : 1, nh = h / fy > 0 ? h / fy : 1;
    void *buf = pixels ? reduce(pixels, w, h, px, align, type == GL_UNSIGNED_BYTE, fx, fy, &nw, &nh) : NULL;
    if (pixels && !buf) { // out of memory: as before
        if (sub) real_subimage(target, level, xo, yo, w, h, format, type, pixels);
        else real_teximage(target, level, internal, w, h, border, format, type, pixels);
        return;
    }
    real_store(GL_UNPACK_ALIGNMENT, 1);
    if (sub) real_subimage(target, level, xo / fx, yo / fy, nw, nh, format, type, buf);
    else real_teximage(target, level, internal, nw, nh, border, format, type, buf);
    real_store(GL_UNPACK_ALIGNMENT, align);
    free(buf);
}

static void fl_glTexImage2D(GLenum target, GLint level, GLint internal, GLsizei w, GLsizei h, GLint border, GLenum format,
                            GLenum type, const void *pixels) {
    GLint m = target == GL_TEXTURE_2D && bpp(format, type) ? max_size() : 0;
    if (m <= 0) { real_teximage(target, level, internal, w, h, border, format, type, pixels); return; }
    void *g = current_group(); GLuint name = bound_2d();
    int fx = 1, fy = 1;
    if (level == 0) {
        if (w <= m && h <= m) {   // fits: as before (a reused name forgets an earlier reduction)
            if (g_nscaled) forget(g, name);
            real_teximage(target, level, internal, w, h, border, format, type, pixels);
            return;
        }
        fx = (w + m - 1) / m; fy = (h + m - 1) / m;
        remember(g, name, fx, fy);
    } else if (!(g_nscaled && lookup(g, name, &fx, &fy))) {   // a mip level of a texture whose level 0 fitted
        if (w <= m && h <= m) { real_teximage(target, level, internal, w, h, border, format, type, pixels); return; }
        fx = (w + m - 1) / m; fy = (h + m - 1) / m;
    }
    if (atomic_fetch_add(&g_logged, 1) == 0) {
        char line[240];
        snprintf(line, sizeof line, "frostline-gl: texture %d x %d is above this renderer's %d limit; stored at %d x %d "
                 "(FROSTLINE_GL_TEXLIMIT=0 = off)\n", w, h, m, w / fx, h / fy);
        say(line);
    }
    upload_reduced(0, target, level, internal, 0, 0, w, h, border, format, type, pixels, fx, fy);
}

static void fl_glTexSubImage2D(GLenum target, GLint level, GLint xo, GLint yo, GLsizei w, GLsizei h, GLenum format, GLenum type,
                               const void *pixels) {
    int fx, fy;
    if (target != GL_TEXTURE_2D || !g_nscaled || !pixels || bpp(format, type) == 0 || !lookup(current_group(), bound_2d(), &fx, &fy)) {
        real_subimage(target, level, xo, yo, w, h, format, type, pixels);
        return;
    }
    upload_reduced(1, target, level, 0, xo, yo, w, h, 0, format, type, pixels, fx, fy);
}

static void fl_glDeleteTextures(GLsizei n, const GLuint *names) {
    if (g_nscaled && names) { void *g = current_group(); for (GLsizei i = 0; i < n; i++) forget(g, names[i]); }
    real_delete(n, names);
}

struct rebind { const char *name; void *replacement; };
static const struct rebind g_rebinds[] = {
    {"_glTexImage2D", (void *)fl_glTexImage2D}, {"_glTexSubImage2D", (void *)fl_glTexSubImage2D}, {"_glDeleteTextures", (void *)fl_glDeleteTextures},
};

static void rebind_section(intptr_t slide, const struct section_64 *sect, const struct nlist_64 *symtab, const char *strtab,
                           const uint32_t *indirect) {
    const uint32_t *ind = indirect + sect->reserved1;
    void **slots = (void **)((uintptr_t)slide + sect->addr);
    for (uint64_t i = 0; i < sect->size / sizeof(void *); i++) {
        uint32_t si = ind[i];
        if (si & (INDIRECT_SYMBOL_ABS | INDIRECT_SYMBOL_LOCAL)) continue;
        const char *nm = strtab + symtab[si].n_un.n_strx;
        if (strncmp(nm, "_gl", 3)) continue;
        for (size_t k = 0; k < sizeof g_rebinds / sizeof g_rebinds[0]; k++) {
            if (strcmp(nm, g_rebinds[k].name) || slots[i] == g_rebinds[k].replacement) continue;
            uintptr_t page = (uintptr_t)&slots[i] & ~(uintptr_t)(getpagesize() - 1);
            mprotect((void *)page, getpagesize() * 2, PROT_READ | PROT_WRITE);
            slots[i] = g_rebinds[k].replacement;
            atomic_fetch_add(&g_rebound, 1);
        }
    }
}

static void image_added(const struct mach_header *mh0, intptr_t slide) {
    const struct mach_header_64 *mh = (const struct mach_header_64 *)mh0;
    const struct segment_command_64 *linkedit = NULL; const struct symtab_command *st = NULL; const struct dysymtab_command *dst = NULL;
    const uint8_t *p = (const uint8_t *)(mh + 1);
    for (uint32_t i = 0; i < mh->ncmds; i++, p += ((const struct load_command *)p)->cmdsize) {
        const struct load_command *lc = (const struct load_command *)p;
        if (lc->cmd == LC_SEGMENT_64 && !strcmp(((const struct segment_command_64 *)lc)->segname, SEG_LINKEDIT)) linkedit = (const struct segment_command_64 *)lc;
        else if (lc->cmd == LC_SYMTAB) st = (const struct symtab_command *)lc;
        else if (lc->cmd == LC_DYSYMTAB) dst = (const struct dysymtab_command *)lc;
    }
    if (!linkedit || !st || !dst || !dst->nindirectsyms) return;
    uintptr_t base = (uintptr_t)slide + linkedit->vmaddr - linkedit->fileoff;
    const struct nlist_64 *symtab = (const struct nlist_64 *)(base + st->symoff);
    const char *strtab = (const char *)(base + st->stroff);
    const uint32_t *indirect = (const uint32_t *)(base + dst->indirectsymoff);
    p = (const uint8_t *)(mh + 1);
    for (uint32_t i = 0; i < mh->ncmds; i++, p += ((const struct load_command *)p)->cmdsize) {
        const struct segment_command_64 *seg = (const struct segment_command_64 *)p;
        if (seg->cmd != LC_SEGMENT_64) continue;
        if (strcmp(seg->segname, SEG_DATA) && strcmp(seg->segname, "__DATA_CONST") && strcmp(seg->segname, "__AUTH_CONST") && strcmp(seg->segname, "__AUTH")) continue;
        const struct section_64 *s = (const struct section_64 *)(seg + 1);
        for (uint32_t j = 0; j < seg->nsects; j++) {
            uint32_t type = s[j].flags & SECTION_TYPE;
            if (type == S_LAZY_SYMBOL_POINTERS || type == S_NON_LAZY_SYMBOL_POINTERS) rebind_section(slide, &s[j], symtab, strtab, indirect);
        }
    }
}

__attribute__((constructor))
static void frostline_gl_texture_limit_init(void) {
    const char *off = getenv("FROSTLINE_GL_TEXLIMIT");
    if (off && !strcmp(off, "0")) return;
    // Resolve the genuine entry points first (OpenGLES is loaded only by apps that use it; RTLD_NOLOAD keeps others clean).
    void *gles = dlopen("/System/Library/Frameworks/OpenGLES.framework/OpenGLES", RTLD_LAZY | RTLD_NOLOAD);
    if (!gles) {
        // not linked yet: hook when it arrives (SpriteKit / GLKit / the app may bring it later)
        return;
    }
    real_teximage = (TexImage2D)dlsym(gles, "glTexImage2D"); real_subimage = (TexSubImage2D)dlsym(gles, "glTexSubImage2D");
    real_delete = (DeleteTextures)dlsym(gles, "glDeleteTextures"); real_getint = (GetIntegerv)dlsym(gles, "glGetIntegerv");
    real_store = (PixelStorei)dlsym(gles, "glPixelStorei");
    if (!real_teximage || !real_subimage || !real_delete || !real_getint || !real_store) return;
    _dyld_register_func_for_add_image(image_added);
    if (getenv("FROSTLINE_GL_TEXLIMIT_TRACE")) {
        char line[120]; snprintf(line, sizeof line, "frostline-gl: texture-limit hooks rebound %d symbol pointers\n", atomic_load(&g_rebound)); say(line);
    }
}
