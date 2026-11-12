#include <metal_stdlib>
using namespace metal;
struct Initialized { float a, b = 2.0; const float c, d = 3.0; float e, f = {4.0}; float g, h{5.0}; };
fragment float4 initialized(constant Initialized &p [[buffer(0)]]) {
    return float4(p.a + p.g, p.b + p.c, p.d + p.e, p.f + p.h);
}
