#include <metal_stdlib>
using namespace metal;
fragment float4 array_sample(texture2d_array<float> image [[texture(0)]], sampler state [[sampler(0)]]) {
    return image.sample(state, float2(0.5), 2u);
}
