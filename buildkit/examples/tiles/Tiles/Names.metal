// The newer ways to write a kernel: its stage as an attribute, a name of its own for the app, and instances of a template.
#include "Numbers.h"

[[kernel]] void n_attribute(ARGUMENTS) { out[i] = a[i] + b[i]; }
[[host_name("n_renamed")]] [[kernel]] void another_name(ARGUMENTS) { out[i] = a[i] - b[i]; }

template <typename T> struct Sum { T operator()(T x, T y) { return x + y; } };
template <typename T> struct Largest { T operator()(T x, T y) { return x > y ? x : y; } };
template <typename T, typename Op, int width> [[kernel]] void reduce(device const T *a [[buffer(0)]], device const T *b [[buffer(1)]], device T *out [[buffer(2)]], uint i [[thread_position_in_grid]]) {
  Op op; T all = b[i]; for (int k = 0; k < width; ++k) all = op(all, a[(i * 4 + k) % 64]); out[i] = all;
}
template [[host_name("n_reduce_sum")]] [[kernel]] void reduce<float, Sum<float>, 4>(device const float *, device const float *, device float *, uint);
template [[host_name("n_reduce_largest")]] [[kernel]] decltype(reduce<int, Largest<int>, 7>) reduce<int, Largest<int>, 7>;
