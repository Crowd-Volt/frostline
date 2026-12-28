#pragma once
#include <metal_stdlib>
using namespace metal;

#define ARGUMENTS device const float4 *a [[buffer(0)]], device const float4 *b [[buffer(1)]], device float4 *out [[buffer(2)]], uint i [[thread_position_in_grid]]
#define NUMBER(name, value) kernel void n_##name(ARGUMENTS) { float4 x = a[i], y = b[i]; (void)x; (void)y; out[i] = value; }
#define WHOLE(name, value) kernel void n_##name(ARGUMENTS) { uint4 x = as_type<uint4>(a[i]), y = as_type<uint4>(b[i]); int4 s = int4(a[i] * 100), t = int4(b[i] * 7) + 1; (void)x; (void)y; (void)s; (void)t; out[i] = as_type<float4>(uint4(value)); }
