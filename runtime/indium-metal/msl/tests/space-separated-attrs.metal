// lab 3 v77 L3-0392: several attributes in one bracket separated by white space (as SkSL->MSL writes them) on a stage struct
// with a half field; the fragment must return its input, not undef.
#include <metal_stdlib>
using namespace metal;
struct VertexIn {
    float2 position [[attribute(0)]];
    half4 color [[attribute(1)]];
};
struct Varyings {
    float4 position [[position]];
    half4 color [[user(locn0) flat]];
};
struct FragmentIn {
    half4 color [[user(locn0) flat]];
};
struct FragmentOut {
    half4 color [[color(0)]];
};
vertex Varyings vertexMain(VertexIn in [[stage_in]]) {
    Varyings out;
    out.position = float4(in.position, 0.0, 1.0);
    out.color = in.color;
    return out;
}
fragment FragmentOut fragmentMain(FragmentIn in [[stage_in]]) {
    FragmentOut out;
    out.color = in.color;
    return out;
}
