#include <metal_stdlib>
using namespace metal;
kernel void write_float(texture2d<float, access::write> target [[texture(0)]], uint2 gid [[thread_position_in_grid]]) {
    target.write(float4(0.25, 0.5, 0.75, 1.0), gid);
}
kernel void write_read_write(texture2d<float, access::read_write> target [[texture(0)]], uint2 gid [[thread_position_in_grid]]) {
    target.write(target.read(gid), gid);
}
kernel void write_half(texture2d<half, access::write> target [[texture(0)]], uint2 gid [[thread_position_in_grid]]) {
    target.write(half4(0.25, 0.5, 0.75, 1.0), gid);
}
kernel void write_uint(texture2d<uint, access::write> target [[texture(0)]], uint2 gid [[thread_position_in_grid]]) {
    target.write(uint4(1, 2, 3, 4), gid);
}
