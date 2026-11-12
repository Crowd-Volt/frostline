#include <metal_stdlib>
using namespace metal;
struct First { float3 v{1,2,3}, w; };
fragment float4 firstVector(constant First &p [[buffer(0)]]) { First defaults; return float4(p.v + defaults.v, 1.0); }
