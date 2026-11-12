#include <metal_stdlib>
using namespace metal;
constexpr float3 direction = float3(0.316, 0.0, 0.948);
constexpr float4 broadcast = float4(2.0);
constexpr float2x2 diagonal = float2x2(2.0);
constexpr float2x2 columns = float2x2(float2(1.0, 2.0), float2(3.0, 4.0));
constexpr float2x2 scalars = float2x2(1.0, 2.0, 3.0, 4.0);
fragment float4 const_values() {
    return float4(direction.xy + diagonal[1], columns[0].x, scalars[1].y) + broadcast;
}
