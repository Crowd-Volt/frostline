// lab 3 v118: texturecube<float> sample (implicit and explicit level) and size queries (SceneKit's runtime shaders, Fox 2).
// Measured AIR shapes: air.sample_texture_cube.v4f32, air.get_width/height_texture_cube, air.get_num_mip_levels_texture_cube.
#include <metal_stdlib>
using namespace metal;
fragment float4 cube_sample(float4 p [[position]], texturecube<float> t [[texture(0)]], sampler s [[sampler(0)]]) {
  float3 d = normalize(float3(p.xy, 1.0));
  float levels = float(t.get_num_mip_levels());
  return t.sample(s, d) + t.sample(s, d, level(levels - 1.0)) * float(t.get_width()) / float(t.get_height(1)) +
         float4(copysign(1.0, p.x - 0.5));
}
