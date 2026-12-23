#version 460
#extension GL_EXT_buffer_reference : require
#extension GL_EXT_buffer_reference2 : require
#extension GL_EXT_buffer_reference_uvec2 : require
#extension GL_EXT_demote_to_helper_invocation : require
#extension GL_EXT_nonuniform_qualifier : require
// Only pixel column 0 is covered. Column 1 is the helper of the same quads.
layout(buffer_reference, std430, buffer_reference_align = 16) readonly buffer Stop { vec4 value; };
layout(buffer_reference) buffer Node;
layout(buffer_reference, std430, buffer_reference_align = 16) readonly buffer Node { Node next; float value; };
layout(buffer_reference, std430, buffer_reference_align = 4) readonly buffer Material { uvec4 words; };
layout(set = 0, binding = 0, std430) readonly buffer Table { float v[]; } tables[];
layout(push_constant) uniform Push {
	Stop first;
	Node list;     // two nodes, the second one's next is null
	int step_down; // 1; 0 makes the helper's loop endless
	int kill;      // 1: every covered pixel is discarded before the loop
	int offset;    // added to the pointer after the loop
	Material material;
};
layout(location = 0) in float total;
layout(location = 0) out vec4 color;

void main() {
	int column = int(gl_FragCoord.x);
#if defined(LIST)
	// A pointer that is the same for all pixels. When it is null the last pixel leaves the loop, and the rest of the body runs
	// once more with nobody in it.
	float sum = 0.0;
	for (Node node = list; uvec2(node) != uvec2(0); node = node.next) sum += node.value;
	color = vec4(sum, 0.0, 0.0, 0.5);
#elif defined(SLOT)
	// The slots count from 1. When the last pixel has left the loop, the number is read once more and used at once as the index of a
	// descriptor, which has no mask: it has to be the real one, not a zero.
	float sum = 0.0;
	for (int i = 0; i < step_down * 2; ++i) {
		uvec4 words = material.words;
		sum += tables[words.z - 1u].v[4 * i];
	}
	color = vec4(sum, 0.0, 0.0, 0.5);
#elif defined(OPTIONAL)
	// A pointer that may be null, behind a test. The branch is short, so it is run without a pixel in it.
	color = vec4(3.0, 0.0, 0.0, 0.5);
	if (uvec2(list) != uvec2(0)) color.x = list.value;
#elif defined(AGAIN)
	// The loop that ends without the helper is in another loop, and the load comes before it: at its second round there is no pointer.
	Stop stop = first;
	float sum = 0.0;
	for (int round = 0; round < step_down * 2; ++round) {
		sum += stop.value.x;
		Stop next = first, found;
		for (int i = 0;; ++i) {
			if (i >= column * 3) {
				found = next;
				break;
			}
			next = next + step_down;
		}
		sum += stop.value.y; // 0; the old pointer is still there when the new one is found
		stop = found;
	}
	color = vec4(sum, dFdx(sum), 0.0, 0.5);
#elif defined(ALONE) || defined(GONE)
	// The same pointer for all pixels again, but only the helper is here. The loop ends without it, before `last` is written.
	float seen = 1.0;
#ifdef GONE
	if (kill != 0) demote; // every covered pixel, so there is no branch
	{
#else
	if (column == 1) {
#endif
		Stop stop = first, last = first;
		for (int i = 0;; ++i) {
			if (i >= step_down * 3) {
				last = stop + offset;
				break;
			}
			stop = stop + 1;
		}
		seen = last.value.x;
	}
	color = vec4(seen, 0.0, 0.0, 0.5);
#else
	// The covered pixel takes no step. The helper has three to do, and the loop ends without it: its pointer is never written.
	Stop stop = first;
	int left = column * 3;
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
	float stepped = stop[offset].value.x; // through the pointer the loop gives
	float beside = first[column].value.y; // through one it does not: the helper's own value has to stay
	color = vec4(stepped + total, dFdx(stepped), dFdx(beside), 0.5);
#endif
}
