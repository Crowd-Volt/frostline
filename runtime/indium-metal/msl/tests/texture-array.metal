#include <metal_stdlib>
using namespace metal;
fragment float4 array_sample(float4 position [[position]], texture2d_array<float> image [[texture(0)]], sampler state [[sampler(0)]]) {
    return image.sample(state, position.xy, 2u);
}
