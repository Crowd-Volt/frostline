#pragma once
#include <metal_stdlib>

struct Add { template <typename T> T operator()(T x, T y) const { return x + y; } };
struct Power { template <typename T> T operator()(T x, T y) const { return metal::pow(metal::abs(x), y); } };
struct Greater { template <typename T> T operator()(T x, T y) const { return x > y ? T(1) : T(0); } };
