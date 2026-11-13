#include <metal_stdlib>
using namespace metal;
struct Pair { float a; float b; };
struct Pairs { Pair values[2]; };
kernel void pairs(device float* out [[buffer(0)]], threadgroup volatile Pairs& p) {
 p.values[1].a=1.0; p.values[1].b=2.0; threadgroup_barrier(mem_flags::mem_threadgroup); out[0]=p.values[1].a+p.values[1].b;
}
