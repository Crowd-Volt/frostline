// Original Frostline fixture, shaped like SkSL-to-MSL exponent reconstruction.
// No application shader text was used.
#include <metal_stdlib>
using namespace metal;
fragment half4 sksl_exponent_reconstruction(float4 position [[position]]) {
 float x = position.x - 4.0;
 int exponent = int(position.y) - 7;
 float expanded = ldexp(x, exponent);
 return half4(expanded, ldexp(position.xy, int2(1, -2)), 1.0);
}
