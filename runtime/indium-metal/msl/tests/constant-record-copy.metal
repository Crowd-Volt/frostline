#include <metal_stdlib>
using namespace metal;
struct ValuePair { float value; uint tag; };
static_assert(__is_aggregate(ValuePair), "record must retain aggregate initialization");
static_assert(sizeof(ValuePair) == 8, "record layout must remain unchanged");
float readPair(ValuePair pair) { return pair.value + float(pair.tag); }
kernel void recordCopy(device float* out [[buffer(0)]], constant ValuePair& input [[buffer(1)]]) {
    ValuePair first = input;
    ValuePair second = first;
    out[0] = readPair(second);
}
