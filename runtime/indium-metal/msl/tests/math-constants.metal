#include <metal_stdlib>
using namespace metal;
static_assert(M_E_F == 0x1.5bf0a80000000p+1f, "M_E_F is correctly rounded float");
static_assert(M_LOG2E_F == 0x1.7154760000000p+0f, "M_LOG2E_F is correctly rounded float");
static_assert(M_LOG10E_F == 0x1.bcb7b20000000p-2f, "M_LOG10E_F is correctly rounded float");
static_assert(M_LN2_F == 0x1.62e4300000000p-1f, "M_LN2_F is correctly rounded float");
static_assert(M_LN10_F == 0x1.26bb1c0000000p+1f, "M_LN10_F is correctly rounded float");
static_assert(M_PI_F == 0x1.921fb60000000p+1f, "M_PI_F is correctly rounded float");
static_assert(M_PI_2_F == 0x1.921fb60000000p+0f, "M_PI_2_F is correctly rounded float");
static_assert(M_PI_4_F == 0x1.921fb60000000p-1f, "M_PI_4_F is correctly rounded float");
static_assert(M_1_PI_F == 0x1.45f3060000000p-2f, "M_1_PI_F is correctly rounded float");
static_assert(M_2_PI_F == 0x1.45f3060000000p-1f, "M_2_PI_F is correctly rounded float");
static_assert(M_2_SQRTPI_F == 0x1.20dd760000000p+0f, "M_2_SQRTPI_F is correctly rounded float");
static_assert(M_SQRT2_F == 0x1.6a09e60000000p+0f, "M_SQRT2_F is correctly rounded float");
static_assert(M_SQRT1_2_F == 0x1.6a09e60000000p-1f, "M_SQRT1_2_F is correctly rounded float");
static_assert(MAXFLOAT == 0x1.fffffep+127f, "maximum finite float");
static_assert(HUGE_VALF == INFINITY && INFINITY > MAXFLOAT, "positive infinity");
static_assert(__builtin_isnan(NAN), "quiet NaN constant");
fragment float4 math_constants() {
 return float4(M_2_PI_F, M_LOG2E_F + M_LOG10E_F, M_LN2_F + M_LN10_F, M_2_SQRTPI_F + M_SQRT2_F + M_SQRT1_2_F);
}
