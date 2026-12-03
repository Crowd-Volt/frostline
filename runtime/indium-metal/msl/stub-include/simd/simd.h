// Frostline's own SIMD aliases. 0BSD; no SDK header text.
#ifndef FLMSL_SIMD_FLOAT_ALIASES
#define FLMSL_SIMD_FLOAT_ALIASES
typedef char2 vector_char2; typedef char2 simd_char2;
typedef char3 vector_char3; typedef char3 simd_char3;
typedef char4 vector_char4; typedef char4 simd_char4;
typedef uchar2 vector_uchar2; typedef uchar2 simd_uchar2;
typedef uchar3 vector_uchar3; typedef uchar3 simd_uchar3;
typedef uchar4 vector_uchar4; typedef uchar4 simd_uchar4;
typedef short2 vector_short2; typedef short2 simd_short2;
typedef short3 vector_short3; typedef short3 simd_short3;
typedef short4 vector_short4; typedef short4 simd_short4;
typedef ushort2 vector_ushort2; typedef ushort2 simd_ushort2;
typedef ushort3 vector_ushort3; typedef ushort3 simd_ushort3;
typedef ushort4 vector_ushort4; typedef ushort4 simd_ushort4;
typedef int2 vector_int2; typedef int2 simd_int2;
typedef int3 vector_int3; typedef int3 simd_int3;
typedef int4 vector_int4; typedef int4 simd_int4;
typedef uint2 vector_uint2; typedef uint2 simd_uint2;
typedef uint3 vector_uint3; typedef uint3 simd_uint3;
typedef uint4 vector_uint4; typedef uint4 simd_uint4;
typedef half2 vector_half2; typedef half2 simd_half2;
typedef half3 vector_half3; typedef half3 simd_half3;
typedef half4 vector_half4; typedef half4 simd_half4;
typedef float2 vector_float2; typedef float2 simd_float2;
typedef float3 vector_float3; typedef float3 simd_float3;
typedef float4 vector_float4; typedef float4 simd_float4;
typedef half2x2 matrix_half2x2; typedef half2x2 simd_half2x2;
typedef half2x3 matrix_half2x3; typedef half2x3 simd_half2x3;
typedef half2x4 matrix_half2x4; typedef half2x4 simd_half2x4;
typedef half3x2 matrix_half3x2; typedef half3x2 simd_half3x2;
typedef half3x3 matrix_half3x3; typedef half3x3 simd_half3x3;
typedef half3x4 matrix_half3x4; typedef half3x4 simd_half3x4;
typedef half4x2 matrix_half4x2; typedef half4x2 simd_half4x2;
typedef half4x3 matrix_half4x3; typedef half4x3 simd_half4x3;
typedef half4x4 matrix_half4x4; typedef half4x4 simd_half4x4;
typedef float2x2 matrix_float2x2; typedef float2x2 simd_float2x2;
typedef float2x3 matrix_float2x3; typedef float2x3 simd_float2x3;
typedef float2x4 matrix_float2x4; typedef float2x4 simd_float2x4;
typedef float3x2 matrix_float3x2; typedef float3x2 simd_float3x2;
typedef float3x3 matrix_float3x3; typedef float3x3 simd_float3x3;
typedef float3x4 matrix_float3x4; typedef float3x4 simd_float3x4;
typedef float4x2 matrix_float4x2; typedef float4x2 simd_float4x2;
typedef float4x3 matrix_float4x3; typedef float4x3 simd_float4x3;
typedef float4x4 matrix_float4x4; typedef float4x4 simd_float4x4;
// flmslc gives the 16-bit names Metal's storage; C++ code may also write them as simd::.
namespace simd {
using ::vector_short2; using ::simd_short2; using ::vector_short3; using ::simd_short3; using ::vector_short4; using ::simd_short4;
using ::vector_ushort2; using ::simd_ushort2; using ::vector_ushort3; using ::simd_ushort3; using ::vector_ushort4; using ::simd_ushort4;
using ::vector_half2; using ::simd_half2; using ::vector_half3; using ::simd_half3; using ::vector_half4; using ::simd_half4;
using ::matrix_half2x2; using ::simd_half2x2; using ::matrix_half2x3; using ::simd_half2x3; using ::matrix_half2x4; using ::simd_half2x4;
using ::matrix_half3x2; using ::simd_half3x2; using ::matrix_half3x3; using ::simd_half3x3; using ::matrix_half3x4; using ::simd_half3x4;
using ::matrix_half4x2; using ::simd_half4x2; using ::matrix_half4x3; using ::simd_half4x3; using ::matrix_half4x4; using ::simd_half4x4;
}
#endif
