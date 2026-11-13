#include <metal_stdlib>
using namespace metal;
kernel void bitfields(device uint4*out [[buffer(0)]],device int4*in [[buffer(1)]],uint i [[thread_position_in_grid]]) {
 int4 v=in[i];
 out[i] = uint4(extract_bits(v, 4, 8)) + insert_bits(uint4(v), uint4(5), 3, 4);
 out[i].x += extract_bits(uint(v.x), 0, 32) + insert_bits(uint(v.y), 9u, 32, 0);
 out[i].y += uint(extract_bits(char(v.x), 0, 8));
 out[i].z += uint(extract_bits(long(v.z), 32, 16));
}
