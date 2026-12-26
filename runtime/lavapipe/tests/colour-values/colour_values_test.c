// What the driver's own AArch64 code gives, against the numbers worked out here. The patches 0004 to 0011 make drawing faster and change no
// value but one, and this holds that: a NaN gives the byte 0, as Metal has it. Without 0004 it gives its own lowest byte, and only that fails there.
//   what      colours into each format the driver packs with its own code: the numbers beside every rounding point, those out of
//             range, infinity, NaN and random bits; the same with blending into 4 samples and into one, by one colour and by two; samples that are
//             equal and samples that are not, resolved in their place and moved; triangles that share edges, which have to cover each pixel and each sample once; depth and stencil that a draw
//             must leave alone or must write; exp2 of every half-float and the rounding to one
//   colour_values_test DRIVER.so     prints a line for each case; exit 1: a case is wrong, exit 2: could not run
// build_ours.py lavapipe builds this and runs it on the driver it built. The driver is opened as it is, with no Vulkan loader.
#include <dlfcn.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define VK_NO_PROTOTYPES
#include <vulkan/vulkan.h>

static const uint32_t vert[] =
#include "colour.vert.h"
;
static const uint32_t frag_float[] =
#include "colour.vec4.h"
;
static const uint32_t frag_int[] =
#include "colour.ivec4.h"
;
static const uint32_t frag_uint[] =
#include "colour.uvec4.h"
;
static const uint32_t frag_mixed[] =
#include "colour.mixed.h"
;
static const uint32_t frag_two[] =
#include "colour.two.h"
;
static const uint32_t comp[] =
#include "half.comp.h"
;
static const struct { const uint32_t* code; size_t size; } fragments[] = { { frag_float, sizeof frag_float }, { frag_int, sizeof frag_int }, { frag_uint, sizeof frag_uint }, { frag_mixed, sizeof frag_mixed }, { frag_two, sizeof frag_two } };
enum { FLOAT, INT, UINT, MIXED, TWO };

// every call but vkCreateInstance, looked up with the instance
#define CALLS \
	X(vkAllocateCommandBuffers) X(vkAllocateDescriptorSets) X(vkAllocateMemory) X(vkBeginCommandBuffer) X(vkBindBufferMemory) \
	X(vkBindImageMemory) X(vkCmdBeginRendering) X(vkCmdBindDescriptorSets) X(vkCmdBindPipeline) X(vkCmdCopyImageToBuffer) X(vkCmdDispatch) \
	X(vkCmdDraw) X(vkCmdEndRendering) X(vkCmdPipelineBarrier) X(vkCmdPushConstants) X(vkCmdResolveImage) X(vkCreateBuffer) X(vkCreateCommandPool) \
	X(vkCreateComputePipelines) X(vkCreateDescriptorPool) X(vkCreateDescriptorSetLayout) X(vkCreateDevice) X(vkCreateGraphicsPipelines) \
	X(vkCreateImage) X(vkCreateImageView) X(vkCreatePipelineLayout) X(vkCreateShaderModule) X(vkEndCommandBuffer) \
	X(vkEnumeratePhysicalDevices) X(vkGetBufferMemoryRequirements) X(vkGetDeviceQueue) X(vkGetImageMemoryRequirements) \
	X(vkGetPhysicalDeviceMemoryProperties) X(vkMapMemory) X(vkQueueSubmit) X(vkQueueWaitIdle) X(vkUpdateDescriptorSets)
#define X(name) static PFN_##name name;
CALLS
#undef X

#define VK(call) do { VkResult r_ = (call); if (r_ != VK_SUCCESS) { fprintf(stderr, "%s: %d\n", #call, r_); exit(2); } } while (0)

// more than two of the driver's tiles of 64 in each direction, so that some lie whole in what is drawn
enum { SIDE = 256, PIXELS = SIDE * SIDE, NUMBERS = 4 * PIXELS, HALVES = 65536 };
struct push { float colour[4]; float z; int32_t source; };
// one draw. depth: 0 no test; 1 a test that always passes and writes nothing; 2 equal to z and to the stencil; 3 always, and writes both; the last three write
// the stencil alone: 4 where z is not equal, 5 where the stencil is not equal, 6 where both pass
struct step { int fragment, first, count, blend, depth, stencil; uint32_t samples; struct push push; };
enum { NONE, OVER, ADD };

static VkPhysicalDevice physical;
static VkDevice device;
static VkQueue queue;
static VkCommandPool pool;
static VkPipelineLayout layout;
static VkDescriptorSet set;
static float* numbers;
static uint32_t* halves;

static VkDeviceMemory memory(VkMemoryRequirements need, VkMemoryPropertyFlags want) {
	VkPhysicalDeviceMemoryProperties p;
	vkGetPhysicalDeviceMemoryProperties(physical, &p);
	uint32_t type = 0;
	while (type < p.memoryTypeCount && !((need.memoryTypeBits & (1u << type)) && (p.memoryTypes[type].propertyFlags & want) == want)) ++type;
	VkMemoryAllocateInfo info = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = need.size, .memoryTypeIndex = type };
	VkDeviceMemory m;
	VK(vkAllocateMemory(device, &info, NULL, &m));
	return m;
}

static VkBuffer buffer(VkDeviceSize size, VkBufferUsageFlags usage, void** mapped) {
	VkBufferCreateInfo info = { .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = size, .usage = usage };
	VkBuffer b;
	VK(vkCreateBuffer(device, &info, NULL, &b));
	VkMemoryRequirements need;
	vkGetBufferMemoryRequirements(device, b, &need);
	VkDeviceMemory m = memory(need, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
	VK(vkBindBufferMemory(device, b, m, 0));
	VK(vkMapMemory(device, m, 0, VK_WHOLE_SIZE, 0, mapped));
	return b;
}

static VkImage image(VkFormat format, int samples, VkImageUsageFlags usage, VkImageAspectFlags aspect, VkImageView* view) {
	VkImageCreateInfo info = { .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .imageType = VK_IMAGE_TYPE_2D, .format = format, .extent = { SIDE, SIDE, 1 }, .mipLevels = 1,
		.arrayLayers = 1, .samples = (VkSampleCountFlagBits)samples, .usage = usage };
	VkImage i;
	VK(vkCreateImage(device, &info, NULL, &i));
	VkMemoryRequirements need;
	vkGetImageMemoryRequirements(device, i, &need);
	VK(vkBindImageMemory(device, i, memory(need, 0), 0));
	VkImageViewCreateInfo view_info = { .sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO, .image = i, .viewType = VK_IMAGE_VIEW_TYPE_2D, .format = format, .subresourceRange = { aspect, 0, 1, 0, 1 } };
	VK(vkCreateImageView(device, &view_info, NULL, view));
	return i;
}

static VkPipelineShaderStageCreateInfo stage(VkShaderStageFlagBits bit, const uint32_t* code, size_t size) {
	VkShaderModuleCreateInfo info = { .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, .codeSize = size, .pCode = code };
	VkPipelineShaderStageCreateInfo s = { .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = bit, .pName = "main" };
	VK(vkCreateShaderModule(device, &info, NULL, &s.module));
	return s;
}

static VkPipeline pipeline(VkFormat format, VkFormat depth_format, int samples, const struct step* s) {
	VkPipelineShaderStageCreateInfo stages[2] = { stage(VK_SHADER_STAGE_VERTEX_BIT, vert, sizeof vert), stage(VK_SHADER_STAGE_FRAGMENT_BIT, fragments[s->fragment].code, fragments[s->fragment].size) };
	VkPipelineVertexInputStateCreateInfo input = { .sType = VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO };
	VkPipelineInputAssemblyStateCreateInfo assembly = { .sType = VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO, .topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST };
	VkViewport viewport = { 0, 0, SIDE, SIDE, 0, 1 };
	VkRect2D scissor = { { 0, 0 }, { SIDE, SIDE } };
	VkPipelineViewportStateCreateInfo view = { .sType = VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO, .viewportCount = 1, .pViewports = &viewport, .scissorCount = 1, .pScissors = &scissor };
	VkPipelineRasterizationStateCreateInfo raster = { .sType = VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO, .lineWidth = 1 };
	VkPipelineMultisampleStateCreateInfo multi = { .sType = VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO, .rasterizationSamples = (VkSampleCountFlagBits)samples, .pSampleMask = &s->samples };
	const VkStencilOp put[2] = { VK_STENCIL_OP_KEEP, VK_STENCIL_OP_REPLACE };
	const VkCompareOp test[2] = { VK_COMPARE_OP_ALWAYS, VK_COMPARE_OP_EQUAL };
	const int k = s->depth;
	const VkStencilOpState face = { put[k == 3 || k == 5], put[k == 3 || k == 6], put[k == 3 || k == 4], test[k == 2 || k == 5], 255, 255, (uint32_t)s->stencil };
	VkPipelineDepthStencilStateCreateInfo depth = { .sType = VK_STRUCTURE_TYPE_PIPELINE_DEPTH_STENCIL_STATE_CREATE_INFO, .depthTestEnable = s->depth != 0, .depthWriteEnable = s->depth == 3,
		.depthCompareOp = test[k == 2 || k == 4], .stencilTestEnable = s->depth != 0, .front = face, .back = face };
	VkPipelineColorBlendAttachmentState blend = { .blendEnable = s->blend != NONE, .srcColorBlendFactor = s->blend == ADD ? VK_BLEND_FACTOR_ONE : VK_BLEND_FACTOR_SRC_ALPHA,
		.dstColorBlendFactor = s->blend == ADD ? VK_BLEND_FACTOR_ONE : VK_BLEND_FACTOR_ONE_MINUS_SRC_ALPHA, .srcAlphaBlendFactor = VK_BLEND_FACTOR_ONE,
		.dstAlphaBlendFactor = s->blend == ADD ? VK_BLEND_FACTOR_ONE : VK_BLEND_FACTOR_ONE_MINUS_SRC_ALPHA, .colorWriteMask = 15 };
	if (s->fragment == TWO) {                                                            // what is there counts by the shader's second colour
		blend.dstColorBlendFactor = format == VK_FORMAT_R8G8_UNORM ? VK_BLEND_FACTOR_ONE_MINUS_SRC1_ALPHA : VK_BLEND_FACTOR_ONE_MINUS_SRC1_COLOR;
		blend.dstAlphaBlendFactor = VK_BLEND_FACTOR_ONE_MINUS_SRC1_ALPHA;
	}
	VkPipelineColorBlendStateCreateInfo blends = { .sType = VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO, .attachmentCount = 1, .pAttachments = &blend };
	VkPipelineRenderingCreateInfo rendering = { .sType = VK_STRUCTURE_TYPE_PIPELINE_RENDERING_CREATE_INFO, .colorAttachmentCount = 1, .pColorAttachmentFormats = &format,
		.depthAttachmentFormat = depth_format, .stencilAttachmentFormat = depth_format };
	VkGraphicsPipelineCreateInfo info = { .sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO, .pNext = &rendering, .stageCount = 2, .pStages = stages, .pVertexInputState = &input,
		.pInputAssemblyState = &assembly, .pViewportState = &view, .pRasterizationState = &raster, .pMultisampleState = &multi, .pDepthStencilState = &depth, .pColorBlendState = &blends, .layout = layout };
	VkPipeline p;
	VK(vkCreateGraphicsPipelines(device, VK_NULL_HANDLE, 1, &info, NULL, &p));
	return p;
}

static VkCommandBuffer commands_begin(void) {
	VkCommandBufferAllocateInfo info = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = pool, .commandBufferCount = 1 };
	VkCommandBuffer commands;
	VK(vkAllocateCommandBuffers(device, &info, &commands));
	VkCommandBufferBeginInfo begin = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO };
	VK(vkBeginCommandBuffer(commands, &begin));
	return commands;
}

static void commands_run(VkCommandBuffer commands) {
	VK(vkEndCommandBuffer(commands));
	VkSubmitInfo submit = { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &commands };
	VK(vkQueueSubmit(queue, 1, &submit, VK_NULL_HANDLE));
	VK(vkQueueWaitIdle(queue));
}

static void ready(VkCommandBuffer commands, VkImage i, VkImageAspectFlags aspect) {
	VkImageMemoryBarrier b = { .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER, .dstAccessMask = VK_ACCESS_MEMORY_READ_BIT | VK_ACCESS_MEMORY_WRITE_BIT, .oldLayout = VK_IMAGE_LAYOUT_UNDEFINED,
		.newLayout = VK_IMAGE_LAYOUT_GENERAL, .image = i, .subresourceRange = { aspect, 0, 1, 0, 1 } };
	vkCmdPipelineBarrier(commands, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, 0, 0, NULL, 0, NULL, 1, &b);
}

// where a resolve puts the picture, if not where it was
static int shift[2];

// The picture that STEPS leave in an image of FORMAT, drawn into SAMPLES samples and resolved.
static const void* picture(VkFormat format, int samples, const struct step* steps, int count) {
	const VkFormat depth_format = steps[0].depth ? VK_FORMAT_D32_SFLOAT_S8_UINT : VK_FORMAT_UNDEFINED;
	const VkImageAspectFlags both = VK_IMAGE_ASPECT_DEPTH_BIT | VK_IMAGE_ASPECT_STENCIL_BIT;
	VkImageView single_view, multi_view = VK_NULL_HANDLE, depth_view = VK_NULL_HANDLE;
	void* bytes;
	VkBuffer copy = buffer(PIXELS * 8, VK_BUFFER_USAGE_TRANSFER_DST_BIT, &bytes);
	VkCommandBuffer commands = commands_begin();
	VkImage multi = VK_NULL_HANDLE, single = image(format, 1, VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT, VK_IMAGE_ASPECT_COLOR_BIT, &single_view);
	const int moved = shift[0] | shift[1];
	ready(commands, single, VK_IMAGE_ASPECT_COLOR_BIT);
	if (samples > 1) ready(commands, multi = image(format, samples, VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT, VK_IMAGE_ASPECT_COLOR_BIT, &multi_view), VK_IMAGE_ASPECT_COLOR_BIT);
	if (depth_format) ready(commands, image(depth_format, samples, VK_IMAGE_USAGE_DEPTH_STENCIL_ATTACHMENT_BIT, both, &depth_view), both);
	VkRenderingAttachmentInfo colour = { .sType = VK_STRUCTURE_TYPE_RENDERING_ATTACHMENT_INFO, .imageView = samples > 1 ? multi_view : single_view, .imageLayout = VK_IMAGE_LAYOUT_GENERAL,
		.resolveMode = samples > 1 && !moved ? VK_RESOLVE_MODE_AVERAGE_BIT : VK_RESOLVE_MODE_NONE, .resolveImageView = samples > 1 && !moved ? single_view : VK_NULL_HANDLE, .resolveImageLayout = VK_IMAGE_LAYOUT_GENERAL,
		.loadOp = VK_ATTACHMENT_LOAD_OP_CLEAR, .storeOp = VK_ATTACHMENT_STORE_OP_STORE };
	VkRenderingAttachmentInfo depth = { .sType = VK_STRUCTURE_TYPE_RENDERING_ATTACHMENT_INFO, .imageView = depth_view, .imageLayout = VK_IMAGE_LAYOUT_GENERAL, .loadOp = VK_ATTACHMENT_LOAD_OP_CLEAR,
		.storeOp = VK_ATTACHMENT_STORE_OP_STORE, .clearValue = { .depthStencil = { 0.5f, 7 } } };
	VkRenderingInfo rendering = { .sType = VK_STRUCTURE_TYPE_RENDERING_INFO, .renderArea = { { 0, 0 }, { SIDE, SIDE } }, .layerCount = 1, .colorAttachmentCount = 1, .pColorAttachments = &colour,
		.pDepthAttachment = depth_format ? &depth : NULL, .pStencilAttachment = depth_format ? &depth : NULL };
	vkCmdBindDescriptorSets(commands, VK_PIPELINE_BIND_POINT_GRAPHICS, layout, 0, 1, &set, 0, NULL);
	vkCmdBeginRendering(commands, &rendering);
	for (int i = 0; i < count; ++i) {
		vkCmdBindPipeline(commands, VK_PIPELINE_BIND_POINT_GRAPHICS, pipeline(format, depth_format, samples, &steps[i]));
		vkCmdPushConstants(commands, layout, VK_SHADER_STAGE_ALL, 0, sizeof steps[i].push, &steps[i].push);
		vkCmdDraw(commands, (uint32_t)steps[i].count, 1, (uint32_t)steps[i].first, 0);
	}
	vkCmdEndRendering(commands);
	VkMemoryBarrier drawn = { .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER, .srcAccessMask = VK_ACCESS_MEMORY_WRITE_BIT, .dstAccessMask = VK_ACCESS_MEMORY_READ_BIT };
	vkCmdPipelineBarrier(commands, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, 0, 1, &drawn, 0, NULL, 0, NULL);
	if (moved) {
		const VkImageSubresourceLayers all = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 };
		VkImageResolve part = { .srcSubresource = all, .dstSubresource = all, .dstOffset = { shift[0], shift[1], 0 }, .extent = { (uint32_t)(SIDE - shift[0]), (uint32_t)(SIDE - shift[1]), 1 } };
		vkCmdResolveImage(commands, multi, VK_IMAGE_LAYOUT_GENERAL, single, VK_IMAGE_LAYOUT_GENERAL, 1, &part);
		vkCmdPipelineBarrier(commands, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, 0, 1, &drawn, 0, NULL, 0, NULL);
	}
	VkBufferImageCopy region = { .imageSubresource = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 }, .imageExtent = { SIDE, SIDE, 1 } };
	vkCmdCopyImageToBuffer(commands, single, VK_IMAGE_LAYOUT_GENERAL, copy, 1, &region);
	commands_run(commands);
	return bytes;
}

static int32_t bits(float x) { int32_t i; memcpy(&i, &x, 4); return i; }
static float number(uint32_t i) { float x; memcpy(&x, &i, 4); return x; }
static int is_nan(uint32_t half) { return (half & 0x7fff) > 0x7c00; }

// X as a half-float: the nearest one, of two the even one, or the next one towards zero
static uint32_t half(double x, int nearest) {
	const uint32_t sign = signbit(x) ? 0x8000 : 0;
	int e;
	x = fabs(x);
	if (isnan(x)) return sign | 0x7e00;
	if (isinf(x)) return sign | 0x7c00;
	if (x == 0) return sign;
	frexp(x, &e);
	e = e - 1 < -14 ? -14 : e - 1;
	const double steps = ldexp(x, 10 - e);
	const double all = (nearest ? nearbyint(steps) : floor(steps)) + (e + 14) * 1024.0;
	return sign | (uint32_t)(all >= 0x7c00 ? (nearest ? 0x7c00 : 0x7bff) : all);
}

static int fits(double x, int low, int high) { return isnan(x) || x <= low ? low : x >= high ? high : (int)nearbyint(x); }

enum { UNORM8, SNORM8, UINT8, SINT8, HALF };
// what channel C of pixel I has to be, for the number it was given
static int stored(int kind, int i, int c) {
	const float x = numbers[4 * i + c];
	const float byte = x * 255.0f, signed_byte = fminf(fmaxf(x, -1.0f), 1.0f) * 127.0f;
	switch (kind) {
	case UNORM8: return fits(byte, 0, 255);
	case SNORM8: return fits(signed_byte, -127, 127);
	case UINT8: return (uint32_t)bits(x) > 255 ? 255 : bits(x);
	case SINT8: return bits(x) > 127 ? 127 : bits(x) < -128 ? -128 : bits(x);
	default: return (int)half(x, 0);
	}
}

static int cases_wrong;
static void say(const char* name, int wrong, const char* first) {
	if (wrong) printf("%s: wrong, %d numbers, first %s\n", name, wrong, first); else printf("%s: right\n", name);
	cases_wrong += !!wrong;
}

static void packed(const char* name, VkFormat format, int fragment, int kind, int channels, int bgra) {
	const struct step s = { .fragment = fragment, .count = 3, .samples = ~0u };
	const void* got = picture(format, 1, &s, 1);
	int wrong = 0;
	char first[160] = "";
	for (int i = 0; i < PIXELS; ++i) for (int c = 0; c < channels; ++c) {
		const int at = i * channels + (bgra && c < 3 ? 2 - c : c), want = stored(kind, i, c);
		const int is = kind == HALF ? ((const uint16_t*)got)[at] : kind == SNORM8 || kind == SINT8 ? ((const int8_t*)got)[at] : ((const uint8_t*)got)[at];
		// a NaN is another NaN in a half-float, and no number in a signed byte
		if (is == want || (kind == HALF && is_nan((uint32_t)want) && is_nan((uint32_t)is)) || (kind == SNORM8 && isnan(numbers[4 * i + c]))) continue;
		if (!wrong++) snprintf(first, sizeof first, "pixel %d channel %d: %d for %d (%a)", i, c, is, want, (double)numbers[4 * i + c]);
	}
	say(name, wrong, first);
}

// blended into the samples 0 and 2, then into 1 and 3: the same picture as in one sample
static void blended(const char* name, VkFormat format, size_t size, int fragment) {
	struct step steps[4] = { { .fragment = fragment, .count = 3, .blend = OVER, .samples = 5, .push = { .source = 1 } } };
	steps[1] = steps[2] = steps[3] = steps[0];
	steps[1].samples = 10;
	steps[2].push = steps[3].push = (struct push){ .colour = { 0.2f, 0.9f, 0.4f, 0.3f }, .source = 2 };
	steps[3].samples = 10;
	const uint8_t* four = picture(format, 4, steps, 4);
	steps[0].samples = steps[2].samples = ~0u;
	steps[1] = steps[2];
	const uint8_t* one = picture(format, 1, steps, 2);
	int wrong = 0, plain = 1;
	char first[160] = "";
	for (size_t i = 0; i < PIXELS * size; ++i) {
		plain &= one[i] == one[i % size];
		if (four[i] != one[i] && !wrong++) snprintf(first, sizeof first, "byte %zu: %d in four samples, %d in one", i, four[i], one[i]);
	}
	if (plain && !wrong++) snprintf(first, sizeof first, "a picture of one colour");
	say(name, wrong, first);
}

enum { PLAIN, SRGB, HALFS };
static double curve(double v) { return 255 * (v <= 0.0031308 ? 12.92 * v : 1.055 * pow(v, 1 / 2.4) - 0.055); }

// each pixel is the mean of its samples; where they are equal it is that colour to the bit
static void resolved(const char* name, VkFormat format, int bgra, int kind) {
	const float full = kind == HALFS ? 256 : 255;
	const struct step s = { .fragment = MIXED, .count = 3, .samples = ~0u, .push = { .colour = { full, full, full, full } } };
	const void* got = picture(format, 4, &s, 1);
	int wrong = 0;
	char first[160] = "";
	for (int i = 0; i < PIXELS; ++i) for (int c = 0; c < 4; ++c) {
		if (i % SIDE >= SIDE - shift[0] || i / SIDE >= SIDE - shift[1]) continue;
		const int x = i % SIDE, y = i / SIDE, mixed = (x * 3 + y * 5) % 7 < 3 && ((x >> 2) + (y >> 2)) % 3 != 0 && (!(y & 4) || (x & 2)), curved = kind == SRGB && c < 3;
		const int at = 4 * (i + shift[1] * SIDE + shift[0]) + (bgra && c < 3 ? 2 - c : c), is = kind == HALFS ? ((const uint16_t*)got)[at] : ((const uint8_t*)got)[at];
		double sum = 0;
		for (int k = 0; k < 4; ++k) {
			const int here = !mixed ? 0 : x & 4 ? k / 3 : k;
			sum += c == 0 ? (i + 61 * here) & 255 : c == 1 ? (i * 3 + 90 * here) & 255 : c == 2 ? 255 - ((i + 17 * here) & 255) : (i >> 6) & 255;
		}
		const double mean = sum / 4;
		// a mean between two bytes may go to either
		const int right = kind == HALFS ? is == (int)half(mean / 256, 1) : curved ? fabs(is - curve(mean / 255)) <= 1.5 : fabs(is - mean) <= (mixed ? 0.5 : 0);
		if (!right && !wrong++) snprintf(first, sizeof first, "pixel %d channel %d: %d for %g", i, c, is, curved ? curve(mean / 255) : mean);
	}
	say(name, wrong, first);
}

// STEPS add up to WANT in every pixel
static void summed(const char* name, int samples, const struct step* steps, int count, int want) {
	const uint8_t* got = picture(VK_FORMAT_R8G8B8A8_UNORM, samples, steps, count);
	int wrong = 0;
	char first[160] = "";
	for (int i = 0; i < 4 * PIXELS; ++i)
		if (got[i] != want && !wrong++) snprintf(first, sizeof first, "pixel %d channel %d: %d for %d", i / 4, i % 4, got[i], want);
	say(name, wrong, first);
}

static struct step add(int value, int first, int count) {
	const float v = (float)value / 255;
	return (struct step){ .fragment = FLOAT, .first = first, .count = count, .blend = ADD, .samples = ~0u, .push = { .colour = { v, v, v, v }, .source = 2 } };
}

static struct step deep(struct step s, int depth, float z, int stencil) { s.depth = depth; s.push.z = z; s.stencil = stencil; return s; }

static void half_floats(void) {
	VkComputePipelineCreateInfo info = { .sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO, .stage = stage(VK_SHADER_STAGE_COMPUTE_BIT, comp, sizeof comp), .layout = layout };
	VkPipeline p;
	VK(vkCreateComputePipelines(device, VK_NULL_HANDLE, 1, &info, NULL, &p));
	VkCommandBuffer commands = commands_begin();
	vkCmdBindDescriptorSets(commands, VK_PIPELINE_BIND_POINT_COMPUTE, layout, 0, 1, &set, 0, NULL);
	vkCmdBindPipeline(commands, VK_PIPELINE_BIND_POINT_COMPUTE, p);
	vkCmdDispatch(commands, HALVES / 64, 1, 1);
	commands_run(commands);
	int wrong[2] = { 0 };
	char first[2][160] = { "", "" };
	for (uint32_t i = 0; i < HALVES; ++i) {
		const uint32_t e = (i >> 10) & 31, m = i & 1023;
		const double x = (i & 0x8000 ? -1 : 1) * (e == 31 ? (m ? NAN : INFINITY) : e ? ldexp(1024 + m, (int)e - 25) : ldexp(m, -24));
		const uint32_t want[2] = { half((float)exp2(x), 1), half(numbers[i], 1) }, is[2] = { halves[i] & 0xffff, halves[i] >> 16 };
		for (int k = 0; k < 2; ++k)
			if (is[k] != want[k] && !(is_nan(is[k]) && is_nan(want[k])) && !wrong[k]++) snprintf(first[k], sizeof first[k], "%a: %04x for %04x", k ? (double)numbers[i] : x, is[k], want[k]);
	}
	say("exp2 of a half", wrong[0], first[0]);
	say("nearest half", wrong[1], first[1]);
}

int main(int argc, char** argv) {
	if (argc != 2) { fprintf(stderr, "usage: %s DRIVER.so\n", argv[0]); return 2; }
	VkApplicationInfo app = { .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .apiVersion = VK_API_VERSION_1_3 };
	VkInstanceCreateInfo instance_info = { .sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app };
	void* driver = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
	if (!driver) { fprintf(stderr, "%s\n", dlerror()); return 2; }
	VkResult (*negotiate)(uint32_t*) = (VkResult (*)(uint32_t*))dlsym(driver, "vk_icdNegotiateLoaderICDInterfaceVersion");
	PFN_vkGetInstanceProcAddr find = (PFN_vkGetInstanceProcAddr)dlsym(driver, "vk_icdGetInstanceProcAddr");
	uint32_t interface = 5, count = 1;
	if (!negotiate || !find || negotiate(&interface) != VK_SUCCESS) { fprintf(stderr, "%s: not a Vulkan driver\n", argv[1]); return 2; }
	PFN_vkCreateInstance vkCreateInstance = (PFN_vkCreateInstance)find(NULL, "vkCreateInstance");
	VkInstance instance;
	VK(vkCreateInstance(&instance_info, NULL, &instance));
#define X(name) if (!(name = (PFN_##name)find(instance, #name))) { fprintf(stderr, "the driver has no " #name "\n"); return 2; }
	CALLS
#undef X
	vkEnumeratePhysicalDevices(instance, &count, &physical);
	if (!count) { fprintf(stderr, "the driver has no device\n"); return 2; }

	float priority = 1;
	VkDeviceQueueCreateInfo queue_info = { .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueCount = 1, .pQueuePriorities = &priority };
	VkPhysicalDeviceVulkan13Features v13 = { .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_3_FEATURES, .dynamicRendering = VK_TRUE };
	VkPhysicalDeviceVulkan12Features v12 = { .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_FEATURES, .pNext = &v13, .shaderFloat16 = VK_TRUE };
	VkPhysicalDeviceFeatures features = { .sampleRateShading = VK_TRUE, .dualSrcBlend = VK_TRUE };
	VkDeviceCreateInfo device_info = { .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .pNext = &v12, .queueCreateInfoCount = 1, .pQueueCreateInfos = &queue_info, .pEnabledFeatures = &features };
	VK(vkCreateDevice(physical, &device_info, NULL, &device));
	vkGetDeviceQueue(device, 0, 0, &queue);
	VkCommandPoolCreateInfo pool_info = { .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO };
	VK(vkCreateCommandPool(device, &pool_info, NULL, &pool));

	VkDescriptorSetLayoutBinding bindings[2] = { { 0, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1, VK_SHADER_STAGE_ALL, NULL }, { 1, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1, VK_SHADER_STAGE_ALL, NULL } };
	VkDescriptorSetLayoutCreateInfo set_info = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, .bindingCount = 2, .pBindings = bindings };
	VkDescriptorSetLayout set_layout;
	VK(vkCreateDescriptorSetLayout(device, &set_info, NULL, &set_layout));
	VkPushConstantRange range = { VK_SHADER_STAGE_ALL, 0, sizeof(struct push) };
	VkPipelineLayoutCreateInfo layout_info = { .sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1, .pSetLayouts = &set_layout, .pushConstantRangeCount = 1, .pPushConstantRanges = &range };
	VK(vkCreatePipelineLayout(device, &layout_info, NULL, &layout));
	VkDescriptorPoolSize sizes = { VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 2 };
	VkDescriptorPoolCreateInfo sets_info = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, .maxSets = 1, .poolSizeCount = 1, .pPoolSizes = &sizes };
	VkDescriptorPool sets;
	VK(vkCreateDescriptorPool(device, &sets_info, NULL, &sets));
	VkDescriptorSetAllocateInfo one = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, .descriptorPool = sets, .descriptorSetCount = 1, .pSetLayouts = &set_layout };
	VK(vkAllocateDescriptorSets(device, &one, &set));
	VkDescriptorBufferInfo from = { buffer(NUMBERS * 4, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, (void**)&numbers), 0, VK_WHOLE_SIZE }, to = { buffer(HALVES * 4, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, (void**)&halves), 0, VK_WHOLE_SIZE };
	VkWriteDescriptorSet writes[2] = {
		{ .sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = set, .dstBinding = 0, .descriptorCount = 1, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .pBufferInfo = &from },
		{ .sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = set, .dstBinding = 1, .descriptorCount = 1, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .pBufferInfo = &to } };
	vkUpdateDescriptorSets(device, 2, writes, 0, NULL);

	// the numbers: five beside each rounding point of a byte, of a signed byte and of a half-float, some that are special, small ones, any bits
	static const uint32_t special[] = { 0, 0x80000000, 1, 0x80000001, 0x7f800000, 0xff800000, 0x7fc00000, 0xffc00000, 0x7f800001, 0x3f800000, 0xbf800000, 0x3f800001, 0xbf800001, 0x7f7fffff, 0xff7fffff,
		0x477fe000, 0x477fefff, 0x477ff000, 0x47800000, 0xc77ff000, 0x33000000, 0x33000001, 0x33800000, 0x38800000, 0x387fffff, 127, 128, 255, 256, 0xffffff80, 0xffffff7f };
	uint32_t n = 0, seed = 1;
	for (uint32_t i = 0; i < sizeof special / sizeof *special; ++i) numbers[n++] = number(special[i]);
	for (int i = 0; i < 256; ++i) for (int step = -2; step <= 2; ++step) {
		numbers[n++] = number((uint32_t)(bits(((float)i + 0.5f) / 255) + step));
		numbers[n++] = number((uint32_t)(bits(((float)i - 127.5f) / 127) + step));
	}
	for (uint32_t i = 0; i < 0x8000; i += 7) numbers[n++] = number(0x33000000 + i * 0x1000 + i % 3 - 1 + (i & 1) * 0x80000000);
	while (n < NUMBERS) {
		seed = seed * 1664525 + 1013904223;
		const uint32_t any = seed ^ seed >> 15;
		numbers[n] = n % 4 == 0 ? number(any) : n % 4 == 1 ? number(any & 0x800001ff) : (float)(any & 0xffffff) / 0x1000000 * (n % 4 == 2 ? 1.0f : -1.1f);
		++n;
	}

	packed("RGBA unorm", VK_FORMAT_R8G8B8A8_UNORM, FLOAT, UNORM8, 4, 0);
	packed("BGRA unorm", VK_FORMAT_B8G8R8A8_UNORM, FLOAT, UNORM8, 4, 1);
	packed("RG unorm", VK_FORMAT_R8G8_UNORM, FLOAT, UNORM8, 2, 0);
	packed("R unorm", VK_FORMAT_R8_UNORM, FLOAT, UNORM8, 1, 0);
	packed("RGBA snorm", VK_FORMAT_R8G8B8A8_SNORM, FLOAT, SNORM8, 4, 0);
	packed("RGBA uint", VK_FORMAT_R8G8B8A8_UINT, UINT, UINT8, 4, 0);
	packed("RGBA sint", VK_FORMAT_R8G8B8A8_SINT, INT, SINT8, 4, 0);
	packed("RGBA half", VK_FORMAT_R16G16B16A16_SFLOAT, FLOAT, HALF, 4, 0);
	blended("RGBA unorm blended", VK_FORMAT_R8G8B8A8_UNORM, 4, FLOAT);
	blended("BGRA unorm blended", VK_FORMAT_B8G8R8A8_UNORM, 4, FLOAT);
	blended("RGBA sRGB blended", VK_FORMAT_R8G8B8A8_SRGB, 4, FLOAT);
	blended("BGRA sRGB blended", VK_FORMAT_B8G8R8A8_SRGB, 4, FLOAT);
	blended("RG unorm blended", VK_FORMAT_R8G8_UNORM, 2, FLOAT);
	blended("RGBA half blended", VK_FORMAT_R16G16B16A16_SFLOAT, 8, FLOAT);
	blended("RGBA unorm blended with two colours", VK_FORMAT_R8G8B8A8_UNORM, 4, TWO);
	blended("RG unorm blended with two colours", VK_FORMAT_R8G8_UNORM, 2, TWO);
	resolved("RGBA unorm resolved", VK_FORMAT_R8G8B8A8_UNORM, 0, PLAIN);
	resolved("BGRA unorm resolved", VK_FORMAT_B8G8R8A8_UNORM, 1, PLAIN);
	resolved("RGBA sRGB resolved", VK_FORMAT_R8G8B8A8_SRGB, 0, SRGB);
	resolved("BGRA sRGB resolved", VK_FORMAT_B8G8R8A8_SRGB, 1, SRGB);
	resolved("RGBA half resolved", VK_FORMAT_R16G16B16A16_SFLOAT, 0, HALFS);
	shift[0] = 64;
	resolved("RGBA unorm resolved to the right", VK_FORMAT_R8G8B8A8_UNORM, 0, PLAIN);
	shift[0] = 0; shift[1] = 64;
	resolved("RGBA unorm resolved below", VK_FORMAT_R8G8B8A8_UNORM, 0, PLAIN);
	shift[1] = 0;
	const struct step once[2] = { add(1, 3, 1536), add(2, 1539, 288) };
	summed("every pixel once", 1, once, 2, 3);
	summed("every sample once", 4, once, 2, 3);
	// what passes adds a power of two, what must fail 3; before it depth is 0.5 and the stencil 7
	const struct step depth[] = { deep(add(1, 0, 3), 1, 0.25f, 9), deep(add(2, 0, 3), 2, 0.5f, 7), deep(add(3, 0, 3), 2, 0.25f, 7),
		deep(add(3, 0, 3), 4, 0.25f, 5), deep(add(4, 0, 3), 2, 0.5f, 5), deep(add(3, 0, 3), 2, 0.5f, 7),          // z fails, and 5 is written
		deep(add(8, 0, 3), 3, 0.75f, 9), deep(add(16, 0, 3), 2, 0.75f, 9),                                      // both are written
		deep(add(3, 0, 3), 5, 0.75f, 3), deep(add(32, 0, 3), 2, 0.75f, 3),                                      // the stencil fails, and 3 is written
		deep(add(64, 0, 3), 6, 0.75f, 4), deep(add(100, 0, 3), 2, 0.75f, 4) };                                  // both pass, and 4 is written
	summed("depth and stencil", 1, depth, sizeof depth / sizeof *depth, 227);
	summed("depth and stencil of samples", 4, depth, sizeof depth / sizeof *depth, 227);
	half_floats();
	return cases_wrong ? 1 : 0;
}
