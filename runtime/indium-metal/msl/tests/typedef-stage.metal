#include <metal_stdlib>
using namespace metal;
typedef struct { float2 xy [[attribute(0)]]; } StageInput;
struct StageOutput { float4 position [[position]]; };
vertex StageOutput alias_vertex(StageInput in [[stage_in]]) {
    StageOutput out;
    out.position = float4(in.xy, 0.0, 1.0);
    return out;
}
