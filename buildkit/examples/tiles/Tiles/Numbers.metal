// Kernels that each write sixteen float4 (or the bits of integers in them). Numbers.swift runs all of them and writes the
// table; tests/tiles.py compares it with what Metal's own compiler gives for the same text on a Mac.
#include "Numbers.h"

// one value
NUMBER(sin, sin(x)) NUMBER(cos, cos(x)) NUMBER(tan, tan(x * 0.3)) NUMBER(asin, asin(clamp(x * 0.1, -1.0, 1.0))) NUMBER(acos, acos(clamp(x * 0.1, -1.0, 1.0)))
NUMBER(atan, atan(x)) NUMBER(sinh, sinh(x * 0.5)) NUMBER(cosh, cosh(x * 0.5)) NUMBER(tanh, tanh(x)) NUMBER(exp, exp(x)) NUMBER(exp2, exp2(x))
NUMBER(log, log(y)) NUMBER(log2, log2(y)) NUMBER(sqrt, sqrt(y)) NUMBER(rsqrt, rsqrt(y)) NUMBER(floor, floor(x)) NUMBER(ceil, ceil(x))
NUMBER(round, round(x)) NUMBER(rint, rint(x)) NUMBER(trunc, trunc(x)) NUMBER(fract, fract(x)) NUMBER(sign, sign(x)) NUMBER(abs, abs(x)) NUMBER(saturate, saturate(x))
// two and three
NUMBER(pow, pow(y, x * 0.25)) NUMBER(powr, powr(y, x * 0.25)) NUMBER(atan2, atan2(x, y)) NUMBER(fmod, fmod(x, y)) NUMBER(min, min(x, y)) NUMBER(max, max(x, y)) NUMBER(step, step(x, y))
NUMBER(copysign, copysign(y, x)) NUMBER(mix, mix(x, y, 0.3)) NUMBER(clamp, clamp(x, -1.5, 2.5)) NUMBER(smoothstep, smoothstep(-3.0, 4.0, x)) NUMBER(fma, fma(x, y, float4(0.5)))
NUMBER(ldexp, ldexp(x, int4(i, 1, -2, 5)))
NUMBER(asinh, asinh(x)) NUMBER(acosh, acosh(y + 1)) NUMBER(atanh, atanh(clamp(x * 0.14, -0.99, 0.99))) NUMBER(sinpi, sinpi(x)) NUMBER(cospi, cospi(x)) NUMBER(tanpi, tanpi(x * 0.3)) NUMBER(exp10, exp10(x * 0.5)) NUMBER(log10, log10(y))
NUMBER(fdim, fdim(x, y)) NUMBER(quotient, divide(x, y)) NUMBER(min3, min3(x, y, x.wzyx)) NUMBER(max3, max3(x, y, x.wzyx)) NUMBER(median3, median3(x, y, x.wzyx)) NUMBER(distance_squared, float4(distance_squared(x, y), distance_squared(x.xyz, y.xyz), 0, 0))
NUMBER(classes, float4(signbit(x)) + 2 * float4(isnormal(x * 0)) + 4 * float4(isordered(x, y)) + 8 * float4(isunordered(x, y)))
// geometry
NUMBER(dot, float4(dot(x, y), dot(x.xyz, y.xyz), dot(x.xy, y.xy), 1)) NUMBER(length, float4(length(x), distance(x, y), length(x.xy), length_squared(x)))
NUMBER(normalize, normalize(x)) NUMBER(cross, float4(cross(x.xyz, y.xyz), 0)) NUMBER(reflect, reflect(x, normalize(y))) NUMBER(refract, refract(normalize(x), normalize(y), 0.66))
NUMBER(faceforward, faceforward(x, y, x.wzyx))
// matrices
constant float4x4 turn = float4x4(float4(1, 2, 3, 4), float4(0.5, -1, 0.25, 2), float4(3, 1, -2, 0), float4(0, 1, 0, 1));
NUMBER(matrix_vector, turn * x) NUMBER(vector_matrix, x * turn) NUMBER(transpose, transpose(turn) * x) NUMBER(determinant, float4(determinant(turn), determinant(float3x3(x.xyz, y.xyz, float3(1, 2, 3))), 0, 0))
NUMBER(matrix_matrix, (turn * float4x4(x, y, x.wzyx, y.wzyx))[i % 4])
kernel void n_matrix_3(ARGUMENTS) { float3x3 m(a[i].xyz, b[i].xyz, a[i].wxy); float3 r = m * float3(1, -2, 0.5) + float3(1, 2, 3) * m; out[i] = float4(r, m[1][2]); }
// sixteen bits
NUMBER(half_sum, float4(half4(x) + half4(y) * half(0.1))) NUMBER(half_product, float4(half4(x) * half4(y))) NUMBER(half_round, float4(half4(x * 1000.3))) NUMBER(half_root, float4(sqrt(half4(y))))
NUMBER(half_sine, float4(sin(half4(x)))) NUMBER(half_mix, float4(mix(half4(x), half4(y), half4(0.25h))))
kernel void n_half_memory(ARGUMENTS) { half4 kept[4]; for (uint k = 0; k < 4; ++k) kept[k] = half4(a[i] * float(k) * 0.77); out[i] = float4(kept[i % 4] + kept[(i + 1) % 4]); }
// integers
WHOLE(add, x + y) WHOLE(multiply, x * y) WHOLE(divide, s / t) WHOLE(remainder, s % t) WHOLE(divide_unsigned, x / (y >> 9)) WHOLE(shift_left, x << (y >> 28)) WHOLE(shift_right, s >> 3)
WHOLE(bits, (x & y) ^ (~x | (y >> 3))) WHOLE(clz, clz(x >> 5)) WHOLE(ctz, ctz(x)) WHOLE(popcount, popcount(x)) WHOLE(reverse_bits, reverse_bits(x)) WHOLE(rotate, rotate(x, uint4(3, 7, 11, 31)))
WHOLE(extract_bits, extract_bits(s, 3, 9)) WHOLE(insert_bits, insert_bits(x, y, 5, 11)) WHOLE(mulhi, mulhi(x, y)) WHOLE(absdiff, absdiff(s, t)) WHOLE(char_wraps, uint4(int4(char4(s))))
WHOLE(mulhi_signed, mulhi(int4(x), int4(y))) WHOLE(madhi, madhi(x, y, uint4(9, 8, 7, 6))) WHOLE(madhi_signed, madhi(int4(x), int4(y), s)) WHOLE(addsat, addsat(x, y)) WHOLE(addsat_signed, addsat(int4(x), int4(y))) WHOLE(subsat, subsat(x, y))
WHOLE(subsat_signed, subsat(int4(x), int4(y))) WHOLE(madsat, madsat(x >> 14, y >> 14, x)) WHOLE(madsat_signed, madsat(s << 10, t << 10, int4(x))) WHOLE(hadd, hadd(x, y)) WHOLE(hadd_signed, hadd(int4(x), int4(y))) WHOLE(rhadd, rhadd(x, y)) WHOLE(rhadd_signed, rhadd(int4(x), int4(y)))
WHOLE(three_whole, min3(s, t, s.wzyx) + max3(s, t, s.wzyx) * 100 + median3(s, t, s.wzyx) * 10000) WHOLE(three_unsigned, min3(x, y, x.wzyx) ^ max3(x, y, y.wzyx) ^ median3(x, y, x.yxwz))
WHOLE(int_minimum, min(max(s, -50), 60)) WHOLE(select, select(x, y, s > t))
// conversions and packing
WHOLE(to_int, int4(a[i] * 1234.5)) WHOLE(to_uint, uint4(b[i] * 1234.5)) NUMBER(from_int, float4(int4(x * 1e6))) NUMBER(from_uint, float4(as_type<uint4>(y)))
WHOLE(unorm8, uint4(pack_float_to_unorm4x8(saturate(b[i])), pack_float_to_snorm4x8(a[i] * 0.1), pack_float_to_unorm2x16(saturate(b[i].xy)), pack_float_to_snorm2x16(a[i].zw * 0.1)))
NUMBER(from_unorm8, unpack_unorm4x8_to_float(as_type<uint4>(x).x) + unpack_snorm4x8_to_float(as_type<uint4>(y).y))
NUMBER(from_unorm16, float4(unpack_unorm2x16_to_float(as_type<uint4>(x).x), unpack_snorm2x16_to_float(as_type<uint4>(y).y)))
// what comparisons and branches say
NUMBER(relational, float4(any(x > y), all(x > y), any(isnan(x)), dot(float4(x < y), float4(1, 2, 4, 8))))
NUMBER(swizzles, float4(x.zy, y.wx) + x.xxyy * float4(1, 0, 0, 1))
kernel void n_loop(ARGUMENTS) { float4 sum = 0; for (uint k = 0; k <= i; ++k) { if (k % 3 == 1) continue; sum += a[k] * 0.5; if (sum.x > 20) break; } out[i] = sum; }
kernel void n_switch(ARGUMENTS) { float4 r = a[i]; switch (i % 5) { case 0: r = -r; break; case 1: r += 1; case 2: r *= 2; break; case 3: r = r.wzyx; break; default: r = b[i]; } out[i] = r; }

// functions, templates, structures and tables of the file's own
template <typename T> T cubed(T x) { return x * x * x; }
struct Spring { float stiffness, damping; packed_float3 rest; float at(float t) const { return exp(-damping * t) * cos(sqrt(stiffness) * t) + rest.y; } };
constant float table[5] = {0.5, 1.5, -2.25, 8, 0.125};
constant Spring springs[2] = {{120, 3, {0, 0.25, 0}}, {40, 7, {1, 2, 3}}};
NUMBER(cubed, cubed(x) + float4(cubed(y.x), cubed(int(i)), cubed(half(1.5)), 0))
kernel void n_table(ARGUMENTS) { Spring spring = springs[i % 2]; out[i] = float4(table[i % 5], table[(i * 3) % 5], spring.at(b[i].x), spring.rest[i % 3]); }
float hash(float2 p) { return fract(sin(dot(p, float2(127.1, 311.7))) * 43.7585); }
float noise(float2 p) { float2 c = floor(p), f = fract(p); f = f * f * (3 - 2 * f); return mix(mix(hash(c), hash(c + float2(1, 0)), f.x), mix(hash(c + float2(0, 1)), hash(c + float2(1, 1)), f.x), f.y); }
NUMBER(noise, float4(noise(x.xy), noise(y.xy), noise(x.zw * 0.5) * 0.5 + noise(y.zw) * 0.25, 1))
void both(float x, thread float &low, thread float &high) { low = floor(x); high = low + 1; }
kernel void n_references(ARGUMENTS) { float l, h; both(a[i].x, l, h); float whole; float part = modf(a[i].y, whole); int power; float shape = frexp(b[i].x, power); float c; float s = sincos(a[i].z, c); out[i] = float4(l + h, part + whole * 2, shape + power, s - c); }

// memory that a group shares, and atomics
kernel void n_group(ARGUMENTS, threadgroup float4 *shared [[threadgroup(0)]], uint l [[thread_index_in_threadgroup]], uint g [[threadgroup_position_in_grid]], uint size [[threads_per_threadgroup]]) {
  shared[l] = a[i]; threadgroup_barrier(mem_flags::mem_threadgroup);
  float4 sum = 0; for (uint k = 0; k < size; ++k) sum += shared[k]; out[i] = sum + float(g);
}
kernel void n_atomic(device const float4 *a [[buffer(0)]], device const float4 *b [[buffer(1)]], device atomic_uint *count [[buffer(2)]], uint i [[thread_position_in_grid]]) {
  atomic_fetch_add_explicit(&count[i % 4], uint(b[i].x * 10), memory_order_relaxed); atomic_fetch_max_explicit(&count[4 + i % 4], uint(b[i].y * 10), memory_order_relaxed);
}

// values that the app sets when it makes the pipeline
constant bool louder [[function_constant(0)]];
constant float gain [[function_constant(1)]];
constant int steps [[function_constant(2)]];
kernel void n_constants(ARGUMENTS) { float4 x = a[i]; if (louder) x *= gain; for (int k = 0; k < steps; ++k) x += 1; out[i] = x; }

// textures
kernel void n_texture(device const float4 *a [[buffer(0)]], device const float4 *b [[buffer(1)]], device float4 *out [[buffer(2)]], texture2d<float> picture [[texture(0)]], texture2d<half, access::write> target [[texture(1)]], uint i [[thread_position_in_grid]]) {
  constexpr sampler smooth(coord::normalized, address::clamp_to_edge, filter::linear);
  constexpr sampler pixels(coord::pixel, address::clamp_to_zero, filter::nearest);
  out[i] = picture.sample(smooth, fract(a[i].xy * 0.1)) + picture.sample(pixels, float2(i % 5, i / 5)) * 2 + picture.read(uint2(i % 4, i / 4)) * 4 + float(picture.get_width());
  target.write(half4(half(i) / 16, 0.5h, 0.25h, 1), uint2(i % 4, i / 4));
}
