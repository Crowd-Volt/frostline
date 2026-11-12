#include <metal_stdlib>
using namespace metal;
struct First { float a = 1.0; };
fragment float4 firstSingle(constant First &p [[buffer(0)]]) { First defaults; return float4(p.a + defaults.a); }
