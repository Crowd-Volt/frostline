#include <metal_stdlib>
fragment metal::float4 globalBitcast(){ return metal::float4(as_type<float>(0x3f800000u)); }
