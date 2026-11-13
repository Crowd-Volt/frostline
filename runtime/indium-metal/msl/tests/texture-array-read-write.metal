#include <metal_stdlib>
using namespace metal;
kernel void arrayAccess(texture2d_array<float, access::sample> src [[texture(0)]],
 texture2d_array<float, access::read_write> scratch [[texture(1)]],
 texture2d_array<float, access::write> dst [[texture(2)]],
 uint2 p [[thread_position_in_grid]]) {
 float4 value = src.read(p, 2u, 0u);
 scratch.write(value, p, 1u);
 dst.write(scratch.read(p, 1u), p, 3u);
}
