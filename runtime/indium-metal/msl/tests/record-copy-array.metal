#include <metal_stdlib>
using namespace metal;
struct ArrayValue { float values[3]; uint tag; };
float arraySum(ArrayValue p) { return p.values[0] + 10.0f*p.values[1] + 100.0f*p.values[2] + float(p.tag); }
kernel void arrayRecordCopy(device float* out [[buffer(0)]], constant ArrayValue& input [[buffer(1)]]) {
    ArrayValue first = input;
    ArrayValue second = first;
    out[0] = arraySum(second);
}
