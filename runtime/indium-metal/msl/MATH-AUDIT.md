# MSL common and math audit

MEASURED: audited the generated prelude at canon 4.32 / main d39476c1 against the public [Metal Shading Language 4.1 specification](https://developer.apple.com/metal/Metal-Shading-Language-Specification.pdf), dated 2026-06-04, sections 6.3/Table 6.1 and 6.6/Table 6.4. This is an API-presence audit of those two tables, not an accuracy certification of every existing implementation or the separate fast/precise namespaces.

MEASURED: T denotes float or half, scalar or 2/3/4 lanes. Ti denotes an integer scalar/vector of matching width; frexp writes a reference, not an OpenCL pointer. The new overloads support integer exponent types, including intN and shortN for halfN. Scalar exponent broadcasting for vector ldexp is also accepted. The existing Frostline model computes half as float and short as int; this change does not claim native binary16 computation.

MEASURED: 22 math names were absent; this patch adds 3. All 6 common names were present. The remaining 19 split into 13 prelude follow-ups using existing operations and 6 proposed AIR calls awaiting runtime translation.

| Function | Specification overload family | Present before | Present now / disposition |
|---|---|---|---|
| clamp (common) | `T(T, T, T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| mix (common) | `T(T, T, T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| saturate (common) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| sign (common) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| smoothstep (common) | `T(T, T, T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| step (common) | `T(T, T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| abs (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| acos (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| acosh (math) | `T(T)`; T scalar/2/3/4 | MEASURED: no | INFERRED: runtime call needed |
| asin (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| asinh (math) | `T(T)`; T scalar/2/3/4 | MEASURED: no | INFERRED: runtime call needed |
| atan (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| atan2 (math) | `T(T, T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| atanh (math) | `T(T)`; T scalar/2/3/4 | MEASURED: no | INFERRED: runtime call needed |
| ceil (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| copysign (math) | `T(T, T)`; T scalar/2/3/4 | MEASURED: no | INFERRED: prelude follow-up |
| cos (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| cosh (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| cospi (math) | `T(T)`; T scalar/2/3/4 | MEASURED: no | INFERRED: runtime call needed |
| divide (math) | `T(T, T)`; T scalar/2/3/4 | MEASURED: no | INFERRED: prelude follow-up |
| exp (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| exp10 (math) | `T(T)`; T scalar/2/3/4 | MEASURED: no | INFERRED: prelude follow-up |
| exp2 (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| fabs (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| fdim (math) | `T(T, T)`; T scalar/2/3/4 | MEASURED: no | INFERRED: prelude follow-up |
| floor (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| fma (math) | `T(T, T, T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| fmax (math) | `T(T, T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| fmax3 (math) | `T(T, T, T)`; T scalar/2/3/4 | MEASURED: no | INFERRED: prelude follow-up |
| fmedian3 (math) | `T(T, T, T)`; T scalar/2/3/4 | MEASURED: no | INFERRED: prelude follow-up |
| fmin (math) | `T(T, T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| fmin3 (math) | `T(T, T, T)`; T scalar/2/3/4 | MEASURED: no | INFERRED: prelude follow-up |
| fmod (math) | `T(T, T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| fract (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| frexp (math) | `T(T, Ti&)`; T scalar/2/3/4 | MEASURED: no | MEASURED: yes (added) |
| ilogb (math) | `Ti(T)`; T scalar/2/3/4 | MEASURED: no | INFERRED: prelude follow-up |
| ldexp (math) | `T(T, Ti)`; T scalar/2/3/4 | MEASURED: no | MEASURED: yes (added) |
| log (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| log10 (math) | `T(T)`; T scalar/2/3/4 | MEASURED: no | INFERRED: prelude follow-up |
| log2 (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| max (math) | `T(T, T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| max3 (math) | `T(T, T, T)`; T scalar/2/3/4 | MEASURED: no | INFERRED: prelude follow-up |
| median3 (math) | `T(T, T, T)`; T scalar/2/3/4 | MEASURED: no | INFERRED: prelude follow-up |
| min (math) | `T(T, T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| min3 (math) | `T(T, T, T)`; T scalar/2/3/4 | MEASURED: no | INFERRED: prelude follow-up |
| modf (math) | `T(T, T&)`; T scalar/2/3/4 | MEASURED: no | MEASURED: yes (added) |
| nextafter (math) | `T(T, T)`; T scalar/2/3/4 | MEASURED: no | INFERRED: prelude follow-up |
| pow (math) | `T(T, T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| powr (math) | `T(T, T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| rint (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| round (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| rsqrt (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| sin (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| sincos (math) | `T(T, T&)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| sinh (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| sinpi (math) | `T(T)`; T scalar/2/3/4 | MEASURED: no | INFERRED: runtime call needed |
| sqrt (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| tan (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| tanh (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |
| tanpi (math) | `T(T)`; T scalar/2/3/4 | MEASURED: no | INFERRED: runtime call needed |
| trunc (math) | `T(T)`; T scalar/2/3/4 | MEASURED: yes | MEASURED: yes (unchanged) |

## Prelude follow-up, existing runtime operations

INFERRED: these are implementable without adding a new translator call; their numerical edge cases still need their own tests before delivery.

| Function | Existing lowering ingredients |
|---|---|
| copysign | Integer bitcast, mask and combine |
| divide | Floating divide |
| exp10 | air.exp2.f32 / air.exp2.vNf32 and multiplication by log2(10) |
| fdim | Floating subtract, comparisons and NaN-preserving selection |
| fmax3, max3 | Existing air.fmax.f32 / air.fmax.vNf32 twice |
| fmin3, min3 | Existing air.fmin.f32 / air.fmin.vNf32 twice |
| fmedian3, median3 | Existing min/max plus the specification's NaN selection rules |
| ilogb | Integer exponent extraction/normalization, related to frexp |
| log10 | air.log2.f32 / air.log2.vNf32 and multiplication by log10(2) |
| nextafter | Integer bitcast and adjacent representation, with zero/NaN handling |

## Runtime-call follow-up

MEASURED: acosh, asinh, atanh, cospi, sinpi and tanpi have no translated AIR call in the inspected #298 Iridium tree. No declarations for these names are added here. The runtime handoff specifies the proposed exact scalar/vector calls and original three-line shaders. INFERRED: dedicated calls avoid committing to numerically fragile compositions for these functions.

## Decomposition implementation and evidence

MEASURED: ldexp normalizes the binary32 significand with integer operations, changes the exponent, and rounds subnormal results to nearest/even. It handles INT_MIN/INT_MAX and wider signed/unsigned exponents before narrowing, preserves signed zero and infinity, and returns NaN inputs. frexp extracts the same normalized significand and writes the exponent by reference; zero preserves its sign. For infinity/NaN the exponent is set to 0, where the specification does not give a finite decomposition. modf masks the integral significand and subtracts exactly for the remainder, preserving the sign of both zero parts and returning a signed zero fractional part for infinity.

MEASURED: each added function failed before with an undeclared-identifier diagnostic. After the change, its own source fixture translates 1 of 1 functions and passes spirv-val --target-env vulkan1.3. Existing fract and an original SkSL-like ldexp reconstruction fragment each translate 1 of 1 and validate. There is no captured application source in these fixtures.

MEASURED: the native value executable includes exactly the scalar implementation embedded by gen_prelude.py. Against independent host libm it checks 50,011 binary32 bit patterns, including signed zeros, negative values, minimum/maximum subnormals, the smallest normal, infinities and the largest finite value. ldexp has 16 exponent cases per pattern (800,176 comparisons) plus 3 wide-integer bound checks; frexp/modf compare finite/defined results and signed parts for the same patterns. GPU execution of these value cases has not been measured.

MEASURED: 139 of 139 regression inputs are unchanged against the unmodified canon 4.32 compiler: 38 of 38 successful metallibs have identical full SHA-256 hashes, and 101 of 101 expected failures have identical first errors. The plugin was rebuilt from the compiler under test with Ubuntu clang 19.1.1 (1ubuntu1~24.04.2) and llvm-config-19 flags. The private sources and diagnostic text remain on an M1 Mac lab.

MEASURED: seven decomposition/audit tests passed on an M1 Mac lab with the rebuilt plugin and the unchanged irtime checker from #232 (bb897dee4c253c265585a5a196d7d889835e004d). The five shader fixtures translate 5 of 5 functions and all five SPIR-V modules validate under Vulkan 1.3. Native values cover the same scalar implementation that the generator embeds. All 24 proposed unsupported-call forms (6 names times scalar/2/3/4 lanes) were also rejected by the unchanged #298 checker (5f25388f444ce9f836c41ff22cafca9d8f8d857c), confirming the runtime handoff rather than silently declaring unsupported functions.

INFERRED: this removes the reported ldexp compile stop in React Native Skia. Lab 4 must rerun its application after a sealed kit; no application rendering result is claimed here.


## Known overload and representation differences

MEASURED: the following Frostline results were reproduced by the independent reader. No Apple compiler was run for this audit; the two rejection statuses below are explicitly inferred interpretations of the specification's generic `Ti` notation, not measured Apple diagnostics.

| Construct | Frostline behavior | Apple rejection status |
|---|---|---|
| `uchar e; frexp(0.001f, e)` | MEASURED: accepted; exponent -9 wraps to 247 in the unsigned output | INFERRED: rejection expected for an unsigned output; not measured, and generic `Ti` notation is ambiguous |
| `ldexp(float2(1), 2)` | MEASURED: accepted; scalar exponent broadcasts to both vector lanes | INFERRED: rejection expected for a scalar exponent with a vector value; not measured, and generic `Ti` notation is ambiguous |
| `ldexp(half(1), short(20))` | MEASURED: accepted; half is computed as float, producing 1048576 | INFERRED: source is accepted by Apple; binary16 evaluation would overflow to infinity. No Apple execution was measured |

MEASURED: these are documented existing behavior differences; this review changes no decomposition implementation. `fract` remains an existing AIR call with a translation-only fixture. Its required upper clamp for negative values near zero has been raised with the runtime team; numerical agreement is not claimed here.
