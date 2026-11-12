#include <metal_stdlib>
using namespace metal;
typedef struct { float4 position [[position]]; half4 color; } HalfVarying;
fragment half4 pass_color(HalfVarying in [[stage_in]]) { return in.color; }
