// Our own value oracle: host libm, independently of the implementation's bit arithmetic.
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <climits>
using uint = unsigned int;
#define FLMSL_INLINE inline __attribute__((always_inline))
#include "../math_decomposition.h"
static uint bits(float x) { return __builtin_bit_cast(uint, x); }
static float value(uint x) { return __builtin_bit_cast(float, x); }
int main() {
 uint samples[] = {0u, 0x80000000u, 1u, 0x80000001u, 0x007fffffu, 0x00800000u, 0x3f800000u, 0xc0400000u, 0x7f7fffffu, 0x7f800000u, 0xff800000u};
 int powers[] = {INT_MIN, -1000, -150, -149, -127, -126, -25, -24, -1, 0, 1, 24, 127, 128, 1000, INT_MAX};
 if (bits(metal::ldexp(-1.0f, LLONG_MIN)) != 0x80000000u ||
     bits(metal::ldexp(1.0f, ULLONG_MAX)) != 0x7f800000u ||
     bits(metal::ldexp(1.0f, UINT_MAX)) != 0x7f800000u) return 4;
 uint state = 0x12345678u;
 for (int i = 0; i < 50011; ++i) {
   state = state * 1664525u + 1013904223u;
   uint b = i < 11 ? samples[i] : state;
   float x = value(b);
   float actual_i, expected_i;
   float actual_f = metal::modf(x, actual_i), expected_f = std::modf(x, &expected_i);
   if (!std::isnan(x) && (bits(actual_f) != bits(expected_f) || bits(actual_i) != bits(expected_i))) {
     std::fprintf(stderr, "modf %08x: %08x/%08x != %08x/%08x\\n", b, bits(actual_f), bits(actual_i), bits(expected_f), bits(expected_i)); return 3;
   }
   // lab 3 v118: copysign takes x's magnitude and y's sign bit, bit for bit (NaN payloads included)
   for (uint sb : samples) {
     float y = value(sb), actual_c = metal::copysign(x, y), expected_c = std::copysign(x, y);
     if (bits(actual_c) != bits(expected_c)) { std::fprintf(stderr, "copysign %08x %08x: %08x != %08x\n", b, sb, bits(actual_c), bits(expected_c)); return 5; }
   }
   int actual_e = 999, expected_e = 999;
   float actual_m = metal::frexp(x, actual_e), expected_m = std::frexp(x, &expected_e);
   if (std::isfinite(x) && (bits(actual_m) != bits(expected_m) || actual_e != expected_e)) {
     std::fprintf(stderr, "frexp %08x: %08x/%d != %08x/%d\\n", b, bits(actual_m), actual_e, bits(expected_m), expected_e); return 2;
   }
   for (int k : powers) {
     float actual = metal::ldexp(x, k), expected = std::ldexp(x, k);
     if (std::isnan(expected) ? !std::isnan(actual) : bits(actual) != bits(expected)) {
       std::fprintf(stderr, "ldexp %08x %d: %08x != %08x\n", b, k, bits(actual), bits(expected)); return 1;
     }
   }
 }
}
