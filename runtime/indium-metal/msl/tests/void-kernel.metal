#include <metal_stdlib>
using namespace metal;
kernel void write_value(device float *out [[buffer(0)]], uint id [[thread_position_in_grid]]) {
    out[id] = float(id);
}
