#include <metal_stdlib>
using namespace metal;
kernel void math_fract(device float4* out [[buffer(0)]], device float4* in [[buffer(1)]], uint i [[thread_position_in_grid]]) {
 out[i] = fract(in[i]);
}
