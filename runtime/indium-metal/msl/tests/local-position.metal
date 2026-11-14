#include <metal_stdlib>
using namespace metal;
kernel void localPosition(device uint* out [[buffer(0)]], uint3 p [[thread_position_in_threadgroup]]) {
    out[0] = p.x + 17u * p.y + 257u * p.z;
}
