#include <metal_stdlib>
fragment metal::float4 qualifiedVectors(metal::float4 p [[position]]) { metal::float2 xy=metal::float2(p.x,p.y); return ::metal::float4(xy, metal::float2(3.0,4.0)); }
