#include <metal_stdlib>
using namespace metal;
fragment float4 offset_sample(texture2d<float> image [[texture(0)]], sampler state [[sampler(0)]]) {
    return image.sample(state, float2(0.5), level(0.0), int2(1, -1));
}
