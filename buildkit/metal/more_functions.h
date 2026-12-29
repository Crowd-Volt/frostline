// Frostline 0BSD. Functions of the MSL specification (sections 6.4 to 6.7) that no AIR intrinsic here covers, from those that have one.
// short is computed as int. The integer functions here give the same result then, but for addsat, subsat, mulhi, madhi, madsat and rotate, and for clz,
// ctz, popcount and reverse_bits of one: a source that calls them so is refused by name before it comes here (flmslc.py, refuse_16_bit_whole).
namespace __msl_math {
FLMSL_INLINE float asinh(float x) {
  float a = metal::fabs(x), s = x * x;
  // near zero the logarithm's argument loses the digits that count; the series is exact to a float below a quarter
  if (a < 0.25f) return x * (1.0f + s * (-1.0f / 6.0f + s * (3.0f / 40.0f + s * (-15.0f / 336.0f + s * (105.0f / 3456.0f)))));
  return metal::copysign(metal::log(a + metal::sqrt(s + 1.0f)), x);
}
FLMSL_INLINE float acosh(float x) { return metal::log(x + metal::sqrt((x - 1.0f) * (x + 1.0f))); }
FLMSL_INLINE float atanh(float x) {
  float a = metal::fabs(x), s = x * x;
  if (a < 0.25f) return x * (1.0f + s * (1.0f / 3.0f + s * (0.2f + s * (1.0f / 7.0f + s * (1.0f / 9.0f + s * (1.0f / 11.0f))))));
  return 0.5f * metal::log((1.0f + x) / (1.0f - x));
}
FLMSL_INLINE float sinpi(float x) { return metal::sin(3.14159265358979323846f * (x - 2.0f * metal::rint(x * 0.5f))); }
FLMSL_INLINE float cospi(float x) { return metal::cos(3.14159265358979323846f * (x - 2.0f * metal::rint(x * 0.5f))); }
FLMSL_INLINE float tanpi(float x) { return metal::tan(3.14159265358979323846f * (x - metal::rint(x))); }
FLMSL_INLINE float exp10(float x) { return metal::exp2(x * 3.32192809488736234787f); }
FLMSL_INLINE float log10(float x) { return metal::log2(x) * 0.30102999566398119521f; }
FLMSL_INLINE float fdim(float x, float y) { return x > y ? x - y : 0.0f; }
FLMSL_INLINE float divide(float x, float y) { return x / y; }
FLMSL_INLINE bool signbit(float x) { return (__builtin_bit_cast(uint, x) >> 31) != 0u; }
FLMSL_INLINE bool isnormal(float x) { uint e = (__builtin_bit_cast(uint, x) >> 23) & 255u; return e != 0u && e != 255u; }
}
namespace metal {
#define FLMSL_LANES(N, value) float##N r; for (int i = 0; i < N; ++i) r[i] = value; return r;
#define FLMSL_ONE(f) FLMSL_INLINE float f(float x) { return __msl_math::f(x); } FLMSL_ONE_N(f, 2) FLMSL_ONE_N(f, 3) FLMSL_ONE_N(f, 4)
#define FLMSL_ONE_N(f, N) FLMSL_INLINE float##N f(float##N x) { FLMSL_LANES(N, __msl_math::f(x[i])) }
#define FLMSL_TWO(f) FLMSL_INLINE float f(float x, float y) { return __msl_math::f(x, y); } FLMSL_TWO_N(f, 2) FLMSL_TWO_N(f, 3) FLMSL_TWO_N(f, 4)
#define FLMSL_TWO_N(f, N) FLMSL_INLINE float##N f(float##N x, float##N y) { FLMSL_LANES(N, __msl_math::f(x[i], y[i])) }
#define FLMSL_ASK(f) FLMSL_INLINE bool f(float x) { return __msl_math::f(x); } FLMSL_ASK_N(f, 2) FLMSL_ASK_N(f, 3) FLMSL_ASK_N(f, 4)
#define FLMSL_ASK_N(f, N) FLMSL_INLINE bool##N f(float##N x) { bool##N r; for (int i = 0; i < N; ++i) r[i] = __msl_math::f(x[i]) ? 1 : 0; return r; }
FLMSL_ONE(asinh) FLMSL_ONE(acosh) FLMSL_ONE(atanh) FLMSL_ONE(sinpi) FLMSL_ONE(cospi) FLMSL_ONE(tanpi) FLMSL_ONE(exp10) FLMSL_ONE(log10)
FLMSL_TWO(fdim) FLMSL_TWO(divide) FLMSL_ASK(signbit) FLMSL_ASK(isnormal)
FLMSL_INLINE bool isunordered(float x, float y) { return isnan(x) || isnan(y); }
FLMSL_INLINE bool isordered(float x, float y) { return !isunordered(x, y); }
#define FLMSL_ASK_2(f, N) FLMSL_INLINE bool##N f(float##N x, float##N y) { bool##N r; for (int i = 0; i < N; ++i) r[i] = f(x[i], y[i]) ? 1 : 0; return r; }
FLMSL_ASK_2(isunordered, 2) FLMSL_ASK_2(isunordered, 3) FLMSL_ASK_2(isunordered, 4) FLMSL_ASK_2(isordered, 2) FLMSL_ASK_2(isordered, 3) FLMSL_ASK_2(isordered, 4)
#define FLMSL_THREE(T) \
FLMSL_INLINE T min3(T x, T y, T z) { return min(x, min(y, z)); } FLMSL_INLINE T max3(T x, T y, T z) { return max(x, max(y, z)); } \
FLMSL_INLINE T median3(T x, T y, T z) { return max(min(x, y), min(max(x, y), z)); }
#define FLMSL_THREE_F(T) FLMSL_THREE(T) FLMSL_INLINE T fmin3(T x, T y, T z) { return min3(x, y, z); } \
FLMSL_INLINE T fmax3(T x, T y, T z) { return max3(x, y, z); } FLMSL_INLINE T fmedian3(T x, T y, T z) { return median3(x, y, z); }
FLMSL_THREE_F(float) FLMSL_THREE_F(float2) FLMSL_THREE_F(float3) FLMSL_THREE_F(float4)
FLMSL_THREE(int) FLMSL_THREE(int2) FLMSL_THREE(int3) FLMSL_THREE(int4) FLMSL_THREE(uint) FLMSL_THREE(uint2) FLMSL_THREE(uint3) FLMSL_THREE(uint4)
#define FLMSL_FACING(T) FLMSL_INLINE float distance_squared(T x, T y) { T d = x - y; return dot(d, d); } \
FLMSL_INLINE T faceforward(T n, T incident, T reference) { return dot(reference, incident) < 0.0f ? n : -n; }
FLMSL_FACING(float2) FLMSL_FACING(float3) FLMSL_FACING(float4)
// int and uint, one or two to four of them
#define FLMSL_WHOLE_N(f, T, R, N, ARGS, ONE) FLMSL_INLINE R##N f ARGS { R##N r; for (int i = 0; i < N; ++i) r[i] = ONE; return r; }
#define FLMSL_WHOLE_2(f, T, R) FLMSL_WHOLE_N(f, T, R, 2, (T##2 x, T##2 y), f(x[i], y[i])) FLMSL_WHOLE_N(f, T, R, 3, (T##3 x, T##3 y), f(x[i], y[i])) FLMSL_WHOLE_N(f, T, R, 4, (T##4 x, T##4 y), f(x[i], y[i]))
#define FLMSL_WHOLE_3(f, T, R) FLMSL_WHOLE_N(f, T, R, 2, (T##2 x, T##2 y, T##2 z), f(x[i], y[i], z[i])) FLMSL_WHOLE_N(f, T, R, 3, (T##3 x, T##3 y, T##3 z), f(x[i], y[i], z[i])) FLMSL_WHOLE_N(f, T, R, 4, (T##4 x, T##4 y, T##4 z), f(x[i], y[i], z[i]))
FLMSL_INLINE uint rotate(uint x, uint n) { n &= 31u; return (x << n) | (x >> ((32u - n) & 31u)); }
FLMSL_INLINE int rotate(int x, int n) { return int(rotate(uint(x), uint(n))); }
FLMSL_INLINE uint mulhi(uint x, uint y) { return uint((ulong(x) * ulong(y)) >> 32); }
FLMSL_INLINE int mulhi(int x, int y) { return int((long(x) * long(y)) >> 32); }
FLMSL_INLINE uint madhi(uint x, uint y, uint z) { return mulhi(x, y) + z; }
FLMSL_INLINE int madhi(int x, int y, int z) { return int(uint(mulhi(x, y)) + uint(z)); }
FLMSL_INLINE uint addsat(uint x, uint y) { uint s = x + y; return s < x ? 0xffffffffu : s; }
FLMSL_INLINE uint subsat(uint x, uint y) { return x > y ? x - y : 0u; }
FLMSL_INLINE int __flmsl_whole(long x) { return x > 2147483647l ? 2147483647 : x < -2147483647l - 1l ? -2147483647 - 1 : int(x); }
FLMSL_INLINE int addsat(int x, int y) { return __flmsl_whole(long(x) + long(y)); }
FLMSL_INLINE int subsat(int x, int y) { return __flmsl_whole(long(x) - long(y)); }
FLMSL_INLINE uint madsat(uint x, uint y, uint z) { ulong s = ulong(x) * ulong(y) + ulong(z); return s > 0xfffffffful ? 0xffffffffu : uint(s); }
FLMSL_INLINE int madsat(int x, int y, int z) { return __flmsl_whole(long(x) * long(y) + long(z)); }
FLMSL_WHOLE_2(rotate, uint, uint) FLMSL_WHOLE_2(rotate, int, int) FLMSL_WHOLE_2(mulhi, uint, uint) FLMSL_WHOLE_2(mulhi, int, int)
FLMSL_WHOLE_2(addsat, uint, uint) FLMSL_WHOLE_2(addsat, int, int) FLMSL_WHOLE_2(subsat, uint, uint) FLMSL_WHOLE_2(subsat, int, int)
FLMSL_WHOLE_3(madhi, uint, uint) FLMSL_WHOLE_3(madhi, int, int) FLMSL_WHOLE_3(madsat, uint, uint) FLMSL_WHOLE_3(madsat, int, int)
FLMSL_INLINE uint absdiff(int x, int y) { return x > y ? uint(x) - uint(y) : uint(y) - uint(x); }
FLMSL_INLINE uint absdiff(uint x, uint y) { return x > y ? x - y : y - x; }
FLMSL_INLINE int hadd(int x, int y) { return (x & y) + ((x ^ y) >> 1); }
FLMSL_INLINE uint hadd(uint x, uint y) { return (x & y) + ((x ^ y) >> 1); }
FLMSL_INLINE int rhadd(int x, int y) { return (x | y) - ((x ^ y) >> 1); }
FLMSL_INLINE uint rhadd(uint x, uint y) { return (x | y) - ((x ^ y) >> 1); }
FLMSL_WHOLE_2(absdiff, int, uint) FLMSL_WHOLE_2(absdiff, uint, uint) FLMSL_WHOLE_2(hadd, int, int) FLMSL_WHOLE_2(hadd, uint, uint) FLMSL_WHOLE_2(rhadd, int, int) FLMSL_WHOLE_2(rhadd, uint, uint)
// char and uchar: worked out in int, and brought back to 8 bits as each function says. Without these the ones for int are taken, and addsat(uchar(200), uchar(100)) is 300.
#define FLMSL_BYTE(T, LOW, HIGH) \
FLMSL_INLINE T __flmsl_byte(int x, T) { return T(x < LOW ? LOW : x > HIGH ? HIGH : x); } \
FLMSL_INLINE T addsat(T x, T y) { return __flmsl_byte(int(x) + int(y), x); } FLMSL_INLINE T subsat(T x, T y) { return __flmsl_byte(int(x) - int(y), x); } \
FLMSL_INLINE T madsat(T x, T y, T z) { return __flmsl_byte(int(x) * int(y) + int(z), x); } \
FLMSL_INLINE T mulhi(T x, T y) { return T((int(x) * int(y)) >> 8); } FLMSL_INLINE T madhi(T x, T y, T z) { return T(((int(x) * int(y)) >> 8) + int(z)); } \
FLMSL_INLINE T rotate(T x, T n) { uint b = uint(x) & 255u, k = uint(n) & 7u; return T(((b << k) | (b >> (8u - k))) & 255u); } \
FLMSL_INLINE uchar absdiff(T x, T y) { return uchar(x > y ? int(x) - int(y) : int(y) - int(x)); } \
FLMSL_INLINE T hadd(T x, T y) { return T((int(x) + int(y)) >> 1); } FLMSL_INLINE T rhadd(T x, T y) { return T((int(x) + int(y) + 1) >> 1); }
FLMSL_BYTE(char, -128, 127) FLMSL_BYTE(uchar, 0, 255)
// long and ulong
FLMSL_INLINE long abs(long x) { return x < 0l ? -x : x; } FLMSL_INLINE ulong abs(ulong x) { return x; }
#define FLMSL_LONG(T) \
FLMSL_INLINE T min(T x, T y) { return y < x ? y : x; } FLMSL_INLINE T max(T x, T y) { return x < y ? y : x; } FLMSL_INLINE T clamp(T x, T low, T high) { return min(max(x, low), high); } \
FLMSL_INLINE T rotate(T x, T n) { ulong b = ulong(x), k = ulong(n) & 63ul; return T((b << k) | (b >> ((64ul - k) & 63ul))); } \
FLMSL_INLINE ulong absdiff(T x, T y) { return x > y ? ulong(x) - ulong(y) : ulong(y) - ulong(x); } \
FLMSL_INLINE T hadd(T x, T y) { return (x & y) + ((x ^ y) >> 1); } FLMSL_INLINE T rhadd(T x, T y) { return (x | y) - ((x ^ y) >> 1); }
FLMSL_LONG(long) FLMSL_LONG(ulong)
FLMSL_INLINE ulong mulhi(ulong x, ulong y) {
  ulong a = x & 0xfffffffful, b = x >> 32, c = y & 0xfffffffful, d = y >> 32, low = a * c, one = b * c + (low >> 32), two = a * d + (one & 0xfffffffful);
  return b * d + (one >> 32) + (two >> 32);
}
FLMSL_INLINE long mulhi(long x, long y) { return long(mulhi(ulong(x), ulong(y)) - (x < 0l ? ulong(y) : 0ul) - (y < 0l ? ulong(x) : 0ul)); }
FLMSL_INLINE ulong madhi(ulong x, ulong y, ulong z) { return mulhi(x, y) + z; } FLMSL_INLINE long madhi(long x, long y, long z) { return long(ulong(mulhi(x, y)) + ulong(z)); }
FLMSL_INLINE ulong addsat(ulong x, ulong y) { ulong s = x + y; return s < x ? ~0ul : s; } FLMSL_INLINE ulong subsat(ulong x, ulong y) { return x > y ? x - y : 0ul; }
FLMSL_INLINE long __flmsl_over(long x) { return x < 0l ? long(1ul << 63) : long(~0ul >> 1); }
FLMSL_INLINE long addsat(long x, long y) { long s = long(ulong(x) + ulong(y)); return ((x ^ s) & (y ^ s)) < 0l ? __flmsl_over(x) : s; }
FLMSL_INLINE long subsat(long x, long y) { long s = long(ulong(x) - ulong(y)); return ((x ^ y) & (x ^ s)) < 0l ? __flmsl_over(x) : s; }
// a comparison of these vectors is a vector of the signed type of their width here, and boolN is intN: both can say which one is taken
#define FLMSL_CHOOSE_BY(T, N, B) FLMSL_INLINE T##N select(T##N x, T##N y, B##N c) { T##N r; for (int i = 0; i < N; ++i) r[i] = c[i] ? y[i] : x[i]; return r; }
#define FLMSL_CHOOSE(T, S, N) FLMSL_CHOOSE_BY(T, N, bool) FLMSL_CHOOSE_BY(T, N, S)
#define FLMSL_ALL(T, U, S) FLMSL_WHOLE_2(addsat, T, T) FLMSL_WHOLE_2(subsat, T, T) FLMSL_WHOLE_2(mulhi, T, T) FLMSL_WHOLE_3(madhi, T, T) FLMSL_WHOLE_2(rotate, T, T) FLMSL_WHOLE_2(absdiff, T, U) \
FLMSL_WHOLE_2(hadd, T, T) FLMSL_WHOLE_2(rhadd, T, T) FLMSL_CHOOSE(T, S, 2) FLMSL_CHOOSE(T, S, 3) FLMSL_CHOOSE(T, S, 4)
#define FLMSL_WIDE(T) FLMSL_WHOLE_2(min, T, T) FLMSL_WHOLE_2(max, T, T) FLMSL_WHOLE_3(clamp, T, T) \
FLMSL_WHOLE_N(abs, T, T, 2, (T##2 x), abs(x[i])) FLMSL_WHOLE_N(abs, T, T, 3, (T##3 x), abs(x[i])) FLMSL_WHOLE_N(abs, T, T, 4, (T##4 x), abs(x[i]))
FLMSL_ALL(char, uchar, char) FLMSL_ALL(uchar, uchar, char) FLMSL_ALL(long, ulong, long) FLMSL_ALL(ulong, ulong, long) FLMSL_WHOLE_3(madsat, char, char) FLMSL_WHOLE_3(madsat, uchar, uchar) FLMSL_WIDE(long) FLMSL_WIDE(ulong)
#define FLMSL_THREE_ALL(T) FLMSL_THREE(T) FLMSL_THREE(T##2) FLMSL_THREE(T##3) FLMSL_THREE(T##4)
FLMSL_THREE_ALL(char) FLMSL_THREE_ALL(uchar) FLMSL_THREE_ALL(long) FLMSL_THREE_ALL(ulong)
FLMSL_INLINE float determinant(float4x4 m) {
  float4 a = m.columns[0], b = m.columns[1], c = m.columns[2], d = m.columns[3];
  float s0 = a.x * b.y - b.x * a.y, s1 = a.x * c.y - c.x * a.y, s2 = a.x * d.y - d.x * a.y;
  float s3 = b.x * c.y - c.x * b.y, s4 = b.x * d.y - d.x * b.y, s5 = c.x * d.y - d.x * c.y;
  float t0 = a.z * b.w - b.z * a.w, t1 = a.z * c.w - c.z * a.w, t2 = a.z * d.w - d.z * a.w;
  float t3 = b.z * c.w - c.z * b.w, t4 = b.z * d.w - d.z * b.w, t5 = c.z * d.w - d.z * c.w;
  return s0 * t5 - s1 * t4 + s2 * t3 + s3 * t2 - s4 * t1 + s5 * t0;
}
// whether a thing is so in one lane of the group, or in all
FLMSL_INLINE __attribute__((convergent)) bool simd_any(bool so) { return metal::simd_or(so ? 1 : 0) != 0; }
FLMSL_INLINE __attribute__((convergent)) bool simd_all(bool so) { return metal::simd_and(so ? 1 : 0) != 0; }
// atomic<uint> is another name of atomic_uint
template <typename T> struct __flmsl_atomic; template <> struct __flmsl_atomic<int> { typedef int type; }; template <> struct __flmsl_atomic<uint> { typedef uint type; };
template <typename T> using atomic = typename __flmsl_atomic<T>::type;
}
// a source can open it before it asks for something that is in it, and only that is what this compiler does not have
namespace metal { namespace raytracing { } }
