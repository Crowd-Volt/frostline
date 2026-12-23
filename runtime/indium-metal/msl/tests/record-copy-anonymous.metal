#include <metal_stdlib>
using namespace metal;
// A light of a scene: 52 words with an unnamed union among them, picked by its index and copied whole out of constant storage.
struct SceneLight {
    float4 tint;        // words 0 to 3
    float3 place;       // words 4 to 7
    union {             // words 8 to 11
        struct { float reach; int kind; float2 cone; } spot;
        struct { float4 extent; } area;
    };
    float4x4 toLight;   // words 12 to 27
    float4x4 toShadow;  // words 28 to 43
    float4 falloff[2];  // words 44 to 51
};
static_assert(sizeof(SceneLight) == 52 * 4, "the test writes the record word by word");
kernel void anonymousRecordCopy(device float* out [[buffer(0)]], constant SceneLight* lights [[buffer(1)]],
                                constant uint& index [[buffer(2)]]) {
    SceneLight light = lights[index];
    out[0] = light.tint.y + light.place.z + light.spot.reach + float(light.spot.kind);
}
