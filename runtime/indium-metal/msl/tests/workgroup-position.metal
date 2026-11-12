#include <metal_stdlib>
using namespace metal;
kernel void workgroupPosition(device uint *out [[buffer(0)]], uint3 group [[threadgroup_position_in_grid]], uint index [[thread_index_in_threadgroup]]) {out[group.x*64+index]=group.y+index;}
