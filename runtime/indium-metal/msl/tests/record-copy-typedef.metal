#include <metal_stdlib>
using namespace metal;
// The record has no name of its own, only the typedef's.
typedef struct {
    float value;
    int tag;
} TypedefPair;
static float sum(TypedefPair pair) { return pair.value + float(pair.tag); }
kernel void typedefRecordCopy(device float* out [[buffer(0)]], constant TypedefPair& input [[buffer(1)]]) {
    TypedefPair first = input;
    TypedefPair second = first;
    out[0] = sum(second);
}
