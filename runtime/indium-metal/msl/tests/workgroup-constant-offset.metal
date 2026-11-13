#include <metal_stdlib>
using namespace metal;
struct Pair { float a; float b; };
kernel void pair(device float* out [[buffer(0)]], threadgroup Pair& p) {
 p.a=1.0; p.b=2.0; threadgroup_barrier(mem_flags::mem_threadgroup); out[0]=p.a+p.b;
}
