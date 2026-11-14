#include <metal_stdlib>
using namespace metal;
fragment float4 depthCubeGather(depthcube<float> image [[texture(0)]],sampler s [[sampler(0)]]) {return image.gather(s,float3(0.25,0.5,0.75));}
