#include <metal_stdlib>
using namespace metal;
kernel void vectorCast(device float4* out [[buffer(0)]], device uint4* in [[buffer(1)]], uint i [[thread_position_in_grid]]) {
 constant const char* message = "static_cast<float2>(v)";
 uint4 v = in[i];
 float2 f2 = static_cast<metal::float2>(v.xy);
 half3 f3 = static_cast<half3>(v.xyz);
 float4 f4 = static_cast< float4 >(v);
 int4 s = static_cast<int4>(v);
 out[i] = f4 + float4(f2, 0, 1) + float4(f3, 1) + float4(s);
 out[i].w += float(message[0]);
}
