// constant-list.cpp makes this kernel with many sets of constants and compares what it writes.
#include <metal_stdlib>
using namespace metal;

constant uint count [[function_constant(0)]];
constant float scale [[function_constant(1)]];
constant bool flip [[function_constant(2)]];
constant int below [[function_constant(3)]];
constant half small [[function_constant(4)]];

kernel void constants(device float *out [[buffer(0)]]) {
    out[0] = float(count);
    out[1] = scale;
    out[2] = flip ? 1.0f : 0.0f;
    out[3] = float(below);
    out[4] = float(small);
}
