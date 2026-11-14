#include <metal_stdlib>
using namespace metal;
kernel void depthCubeRead(depthcube<float, access::read> image [[texture(0)]],device float*out [[buffer(0)]]) {out[0]=image.read(uint2(2,3),4,1);}
