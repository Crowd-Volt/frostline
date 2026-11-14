#include <metal_stdlib>
using namespace metal;
kernel void rectangularTranspose(device float* out [[buffer(0)]]) {
    float3x4 a = float3x4(1,2,3,4,5,6,7,8,9,10,11,12);
    float4x3 b = transpose(a);
    out[0] = b[0][1] + 10.0f * b[2][2];
}
