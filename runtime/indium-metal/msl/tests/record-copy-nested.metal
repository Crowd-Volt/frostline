#include <metal_stdlib>
using namespace metal;
struct ChildValue { float value; uint tag; };
struct ParentValue { ChildValue child; float extra; };
float nestedSum(ParentValue p) { return p.child.value + float(p.child.tag) + p.extra; }
kernel void nestedRecordCopy(device float* out [[buffer(0)]], constant ParentValue& input [[buffer(1)]]) {
    ParentValue first = input;
    ParentValue second = first;
    out[0] = nestedSum(second);
}
