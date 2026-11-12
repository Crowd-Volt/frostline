#include <metal_stdlib>
using namespace metal;
struct Uniform { char leading; packed_float3 point; float tail; packed_float2 uv; };
static_assert(sizeof(packed_float3) == 12, "MSL 2.2.3 size");
static_assert(alignof(packed_float3) == 4, "MSL 2.2.3 alignment");
static_assert(__builtin_offsetof(Uniform, point) == 4, "element alignment");
static_assert(__builtin_offsetof(Uniform, tail) == 16, "no vector tail padding");
kernel void packed_reader(constant Uniform *in [[buffer(0)]], device float4 *out [[buffer(1)]]) {
    float3 p = in[0].point;
    float2 uv = float2(in[0].uv);
    packed_float3 constructed(1.0, 2.0, 3.0);
    out[0] = float4(p.xy + uv, p.z, constructed.z);
}
