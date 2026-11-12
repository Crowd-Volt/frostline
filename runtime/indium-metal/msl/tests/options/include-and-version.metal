#include <metal_stdlib>
#include <choice.h>
#if CHOICE != 2 || __METAL_VERSION__ != 240
#error wrong include order or language
#endif
using namespace metal;
fragment float4 option_fixture() {return float4(CHOICE); }
