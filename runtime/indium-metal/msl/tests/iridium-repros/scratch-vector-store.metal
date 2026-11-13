#include <metal_stdlib>
using namespace metal;
struct Scratch {float values[16];};
kernel void scratchVectorStore(threadgroup volatile Scratch&scratch,device float4*in [[buffer(0)]],device float*out [[buffer(1)]],uint lane [[thread_index_in_threadgroup]]) {
 threadgroup volatile float* base=&scratch.values[lane&12];
 *reinterpret_cast<threadgroup volatile float4*>(base)=in[0];
 out[0]=base[0];
}
