#version 460
#extension GL_EXT_buffer_reference : require
#extension GL_EXT_buffer_reference_uvec2 : require
layout(buffer_reference) buffer Node;
layout(buffer_reference, std430, buffer_reference_align = 16) readonly buffer Node { Node next; float value; };
layout(push_constant) uniform Push { layout(offset = 8) Node list; };
layout(location = 0) out float total;

void main() {
	total = 0.0;
#ifdef LIST // no pixels here, so no helpers: the same walk as loop.frag's
	for (Node node = list; uvec2(node) != uvec2(0); node = node.next) total += node.value;
#endif
	gl_Position = vec4(gl_VertexIndex == 1 ? 3.0 : -1.0, gl_VertexIndex == 2 ? 3.0 : -1.0, 0.0, 1.0);
}
