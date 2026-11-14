#include <metal_stdlib>
using namespace metal;
fragment float4 depthArrayGather(depth2d_array<float> image [[texture(0)]],sampler s [[sampler(0)]]) {return image.gather(s,float2(0.25,0.5),3,int2(1,-1));}
