#version 460
#extension GL_EXT_buffer_reference : require
#extension GL_EXT_buffer_reference2 : require
#extension GL_EXT_demote_to_helper_invocation : require
// A pointer stepped by a loop, then read. Only pixel column 0 is covered: it takes no step. Column 1 is the helper of the
// same quads and has three steps to do, which it needs for the derivatives of the covered pixels.
layout(buffer_reference, std430, buffer_reference_align = 16) readonly buffer Stop { vec4 value; };
layout(push_constant) uniform Push {
	Stop first;
	int step_down; // 1; 0 makes the helper's loop endless
	int kill;      // 1: every covered pixel is discarded before the loop
	int inner;     // how many other loops, of two steps for both columns, come before it
};
layout(location = 0) out vec4 color;

void main() {
	Stop stop = first;
	int column = int(gl_FragCoord.x);
	int left = column * 3;
	float other = 0.0;
	for (int i = 0; i < inner; ++i) {
		int steps = step_down + 1;
		do {
			other += first[steps].value.z;
		} while (--steps > 0);
	}
	if (kill != 0) {
		demote;
		left = 3;
	}
	if (left > 0) {
		do {
			stop = stop + 1;
			left -= step_down;
		} while (left > 0);
	}
	float stepped = stop.value.x;         // through the pointer the loop gives
	float beside = first[column].value.y; // through one it does not
#ifdef NO_DERIVATIVE
	color = vec4(stepped, beside, other, 0.5);
#else
	color = vec4(stepped, dFdx(stepped), dFdx(beside), dFdx(gl_FragCoord.x * 0.5) + other);
#endif
}
