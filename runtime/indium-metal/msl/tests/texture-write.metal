#include <metal_stdlib>
using namespace metal;
fragment float4 texture_write(texture2d<float, access::write> target [[texture(0)]], float4 position [[position]]) {
    target.write(float4(1.0, 0.0, 0.0, 1.0), uint2(position.xy));
    return float4(1.0);
}
