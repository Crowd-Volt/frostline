#include <metal_stdlib>
using namespace metal;
kernel void depthGather(depth2d<float> image [[texture(0)]], device float* out [[buffer(0)]]) {
    constexpr sampler state;
    float4 value = image.gather(state, float2(0.5,0.5));
    out[0] = value.x + 2.0f*value.y + 4.0f*value.z + 8.0f*value.w;
}
