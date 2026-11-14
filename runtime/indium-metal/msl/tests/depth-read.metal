#include <metal_stdlib>
using namespace metal;
kernel void depthRead(depth2d<float, access::read> image [[texture(0)]], device float* out [[buffer(0)]]) {
    out[0] = image.read(uint2(2,3)) + float(image.get_width() + image.get_height());
}
