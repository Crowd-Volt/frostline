#include <metal_stdlib>
#include <SwiftUI/SwiftUI_Metal.h>
using namespace metal;

// A sea that fills its view: one triangle, one buffer, one texture.
struct Corner { float4 position [[position]]; float2 uv; };
struct Weather { float2 size; float time; float height; };

vertex Corner sea_corner(uint i [[vertex_id]]) {
  float2 at = float2((i << 1) & 2, i & 2);
  Corner out; out.position = float4(at * 2 - 1, 0, 1); out.uv = float2(at.x, 1 - at.y); return out;
}

static float ripple(float2 at) { return sin(at.x * 6.3 + sin(at.y * 3.1)) * 0.5 + 0.5; }

fragment half4 sea(Corner in [[stage_in]], constant Weather &weather [[buffer(0)]], texture2d<half> sky [[texture(0)]]) {
  constexpr sampler linear(filter::linear, address::repeat);
  float2 at = in.uv; float water = smoothstep(0.45, 0.47, at.y + ripple(at * 2 + weather.time) * weather.height);
  half4 above = sky.sample(linear, at * 2);
  half4 below = mix(half4(0.0, 0.25, 0.55, 1), half4(0.1, 0.7, 0.8, 1), half4(half(ripple(at * float2(4, 14) + weather.time))));
  return mix(above, below, half4(half(water)));
}

// SwiftUI's three kinds of effect
[[ stitchable ]] half4 tint(float2 at, half4 color, half4 by, float amount) { return half4(mix(color.rgb, by.rgb * color.a, half(amount)), color.a); }
[[ stitchable ]] half4 checks(float2 at, half4 color, float size) { return (int(at.x / size) + int(at.y / size)) % 2 == 0 ? color : half4(color.bgr, color.a); }
[[ stitchable ]] float2 wave(float2 at, float length, float height) { return at + float2(0, sin(at.x / length) * height); }
[[ stitchable ]] half4 smear(float2 at, SwiftUI::Layer layer, float by) { return (layer.sample(at) + layer.sample(at + float2(by, 0)) + layer.sample(at - float2(by, 0))) / 3; }
[[ stitchable ]] half4 stamp(float2 at, half4 color, float4 box, texture2d<half> picture, device const float *bars, int count) {
  constexpr sampler nearest(filter::nearest, address::clamp_to_edge);
  float2 place = (at - box.xy) / box.zw; int bar = min(int(place.x * float(count)), count - 1);
  return place.y > 1 - bars[bar] ? half4(1, 1, 1, 1) : mix(color, picture.sample(nearest, place), 0.5h);
}
