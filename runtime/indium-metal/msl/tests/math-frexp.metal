#include <metal_stdlib>
using namespace metal;
kernel void math_frexp(device float4* out [[buffer(0)]], device float4* in [[buffer(1)]], uint i [[thread_position_in_grid]]) {
 float4 v = in[i]; int4 e;
 float4 mantissa = frexp(v, e);
 int s; float f = frexp(v.x, s);
 short2 he; half2 h = frexp(half2(v.xy), he);
 out[i] = mantissa + float4(e) + float4(f + s);
 out[i].xy += h + float2(he);
 half hs = half(v.z); short se; half mf = frexp(hs, se);
 short3 e3; half3 m3 = frexp(half3(v.xyz), e3);
 short4 e4; half4 m4 = frexp(half4(v), e4);
 out[i] += m4 + float4(e4) + float4(mf + se);
 out[i].xyz += m3 + float3(e3);
 long2 le; float2 lm = frexp(v.xy, le);
 uint2 ue; float2 um = frexp(v.xy, ue);
 out[i].xy += lm + float2(le) + um + float2(ue);
}
