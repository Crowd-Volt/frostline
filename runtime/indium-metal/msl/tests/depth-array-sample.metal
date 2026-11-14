#include <metal_stdlib>
using namespace metal;
fragment float4 depthArraySample(depth2d_array<float> image [[texture(0)]], sampler s [[sampler(0)]]) {return float4(image.sample(s,float2(0.25,0.5),3,level(2)));}
