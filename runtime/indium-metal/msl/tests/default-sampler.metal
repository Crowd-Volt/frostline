#include <metal_stdlib>
using namespace metal;
fragment float4 sample_default(texture2d<float> image [[texture(0)]]) {
    constexpr sampler default_state;
    constexpr sampler explicit_state(coord::normalized, address::clamp_to_edge, filter::nearest, mip_filter::none);
    return image.sample(default_state, float2(0.5)) + image.sample(explicit_state, float2(0.5));
}
