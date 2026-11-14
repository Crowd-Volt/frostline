#include <metal_stdlib>
using namespace metal;
kernel void volumeWrite(texture3d<float, access::write> image [[texture(0)]]) {image.write(float4(1,2,3,4),uint3(2,3,4));}
