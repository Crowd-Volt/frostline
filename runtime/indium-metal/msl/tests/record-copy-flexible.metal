#include <metal_stdlib>
using namespace metal;
struct FlexibleValue { uint count; float values[]; };
static_assert(sizeof(FlexibleValue) == 4, "only the fixed header is copied");
uint headerCount(FlexibleValue p) { return p.count; }
kernel void flexibleRecordCopy(device uint* out [[buffer(0)]], constant FlexibleValue& input [[buffer(1)]]) {
    FlexibleValue first = input;
    FlexibleValue second = first;
    out[0] = headerCount(second);
}
