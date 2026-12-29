// Sixteen bits in memory. Apart from Numbers.metal, because rotate() and its like are not made in a file that has them.
#include "Numbers.h"

WHOLE(short_wraps, uint4(ushort4(x)))
struct Record { float x; float3 y; packed_float3 z; half h; short s; uchar4 bytes; float2x2 m; bool on; };
kernel void n_layout(ARGUMENTS) { out[i] = as_type<float4>(uint4(sizeof(Record), alignof(Record), sizeof(float3x3) * 100 + sizeof(packed_half3), i)); }
struct Small { half4 colour; ushort2 place; short low; };
kernel void n_small(ARGUMENTS) { device const Small *small = (device const Small *)a; Small one = small[i]; out[i] = float4(one.colour) + float4(one.place.x, one.place.y, one.low, 0); }
