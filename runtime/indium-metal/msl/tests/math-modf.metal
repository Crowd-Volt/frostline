#include <metal_stdlib>
using namespace metal;
kernel void math_modf(device float4* out [[buffer(0)]], device float4* in [[buffer(1)]], uint i [[thread_position_in_grid]]) {
 float4 whole; float4 fraction = modf(in[i], whole);
 half2 hw; half2 hf = modf(half2(in[i].xy), hw);
 float sw; float sf = modf(in[i].x, sw);
 out[i] = fraction + whole + float4(sf + sw);
 out[i].xy += hf + hw;
 half hs = half(in[i].z); half si; half hsf = modf(hs, si);
 half3 w3; half3 f3 = modf(half3(in[i].xyz), w3);
 half4 w4; half4 f4 = modf(half4(in[i]), w4);
 out[i] += f4 + w4 + float4(hsf + si);
 out[i].xyz += f3 + w3;
}
