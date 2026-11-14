#include <metal_stdlib>
using namespace metal;
fragment float4 depthCubeSample(depthcube<float> image [[texture(0)]], sampler s [[sampler(0)]]) {return float4(image.sample(s,float3(0.25,0.5,0.75),level(2)));}
