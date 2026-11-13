#include <metal_stdlib>
using namespace metal;
struct Named { float local; };
kernel void local(device Named* values [[buffer(0)]]) { values[0].local = values[1].local + 1.0; }
