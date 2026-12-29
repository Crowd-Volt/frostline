#include <CoreImage/CoreImage.h>
using namespace metal;

// Kernels for Core Image. The framework is built with -fcikernel, so that this library holds nothing else.
extern "C" {
  namespace coreimage {
    float4 warm(sample_t color, float by) { return float4(color.r + by * color.a, color.g, color.b - by * color.a, color.a); }
    float4 pairs(sampler picture, float distance, destination place) {
      float2 at = place.coord();
      return (picture.sample(picture.transform(at)) + picture.sample(picture.transform(at + float2(distance, 0)))) * 0.5;
    }
    float2 lean(float by, destination place) { return place.coord() + float2(place.coord().y * by, 0); }
  }
}
