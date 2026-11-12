#include <metal_stdlib>
using namespace metal;
typedef struct { float gain; float2 bias; } Nested;
struct Parameters {
    float threshold;
    float quantizationLevels;
    float weights[3];
    float4 tint;
    packed_float3 tight;
    float tail;
    Nested nested;
};
fragment float4 named_members(constant Parameters &parameters [[buffer(1)]]) {
    return float4(parameters.threshold, parameters.weights[0], parameters.tight.y, parameters.nested.gain);
}
