// lab 3 v115: the source shapes SceneKit's commonprofile shaders use (written for this test, not SceneKit's text)
#include <metal_stdlib>
#include <TargetConditionals.h>
using namespace metal;
#if TARGET_OS_SIMULATOR && TARGET_OS_IOS && !TARGET_OS_OSX
#define FL_TC_OK 1
#endif
struct Light { float4 color; uint8_t kind; union { struct { float4 scale[2]; } directional; struct { float4 factors; } omni; }; };
struct Uniforms { float4 tint; };
inline half twice(half v) { return v * 2.0h; }
inline float twice(float v) { return v * 2.0f; }
template <class U> inline U pick(U a, U b) { return a; }
template <class U> inline U pick(U a, U b) { return b; }
inline float shade(Light l) { return l.color.x + l.directional.scale[1].y; }
fragment float4 shapes_frag(float4 pos [[position]],
                            constant Light* lights [[buffer(0)]],
                            constant Uniforms& uniforms,
                            texture2d<float> colorTexture,
                            sampler colorSampler,
                            depth2d<float> shadowMap [[texture(0)]],
                            sampler shadowSampler [[sampler(0)]],
                            texture1d<ushort> lightIndices) {
    Light first = lights[0];
    float s = shadowMap.sample_compare(shadowSampler, pos.xy, 0.5f) + shadowMap.sample_compare(shadowSampler, pos.xy, 0.5f, int2(1, 0));
    uint index = lightIndices.read((ushort)pos.x).x;
    float4 c = colorTexture.sample(colorSampler, pos.xy) * uniforms.tint;
    return float4(c.rgb * twice(s) * pick(1.0f, 0.5f), shade(first) + float(index) + FL_TC_OK + M_1_PI_H);
}
