#include <metal_stdlib>
using namespace metal;
fragment float4 sine_and_cosine(float4 position [[position]]) {
    float cosine;
    float sine = sincos(position.x, cosine);
    return float4(sine, cosine, 0.0, 1.0);
}
