// Draws a full-screen triangle into a 2x2 image with the scissor on pixel column 0, with loop.frag. Column 1 is not covered, so
// its lanes are helpers. One case per run: "steps" (the helper has three more steps than the covered pixel), "discarded" (no
// covered pixel is left when the loop starts), "endless" (the helper's loop never ends by itself), "many" (3000 other loops end
// before this one, and no helper needs a step more in them) and "plain" (the shader takes no derivative).
//   loop_pointer_helper_test DRIVER.so CASE     exit 0: right, 1: a wrong value, 2: could not run
// A driver that lets a helper's lane leave the loop early and then loads through its pointer dies in vkQueueWaitIdle.
// The driver is opened as it is, with no Vulkan loader. build_ours.py lavapipe builds this and runs it on what it built.
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define VK_NO_PROTOTYPES
#include <vulkan/vulkan.h>

static const uint32_t vert[] =
#include "full.vert.h"
;
static const uint32_t frag[] =
#include "loop.frag.h"
;
static const uint32_t frag_plain[] =
#include "loop.frag.NO_DERIVATIVE.h"
;

// every call but vkCreateInstance, looked up with the instance
#define CALLS \
	X(vkAllocateCommandBuffers) \
	X(vkAllocateMemory) \
	X(vkBeginCommandBuffer) \
	X(vkBindBufferMemory) \
	X(vkBindImageMemory) \
	X(vkCmdBeginRendering) \
	X(vkCmdBindPipeline) \
	X(vkCmdCopyImageToBuffer) \
	X(vkCmdDraw) \
	X(vkCmdEndRendering) \
	X(vkCmdPipelineBarrier) \
	X(vkCmdPushConstants) \
	X(vkCreateBuffer) \
	X(vkCreateCommandPool) \
	X(vkCreateDevice) \
	X(vkCreateGraphicsPipelines) \
	X(vkCreateImage) \
	X(vkCreateImageView) \
	X(vkCreatePipelineLayout) \
	X(vkCreateShaderModule) \
	X(vkEndCommandBuffer) \
	X(vkEnumeratePhysicalDevices) \
	X(vkGetBufferDeviceAddress) \
	X(vkGetBufferMemoryRequirements) \
	X(vkGetDeviceQueue) \
	X(vkGetImageMemoryRequirements) \
	X(vkGetPhysicalDeviceMemoryProperties) \
	X(vkGetPhysicalDeviceProperties) \
	X(vkMapMemory) \
	X(vkQueueSubmit) \
	X(vkQueueWaitIdle)
#define X(name) static PFN_##name name;
CALLS
#undef X

#define VK(call) do { VkResult r_ = (call); if (r_ != VK_SUCCESS) { fprintf(stderr, "%s: %d\n", #call, r_); exit(2); } } while (0)

static VkPhysicalDevice physical;
static VkDevice device;

static uint32_t memory_type(uint32_t bits, VkMemoryPropertyFlags want) {
	VkPhysicalDeviceMemoryProperties p;
	vkGetPhysicalDeviceMemoryProperties(physical, &p);
	for (uint32_t i = 0; i < p.memoryTypeCount; ++i)
		if ((bits & (1u << i)) && (p.memoryTypes[i].propertyFlags & want) == want) return i;
	fprintf(stderr, "no memory type\n");
	exit(2);
}

static VkBuffer buffer(VkDeviceSize size, VkBufferUsageFlags usage, void** mapped) {
	VkBufferCreateInfo info = { .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = size, .usage = usage };
	VkBuffer b;
	VK(vkCreateBuffer(device, &info, NULL, &b));
	VkMemoryRequirements need;
	vkGetBufferMemoryRequirements(device, b, &need);
	VkMemoryAllocateFlagsInfo flags = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_FLAGS_INFO, .flags = VK_MEMORY_ALLOCATE_DEVICE_ADDRESS_BIT };
	VkMemoryAllocateInfo allocate = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .pNext = &flags, .allocationSize = need.size,
		.memoryTypeIndex = memory_type(need.memoryTypeBits, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT) };
	VkDeviceMemory memory;
	VK(vkAllocateMemory(device, &allocate, NULL, &memory));
	VK(vkBindBufferMemory(device, b, memory, 0));
	VK(vkMapMemory(device, memory, 0, VK_WHOLE_SIZE, 0, mapped));
	return b;
}

static VkShaderModule module(const uint32_t* code, size_t size) {
	VkShaderModuleCreateInfo info = { .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, .codeSize = size, .pCode = code };
	VkShaderModule m;
	VK(vkCreateShaderModule(device, &info, NULL, &m));
	return m;
}

int main(int argc, char** argv) {
	if (argc != 3) { fprintf(stderr, "usage: %s DRIVER.so steps|discarded|endless|many|plain\n", argv[0]); return 2; }
	const char* name = argv[2];
	const int discarded = !strcmp(name, "discarded"), endless = !strcmp(name, "endless");
	const int many = !strcmp(name, "many"), plain = !strcmp(name, "plain");
	if (!discarded && !endless && !many && !plain && strcmp(name, "steps")) { fprintf(stderr, "no case %s\n", name); return 2; }
	VkApplicationInfo app = { .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .apiVersion = VK_API_VERSION_1_3 };
	VkInstanceCreateInfo instance_info = { .sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app };
	void* driver = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
	if (!driver) { fprintf(stderr, "%s\n", dlerror()); return 2; }
	VkResult (*negotiate)(uint32_t*) = (VkResult (*)(uint32_t*))dlsym(driver, "vk_icdNegotiateLoaderICDInterfaceVersion");
	PFN_vkGetInstanceProcAddr find = (PFN_vkGetInstanceProcAddr)dlsym(driver, "vk_icdGetInstanceProcAddr");
	uint32_t interface = 5;
	if (!negotiate || !find || negotiate(&interface) != VK_SUCCESS) { fprintf(stderr, "%s: not a Vulkan driver\n", argv[1]); return 2; }
	PFN_vkCreateInstance vkCreateInstance = (PFN_vkCreateInstance)find(NULL, "vkCreateInstance");
	VkInstance instance;
	VK(vkCreateInstance(&instance_info, NULL, &instance));
#define X(name) if (!(name = (PFN_##name)find(instance, #name))) { fprintf(stderr, "the driver has no " #name "\n"); return 2; }
	CALLS
#undef X
	uint32_t count = 1;
	vkEnumeratePhysicalDevices(instance, &count, &physical);
	if (!count) { fprintf(stderr, "the driver has no device\n"); return 2; }
	VkPhysicalDeviceProperties properties;
	vkGetPhysicalDeviceProperties(physical, &properties);
	printf("%s: %s: ", properties.deviceName, name);
	fflush(stdout);

	float priority = 1.0f;
	VkDeviceQueueCreateInfo queue_info = { .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueCount = 1, .pQueuePriorities = &priority };
	VkPhysicalDeviceVulkan13Features v13 = { .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_3_FEATURES, .dynamicRendering = VK_TRUE, .shaderDemoteToHelperInvocation = VK_TRUE };
	VkPhysicalDeviceVulkan12Features v12 = { .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_FEATURES, .pNext = &v13, .bufferDeviceAddress = VK_TRUE };
	VkDeviceCreateInfo device_info = { .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .pNext = &v12, .queueCreateInfoCount = 1, .pQueueCreateInfos = &queue_info };
	VK(vkCreateDevice(physical, &device_info, NULL, &device));
	VkQueue queue;
	vkGetDeviceQueue(device, 0, 0, &queue);

	float* stops;
	VkBuffer table = buffer(4 * 16, VK_BUFFER_USAGE_SHADER_DEVICE_ADDRESS_BIT, (void**)&stops);
	memset(stops, 0, 4 * 16);
	for (int i = 0; i < 4; ++i) { stops[4 * i] = 10.0f + (float)i; stops[4 * i + 1] = 7.0f * (float)i; }
	VkBufferDeviceAddressInfo address_info = { .sType = VK_STRUCTURE_TYPE_BUFFER_DEVICE_ADDRESS_INFO, .buffer = table };
	struct { VkDeviceAddress first; int step_down, kill, inner, pad; } push = { vkGetBufferDeviceAddress(device, &address_info), !endless, discarded, many ? 3000 : 0, 0 };
	float* pixels;
	VkBuffer readback = buffer(4 * 16, VK_BUFFER_USAGE_TRANSFER_DST_BIT, (void**)&pixels);

	const VkFormat format = VK_FORMAT_R32G32B32A32_SFLOAT;
	VkImageCreateInfo image_info = { .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .imageType = VK_IMAGE_TYPE_2D, .format = format, .extent = { 2, 2, 1 },
		.mipLevels = 1, .arrayLayers = 1, .samples = VK_SAMPLE_COUNT_1_BIT, .usage = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT };
	VkImage image;
	VK(vkCreateImage(device, &image_info, NULL, &image));
	VkMemoryRequirements need;
	vkGetImageMemoryRequirements(device, image, &need);
	VkMemoryAllocateInfo allocate = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = need.size, .memoryTypeIndex = memory_type(need.memoryTypeBits, 0) };
	VkDeviceMemory memory;
	VK(vkAllocateMemory(device, &allocate, NULL, &memory));
	VK(vkBindImageMemory(device, image, memory, 0));
	VkImageViewCreateInfo view_info = { .sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO, .image = image, .viewType = VK_IMAGE_VIEW_TYPE_2D, .format = format,
		.subresourceRange = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 } };
	VkImageView view;
	VK(vkCreateImageView(device, &view_info, NULL, &view));

	VkPushConstantRange range = { VK_SHADER_STAGE_FRAGMENT_BIT, 0, sizeof push };
	VkPipelineLayoutCreateInfo layout_info = { .sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .pushConstantRangeCount = 1, .pPushConstantRanges = &range };
	VkPipelineLayout layout;
	VK(vkCreatePipelineLayout(device, &layout_info, NULL, &layout));
	VkPipelineShaderStageCreateInfo stages[] = {
		{ .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_VERTEX_BIT, .module = module(vert, sizeof vert), .pName = "main" },
		{ .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_FRAGMENT_BIT, .module = plain ? module(frag_plain, sizeof frag_plain) : module(frag, sizeof frag), .pName = "main" },
	};
	VkPipelineVertexInputStateCreateInfo vertex_input = { .sType = VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO };
	VkPipelineInputAssemblyStateCreateInfo assembly = { .sType = VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO, .topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST };
	VkViewport viewport = { 0, 0, 2, 2, 0, 1 };
	VkRect2D scissor = { { 0, 0 }, { 1, 2 } };
	VkPipelineViewportStateCreateInfo viewports = { .sType = VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO, .viewportCount = 1, .pViewports = &viewport, .scissorCount = 1, .pScissors = &scissor };
	VkPipelineRasterizationStateCreateInfo raster = { .sType = VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO, .lineWidth = 1 };
	VkPipelineMultisampleStateCreateInfo samples = { .sType = VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO, .rasterizationSamples = VK_SAMPLE_COUNT_1_BIT };
	VkPipelineColorBlendAttachmentState attachment = { .colorWriteMask = 0xf };
	VkPipelineColorBlendStateCreateInfo blend = { .sType = VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO, .attachmentCount = 1, .pAttachments = &attachment };
	VkPipelineRenderingCreateInfo rendering = { .sType = VK_STRUCTURE_TYPE_PIPELINE_RENDERING_CREATE_INFO, .colorAttachmentCount = 1, .pColorAttachmentFormats = &format };
	VkGraphicsPipelineCreateInfo pipeline_info = { .sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO, .pNext = &rendering, .stageCount = 2, .pStages = stages,
		.pVertexInputState = &vertex_input, .pInputAssemblyState = &assembly, .pViewportState = &viewports, .pRasterizationState = &raster,
		.pMultisampleState = &samples, .pColorBlendState = &blend, .layout = layout };
	VkPipeline pipeline;
	VK(vkCreateGraphicsPipelines(device, VK_NULL_HANDLE, 1, &pipeline_info, NULL, &pipeline));

	VkCommandPoolCreateInfo pool_info = { .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO };
	VkCommandPool pool;
	VK(vkCreateCommandPool(device, &pool_info, NULL, &pool));
	VkCommandBufferAllocateInfo command_info = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = pool, .commandBufferCount = 1 };
	VkCommandBuffer commands;
	VK(vkAllocateCommandBuffers(device, &command_info, &commands));
	VkCommandBufferBeginInfo begin = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO };
	VK(vkBeginCommandBuffer(commands, &begin));
	VkImageMemoryBarrier to_general = { .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER, .dstAccessMask = VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT, .newLayout = VK_IMAGE_LAYOUT_GENERAL,
		.image = image, .subresourceRange = view_info.subresourceRange };
	vkCmdPipelineBarrier(commands, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT, 0, 0, NULL, 0, NULL, 1, &to_general);
	VkRenderingAttachmentInfo color = { .sType = VK_STRUCTURE_TYPE_RENDERING_ATTACHMENT_INFO, .imageView = view, .imageLayout = VK_IMAGE_LAYOUT_GENERAL,
		.loadOp = VK_ATTACHMENT_LOAD_OP_CLEAR, .storeOp = VK_ATTACHMENT_STORE_OP_STORE };
	VkRenderingInfo render = { .sType = VK_STRUCTURE_TYPE_RENDERING_INFO, .renderArea = { { 0, 0 }, { 2, 2 } }, .layerCount = 1, .colorAttachmentCount = 1, .pColorAttachments = &color };
	vkCmdBeginRendering(commands, &render);
	vkCmdBindPipeline(commands, VK_PIPELINE_BIND_POINT_GRAPHICS, pipeline);
	vkCmdPushConstants(commands, layout, VK_SHADER_STAGE_FRAGMENT_BIT, 0, sizeof push, &push);
	vkCmdDraw(commands, 3, 1, 0, 0);
	vkCmdEndRendering(commands);
	VkImageMemoryBarrier to_copy = to_general;
	to_copy.srcAccessMask = VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT;
	to_copy.dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT;
	to_copy.oldLayout = VK_IMAGE_LAYOUT_GENERAL;
	vkCmdPipelineBarrier(commands, VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT, 0, 0, NULL, 0, NULL, 1, &to_copy);
	VkBufferImageCopy copy = { .imageSubresource = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 }, .imageExtent = { 2, 2, 1 } };
	vkCmdCopyImageToBuffer(commands, image, VK_IMAGE_LAYOUT_GENERAL, readback, 1, &copy);
	VK(vkEndCommandBuffer(commands));
	VkSubmitInfo submit = { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &commands };
	VK(vkQueueSubmit(queue, 1, &submit, VK_NULL_HANDLE));
	VK(vkQueueWaitIdle(queue));

	// The covered pixel's own value; the derivative of what the loop gives (the helper reads the fourth element); of a load beside
	// it; of the position. An endless helper is left out after a while, so there only the pixel itself and the last one count.
	const float steps[4] = { 10.0f, plain ? 0.0f : 3.0f, plain ? 0.0f : 7.0f, 0.5f };
	int ok = 1;
	for (int row = 0; row < 2; ++row) {
		const float* covered = pixels + 8 * row;
		for (int i = 0; i < 4; ++i) {
			ok &= covered[i] == (discarded ? 0.0f : steps[i]) || (endless && (i == 1 || i == 2));
			ok &= covered[4 + i] == 0.0f; // the helper's own pixel is not written
		}
	}
	printf("%s %g %g %g %g (expected %s)\n", ok ? "PASS" : "FAIL", pixels[0], pixels[1], pixels[2], pixels[3], discarded ? "0 0 0 0" : plain ? "10 0 0 0.5" : endless ? "10 any any 0.5" : "10 3 7 0.5");
	return !ok;
}
