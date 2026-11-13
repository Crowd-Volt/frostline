#include <metal_stdlib>
using namespace metal;
kernel void math_ldexp(device float4* out [[buffer(0)]], device float4* in [[buffer(1)]], uint i [[thread_position_in_grid]]) {
 float4 v = in[i];
 out[i] = ldexp(v, int4(-149, -1, 2, 128)) + ldexp(v, 2) + float4(ldexp(v.x, -1));
 half2 h = half2(v.xy);
 out[i].xy += ldexp(h, short2(1, -2));
 half hs = half(v.z); half4 h4 = half4(v); half3 h3 = half3(v.xyz);
 out[i].xyz += ldexp(h3, short3(1, -2, 3));
 out[i] += ldexp(h4, short4(1, 2, 3, 4)) + float4(ldexp(hs, short(2)));
 out[i].xy += ldexp(v.xy, uint2(1, 2)) + ldexp(v.xy, long2(-1, 2));
 out[i] += float4(ldexp(v.x, ulong(1)), ldexp(v.y, char(2)), ldexp(v.z, uchar(3)), 0);
 out[i] += ldexp(v, long4(int4(v))) + ldexp(v, uint4(v));
}
