// Frostline 0BSD. MSL 4.1 section 6.6, Table 6.4.
// Binary32 operations preserve subnormals without floating-point arithmetic.
// half follows flmslc's documented float-computation model.
namespace __msl_math {
template<class E> FLMSL_INLINE float ldexp(float x, E k) {
  uint bits = __builtin_bit_cast(uint, x);
  uint sign = bits & 0x80000000u;
  uint sig = bits & 0x007fffffu;
  int raw = (bits >> 23) & 255;
  if (raw == 255 || (raw == 0 && sig == 0)) return x;
  if (k > 512) return __builtin_bit_cast(float, sign | 0x7f800000u);
  if constexpr (__is_signed(E)) { if (k < -512) return __builtin_bit_cast(float, sign); }
  int exponent = raw ? raw - 127 : -126;
  if (raw) sig |= 0x00800000u;
  else while (sig < 0x00800000u) { sig <<= 1; --exponent; }
  exponent += int(k);
  if (exponent > 127) return __builtin_bit_cast(float, sign | 0x7f800000u);
  if (exponent >= -126)
    return __builtin_bit_cast(float, sign | (uint(exponent + 127) << 23) | (sig & 0x007fffffu));
  if (exponent < -150) return __builtin_bit_cast(float, sign);
  uint shift = uint(-126 - exponent);
  uint result = sig >> shift;
  uint remainder = sig & ((1u << shift) - 1u);
  uint halfway = 1u << (shift - 1u);
  if (remainder > halfway || (remainder == halfway && (result & 1u))) ++result;
  return __builtin_bit_cast(float, sign | result);
}
FLMSL_INLINE float frexp(float x, int& exponent) {
  uint bits = __builtin_bit_cast(uint, x);
  uint sig = bits & 0x007fffffu;
  int raw = (bits >> 23) & 255;
  exponent = 0;
  if (raw == 255 || (raw == 0 && sig == 0)) return x;
  if (raw) exponent = raw - 126;
  else {
    exponent = -125;
    while (sig < 0x00800000u) { sig <<= 1; --exponent; }
  }
  return __builtin_bit_cast(float, (bits & 0x80000000u) | 0x3f000000u | (sig & 0x007fffffu));
}
FLMSL_INLINE float modf(float x, float& integral) {
  uint bits = __builtin_bit_cast(uint, x);
  uint sign = bits & 0x80000000u;
  int raw = (bits >> 23) & 255;
  if (raw >= 150) {
    integral = x;
    if (raw == 255 && (bits & 0x007fffffu)) return x;
    return __builtin_bit_cast(float, sign);
  }
  if (raw < 127) { integral = __builtin_bit_cast(float, sign); return x; }
  uint mask = (1u << uint(150 - raw)) - 1u;
  integral = __builtin_bit_cast(float, bits & ~mask);
  return (bits & mask) ? x - integral : __builtin_bit_cast(float, sign);
}
}
namespace metal {
template<class E> FLMSL_INLINE float ldexp(float x, E k) {
  static_assert(__is_integral(E), "ldexp exponent must be an integer");
  return __msl_math::ldexp(x, k);
}
template<class E> FLMSL_INLINE float frexp(float x, E& exponent) {
  static_assert(__is_integral(E), "frexp exponent must be an integer");
  int e; float result = __msl_math::frexp(x, e); exponent = E(e); return result;
}
FLMSL_INLINE float modf(float x, float& integral) { return __msl_math::modf(x, integral); }
// lab 3 v118 (SceneKit's runtime shaders, Fox 2): copysign is the magnitude of x with the sign bit of y (MATH-AUDIT
// follow-up: integer bitcast, mask and combine; exact for every input, NaN and infinity included).
FLMSL_INLINE float copysign(float x, float y) {
  return __builtin_bit_cast(float, (__builtin_bit_cast(uint, x) & 0x7fffffffu) | (__builtin_bit_cast(uint, y) & 0x80000000u));
}
}
