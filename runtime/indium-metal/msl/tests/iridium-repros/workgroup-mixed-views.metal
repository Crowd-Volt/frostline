#include <metal_stdlib>
using namespace metal;
struct Scratch {float values[16];};
kernel void needsOriginal(device float4* in [[buffer(0)]], threadgroup volatile Scratch& scratch, uint lane [[thread_index_in_threadgroup]]) {
 threadgroup volatile float* base=&scratch.values[lane&12];
 *reinterpret_cast<threadgroup volatile float4*>(base)=in[0];
}
kernel void simple(device float* out [[buffer(0)]],threadgroup volatile Scratch& scratch,uint lane [[thread_index_in_threadgroup]]) {
 scratch.values[lane]=float(lane);
 out[lane]=scratch.values[lane];
}
