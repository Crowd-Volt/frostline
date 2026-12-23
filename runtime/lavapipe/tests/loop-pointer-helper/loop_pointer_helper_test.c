// Draws a full-screen triangle into a 2x2 image with the scissor on pixel column 0: column 1 is not covered, so its lanes are
// helpers. Each case loads through an address that no pixel asked for, and a driver that does it dies in vkQueueWaitIdle.
//   steps      a loop ends while the helper has steps left, and its pointer is never written
//   far        the same, and then 10000 elements are added to the pointer
//   before     the same, and then one element is taken from it
//   low        the same with a table below 4 GB: the covered pixel has to get its value, its helper gets none, not beside the loop either
//   discarded  the same, and no covered pixel is left when the loop starts
//   endless    the same, and the helper's loop never ends by itself
//   alone      the same with a pointer that all pixels share, in a branch that only the helper takes
//   gone       the same outside of any branch, and no covered pixel is left when the loop starts
//   again      the same in a loop of its own: the load of the second round comes before the loop that ends too early
//   list       a walk to the end of a list: a pointer that all pixels share is null when the last one leaves the loop
//   vertex     the same walk in a vertex shader
//   optional   a shared pointer that is null, behind a test for it, with no loop at all
// The last three run without the patch too. The load they make with nobody left in the loop may not be left out: what it gives is used
// at once as an index that has neither mask nor bound.
//   slot       a shared pointer to the number of a descriptor
//   edge       the same, and the load begins 8 bytes below 4 GB, where nothing is mapped: only the numbers above are used
//   shared     the same number as an index into the memory of a compute shader's group
//   loop_pointer_helper_test DRIVER.so CASE     prints the four pixels, row by row; exit 2: could not run
// build_ours.py lavapipe builds this, runs it on the driver it built and compares the pixels with its DRIVER_CASES.
// The driver is opened as it is, with no Vulkan loader.
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#define VK_NO_PROTOTYPES
#include <vulkan/vulkan.h>

static const uint32_t vert[] =
#include "full.vert.h"
;
static const uint32_t vert_list[] =
#include "full.vert.LIST.h"
;
static const uint32_t frag[] =
#include "loop.frag.h"
;
static const uint32_t frag_list[] =
#include "loop.frag.LIST.h"
;
static const uint32_t frag_optional[] =
#include "loop.frag.OPTIONAL.h"
;
static const uint32_t frag_again[] =
#include "loop.frag.AGAIN.h"
;
static const uint32_t frag_alone[] =
#include "loop.frag.ALONE.h"
;
static const uint32_t frag_gone[] =
#include "loop.frag.GONE.h"
;
static const uint32_t frag_slot[] =
#include "loop.frag.SLOT.h"
;
static const uint32_t comp_shared[] =
#include "shared.comp.h"
;

static const struct test {
	const char* name;
	const uint32_t* vert;
	size_t vert_size;
	const uint32_t* frag;
	size_t frag_size;
	int first, step_down, kill, offset;
} tests[] = {
	{ "steps", vert, sizeof vert, frag, sizeof frag, 0, 1, 0, 0 },
	{ "far", vert, sizeof vert, frag, sizeof frag, 0, 1, 0, 10000 },
	{ "before", vert, sizeof vert, frag, sizeof frag, 1, 1, 0, -1 },
	{ "low", vert, sizeof vert, frag, sizeof frag, 0, 1, 0, 0 },
	{ "discarded", vert, sizeof vert, frag, sizeof frag, 0, 1, 1, 0 },
	{ "endless", vert, sizeof vert, frag, sizeof frag, 0, 0, 0, 0 },
	{ "alone", vert, sizeof vert, frag_alone, sizeof frag_alone, 0, 1, 0, 0 },
	{ "gone", vert, sizeof vert, frag_gone, sizeof frag_gone, 0, 1, 1, 0 },
	{ "again", vert, sizeof vert, frag_again, sizeof frag_again, 0, 1, 0, 0 },
	{ "list", vert, sizeof vert, frag_list, sizeof frag_list, 0, 1, 0, 0 },
	{ "optional", vert, sizeof vert, frag_optional, sizeof frag_optional, 0, 1, 0, 0 },
	{ "vertex", vert_list, sizeof vert_list, frag, sizeof frag, 0, 1, 0, 0 },
	{ "slot", vert, sizeof vert, frag_slot, sizeof frag_slot, 0, 1, 0, 0 },
	{ "edge", vert, sizeof vert, frag_slot, sizeof frag_slot, 0, 1, 0, 0 },
	{ "shared", vert, sizeof vert, comp_shared, sizeof comp_shared, 0, 1, 0, 0 }, // frag is the compute shader
};

// every call but vkCreateInstance, looked up with the instance
#define CALLS \
	X(vkAllocateCommandBuffers) \
	X(vkAllocateDescriptorSets) \
	X(vkAllocateMemory) \
	X(vkBeginCommandBuffer) \
	X(vkBindBufferMemory) \
	X(vkBindImageMemory) \
	X(vkCmdBeginRendering) \
	X(vkCmdBindDescriptorSets) \
	X(vkCmdBindPipeline) \
	X(vkCmdCopyImageToBuffer) \
	X(vkCmdDispatch) \
	X(vkCmdDraw) \
	X(vkCmdEndRendering) \
	X(vkCmdPipelineBarrier) \
	X(vkCmdPushConstants) \
	X(vkCreateBuffer) \
	X(vkCreateCommandPool) \
	X(vkCreateComputePipelines) \
	X(vkCreateDescriptorPool) \
	X(vkCreateDescriptorSetLayout) \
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
	X(vkQueueWaitIdle) \
	X(vkUpdateDescriptorSets)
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

// memory of the process's own at AT: the driver's addresses are the process's
static void* mapped_at(uintptr_t at) {
	void* p = mmap((void*)at, 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
	if (p != (void*)at) { perror("mmap"); exit(2); }
	return p;
}

static VkShaderModule module(const uint32_t* code, size_t size) {
	VkShaderModuleCreateInfo info = { .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, .codeSize = size, .pCode = code };
	VkShaderModule m;
	VK(vkCreateShaderModule(device, &info, NULL, &m));
	return m;
}

int main(int argc, char** argv) {
	const struct test* test = NULL;
	for (size_t i = 0; argc == 3 && i < sizeof tests / sizeof *tests; ++i)
		if (!strcmp(argv[2], tests[i].name)) test = &tests[i];
	if (!test) { fprintf(stderr, "usage: %s DRIVER.so CASE\n", argv[0]); return 2; }
	const int compute = test->frag == comp_shared;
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
	printf("%s: %s: ", properties.deviceName, test->name);
	fflush(stdout);

	float priority = 1.0f;
	VkDeviceQueueCreateInfo queue_info = { .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueCount = 1, .pQueuePriorities = &priority };
	VkPhysicalDeviceVulkan13Features v13 = { .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_3_FEATURES, .dynamicRendering = VK_TRUE, .shaderDemoteToHelperInvocation = VK_TRUE };
	VkPhysicalDeviceVulkan12Features v12 = { .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_FEATURES, .pNext = &v13, .bufferDeviceAddress = VK_TRUE, .runtimeDescriptorArray = VK_TRUE };
	VkPhysicalDeviceFeatures features = { .shaderStorageBufferArrayDynamicIndexing = VK_TRUE };
	VkDeviceCreateInfo device_info = { .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .pNext = &v12, .queueCreateInfoCount = 1, .pQueueCreateInfos = &queue_info, .pEnabledFeatures = &features };
	VK(vkCreateDevice(physical, &device_info, NULL, &device));
	VkQueue queue;
	vkGetDeviceQueue(device, 0, 0, &queue);

	// 10001 stops, then the two nodes of the list, then the material
	enum { STOPS = 10001 };
	float* stops;
	VkBuffer table = buffer((STOPS + 3) * 16, VK_BUFFER_USAGE_SHADER_DEVICE_ADDRESS_BIT | VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, (void**)&stops);
	memset(stops, 0, (STOPS + 3) * 16);
	for (int i = 0; i < 4; ++i) { stops[4 * i] = 10.0f + (float)i; stops[4 * i + 1] = 7.0f * (float)i; }
	stops[4 * (STOPS - 1)] = 42.0f;
	VkBufferDeviceAddressInfo address_info = { .sType = VK_STRUCTURE_TYPE_BUFFER_DEVICE_ADDRESS_INFO, .buffer = table };
	const VkDeviceAddress start = vkGetBufferDeviceAddress(device, &address_info);
	struct node { VkDeviceAddress next; float value, pad; } *nodes = (struct node*)(stops + 4 * STOPS);
	nodes[0] = (struct node){ start + (STOPS + 1) * 16, 2.0f, 0.0f };
	nodes[1] = (struct node){ 0, 3.0f, 0.0f };
	VkDeviceAddress first = start + (VkDeviceAddress)test->first * 16;
	if (!strcmp(test->name, "low")) first = (VkDeviceAddress)memcpy(mapped_at(0x10000000), stops, 4 * 16);
	VkDeviceAddress material = start + (STOPS + 2) * 16;
	((uint32_t*)(stops + 4 * (STOPS + 2)))[2] = 1;
	if (!strcmp(test->name, "edge")) { // only the third of the four numbers, the one that is used, and the fourth are there
		*(uint32_t*)mapped_at(0x100000000) = 1;
		material = 0x100000000 - 8;
	}
	float* pixels;
	VkBuffer readback = buffer(4 * 16, VK_BUFFER_USAGE_TRANSFER_DST_BIT | VK_BUFFER_USAGE_SHADER_DEVICE_ADDRESS_BIT, (void**)&pixels);
	memset(pixels, 0, 4 * 16);
	address_info.buffer = readback;
	if (compute) first = vkGetBufferDeviceAddress(device, &address_info);
	struct { VkDeviceAddress first, list; int step_down, kill, offset, pad; VkDeviceAddress material; } push = { first,
		strcmp(test->name, "optional") ? start + STOPS * 16 : 0,
		test->step_down, test->kill, test->offset, 0, material };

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

	// the stops as the only descriptor of a set: the one before it is no memory of the set's
	const VkShaderStageFlags all = VK_SHADER_STAGE_VERTEX_BIT | VK_SHADER_STAGE_FRAGMENT_BIT | VK_SHADER_STAGE_COMPUTE_BIT;
	VkDescriptorSetLayoutBinding binding = { .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = 1, .stageFlags = all };
	VkDescriptorSetLayoutCreateInfo set_info = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, .bindingCount = 1, .pBindings = &binding };
	VkDescriptorSetLayout set_layout;
	VK(vkCreateDescriptorSetLayout(device, &set_info, NULL, &set_layout));
	VkDescriptorPoolSize size = { VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1 };
	VkDescriptorPoolCreateInfo sets_info = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, .maxSets = 1, .poolSizeCount = 1, .pPoolSizes = &size };
	VkDescriptorPool sets;
	VK(vkCreateDescriptorPool(device, &sets_info, NULL, &sets));
	VkDescriptorSetAllocateInfo one_set = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, .descriptorPool = sets, .descriptorSetCount = 1, .pSetLayouts = &set_layout };
	VkDescriptorSet set;
	VK(vkAllocateDescriptorSets(device, &one_set, &set));
	VkDescriptorBufferInfo stops_info = { table, 0, STOPS * 16 };
	VkWriteDescriptorSet write = { .sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = set, .descriptorCount = 1, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .pBufferInfo = &stops_info };
	vkUpdateDescriptorSets(device, 1, &write, 0, NULL);

	VkPushConstantRange range = { all, 0, sizeof push };
	VkPipelineLayoutCreateInfo layout_info = { .sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1, .pSetLayouts = &set_layout,
		.pushConstantRangeCount = 1, .pPushConstantRanges = &range };
	VkPipelineLayout layout;
	VK(vkCreatePipelineLayout(device, &layout_info, NULL, &layout));
	VkPipelineShaderStageCreateInfo stages[] = {
		{ .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_VERTEX_BIT, .module = module(test->vert, test->vert_size), .pName = "main" },
		{ .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_FRAGMENT_BIT, .module = module(test->frag, test->frag_size), .pName = "main" },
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
	VkComputePipelineCreateInfo compute_info = { .sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO, .stage = stages[1], .layout = layout };
	compute_info.stage.stage = VK_SHADER_STAGE_COMPUTE_BIT;
	VkPipeline pipeline;
	if (compute) VK(vkCreateComputePipelines(device, VK_NULL_HANDLE, 1, &compute_info, NULL, &pipeline));
	else VK(vkCreateGraphicsPipelines(device, VK_NULL_HANDLE, 1, &pipeline_info, NULL, &pipeline));

	VkCommandPoolCreateInfo pool_info = { .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO };
	VkCommandPool pool;
	VK(vkCreateCommandPool(device, &pool_info, NULL, &pool));
	VkCommandBufferAllocateInfo command_info = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = pool, .commandBufferCount = 1 };
	VkCommandBuffer commands;
	VK(vkAllocateCommandBuffers(device, &command_info, &commands));
	VkCommandBufferBeginInfo begin = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO };
	VK(vkBeginCommandBuffer(commands, &begin));
	const VkPipelineBindPoint point = compute ? VK_PIPELINE_BIND_POINT_COMPUTE : VK_PIPELINE_BIND_POINT_GRAPHICS;
	vkCmdBindPipeline(commands, point, pipeline);
	vkCmdBindDescriptorSets(commands, point, layout, 0, 1, &set, 0, NULL);
	vkCmdPushConstants(commands, layout, all, 0, sizeof push, &push);
	if (compute) vkCmdDispatch(commands, 2, 1, 1); // one thread for each row; the picture is left as it is
	VkImageMemoryBarrier to_general = { .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER, .dstAccessMask = VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT, .newLayout = VK_IMAGE_LAYOUT_GENERAL,
		.image = image, .subresourceRange = view_info.subresourceRange };
	vkCmdPipelineBarrier(commands, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT, 0, 0, NULL, 0, NULL, 1, &to_general);
	VkRenderingAttachmentInfo color = { .sType = VK_STRUCTURE_TYPE_RENDERING_ATTACHMENT_INFO, .imageView = view, .imageLayout = VK_IMAGE_LAYOUT_GENERAL,
		.loadOp = VK_ATTACHMENT_LOAD_OP_CLEAR, .storeOp = VK_ATTACHMENT_STORE_OP_STORE };
	VkRenderingInfo render = { .sType = VK_STRUCTURE_TYPE_RENDERING_INFO, .renderArea = { { 0, 0 }, { 2, 2 } }, .layerCount = 1, .colorAttachmentCount = 1, .pColorAttachments = &color };
	if (!compute) {
		vkCmdBeginRendering(commands, &render);
		vkCmdDraw(commands, 3, 1, 0, 0);
		vkCmdEndRendering(commands);
	}
	VkImageMemoryBarrier to_copy = to_general;
	to_copy.srcAccessMask = VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT;
	to_copy.dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT;
	to_copy.oldLayout = VK_IMAGE_LAYOUT_GENERAL;
	vkCmdPipelineBarrier(commands, VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT, 0, 0, NULL, 0, NULL, 1, &to_copy);
	VkBufferImageCopy copy = { .imageSubresource = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 }, .imageExtent = { 2, 2, 1 } };
	if (!compute) vkCmdCopyImageToBuffer(commands, image, VK_IMAGE_LAYOUT_GENERAL, readback, 1, &copy);
	VK(vkEndCommandBuffer(commands));
	VkSubmitInfo submit = { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &commands };
	VK(vkQueueSubmit(queue, 1, &submit, VK_NULL_HANDLE));
	VK(vkQueueWaitIdle(queue));

	for (int i = 0; i < 16; ++i) printf(i ? " %.9g" : "%.9g", pixels[i]);
	printf("\n");
	return 0;
}
