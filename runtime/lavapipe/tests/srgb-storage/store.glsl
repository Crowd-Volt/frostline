#version 460
// 256 texels, 16 x 16: every value of a colour once in red, green, blue and alpha. BACK reads them again into a buffer.
#extension GL_EXT_shader_image_load_formatted : require
#ifdef FRAGMENT
#define NUMBER (int(gl_FragCoord.y) * 16 + int(gl_FragCoord.x))
#else
layout(local_size_x = 16, local_size_y = 16) in;
#define NUMBER int(gl_LocalInvocationIndex)
#endif
layout(set = 0, binding = 0) uniform image2D texels;
layout(set = 0, binding = 1) buffer Numbers { vec4 numbers[256]; };

void main() {
	const int i = NUMBER;
#ifdef BACK
	numbers[i] = imageLoad(texels, ivec2(i & 15, i >> 4));
#else
	imageStore(texels, ivec2(i & 15, i >> 4), vec4(i, 255 - i, i ^ 85, i) / 255.0);
#endif
}
