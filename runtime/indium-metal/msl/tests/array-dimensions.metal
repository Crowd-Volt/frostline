#include <metal_stdlib>
using namespace metal;
kernel void arrayDimensions(texture2d_array<float, access::write> image [[texture(0)]],device uint* out [[buffer(0)]]) {
 out[0]=image.get_width()+100u*image.get_height();
}
