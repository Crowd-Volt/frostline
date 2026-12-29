// One template and an instance of it for each type and operation, each under a name that the app looks for.
#include "Operators.h"

template <typename T, typename Op>
[[kernel]] void binary(device const T *a [[buffer(0)]], device const T *b [[buffer(1)]], device T *out [[buffer(2)]], uint i [[thread_position_in_grid]]) { out[i] = Op()(a[i], b[i]); }

#define INSTANCE(name, type, op) template [[host_name("n_" #name "_" #type)]] [[kernel]] decltype(binary<type, op>) binary<type, op>;
INSTANCE(add, float, Add)
INSTANCE(add, int, Add)
INSTANCE(power, float, Power)
INSTANCE(greater, float, Greater)
INSTANCE(add, half, Add)
INSTANCE(add, bfloat, Add)
