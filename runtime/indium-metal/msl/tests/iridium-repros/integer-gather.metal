#include <metal_stdlib>
using namespace metal;
fragment uint4 integerGather(texture2d<uint> image [[texture(0)]], sampler s [[sampler(0)]]) {return image.gather(s,float2(0.25,0.5),int2(1,-1),component::z);}
