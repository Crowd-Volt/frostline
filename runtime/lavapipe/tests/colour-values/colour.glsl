#version 460
// The vertex and the fragment shaders of colour_values_test.c, by macro. One colour for each of 256 x 256 pixels, or one for all.
layout(push_constant) uniform Step { vec4 colour; float z; int source; };
#ifdef VERTEX
// a triangle over everything; from 3 on 512 triangles that share their edges, from 1539 on 96 thin ones around a point
float moved(ivec2 corner, int seed) { return fract(sin(dot(vec2(corner), vec2(12.9898, 78.233)) + float(seed)) * 437.5) * 0.48 - 0.24; }

void main() {
	const int n = gl_VertexIndex;
	vec2 at;
	if (n < 3) {
		at = vec2(n == 1 ? 3 : -1, n == 2 ? 3 : -1);
	} else if (n < 1539) {
		const int cell = (n - 3) / 6, corner = (n - 3) % 6;
		const ivec2 c = ivec2(cell % 16, cell / 16) + ivec2(corner == 1 || corner == 3 || corner == 4, corner == 2 || corner == 4 || corner == 5);
		at = (vec2(c) + vec2(moved(c, 1), moved(c, 2))) / 16 * 2.25 - 1.125;
	} else {
		const int blade = (n - 1539) / 3, corner = (n - 1539) % 3;
		const float turn = radians(float((blade + corner / 2) % 96) * 3.75);
		at = corner == 0 ? vec2(0.1, -0.07) : 1.9 * vec2(cos(turn), sin(turn));
	}
	gl_Position = vec4(at, z, 1);
}
#else
layout(set = 0, binding = 0) readonly buffer Numbers { vec4 numbers[256 * 256]; };
#ifdef TWO
layout(location = 0, index = 0) out vec4 result;
layout(location = 0, index = 1) out vec4 second;
#else
layout(location = 0) out KIND result;
#endif

void main() {
	const int x = int(gl_FragCoord.x), y = int(gl_FragCoord.y), i = y * 256 + x;
#ifdef MIXED
	// a pixel has one colour in all of its samples, or another in each, or another in the last one. In every third block of 4 x 4 all pixels have
	// one colour, and in every second row of blocks the two on the left
	const bool mixed = (x * 3 + y * 5) % 7 < 3 && ((x >> 2) + (y >> 2)) % 3 != 0 && ((y & 4) == 0 || (x & 2) != 0);
	const int here = !mixed ? 0 : (x & 4) == 0 ? gl_SampleID : gl_SampleID / 3;
	result = vec4((i + 61 * here) & 255, (i * 3 + 90 * here) & 255, 255 - ((i + 17 * here) & 255), (i >> 6) & 255) / colour;
#else
	if (source == 0) result = KIND(BITS(numbers[i]));
	else if (source == 1) result = KIND(vec4(i & 255, (i >> 3) & 255, (i * 7) & 255, (i >> 6) & 255) / 255.0);
	else result = KIND(colour);
#endif
#ifdef TWO
	second = vec4((i >> 2) & 255, (i * 5) & 255, (i >> 5) & 255, (i * 11) & 255) / 255.0;
#endif
}
#endif
