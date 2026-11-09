// FLSoftMetal: a CPU-backed MTLDevice for Frostline (lab 3 v38 prototype, patch 0234).
//
// Scope (prototype, stage "clear-and-present"):
//   * MTLCreateSystemDefaultDevice() / MTLCopyAllDevices() return a CPU device when the simulator's own driver
//     (MTLSimDriver -> SimMetalHost on a Mac) yields none. A real device is always preferred.
//   * Buffers and textures are plain host memory (unified memory, every storage mode CPU visible).
//   * Command queues/buffers execute in order on a serial queue per command queue; completion handlers run.
//   * Render passes apply load actions (clear) and store/resolve actions. Draw calls are NOT rasterised yet:
//     they are counted and reported once. Pipelines/libraries fail with an honest NSError, never a fake object.
//   * Blit: buffer<->buffer, buffer<->texture, texture<->texture copies, fillBuffer.
//   * CAMetalLayer: -nextDrawable returns a CPU drawable for this device; -present hands a CGImage of the drawable
//     to the layer's contents after the command buffer completes (the CPU CA compositor draws it like any image).
//   * Every selector of the Metal protocols that is not implemented is logged once and answers 0/nil.
//
// Rebinding: no dyld interposing is assumed. On load, and for every image added later, the import pointers of
// _MTLCreateSystemDefaultDevice and _MTLCopyAllDevices are re-pointed (by indirect-symbol name) in images outside
// the runtime's /System and /usr/lib (FROSTLINE_SOFT_METAL_SCOPE=app, the default) or in every image (=all).
// FROSTLINE_SOFT_METAL=0 disables everything. Own code; no third-party or Apple source.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <QuartzCore/QuartzCore.h>
#import <CoreGraphics/CoreGraphics.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include <dlfcn.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <mach-o/nlist.h>
#include <sys/mman.h>
#include <stdatomic.h>
#include <string.h>
#include <stdio.h>
#include <unistd.h>

#define FLLOG(...) do { fprintf(stderr, "FLSoftMetal: " __VA_ARGS__); fputc('\n', stderr); } while (0)

static int fl_scope_all = 0;
static atomic_long fl_draws_dropped = 0;

// ---------------------------------------------------------------------------------------------------------------
// Unimplemented-selector reporter: answer 0/nil with the protocol's own type encoding, log each selector once.
static NSMutableSet *fl_logged;
static struct objc_method_description fl_find_desc(Protocol *p, SEL s, int depth) {
    struct objc_method_description d = {0};
    if (!p || depth > 8) return d;
    for (int req = 1; req >= 0; req--) {
        for (int inst = 1; inst >= 0; inst--) {
            d = protocol_getMethodDescription(p, s, req, inst);
            if (d.name) return d;
        }
    }
    unsigned n = 0; Protocol * __unsafe_unretained *ps = protocol_copyProtocolList(p, &n);
    for (unsigned i = 0; i < n && !d.name; i++) d = fl_find_desc(ps[i], s, depth + 1);
    free(ps);
    return d;
}

@interface FLSoftObject : NSObject
@property (copy) NSString *label;
@end
@implementation FLSoftObject
+ (Protocol *)fl_protocol { return nil; }
- (NSMethodSignature *)methodSignatureForSelector:(SEL)s {
    NSMethodSignature *m = [super methodSignatureForSelector:s];
    if (m) return m;
    struct objc_method_description d = fl_find_desc([[self class] fl_protocol], s, 0);
    if (!d.types) d = fl_find_desc(@protocol(MTLResource), s, 0);
    if (!d.types) return [NSMethodSignature signatureWithObjCTypes:"@@:"];
    return [NSMethodSignature signatureWithObjCTypes:d.types];
}
- (void)forwardInvocation:(NSInvocation *)inv {
    NSString *key = [NSString stringWithFormat:@"-[%@ %@]", NSStringFromClass([self class]), NSStringFromSelector(inv.selector)];
    @synchronized ([FLSoftObject class]) {
        if (!fl_logged) fl_logged = [NSMutableSet set];
        if (![fl_logged containsObject:key]) { [fl_logged addObject:key]; FLLOG("unimplemented %s -> 0/nil", key.UTF8String); }
    }
    NSUInteger n = inv.methodSignature.methodReturnLength;
    if (n) { void *z = calloc(1, n); [inv setReturnValue:z]; free(z); }
}
- (BOOL)respondsToSelector:(SEL)s { return [super respondsToSelector:s]; }
@end

// ---------------------------------------------------------------------------------------------------------------
// Pixel formats
static NSUInteger fl_bpp(MTLPixelFormat f) {
    switch (f) {
        case MTLPixelFormatA8Unorm: case MTLPixelFormatR8Unorm: case MTLPixelFormatR8Unorm_sRGB: case MTLPixelFormatR8Snorm:
        case MTLPixelFormatR8Uint: case MTLPixelFormatR8Sint: case MTLPixelFormatStencil8: return 1;
        case MTLPixelFormatR16Unorm: case MTLPixelFormatR16Snorm: case MTLPixelFormatR16Uint: case MTLPixelFormatR16Sint:
        case MTLPixelFormatR16Float: case MTLPixelFormatRG8Unorm: case MTLPixelFormatRG8Unorm_sRGB: case MTLPixelFormatRG8Snorm:
        case MTLPixelFormatRG8Uint: case MTLPixelFormatRG8Sint: case MTLPixelFormatDepth16Unorm: return 2;
        case MTLPixelFormatR32Uint: case MTLPixelFormatR32Sint: case MTLPixelFormatR32Float: case MTLPixelFormatRG16Unorm:
        case MTLPixelFormatRG16Snorm: case MTLPixelFormatRG16Uint: case MTLPixelFormatRG16Sint: case MTLPixelFormatRG16Float:
        case MTLPixelFormatRGBA8Unorm: case MTLPixelFormatRGBA8Unorm_sRGB: case MTLPixelFormatRGBA8Snorm: case MTLPixelFormatRGBA8Uint:
        case MTLPixelFormatRGBA8Sint: case MTLPixelFormatBGRA8Unorm: case MTLPixelFormatBGRA8Unorm_sRGB: case MTLPixelFormatRGB10A2Unorm:
        case MTLPixelFormatBGR10A2Unorm: case MTLPixelFormatRG11B10Float: case MTLPixelFormatRGB9E5Float: case MTLPixelFormatDepth32Float: return 4;
        case MTLPixelFormatRG32Uint: case MTLPixelFormatRG32Sint: case MTLPixelFormatRG32Float: case MTLPixelFormatRGBA16Unorm:
        case MTLPixelFormatRGBA16Snorm: case MTLPixelFormatRGBA16Uint: case MTLPixelFormatRGBA16Sint: case MTLPixelFormatRGBA16Float:
        case MTLPixelFormatDepth32Float_Stencil8: return 8;
        case MTLPixelFormatRGBA32Uint: case MTLPixelFormatRGBA32Sint: case MTLPixelFormatRGBA32Float: return 16;
        default: return 0;
    }
}
static BOOL fl_is_srgb(MTLPixelFormat f) {
    return f == MTLPixelFormatBGRA8Unorm_sRGB || f == MTLPixelFormatRGBA8Unorm_sRGB || f == MTLPixelFormatR8Unorm_sRGB ||
           f == MTLPixelFormatRG8Unorm_sRGB;
}
static double fl_lin2srgb(double c) {
    if (c <= 0) return 0; if (c >= 1) return 1;
    return c <= 0.0031308 ? 12.92 * c : 1.055 * pow(c, 1.0 / 2.4) - 0.055;
}
static uint8_t fl_u8(double v) { if (!(v > 0)) return 0; if (v >= 1) return 255; return (uint8_t)lrint(v * 255.0); }

// Encode one clear colour as a pixel of format f into out (up to 16 bytes). Returns bytes per pixel, 0 if unsupported.
static NSUInteger fl_encode_color(MTLPixelFormat f, MTLClearColor c, uint8_t out[16]) {
    double r = c.red, g = c.green, b = c.blue, a = c.alpha;
    if (fl_is_srgb(f)) { r = fl_lin2srgb(r); g = fl_lin2srgb(g); b = fl_lin2srgb(b); }
    memset(out, 0, 16);
    switch (f) {
        case MTLPixelFormatBGRA8Unorm: case MTLPixelFormatBGRA8Unorm_sRGB:
            out[0] = fl_u8(b); out[1] = fl_u8(g); out[2] = fl_u8(r); out[3] = fl_u8(a); return 4;
        case MTLPixelFormatRGBA8Unorm: case MTLPixelFormatRGBA8Unorm_sRGB:
            out[0] = fl_u8(r); out[1] = fl_u8(g); out[2] = fl_u8(b); out[3] = fl_u8(a); return 4;
        case MTLPixelFormatR8Unorm: case MTLPixelFormatR8Unorm_sRGB: case MTLPixelFormatA8Unorm:
            out[0] = fl_u8(f == MTLPixelFormatA8Unorm ? a : r); return 1;
        case MTLPixelFormatRG8Unorm: case MTLPixelFormatRG8Unorm_sRGB: out[0] = fl_u8(r); out[1] = fl_u8(g); return 2;
        case MTLPixelFormatRGBA16Float: { __fp16 h[4] = {(__fp16)r, (__fp16)g, (__fp16)b, (__fp16)a}; memcpy(out, h, 8); return 8; }
        case MTLPixelFormatRG16Float: { __fp16 h[2] = {(__fp16)r, (__fp16)g}; memcpy(out, h, 4); return 4; }
        case MTLPixelFormatR16Float: { __fp16 h = (__fp16)r; memcpy(out, &h, 2); return 2; }
        case MTLPixelFormatRGBA32Float: { float v[4] = {r, g, b, a}; memcpy(out, v, 16); return 16; }
        case MTLPixelFormatRG32Float: { float v[2] = {r, g}; memcpy(out, v, 8); return 8; }
        case MTLPixelFormatR32Float: { float v = r; memcpy(out, &v, 4); return 4; }
        case MTLPixelFormatBGR10A2Unorm: {
            uint32_t p = ((uint32_t)lrint(fmin(fmax(b,0),1)*1023)) | ((uint32_t)lrint(fmin(fmax(g,0),1)*1023) << 10) |
                         ((uint32_t)lrint(fmin(fmax(r,0),1)*1023) << 20) | ((uint32_t)lrint(fmin(fmax(a,0),1)*3) << 30);
            memcpy(out, &p, 4); return 4; }
        case MTLPixelFormatRGB10A2Unorm: {
            uint32_t p = ((uint32_t)lrint(fmin(fmax(r,0),1)*1023)) | ((uint32_t)lrint(fmin(fmax(g,0),1)*1023) << 10) |
                         ((uint32_t)lrint(fmin(fmax(b,0),1)*1023) << 20) | ((uint32_t)lrint(fmin(fmax(a,0),1)*3) << 30);
            memcpy(out, &p, 4); return 4; }
        default: return 0;
    }
}

// ---------------------------------------------------------------------------------------------------------------
@class FLSoftDevice;
static const void *kFLPoolKey = &kFLPoolKey, *kFLTexKey = &kFLTexKey, *kFLIdKey = &kFLIdKey;

@interface FLSoftBuffer : FLSoftObject <MTLBuffer>
@end
@implementation FLSoftBuffer {
    @public void *_bytes; NSUInteger _length; BOOL _owns; void (^_dealloc)(void *, NSUInteger);
    __weak id<MTLDevice> _device; MTLResourceOptions _options;
}
+ (Protocol *)fl_protocol { return @protocol(MTLBuffer); }
- (void)dealloc { if (_dealloc) _dealloc(_bytes, _length); else if (_owns) free(_bytes); }
- (void *)contents { return _bytes; }
- (NSUInteger)length { return _length; }
- (id<MTLDevice>)device { return _device; }
- (MTLResourceOptions)resourceOptions { return _options; }
- (MTLStorageMode)storageMode { return (MTLStorageMode)((_options & MTLResourceStorageModeMask) >> MTLResourceStorageModeShift); }
- (MTLCPUCacheMode)cpuCacheMode { return (MTLCPUCacheMode)(_options & MTLResourceCPUCacheModeMask); }
- (MTLHazardTrackingMode)hazardTrackingMode { return MTLHazardTrackingModeTracked; }
- (NSUInteger)allocatedSize { return _length; }
- (uint64_t)gpuAddress { return (uint64_t)(uintptr_t)_bytes; }
- (void)didModifyRange:(NSRange)range {}
- (MTLPurgeableState)setPurgeableState:(MTLPurgeableState)state { return MTLPurgeableStateNonVolatile; }
- (BOOL)isAliasable { return NO; }
- (id<MTLHeap>)heap { return nil; }
- (NSUInteger)heapOffset { return 0; }
- (void)makeAliasable {}
- (void)addDebugMarker:(NSString *)marker range:(NSRange)range {}
- (void)removeAllDebugMarkers {}
@end

@interface FLSoftTexture : FLSoftObject <MTLTexture>
@end
@implementation FLSoftTexture {
    @public uint8_t *_bytes; NSUInteger _rowBytes, _bpp, _w, _h, _depth, _slices, _mips, _samples;
    MTLPixelFormat _fmt; MTLTextureType _type; MTLTextureUsage _usage; MTLStorageMode _storage; BOOL _owns;
    __weak id<MTLDevice> _device; FLSoftBuffer *_backingBuffer; FLSoftTexture *_parent;
    BOOL _framebufferOnly;
}
+ (Protocol *)fl_protocol { return @protocol(MTLTexture); }
- (instancetype)initWithDescriptor:(MTLTextureDescriptor *)d device:(id<MTLDevice>)dev bytes:(void *)bytes rowBytes:(NSUInteger)rb {
    if (!(self = [super init])) return nil;
    _fmt = d.pixelFormat; _bpp = fl_bpp(_fmt);
    if (!_bpp) { FLLOG("texture pixel format %lu unsupported", (unsigned long)_fmt); return nil; }
    _w = d.width; _h = MAX(d.height, 1); _depth = MAX(d.depth, 1); _slices = MAX(d.arrayLength, 1);
    if (d.textureType == MTLTextureTypeCube || d.textureType == MTLTextureTypeCubeArray) _slices *= 6;
    _mips = MAX(d.mipmapLevelCount, 1); _samples = MAX(d.sampleCount, 1); _type = d.textureType; _usage = d.usage;
    _storage = d.storageMode; _device = dev;
    if (bytes) { _bytes = bytes; _rowBytes = rb; _owns = NO; }
    else {
        _rowBytes = (_w * _bpp + 15) & ~(NSUInteger)15;
        // Level 0 only is stored at full size; the mip chain shares one allocation after it (prototype: level 0 is used).
        size_t total = _rowBytes * _h * _depth * _slices * 2;
        _bytes = calloc(1, total ? total : 16); _owns = YES;
        if (!_bytes) return nil;
    }
    return self;
}
- (void)dealloc { if (_owns) free(_bytes); }
- (id<MTLDevice>)device { return _device; }
- (NSUInteger)width { return _w; }
- (NSUInteger)height { return _h; }
- (NSUInteger)depth { return _depth; }
- (NSUInteger)arrayLength { return (_type == MTLTextureTypeCube || _type == MTLTextureTypeCubeArray) ? _slices / 6 : _slices; }
- (NSUInteger)mipmapLevelCount { return _mips; }
- (NSUInteger)sampleCount { return _samples; }
- (MTLPixelFormat)pixelFormat { return _fmt; }
- (MTLTextureType)textureType { return _type; }
- (MTLTextureUsage)usage { return _usage; }
- (MTLStorageMode)storageMode { return _storage; }
- (MTLCPUCacheMode)cpuCacheMode { return MTLCPUCacheModeDefaultCache; }
- (MTLHazardTrackingMode)hazardTrackingMode { return MTLHazardTrackingModeTracked; }
- (MTLResourceOptions)resourceOptions { return (MTLResourceOptions)(_storage << MTLResourceStorageModeShift); }
- (NSUInteger)allocatedSize { return _rowBytes * _h * _depth * _slices; }
- (BOOL)isFramebufferOnly { return _framebufferOnly; }
- (BOOL)allowGPUOptimizedContents { return NO; }
- (BOOL)isShareable { return NO; }
- (BOOL)isSparse { return NO; }
- (BOOL)isAliasable { return NO; }
- (id<MTLTexture>)parentTexture { return _parent; }
- (id<MTLTexture>)rootResource { return _parent; }
- (id<MTLBuffer>)buffer { return _backingBuffer; }
- (NSUInteger)bufferBytesPerRow { return _backingBuffer ? _rowBytes : 0; }
- (IOSurfaceRef)iosurface { return NULL; }
- (NSUInteger)iosurfacePlane { return 0; }
- (MTLTextureSwizzleChannels)swizzle { return MTLTextureSwizzleChannelsMake(MTLTextureSwizzleRed, MTLTextureSwizzleGreen, MTLTextureSwizzleBlue, MTLTextureSwizzleAlpha); }
- (MTLPurgeableState)setPurgeableState:(MTLPurgeableState)state { return MTLPurgeableStateNonVolatile; }
- (void)makeAliasable {}
- (uint8_t *)fl_slice:(NSUInteger)slice depth:(NSUInteger)z { return _bytes + _rowBytes * _h * (slice * _depth + z); }
- (void)replaceRegion:(MTLRegion)r mipmapLevel:(NSUInteger)level slice:(NSUInteger)slice withBytes:(const void *)src
          bytesPerRow:(NSUInteger)bpr bytesPerImage:(NSUInteger)bpi {
    if (level) { FLLOG("replaceRegion: mip level %lu ignored (prototype stores level 0)", (unsigned long)level); return; }
    for (NSUInteger z = 0; z < r.size.depth; z++)
        for (NSUInteger y = 0; y < r.size.height; y++)
            memcpy([self fl_slice:slice depth:r.origin.z + z] + (r.origin.y + y) * _rowBytes + r.origin.x * _bpp,
                   (const uint8_t *)src + z * bpi + y * bpr, r.size.width * _bpp);
}
- (void)replaceRegion:(MTLRegion)r mipmapLevel:(NSUInteger)level withBytes:(const void *)src bytesPerRow:(NSUInteger)bpr {
    [self replaceRegion:r mipmapLevel:level slice:0 withBytes:src bytesPerRow:bpr bytesPerImage:bpr * r.size.height];
}
- (void)getBytes:(void *)dst bytesPerRow:(NSUInteger)bpr bytesPerImage:(NSUInteger)bpi fromRegion:(MTLRegion)r
     mipmapLevel:(NSUInteger)level slice:(NSUInteger)slice {
    for (NSUInteger z = 0; z < r.size.depth; z++)
        for (NSUInteger y = 0; y < r.size.height; y++)
            memcpy((uint8_t *)dst + z * bpi + y * bpr,
                   [self fl_slice:slice depth:r.origin.z + z] + (r.origin.y + y) * _rowBytes + r.origin.x * _bpp, r.size.width * _bpp);
}
- (void)getBytes:(void *)dst bytesPerRow:(NSUInteger)bpr fromRegion:(MTLRegion)r mipmapLevel:(NSUInteger)level {
    [self getBytes:dst bytesPerRow:bpr bytesPerImage:bpr * r.size.height fromRegion:r mipmapLevel:level slice:0];
}
- (id<MTLTexture>)newTextureViewWithPixelFormat:(MTLPixelFormat)f {
    if (fl_bpp(f) != _bpp) { FLLOG("texture view %lu -> %lu: size mismatch", (unsigned long)_fmt, (unsigned long)f); return nil; }
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:f width:_w height:_h mipmapped:NO];
    d.textureType = _type; d.usage = _usage; d.storageMode = _storage; d.arrayLength = self.arrayLength; d.depth = _depth;
    FLSoftTexture *t = [[FLSoftTexture alloc] initWithDescriptor:d device:_device bytes:_bytes rowBytes:_rowBytes];
    t->_parent = self; t->_slices = _slices;
    return t;
}
- (void)fl_fill:(const uint8_t *)px bpp:(NSUInteger)n {
    if (n != _bpp) return;
    NSUInteger planes = _depth * _slices;
    for (NSUInteger p = 0; p < planes; p++)
        for (NSUInteger y = 0; y < _h; y++) {
            uint8_t *row = _bytes + _rowBytes * (_h * p + y);
            if (n == 4) { uint32_t v; memcpy(&v, px, 4); uint32_t *q = (uint32_t *)row; for (NSUInteger x = 0; x < _w; x++) q[x] = v; }
            else for (NSUInteger x = 0; x < _w; x++) memcpy(row + x * n, px, n);
        }
}
@end

// ---------------------------------------------------------------------------------------------------------------
// Command execution
@interface FLSoftCommandQueue : FLSoftObject <MTLCommandQueue>
@end
@interface FLSoftCommandBuffer : FLSoftObject <MTLCommandBuffer>
- (void)fl_add:(dispatch_block_t)op;
@end

@interface FLSoftRenderEncoder : FLSoftObject <MTLRenderCommandEncoder>
@end
@implementation FLSoftRenderEncoder { @public __weak FLSoftCommandBuffer *_cb; MTLRenderPassDescriptor *_rp; id<MTLDevice> _device; BOOL _warned; }
+ (Protocol *)fl_protocol { return @protocol(MTLRenderCommandEncoder); }
- (id<MTLDevice>)device { return _device; }
- (void)fl_drop:(const char *)what {
    long n = atomic_fetch_add(&fl_draws_dropped, 1) + 1;
    if (n == 1 || (n & (n - 1)) == 0) FLLOG("%s not rasterised (prototype: clear/load/store only); dropped=%ld", what, n);
}
- (void)endEncoding {
    MTLRenderPassDescriptor *rp = _rp; FLSoftCommandBuffer *cb = _cb; _rp = nil;
    [cb fl_add:^{
        for (NSUInteger i = 0; i < 8; i++) {
            MTLRenderPassColorAttachmentDescriptor *a = rp.colorAttachments[i];
            FLSoftTexture *t = (FLSoftTexture *)a.texture;
            if (![t isKindOfClass:[FLSoftTexture class]]) continue;
            if ((a.storeAction == MTLStoreActionMultisampleResolve || a.storeAction == MTLStoreActionStoreAndMultisampleResolve) &&
                [a.resolveTexture isKindOfClass:[FLSoftTexture class]]) {
                FLSoftTexture *rt = (FLSoftTexture *)a.resolveTexture;
                if (rt->_bpp == t->_bpp && rt->_w == t->_w && rt->_h == t->_h)
                    for (NSUInteger y = 0; y < t->_h; y++) memcpy(rt->_bytes + y * rt->_rowBytes, t->_bytes + y * t->_rowBytes, t->_w * t->_bpp);
            }
        }
    }];
}
// State setters are accepted and ignored until rasterisation exists.
- (void)setRenderPipelineState:(id<MTLRenderPipelineState>)s {}
- (void)setVertexBuffer:(id<MTLBuffer>)b offset:(NSUInteger)o atIndex:(NSUInteger)i {}
- (void)setFragmentBuffer:(id<MTLBuffer>)b offset:(NSUInteger)o atIndex:(NSUInteger)i {}
- (void)setVertexBytes:(const void *)b length:(NSUInteger)l atIndex:(NSUInteger)i {}
- (void)setFragmentBytes:(const void *)b length:(NSUInteger)l atIndex:(NSUInteger)i {}
- (void)setFragmentTexture:(id<MTLTexture>)t atIndex:(NSUInteger)i {}
- (void)setVertexTexture:(id<MTLTexture>)t atIndex:(NSUInteger)i {}
- (void)setFragmentSamplerState:(id<MTLSamplerState>)s atIndex:(NSUInteger)i {}
- (void)setViewport:(MTLViewport)v {}
- (void)setScissorRect:(MTLScissorRect)r {}
- (void)setCullMode:(MTLCullMode)m {}
- (void)setFrontFacingWinding:(MTLWinding)w {}
- (void)setTriangleFillMode:(MTLTriangleFillMode)m {}
- (void)setDepthStencilState:(id<MTLDepthStencilState>)s {}
- (void)setStencilReferenceValue:(uint32_t)v {}
- (void)setBlendColorRed:(float)r green:(float)g blue:(float)b alpha:(float)a {}
- (void)pushDebugGroup:(NSString *)s {}
- (void)popDebugGroup {}
- (void)insertDebugSignpost:(NSString *)s {}
- (void)drawPrimitives:(MTLPrimitiveType)t vertexStart:(NSUInteger)s vertexCount:(NSUInteger)c { [self fl_drop:"drawPrimitives"]; }
- (void)drawPrimitives:(MTLPrimitiveType)t vertexStart:(NSUInteger)s vertexCount:(NSUInteger)c instanceCount:(NSUInteger)n { [self fl_drop:"drawPrimitives"]; }
- (void)drawIndexedPrimitives:(MTLPrimitiveType)t indexCount:(NSUInteger)c indexType:(MTLIndexType)it indexBuffer:(id<MTLBuffer>)b indexBufferOffset:(NSUInteger)o { [self fl_drop:"drawIndexedPrimitives"]; }
- (void)drawIndexedPrimitives:(MTLPrimitiveType)t indexCount:(NSUInteger)c indexType:(MTLIndexType)it indexBuffer:(id<MTLBuffer>)b indexBufferOffset:(NSUInteger)o instanceCount:(NSUInteger)n { [self fl_drop:"drawIndexedPrimitives"]; }
@end

@interface FLSoftBlitEncoder : FLSoftObject <MTLBlitCommandEncoder>
@end
@implementation FLSoftBlitEncoder { @public __weak FLSoftCommandBuffer *_cb; id<MTLDevice> _device; }
+ (Protocol *)fl_protocol { return @protocol(MTLBlitCommandEncoder); }
- (id<MTLDevice>)device { return _device; }
- (void)endEncoding {}
- (void)pushDebugGroup:(NSString *)s {}
- (void)popDebugGroup {}
- (void)insertDebugSignpost:(NSString *)s {}
- (void)synchronizeResource:(id<MTLResource>)r {}
- (void)synchronizeTexture:(id<MTLTexture>)t slice:(NSUInteger)s level:(NSUInteger)l {}
- (void)generateMipmapsForTexture:(id<MTLTexture>)t { FLLOG("generateMipmapsForTexture: no-op (prototype stores level 0)"); }
- (void)fillBuffer:(id<MTLBuffer>)b range:(NSRange)r value:(uint8_t)v {
    FLSoftBuffer *fb = (FLSoftBuffer *)b; [_cb fl_add:^{ memset((uint8_t *)fb->_bytes + r.location, v, r.length); }];
}
- (void)copyFromBuffer:(id<MTLBuffer>)s sourceOffset:(NSUInteger)so toBuffer:(id<MTLBuffer>)d destinationOffset:(NSUInteger)dof size:(NSUInteger)n {
    FLSoftBuffer *sb = (FLSoftBuffer *)s, *db = (FLSoftBuffer *)d;
    [_cb fl_add:^{ memmove((uint8_t *)db->_bytes + dof, (uint8_t *)sb->_bytes + so, n); }];
}
- (void)copyFromBuffer:(id<MTLBuffer>)s sourceOffset:(NSUInteger)so sourceBytesPerRow:(NSUInteger)bpr sourceBytesPerImage:(NSUInteger)bpi
            sourceSize:(MTLSize)sz toTexture:(id<MTLTexture>)d destinationSlice:(NSUInteger)ds destinationLevel:(NSUInteger)dl
     destinationOrigin:(MTLOrigin)o {
    FLSoftBuffer *sb = (FLSoftBuffer *)s; FLSoftTexture *t = (FLSoftTexture *)d;
    [_cb fl_add:^{ [t replaceRegion:(MTLRegion){o, sz} mipmapLevel:dl slice:ds withBytes:(uint8_t *)sb->_bytes + so bytesPerRow:bpr bytesPerImage:bpi]; }];
}
- (void)copyFromTexture:(id<MTLTexture>)s sourceSlice:(NSUInteger)ss sourceLevel:(NSUInteger)sl sourceOrigin:(MTLOrigin)so
             sourceSize:(MTLSize)sz toBuffer:(id<MTLBuffer>)d destinationOffset:(NSUInteger)dof destinationBytesPerRow:(NSUInteger)bpr
destinationBytesPerImage:(NSUInteger)bpi {
    FLSoftTexture *t = (FLSoftTexture *)s; FLSoftBuffer *db = (FLSoftBuffer *)d;
    [_cb fl_add:^{ [t getBytes:(uint8_t *)db->_bytes + dof bytesPerRow:bpr bytesPerImage:bpi fromRegion:(MTLRegion){so, sz} mipmapLevel:sl slice:ss]; }];
}
- (void)copyFromTexture:(id<MTLTexture>)s sourceSlice:(NSUInteger)ss sourceLevel:(NSUInteger)sl sourceOrigin:(MTLOrigin)so
             sourceSize:(MTLSize)sz toTexture:(id<MTLTexture>)d destinationSlice:(NSUInteger)ds destinationLevel:(NSUInteger)dl
      destinationOrigin:(MTLOrigin)dorg {
    FLSoftTexture *st = (FLSoftTexture *)s, *dt = (FLSoftTexture *)d;
    [_cb fl_add:^{
        if (st->_bpp != dt->_bpp) return;
        for (NSUInteger z = 0; z < sz.depth; z++)
            for (NSUInteger y = 0; y < sz.height; y++)
                memcpy([dt fl_slice:ds depth:dorg.z + z] + (dorg.y + y) * dt->_rowBytes + dorg.x * dt->_bpp,
                       [st fl_slice:ss depth:so.z + z] + (so.y + y) * st->_rowBytes + so.x * st->_bpp, sz.width * st->_bpp);
    }];
}
- (void)copyFromTexture:(id<MTLTexture>)s toTexture:(id<MTLTexture>)d {
    FLSoftTexture *st = (FLSoftTexture *)s;
    [self copyFromTexture:s sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0) sourceSize:MTLSizeMake(st->_w, st->_h, st->_depth)
                toTexture:d destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0,0,0)];
}
@end

// Drawables -----------------------------------------------------------------------------------------------------
@interface FLSoftDrawable : FLSoftObject <CAMetalDrawable>
@end
@implementation FLSoftDrawable {
    @public FLSoftTexture *_texture; __weak CAMetalLayer *_layer; NSUInteger _id; CFTimeInterval _presentedTime;
    NSMutableArray *_presentedHandlers; dispatch_semaphore_t _pool; BOOL _presented, _returned;
}
+ (Protocol *)fl_protocol { return @protocol(CAMetalDrawable); }
- (id<MTLTexture>)texture { return _texture; }
- (CAMetalLayer *)layer { return _layer; }
- (NSUInteger)drawableID { return _id; }
- (CFTimeInterval)presentedTime { return _presentedTime; }
- (void)addPresentedHandler:(MTLDrawablePresentedHandler)h { @synchronized (self) { [_presentedHandlers addObject:[h copy]]; } }
- (void)fl_return { @synchronized (self) { if (_returned) return; _returned = YES; } dispatch_semaphore_signal(_pool); }
- (void)dealloc { if (!_returned) dispatch_semaphore_signal(_pool); }
- (void)fl_presentNow {
    FLSoftTexture *t = _texture; CAMetalLayer *layer = _layer;
    if (!t || !layer) { [self fl_return]; return; }
    // Copy the pixels so the drawable can be reused at once (CA keeps the CGImage).
    size_t rb = t->_w * 4; size_t n = rb * t->_h; uint8_t *copy = malloc(n);
    CGBitmapInfo info; BOOL ok = YES;
    if (t->_fmt == MTLPixelFormatBGRA8Unorm || t->_fmt == MTLPixelFormatBGRA8Unorm_sRGB) {
        for (NSUInteger y = 0; y < t->_h; y++) memcpy(copy + y * rb, t->_bytes + y * t->_rowBytes, rb);
        info = kCGImageAlphaPremultipliedFirst | kCGBitmapByteOrder32Little;
    } else if (t->_fmt == MTLPixelFormatRGBA8Unorm || t->_fmt == MTLPixelFormatRGBA8Unorm_sRGB) {
        for (NSUInteger y = 0; y < t->_h; y++) memcpy(copy + y * rb, t->_bytes + y * t->_rowBytes, rb);
        info = kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big;
    } else if (t->_fmt == MTLPixelFormatRGBA16Float) {
        for (NSUInteger y = 0; y < t->_h; y++) {
            const __fp16 *s = (const __fp16 *)(t->_bytes + y * t->_rowBytes); uint8_t *d = copy + y * rb;
            for (NSUInteger x = 0; x < t->_w; x++) for (int c = 0; c < 4; c++) d[4*x+c] = fl_u8(c == 3 ? s[4*x+c] : fl_lin2srgb(s[4*x+c]));
        }
        info = kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big;
    } else { ok = NO; info = 0; }
    [self fl_return];
    if (!ok) { free(copy); FLLOG("present: pixel format %lu not presentable", (unsigned long)t->_fmt); return; }
    CFDataRef data = CFDataCreateWithBytesNoCopy(NULL, copy, n, kCFAllocatorMalloc);
    CGDataProviderRef dp = CGDataProviderCreateWithCFData(data); CFRelease(data);
    CGColorSpaceRef cs = layer.colorspace ? CGColorSpaceRetain(layer.colorspace) : CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
    CGImageRef img = CGImageCreate(t->_w, t->_h, 8, 32, rb, cs, info, dp, NULL, false, kCGRenderingIntentDefault);
    CGColorSpaceRelease(cs); CGDataProviderRelease(dp);
    NSArray *handlers; @synchronized (self) { handlers = [_presentedHandlers copy]; [_presentedHandlers removeAllObjects]; }
    id obj = (__bridge_transfer id)img;
    dispatch_block_t apply = ^{
        // QuartzCore treats `contents' on a CAMetalLayer as undefined behaviour, so the frame goes to one private,
        // non-interactive sublayer that tracks the layer's bounds.
        [CATransaction begin]; [CATransaction setDisableActions:YES];
        CALayer *sl = objc_getAssociatedObject(layer, kFLTexKey);
        if (!sl) { sl = [CALayer layer]; sl.name = @"FLSoftMetalPresent"; sl.contentsGravity = kCAGravityResize;
                   objc_setAssociatedObject(layer, kFLTexKey, sl, OBJC_ASSOCIATION_RETAIN); [layer addSublayer:sl]; }
        if (!CGRectEqualToRect(sl.frame, layer.bounds)) sl.frame = layer.bounds;
        sl.contentsScale = layer.contentsScale;
        sl.contents = obj;
        [CATransaction commit];
        self->_presentedTime = CACurrentMediaTime();
        for (MTLDrawablePresentedHandler h in handlers) h(self);
    };
    if ([NSThread isMainThread]) apply(); else dispatch_async(dispatch_get_main_queue(), apply);
}
- (void)present { [self fl_presentNow]; }
- (void)presentAtTime:(CFTimeInterval)t { [self fl_presentNow]; }
- (void)presentAfterMinimumDuration:(CFTimeInterval)d { [self fl_presentNow]; }
@end

@implementation FLSoftCommandBuffer {
    @public NSMutableArray<dispatch_block_t> *_ops; NSMutableArray *_completed, *_scheduled, *_present;
    __weak FLSoftCommandQueue *_queue; id<MTLDevice> _device; dispatch_queue_t _q; dispatch_group_t _done;
    MTLCommandBufferStatus _status; BOOL _committed;
}
+ (Protocol *)fl_protocol { return @protocol(MTLCommandBuffer); }
- (instancetype)initWithQueue:(FLSoftCommandQueue *)q device:(id<MTLDevice>)d serial:(dispatch_queue_t)sq {
    if (!(self = [super init])) return nil;
    _ops = [NSMutableArray array]; _completed = [NSMutableArray array]; _scheduled = [NSMutableArray array]; _present = [NSMutableArray array];
    _queue = q; _device = d; _q = sq; _done = dispatch_group_create(); _status = MTLCommandBufferStatusNotEnqueued;
    return self;
}
- (void)fl_add:(dispatch_block_t)op { @synchronized (self) { [_ops addObject:[op copy]]; } }
- (id<MTLDevice>)device { return _device; }
- (id<MTLCommandQueue>)commandQueue { return (id<MTLCommandQueue>)_queue; }
- (BOOL)retainedReferences { return YES; }
- (MTLCommandBufferErrorOption)errorOptions { return MTLCommandBufferErrorOptionNone; }
- (MTLCommandBufferStatus)status { return _status; }
- (NSError *)error { return nil; }
- (id<MTLLogContainer>)logs { return nil; }
- (CFTimeInterval)kernelStartTime { return 0; }
- (CFTimeInterval)kernelEndTime { return 0; }
- (CFTimeInterval)GPUStartTime { return 0; }
- (CFTimeInterval)GPUEndTime { return 0; }
- (void)pushDebugGroup:(NSString *)s {}
- (void)popDebugGroup {}
- (void)enqueue { if (_status == MTLCommandBufferStatusNotEnqueued) _status = MTLCommandBufferStatusEnqueued; }
- (void)addScheduledHandler:(MTLCommandBufferHandler)h { [_scheduled addObject:[h copy]]; }
- (void)addCompletedHandler:(MTLCommandBufferHandler)h { @synchronized (self) { [_completed addObject:[h copy]]; } }
- (void)presentDrawable:(id<MTLDrawable>)d { [_present addObject:d]; }
- (void)presentDrawable:(id<MTLDrawable>)d atTime:(CFTimeInterval)t { [_present addObject:d]; }
- (void)presentDrawable:(id<MTLDrawable>)d afterMinimumDuration:(CFTimeInterval)t { [_present addObject:d]; }
- (void)encodeWaitForEvent:(id<MTLEvent>)e value:(uint64_t)v {}
- (void)encodeSignalEvent:(id<MTLEvent>)e value:(uint64_t)v {}
- (id<MTLRenderCommandEncoder>)renderCommandEncoderWithDescriptor:(MTLRenderPassDescriptor *)rp {
    MTLRenderPassDescriptor *p = [rp copy];
    [self fl_add:^{
        for (NSUInteger i = 0; i < 8; i++) {
            MTLRenderPassColorAttachmentDescriptor *a = p.colorAttachments[i];
            FLSoftTexture *t = (FLSoftTexture *)a.texture;
            if (![t isKindOfClass:[FLSoftTexture class]] || a.loadAction != MTLLoadActionClear) continue;
            uint8_t px[16]; NSUInteger n = fl_encode_color(t->_fmt, a.clearColor, px);
            if (n) [t fl_fill:px bpp:n]; else FLLOG("clear: pixel format %lu unsupported", (unsigned long)t->_fmt);
        }
        FLSoftTexture *dt = (FLSoftTexture *)p.depthAttachment.texture;
        if ([dt isKindOfClass:[FLSoftTexture class]] && p.depthAttachment.loadAction == MTLLoadActionClear) {
            if (dt->_fmt == MTLPixelFormatDepth32Float) { float v = p.depthAttachment.clearDepth; [dt fl_fill:(uint8_t *)&v bpp:4]; }
            else if (dt->_fmt == MTLPixelFormatDepth32Float_Stencil8) {
                uint8_t px[8] = {0}; float v = p.depthAttachment.clearDepth; memcpy(px, &v, 4); px[4] = (uint8_t)p.stencilAttachment.clearStencil;
                [dt fl_fill:px bpp:8];
            } else if (dt->_fmt == MTLPixelFormatDepth16Unorm) { uint16_t v = (uint16_t)lrint(p.depthAttachment.clearDepth * 65535); [dt fl_fill:(uint8_t *)&v bpp:2]; }
        }
        FLSoftTexture *st = (FLSoftTexture *)p.stencilAttachment.texture;
        if ([st isKindOfClass:[FLSoftTexture class]] && st != dt && st->_fmt == MTLPixelFormatStencil8 && p.stencilAttachment.loadAction == MTLLoadActionClear) {
            uint8_t v = (uint8_t)p.stencilAttachment.clearStencil; [st fl_fill:&v bpp:1];
        }
    }];
    FLSoftRenderEncoder *e = [FLSoftRenderEncoder new]; e->_cb = self; e->_rp = p; e->_device = _device;
    return e;
}
- (id<MTLBlitCommandEncoder>)blitCommandEncoder { FLSoftBlitEncoder *e = [FLSoftBlitEncoder new]; e->_cb = self; e->_device = _device; return e; }
- (void)commit {
    @synchronized (self) { if (_committed) return; _committed = YES; }
    _status = MTLCommandBufferStatusCommitted;
    NSArray *ops; @synchronized (self) { ops = [_ops copy]; [_ops removeAllObjects]; }
    NSArray *present = [_present copy];
    dispatch_group_enter(_done);
    dispatch_async(_q, ^{
        self->_status = MTLCommandBufferStatusScheduled;
        for (MTLCommandBufferHandler h in self->_scheduled) h(self);
        for (dispatch_block_t op in ops) op();
        self->_status = MTLCommandBufferStatusCompleted;
        for (id d in present) { if ([d isKindOfClass:[FLSoftDrawable class]]) [(FLSoftDrawable *)d fl_presentNow]; else [d present]; }
        NSArray *hs; @synchronized (self) { hs = [self->_completed copy]; }
        for (MTLCommandBufferHandler h in hs) h(self);
        dispatch_group_leave(self->_done);
    });
}
- (void)waitUntilScheduled { [self waitUntilCompleted]; }
- (void)waitUntilCompleted { if (_committed) dispatch_group_wait(_done, DISPATCH_TIME_FOREVER); }
@end

@implementation FLSoftCommandQueue { @public id<MTLDevice> _device; dispatch_queue_t _q; }
+ (Protocol *)fl_protocol { return @protocol(MTLCommandQueue); }
- (instancetype)initWithDevice:(id<MTLDevice>)d {
    if ((self = [super init])) { _device = d; _q = dispatch_queue_create("frostline.softmetal.queue", DISPATCH_QUEUE_SERIAL); }
    return self;
}
- (id<MTLDevice>)device { return _device; }
- (id<MTLCommandBuffer>)commandBuffer { return [[FLSoftCommandBuffer alloc] initWithQueue:self device:_device serial:_q]; }
- (id<MTLCommandBuffer>)commandBufferWithUnretainedReferences { return [self commandBuffer]; }
- (id<MTLCommandBuffer>)commandBufferWithDescriptor:(MTLCommandBufferDescriptor *)d { return [self commandBuffer]; }
- (void)insertDebugCaptureBoundary {}
- (void)addResidencySet:(id<MTLResidencySet>)r {}
- (void)removeResidencySet:(id<MTLResidencySet>)r {}
@end

// ---------------------------------------------------------------------------------------------------------------
static NSError *fl_err(NSString *what) {
    return [NSError errorWithDomain:MTLLibraryErrorDomain code:MTLLibraryErrorUnsupported
                           userInfo:@{NSLocalizedDescriptionKey: [NSString stringWithFormat:
                               @"Frostline CPU Metal device (prototype): %@ is not supported yet", what]}];
}

@interface FLSoftDevice : FLSoftObject <MTLDevice>
@end
@implementation FLSoftDevice
+ (Protocol *)fl_protocol { return @protocol(MTLDevice); }
- (NSString *)name { return @"Frostline CPU (prototype)"; }
- (uint64_t)registryID { return 0x46524f53544cULL; }
- (BOOL)isLowPower { return NO; }
- (BOOL)hasUnifiedMemory { return YES; }
- (uint64_t)recommendedMaxWorkingSetSize { return 1ULL << 30; }
- (NSUInteger)currentAllocatedSize { return 0; }
- (MTLSize)maxThreadsPerThreadgroup { return MTLSizeMake(256, 256, 64); }
- (NSUInteger)maxThreadgroupMemoryLength { return 32768; }
- (NSUInteger)maxBufferLength { return 1UL << 30; }
- (NSUInteger)maxArgumentBufferSamplerCount { return 16; }
- (BOOL)areProgrammableSamplePositionsSupported { return NO; }
- (BOOL)areRasterOrderGroupsSupported { return NO; }
- (BOOL)isDepth24Stencil8PixelFormatSupported { return NO; }
- (BOOL)supportsFamily:(MTLGPUFamily)f { return NO; }   // honest: no family's mandatory features are implemented
- (BOOL)supportsFeatureSet:(MTLFeatureSet)fs { return NO; }
- (BOOL)supportsTextureSampleCount:(NSUInteger)n { return n == 1; }
- (BOOL)supportsRaytracing { return NO; }
- (BOOL)supportsFunctionPointers { return NO; }
- (BOOL)supportsDynamicLibraries { return NO; }
- (BOOL)supports32BitFloatFiltering { return NO; }
- (BOOL)supports32BitMSAA { return NO; }
- (BOOL)supportsBCTextureCompression { return NO; }
- (BOOL)supportsPullModelInterpolation { return NO; }
- (BOOL)supportsShaderBarycentricCoordinates { return NO; }
- (BOOL)supportsQueryTextureLOD { return NO; }
- (MTLArgumentBuffersTier)argumentBuffersSupport { return MTLArgumentBuffersTier1; }
- (MTLReadWriteTextureTier)readWriteTextureSupport { return MTLReadWriteTextureTierNone; }
- (NSUInteger)minimumLinearTextureAlignmentForPixelFormat:(MTLPixelFormat)f { return 16; }
- (NSUInteger)minimumTextureBufferAlignmentForPixelFormat:(MTLPixelFormat)f { return 16; }
- (id<MTLCommandQueue>)newCommandQueue { return [[FLSoftCommandQueue alloc] initWithDevice:self]; }
- (id<MTLCommandQueue>)newCommandQueueWithMaxCommandBufferCount:(NSUInteger)n { return [self newCommandQueue]; }
- (id<MTLCommandQueue>)newCommandQueueWithDescriptor:(MTLCommandQueueDescriptor *)d { return [self newCommandQueue]; }
- (id<MTLBuffer>)newBufferWithLength:(NSUInteger)len options:(MTLResourceOptions)o {
    FLSoftBuffer *b = [FLSoftBuffer new]; b->_bytes = calloc(1, len ? len : 1); b->_length = len; b->_owns = YES; b->_device = self; b->_options = o;
    return b->_bytes ? b : nil;
}
- (id<MTLBuffer>)newBufferWithBytes:(const void *)p length:(NSUInteger)len options:(MTLResourceOptions)o {
    FLSoftBuffer *b = (FLSoftBuffer *)[self newBufferWithLength:len options:o]; if (b && p) memcpy(b->_bytes, p, len); return b;
}
- (id<MTLBuffer>)newBufferWithBytesNoCopy:(void *)p length:(NSUInteger)len options:(MTLResourceOptions)o deallocator:(void (^)(void *, NSUInteger))d {
    FLSoftBuffer *b = [FLSoftBuffer new]; b->_bytes = p; b->_length = len; b->_dealloc = [d copy]; b->_device = self; b->_options = o; return b;
}
- (id<MTLTexture>)newTextureWithDescriptor:(MTLTextureDescriptor *)d {
    return [[FLSoftTexture alloc] initWithDescriptor:d device:self bytes:NULL rowBytes:0];
}
- (MTLSizeAndAlign)heapTextureSizeAndAlignWithDescriptor:(MTLTextureDescriptor *)d {
    return (MTLSizeAndAlign){ ((d.width * MAX(fl_bpp(d.pixelFormat), 1) + 15) & ~15UL) * MAX(d.height, 1), 16 };
}
- (MTLSizeAndAlign)heapBufferSizeAndAlignWithLength:(NSUInteger)l options:(MTLResourceOptions)o { return (MTLSizeAndAlign){ (l + 15) & ~15UL, 16 }; }
- (id<MTLSamplerState>)newSamplerStateWithDescriptor:(MTLSamplerDescriptor *)d { return (id<MTLSamplerState>)[FLSoftObject new]; }
- (id<MTLDepthStencilState>)newDepthStencilStateWithDescriptor:(MTLDepthStencilDescriptor *)d { return (id<MTLDepthStencilState>)[FLSoftObject new]; }
- (id<MTLFence>)newFence { return (id<MTLFence>)[FLSoftObject new]; }
- (id<MTLLibrary>)newDefaultLibrary { FLLOG("newDefaultLibrary -> nil (no shader execution yet)"); return nil; }
- (id<MTLLibrary>)newDefaultLibraryWithBundle:(NSBundle *)b error:(NSError **)e { if (e) *e = fl_err(@"metallib loading"); FLLOG("newDefaultLibraryWithBundle -> nil"); return nil; }
- (id<MTLLibrary>)newLibraryWithData:(dispatch_data_t)d error:(NSError **)e { if (e) *e = fl_err(@"metallib loading"); FLLOG("newLibraryWithData -> nil"); return nil; }
- (id<MTLLibrary>)newLibraryWithURL:(NSURL *)u error:(NSError **)e { if (e) *e = fl_err(@"metallib loading"); FLLOG("newLibraryWithURL -> nil"); return nil; }
- (id<MTLLibrary>)newLibraryWithSource:(NSString *)s options:(MTLCompileOptions *)o error:(NSError **)e {
    if (e) *e = fl_err(@"MSL source compilation"); FLLOG("newLibraryWithSource -> nil"); return nil;
}
- (void)newLibraryWithSource:(NSString *)s options:(MTLCompileOptions *)o completionHandler:(MTLNewLibraryCompletionHandler)h {
    FLLOG("newLibraryWithSource:async -> nil"); h(nil, fl_err(@"MSL source compilation"));
}
- (id<MTLRenderPipelineState>)newRenderPipelineStateWithDescriptor:(MTLRenderPipelineDescriptor *)d error:(NSError **)e {
    if (e) *e = fl_err(@"render pipelines"); FLLOG("newRenderPipelineState -> nil"); return nil;
}
- (id<MTLComputePipelineState>)newComputePipelineStateWithFunction:(id<MTLFunction>)f error:(NSError **)e {
    if (e) *e = fl_err(@"compute pipelines"); FLLOG("newComputePipelineState -> nil"); return nil;
}
@end

// ---------------------------------------------------------------------------------------------------------------
// CAMetalLayer: CPU drawables for this device. Apple's -nextDrawable is kept for any other device.
static id (*fl_orig_nextDrawable)(id, SEL);
static id fl_nextDrawable(CAMetalLayer *self, SEL _cmd) {
    id<MTLDevice> dev = self.device;
    if (![(id)dev isKindOfClass:[FLSoftDevice class]]) return fl_orig_nextDrawable ? fl_orig_nextDrawable(self, _cmd) : nil;
    dispatch_semaphore_t pool;
    @synchronized (self) {
        pool = objc_getAssociatedObject(self, kFLPoolKey);
        if (!pool) { pool = dispatch_semaphore_create(MAX(self.maximumDrawableCount, 2)); objc_setAssociatedObject(self, kFLPoolKey, pool, OBJC_ASSOCIATION_RETAIN); }
    }
    long waited = dispatch_semaphore_wait(pool, self.allowsNextDrawableTimeout ? dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC) : DISPATCH_TIME_FOREVER);
    if (waited) return nil;
    CGSize sz = self.drawableSize;
    if (sz.width < 1 || sz.height < 1) sz = CGSizeMake(self.bounds.size.width * self.contentsScale, self.bounds.size.height * self.contentsScale);
    if (sz.width < 1 || sz.height < 1) { dispatch_semaphore_signal(pool); return nil; }
    MTLPixelFormat pf = self.pixelFormat ?: MTLPixelFormatBGRA8Unorm;
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:pf width:(NSUInteger)sz.width height:(NSUInteger)sz.height mipmapped:NO];
    d.usage = MTLTextureUsageRenderTarget | (self.framebufferOnly ? 0 : MTLTextureUsageShaderRead);
    FLSoftTexture *t = [[FLSoftTexture alloc] initWithDescriptor:d device:dev bytes:NULL rowBytes:0];
    if (!t) { dispatch_semaphore_signal(pool); return nil; }
    t->_framebufferOnly = self.framebufferOnly;
    FLSoftDrawable *dr = [FLSoftDrawable new];
    dr->_texture = t; dr->_layer = self; dr->_pool = pool; dr->_presentedHandlers = [NSMutableArray array];
    @synchronized (self) {
        NSNumber *n = objc_getAssociatedObject(self, kFLIdKey); dr->_id = n.unsignedIntegerValue + 1;
        objc_setAssociatedObject(self, kFLIdKey, @(dr->_id), OBJC_ASSOCIATION_RETAIN);
    }
    return dr;
}

// ---------------------------------------------------------------------------------------------------------------
// Device creation and rebinding
static FLSoftDevice *fl_shared;
static id<MTLDevice> fl_device(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{ fl_shared = [FLSoftDevice new]; FLLOG("created CPU device %p", fl_shared); });
    return fl_shared;
}
static id<MTLDevice> fl_system_device(void) {
    static id<MTLDevice> sys; static dispatch_once_t once;
    dispatch_once(&once, ^{ sys = MTLCreateSystemDefaultDevice(); FLLOG("system default device: %s", sys ? [[sys description] UTF8String] : "nil"); });
    return sys;
}
static void *fl_MTLCreateSystemDefaultDevice(void) {
    id<MTLDevice> d = fl_system_device() ?: fl_device();
    return (__bridge_retained void *)d;
}
static void *fl_MTLCopyAllDevices(void) {
    NSArray *a = fl_system_device() ? MTLCopyAllDevices() : @[fl_device()];
    return (__bridge_retained void *)a;
}

struct fl_rebind { const char *name; void *replacement; };
static const struct fl_rebind fl_rebinds[] = {
    {"_MTLCreateSystemDefaultDevice", (void *)fl_MTLCreateSystemDefaultDevice},
    {"_MTLCopyAllDevices", (void *)fl_MTLCopyAllDevices},
};

static void fl_rebind_section(const struct mach_header_64 *mh, intptr_t slide, const struct section_64 *sect,
                              const struct nlist_64 *symtab, const char *strtab, const uint32_t *indirect, const char *path) {
    uint32_t *ind = (uint32_t *)indirect + sect->reserved1;
    void **slots = (void **)((uintptr_t)slide + sect->addr);
    for (uint64_t i = 0; i < sect->size / sizeof(void *); i++) {
        uint32_t si = ind[i];
        if (si == INDIRECT_SYMBOL_ABS || si == INDIRECT_SYMBOL_LOCAL || si == (INDIRECT_SYMBOL_LOCAL | INDIRECT_SYMBOL_ABS)) continue;
        const char *nm = strtab + symtab[si].n_un.n_strx;
        for (size_t k = 0; k < sizeof fl_rebinds / sizeof fl_rebinds[0]; k++) {
            if (strcmp(nm, fl_rebinds[k].name)) continue;
            uintptr_t page = (uintptr_t)&slots[i] & ~(uintptr_t)(getpagesize() - 1);
            mprotect((void *)page, getpagesize() * 2, PROT_READ | PROT_WRITE);
            slots[i] = fl_rebinds[k].replacement;
            FLLOG("rebound %s in %s", nm, path);
        }
    }
}

static void fl_image_added(const struct mach_header *mh0, intptr_t slide) {
    const struct mach_header_64 *mh = (const struct mach_header_64 *)mh0;
    Dl_info info; if (!dladdr(mh, &info) || !info.dli_fname) return;
    const char *path = info.dli_fname;
    if (strstr(path, "libFrostlineSoftMetal")) return;
    if (!fl_scope_all && (strstr(path, "/System/Library/") || strstr(path, "/usr/lib/"))) return;
    const struct segment_command_64 *linkedit = NULL; const struct symtab_command *st = NULL; const struct dysymtab_command *dst = NULL;
    const uint8_t *p = (const uint8_t *)(mh + 1);
    for (uint32_t i = 0; i < mh->ncmds; i++, p += ((const struct load_command *)p)->cmdsize) {
        const struct load_command *lc = (const struct load_command *)p;
        if (lc->cmd == LC_SEGMENT_64 && !strcmp(((const struct segment_command_64 *)lc)->segname, SEG_LINKEDIT)) linkedit = (const void *)lc;
        else if (lc->cmd == LC_SYMTAB) st = (const void *)lc;
        else if (lc->cmd == LC_DYSYMTAB) dst = (const void *)lc;
    }
    if (!linkedit || !st || !dst || !dst->nindirectsyms) return;
    uintptr_t base = (uintptr_t)slide + linkedit->vmaddr - linkedit->fileoff;
    const struct nlist_64 *symtab = (const void *)(base + st->symoff);
    const char *strtab = (const char *)(base + st->stroff);
    const uint32_t *indirect = (const uint32_t *)(base + dst->indirectsymoff);
    p = (const uint8_t *)(mh + 1);
    for (uint32_t i = 0; i < mh->ncmds; i++, p += ((const struct load_command *)p)->cmdsize) {
        const struct segment_command_64 *seg = (const void *)p;
        if (seg->cmd != LC_SEGMENT_64) continue;
        if (strcmp(seg->segname, SEG_DATA) && strcmp(seg->segname, "__DATA_CONST") && strcmp(seg->segname, "__AUTH_CONST") && strcmp(seg->segname, "__AUTH")) continue;
        const struct section_64 *s = (const void *)(seg + 1);
        for (uint32_t j = 0; j < seg->nsects; j++) {
            uint32_t type = s[j].flags & SECTION_TYPE;
            if (type == S_LAZY_SYMBOL_POINTERS || type == S_NON_LAZY_SYMBOL_POINTERS)
                fl_rebind_section(mh, slide, &s[j], symtab, strtab, indirect, path);
        }
    }
}

__attribute__((constructor)) static void fl_init(void) {
    const char *on = getenv("FROSTLINE_SOFT_METAL");
    if (on && !strcmp(on, "0")) { FLLOG("disabled (FROSTLINE_SOFT_METAL=0)"); return; }
    const char *scope = getenv("FROSTLINE_SOFT_METAL_SCOPE");
    fl_scope_all = scope && !strcmp(scope, "all");
    Method m = class_getInstanceMethod([CAMetalLayer class], @selector(nextDrawable));
    if (m) fl_orig_nextDrawable = (id (*)(id, SEL))method_setImplementation(m, (IMP)fl_nextDrawable);
    _dyld_register_func_for_add_image(fl_image_added);
    FLLOG("loaded (scope=%s)", fl_scope_all ? "all" : "app");
}

// Exported for diagnostics and for a direct opt-in.
__attribute__((visibility("default"))) id<MTLDevice> FLSoftMetalCreateDevice(void) { return fl_device(); }
__attribute__((visibility("default"))) long FLSoftMetalDroppedDraws(void) { return atomic_load(&fl_draws_dropped); }
