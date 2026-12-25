// A shader writes every value of a colour into an sRGB image, and each byte is compared with the sRGB curve worked out here. A driver that
// has no such storage images, or one that stores the numbers as they are (188 becomes 128 for one half), fails.
//   what      RGBA and BGRA, each as an image of that format and as an sRGB view of a plain one; from a compute and from a fragment shader
//   and back  a compute shader reads the image again: linear numbers
//   srgb_storage_test DRIVER.so     prints a line for each case; exit 1: a case is wrong, exit 2: could not run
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
#include "full.vert.h"
;
static const uint32_t frag[] =
#include "store.frag.h"
;
static const uint32_t comp[] =
#include "store.comp.h"
;
static const uint32_t back[] =
#include "store.back.h"
;

// every call but vkCreateInstance, looked up with the instance
#define CALLS \
	X(vkAllocateCommandBuffers) X(vkAllocateDescriptorSets) X(vkAllocateMemory) X(vkBeginCommandBuffer) X(vkBindBufferMemory) \
	X(vkBindImageMemory) X(vkCmdBeginRendering) X(vkCmdBindDescriptorSets) X(vkCmdBindPipeline) X(vkCmdCopyImageToBuffer) X(vkCmdDispatch) \
	X(vkCmdDraw) X(vkCmdEndRendering) X(vkCmdPipelineBarrier) X(vkCreateBuffer) X(vkCreateCommandPool) X(vkCreateComputePipelines) \
	X(vkCreateDescriptorPool) X(vkCreateDescriptorSetLayout) X(vkCreateDevice) X(vkCreateGraphicsPipelines) X(vkCreateImage) \
	X(vkCreateImageView) X(vkCreatePipelineLayout) X(vkCreateShaderModule) X(vkEndCommandBuffer) X(vkEnumeratePhysicalDevices) \
	X(vkGetBufferMemoryRequirements) X(vkGetDeviceQueue) X(vkGetImageMemoryRequirements) X(vkGetPhysicalDeviceFormatProperties) \
	X(vkGetPhysicalDeviceMemoryProperties) X(vkMapMemory) X(vkQueueSubmit) X(vkQueueWaitIdle) X(vkUpdateDescriptorSets)
#define X(name) static PFN_##name name;
CALLS
#undef X

#define VK(call) do { VkResult r_ = (call); if (r_ != VK_SUCCESS) { fprintf(stderr, "%s: %d\n", #call, r_); exit(2); } } while (0)

static VkPhysicalDevice physical;
static VkDevice device;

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

static VkPipelineShaderStageCreateInfo stage(VkShaderStageFlagBits bit, const uint32_t* code, size_t size) {
	VkShaderModuleCreateInfo info = { .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, .codeSize = size, .pCode = code };
	VkPipelineShaderStageCreateInfo s = { .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = bit, .pName = "main" };
	VK(vkCreateShaderModule(device, &info, NULL, &s.module));
	return s;
}

static VkPipeline compute_pipeline(VkPipelineLayout layout, const uint32_t* code, size_t size) {
	VkComputePipelineCreateInfo info = { .sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO, .stage = stage(VK_SHADER_STAGE_COMPUTE_BIT, code, size), .layout = layout };
	VkPipeline p;
	VK(vkCreateComputePipelines(device, VK_NULL_HANDLE, 1, &info, NULL, &p));
	return p;
}

static VkPipeline draw_pipeline(VkPipelineLayout layout) {
	VkPipelineShaderStageCreateInfo stages[2] = { stage(VK_SHADER_STAGE_VERTEX_BIT, vert, sizeof vert), stage(VK_SHADER_STAGE_FRAGMENT_BIT, frag, sizeof frag) };
	VkPipelineVertexInputStateCreateInfo input = { .sType = VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO };
	VkPipelineInputAssemblyStateCreateInfo assembly = { .sType = VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO, .topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST };
	VkViewport viewport = { 0, 0, 16, 16, 0, 1 };
	VkRect2D scissor = { { 0, 0 }, { 16, 16 } };
	VkPipelineViewportStateCreateInfo view = { .sType = VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO, .viewportCount = 1, .pViewports = &viewport, .scissorCount = 1, .pScissors = &scissor };
	VkPipelineRasterizationStateCreateInfo raster = { .sType = VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO, .lineWidth = 1 };
	VkPipelineMultisampleStateCreateInfo samples = { .sType = VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO, .rasterizationSamples = VK_SAMPLE_COUNT_1_BIT };
	VkPipelineRenderingCreateInfo rendering = { .sType = VK_STRUCTURE_TYPE_PIPELINE_RENDERING_CREATE_INFO };
	VkGraphicsPipelineCreateInfo info = { .sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO, .pNext = &rendering, .stageCount = 2, .pStages = stages, .pVertexInputState = &input,
		.pInputAssemblyState = &assembly, .pViewportState = &view, .pRasterizationState = &raster, .pMultisampleState = &samples, .layout = layout };
	VkPipeline p;
	VK(vkCreateGraphicsPipelines(device, VK_NULL_HANDLE, 1, &info, NULL, &p));
	return p;
}

static double curve(double linear) { return linear <= 0.0031308 ? 12.92 * linear : 1.055 * pow(linear, 1 / 2.4) - 0.055; }
static double linear(double stored) { return stored <= 0.04045 ? stored / 12.92 : pow((stored + 0.055) / 1.055, 2.4); }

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
	VkPhysicalDeviceFeatures features = { .fragmentStoresAndAtomics = VK_TRUE, .shaderStorageImageReadWithoutFormat = VK_TRUE, .shaderStorageImageWriteWithoutFormat = VK_TRUE };
	VkDeviceCreateInfo device_info = { .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .pNext = &v13, .queueCreateInfoCount = 1, .pQueueCreateInfos = &queue_info, .pEnabledFeatures = &features };
	VK(vkCreateDevice(physical, &device_info, NULL, &device));
	VkQueue queue;
	vkGetDeviceQueue(device, 0, 0, &queue);
	VkCommandPoolCreateInfo pool_info = { .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO };
	VkCommandPool pool;
	VK(vkCreateCommandPool(device, &pool_info, NULL, &pool));

	const VkShaderStageFlags both = VK_SHADER_STAGE_COMPUTE_BIT | VK_SHADER_STAGE_FRAGMENT_BIT;
	VkDescriptorSetLayoutBinding bindings[2] = { { 0, VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, 1, both, NULL }, { 1, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1, both, NULL } };
	VkDescriptorSetLayoutCreateInfo set_info = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, .bindingCount = 2, .pBindings = bindings };
	VkDescriptorSetLayout set_layout;
	VK(vkCreateDescriptorSetLayout(device, &set_info, NULL, &set_layout));
	VkPipelineLayoutCreateInfo layout_info = { .sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1, .pSetLayouts = &set_layout };
	VkPipelineLayout layout;
	VK(vkCreatePipelineLayout(device, &layout_info, NULL, &layout));
	VkPipeline by_compute = compute_pipeline(layout, comp, sizeof comp), by_draw = draw_pipeline(layout), again = compute_pipeline(layout, back, sizeof back);

	static const struct { const char* name; VkFormat srgb, plain; int bgra; } formats[] = {
		{ "RGBA", VK_FORMAT_R8G8B8A8_SRGB, VK_FORMAT_R8G8B8A8_UNORM, 0 },
		{ "BGRA", VK_FORMAT_B8G8R8A8_SRGB, VK_FORMAT_B8G8R8A8_UNORM, 1 },
	};
	int wrong_cases = 0;
	for (int c = 0; c < 8; ++c) {
		const int f = c >> 2, through_view = (c >> 1) & 1, draws = c & 1;
		char name[64];
		snprintf(name, sizeof name, "%s %s by a %s", formats[f].name, through_view ? "through a view" : "itself", draws ? "draw" : "kernel");
		VkFormatProperties can;
		vkGetPhysicalDeviceFormatProperties(physical, formats[f].srgb, &can);
		if (!(can.optimalTilingFeatures & VK_FORMAT_FEATURE_STORAGE_IMAGE_BIT)) { printf("%s: wrong, the driver stores no sRGB image\n", name); ++wrong_cases; continue; }
		VkImageCreateInfo image_info = { .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .flags = through_view ? VK_IMAGE_CREATE_MUTABLE_FORMAT_BIT : 0, .imageType = VK_IMAGE_TYPE_2D,
			.format = through_view ? formats[f].plain : formats[f].srgb, .extent = { 16, 16, 1 }, .mipLevels = 1, .arrayLayers = 1, .samples = VK_SAMPLE_COUNT_1_BIT,
			.usage = VK_IMAGE_USAGE_STORAGE_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT };
		VkImage image;
		VK(vkCreateImage(device, &image_info, NULL, &image));
		VkMemoryRequirements need;
		vkGetImageMemoryRequirements(device, image, &need);
		VK(vkBindImageMemory(device, image, memory(need, 0), 0));
		VkImageViewCreateInfo view_info = { .sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO, .image = image, .viewType = VK_IMAGE_VIEW_TYPE_2D, .format = formats[f].srgb,
			.subresourceRange = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 } };
		VkImageView view;
		VK(vkCreateImageView(device, &view_info, NULL, &view));
		uint8_t* bytes;
		float* numbers;
		VkBuffer copy = buffer(1024, VK_BUFFER_USAGE_TRANSFER_DST_BIT, (void**)&bytes), read = buffer(4096, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, (void**)&numbers);
		VkDescriptorPoolSize sizes[2] = { { VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, 1 }, { VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1 } };
		VkDescriptorPoolCreateInfo sets_info = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, .maxSets = 1, .poolSizeCount = 2, .pPoolSizes = sizes };
		VkDescriptorPool sets;
		VK(vkCreateDescriptorPool(device, &sets_info, NULL, &sets));
		VkDescriptorSetAllocateInfo one = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, .descriptorPool = sets, .descriptorSetCount = 1, .pSetLayouts = &set_layout };
		VkDescriptorSet set;
		VK(vkAllocateDescriptorSets(device, &one, &set));
		VkDescriptorImageInfo texels = { .imageView = view, .imageLayout = VK_IMAGE_LAYOUT_GENERAL };
		VkDescriptorBufferInfo to = { read, 0, VK_WHOLE_SIZE };
		VkWriteDescriptorSet writes[2] = {
			{ .sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = set, .dstBinding = 0, .descriptorCount = 1, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, .pImageInfo = &texels },
			{ .sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = set, .dstBinding = 1, .descriptorCount = 1, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .pBufferInfo = &to } };
		vkUpdateDescriptorSets(device, 2, writes, 0, NULL);

		VkCommandBufferAllocateInfo commands_info = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = pool, .commandBufferCount = 1 };
		VkCommandBuffer commands;
		VK(vkAllocateCommandBuffers(device, &commands_info, &commands));
		VkCommandBufferBeginInfo begin = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO };
		VK(vkBeginCommandBuffer(commands, &begin));
		VkImageMemoryBarrier barrier = { .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER, .dstAccessMask = VK_ACCESS_SHADER_WRITE_BIT, .oldLayout = VK_IMAGE_LAYOUT_UNDEFINED,
			.newLayout = VK_IMAGE_LAYOUT_GENERAL, .image = image, .subresourceRange = view_info.subresourceRange };
		vkCmdPipelineBarrier(commands, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, 0, 0, NULL, 0, NULL, 1, &barrier);
		const VkPipelineBindPoint point = draws ? VK_PIPELINE_BIND_POINT_GRAPHICS : VK_PIPELINE_BIND_POINT_COMPUTE;
		vkCmdBindDescriptorSets(commands, point, layout, 0, 1, &set, 0, NULL);
		vkCmdBindPipeline(commands, point, draws ? by_draw : by_compute);
		if (draws) {
			VkRenderingInfo rendering = { .sType = VK_STRUCTURE_TYPE_RENDERING_INFO, .renderArea = { { 0, 0 }, { 16, 16 } }, .layerCount = 1 };
			vkCmdBeginRendering(commands, &rendering);
			vkCmdDraw(commands, 3, 1, 0, 0);
			vkCmdEndRendering(commands);
		} else {
			vkCmdDispatch(commands, 1, 1, 1);
		}
		barrier.oldLayout = VK_IMAGE_LAYOUT_GENERAL;
		barrier.srcAccessMask = VK_ACCESS_SHADER_WRITE_BIT;
		barrier.dstAccessMask = VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_TRANSFER_READ_BIT;
		vkCmdPipelineBarrier(commands, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, 0, 0, NULL, 0, NULL, 1, &barrier);
		VkBufferImageCopy region = { .imageSubresource = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 }, .imageExtent = { 16, 16, 1 } };
		vkCmdCopyImageToBuffer(commands, image, VK_IMAGE_LAYOUT_GENERAL, copy, 1, &region);
		vkCmdBindDescriptorSets(commands, VK_PIPELINE_BIND_POINT_COMPUTE, layout, 0, 1, &set, 0, NULL);
		vkCmdBindPipeline(commands, VK_PIPELINE_BIND_POINT_COMPUTE, again);
		vkCmdDispatch(commands, 1, 1, 1);
		VK(vkEndCommandBuffer(commands));
		VkSubmitInfo submit = { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &commands };
		VK(vkQueueSubmit(queue, 1, &submit, VK_NULL_HANDLE));
		VK(vkQueueWaitIdle(queue));

		int wrong = 0;
		for (int i = 0; i < 256; ++i) {
			const int wrote[4] = { i, 255 - i, i ^ 85, i };
			for (int channel = 0; channel < 4; ++channel) {
				const int byte = bytes[4 * i + (formats[f].bgra && channel < 3 ? 2 - channel : channel)];
				const double want = channel == 3 ? i : curve(wrote[channel] / 255.0) * 255, comes_back = channel == 3 ? byte / 255.0 : linear(byte / 255.0);
				// the driver works the curve out in single precision: one step is allowed, none for alpha, which has no curve
				const int stored = fabs(byte - want) <= (channel == 3 ? 0 : 1), same = fabs(numbers[4 * i + channel] - comes_back) <= 0.002;
				if ((!stored || !same) && !wrong++)
					printf("%s: wrong, channel %d of texel %d is stored as %d for %.1f and comes back as %g for %g\n", name, channel, i, byte, want, numbers[4 * i + channel], comes_back);
			}
		}
		if (!wrong) printf("%s: right\n", name);
		wrong_cases += !!wrong;
	}
	return wrong_cases ? 1 : 0;
}
