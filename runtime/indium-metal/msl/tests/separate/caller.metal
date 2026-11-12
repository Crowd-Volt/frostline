#include <metal_stdlib>
using namespace metal;
float external_scale(float value);
kernel void linked_kernel(device float *out [[buffer(0)]], uint id [[thread_position_in_grid]]) { out[id] = external_scale(float(id)); }
