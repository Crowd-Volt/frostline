#include <metal_stdlib>
using namespace metal;
struct Scratch { float values[16]; };
kernel void sharedScratch(device float *out [[buffer(0)]], uint lane [[thread_index_in_threadgroup]], threadgroup Scratch &scratch) { scratch.values[lane]=float(lane); out[lane]=scratch.values[lane]; }
