#include <metal_stdlib>
using namespace metal;
kernel void volumeRead(texture3d<float, access::read> image [[texture(0)]], device float*out [[buffer(0)]]) {out[0]=image.read(uint3(2,3,4),1).x;}
