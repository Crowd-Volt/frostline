// Shader census helper (lab 3 v137, 0BSD): the partner stage for a lone vertex or fragment function.
#include <metal_stdlib>
using namespace metal;

struct FlCensusOut {
    float4 position [[position]];
};

vertex FlCensusOut flcensus_vertex(uint vid [[vertex_id]]) {
    FlCensusOut o;
    o.position = float4(float(vid & 1u), float(vid >> 1u), 0.0, 1.0);
    return o;
}

fragment float4 flcensus_fragment(FlCensusOut in [[stage_in]]) {
    return float4(1.0, 0.0, 0.0, 1.0);
}
