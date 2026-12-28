// Integers of 8 and of 64 bits: what each function of the language gives for them. A kernel writes sixteen uint4, as those of Numbers.metal do.
#include <metal_stdlib>
using namespace metal;

#define ARGUMENTS device const uint4 *a [[buffer(0)]], device const uint4 *b [[buffer(1)]], device uint4 *out [[buffer(2)]], uint i [[thread_position_in_grid]]
// 256 pairs of bytes, sixteen to a row
#define BYTES(T, name, value) \
kernel void n_##T##_##name(ARGUMENTS) { uint4 o; for (int j = 0; j < 4; ++j) { T##4 x = as_type<T##4>(a[i][j]), y = as_type<T##4>(b[i][j]), z = as_type<T##4>(a[(i + 5) % 16][j]); (void)y; (void)z; o[j] = as_type<uint>(value); } out[i] = o; }
// 32 pairs of long, two to a row
#define LONGS(T, name, value) \
kernel void n_##T##_##name(ARGUMENTS) { T##2 x = as_type<T##2>(a[i]), y = as_type<T##2>(b[i]), z = as_type<T##2>(a[(i + 5) % 16]); (void)y; (void)z; out[i] = as_type<uint4>(value); }
// both for each function
#define COMMON(KIND, T) KIND(T, addsat, addsat(x, y)) KIND(T, subsat, subsat(x, y)) KIND(T, mulhi, mulhi(x, y)) KIND(T, madhi, madhi(x, y, z)) \
KIND(T, rotate, rotate(x, y)) KIND(T, absdiff, absdiff(x, y)) KIND(T, hadd, hadd(x, y)) KIND(T, rhadd, rhadd(x, y)) \
KIND(T, min, min(x, y)) KIND(T, max, max(x, y)) KIND(T, clamp, clamp(x, min(y, z), max(y, z))) KIND(T, abs, abs(x)) \
KIND(T, select, select(x, y, x < z)) KIND(T, min3, min3(x, y, z)) KIND(T, max3, max3(x, y, z)) KIND(T, median3, median3(x, y, z)) \
KIND(T, sums, (x * y + z) ^ (x >> 3))

COMMON(BYTES, char)
COMMON(BYTES, uchar)
COMMON(LONGS, long)
COMMON(LONGS, ulong)
BYTES(char, madsat, madsat(x, y, z))
BYTES(uchar, madsat, madsat(x, y, z))
BYTES(uchar, ctz, ctz(x))
LONGS(ulong, clz, clz(x))
LONGS(long, clz, clz(x))
LONGS(ulong, popcount, popcount(x))
LONGS(ulong, ctz, ctz(x))
LONGS(ulong, reverse, reverse_bits(x))
kernel void n_char_alone(ARGUMENTS) { char x = char(a[i].y), y = char(b[i].x); out[i] = uint4(uint(addsat(x, y)), uint(rotate(x, y)), uint(mulhi(x, y)), uint(absdiff(x, y))); }
kernel void n_uchar_alone(ARGUMENTS) { uchar x = uchar(a[i].y), y = uchar(b[i].x); out[i] = uint4(uint(addsat(x, y)), uint(rotate(x, y)), uint(mulhi(x, y)), uint(absdiff(x, y))); }
kernel void n_long_alone(ARGUMENTS) { long x = as_type<long>(a[i].xy), y = as_type<long>(b[i].xy); out[i] = uint4(as_type<uint2>(addsat(x, y)), as_type<uint2>(rotate(x, y))); }
kernel void n_ulong_alone(ARGUMENTS) { ulong x = as_type<ulong>(a[i].xy), y = as_type<ulong>(b[i].xy); out[i] = uint4(as_type<uint2>(mulhi(x, y)), as_type<uint2>(ulong(absdiff(x, y)))); }
kernel void n_long_divided(ARGUMENTS) { long x = as_type<long>(a[i].xy), y = long(int(b[i].z)); out[i] = uint4(as_type<uint2>(x / y), as_type<uint2>(x % y)); }
kernel void n_atomic_named(ARGUMENTS) { device atomic<uint> *cell = (device atomic<uint> *)out; atomic_store_explicit(cell + i * 4, a[i].x, memory_order_relaxed); uint was = atomic_fetch_add_explicit(cell + i * 4, 7u, memory_order_relaxed); out[i].yzw = uint3(was, 1, 2); }
kernel void n_groups(ARGUMENTS) { int s = int(a[i].y); out[i] = uint4(simd_any(s > 0), simd_all(s > 0), simd_any(i % 4 == 2), simd_all(i < 9)); }

// Metal has quad groups, and the compiler of these tools does not yet: the build says so, and every other function of this file is there.
kernel void neighbours(ARGUMENTS) { out[i] = uint4(quad_sum(a[i].x)); }
