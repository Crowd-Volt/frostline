#include <metal_stdlib>
using namespace metal;
[[clang::noinline]] float4 resource_helper(texture2d<float> image, sampler state, float2 uv) {
    float4 color = float4(0.0);
    color += image.sample(state, uv + float2(0.0 / 1000.0, 0.0));
    return color;
}
fragment float4 resource_caller(texture2d<float> image [[texture(0)]], sampler state [[sampler(0)]], float4 position [[position]]) { return resource_helper(image, state, position.xy); }
