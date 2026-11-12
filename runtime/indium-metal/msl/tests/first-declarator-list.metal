#include <metal_stdlib>
using namespace metal;
struct First { float a = 1.0, b; };
fragment float4 firstList(constant First &p [[buffer(0)]]) { First defaults; return float4(p.a + defaults.a + p.b); }
