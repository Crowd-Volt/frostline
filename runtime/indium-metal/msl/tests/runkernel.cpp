// SPDX-License-Identifier: 0BSD
// runkernel LIBRARY KERNEL THREADS GROUP LOCAL_BYTES BUFFER...: runs one compute kernel of a Metal library with this tree's Indium on the
// Vulkan driver that is there, for test_kernel_values.py (FL_METAL_RUNKERNEL). canon/ci/test_tools.py builds it.
// THREADS threads in groups of GROUP. LOCAL_BYTES of threadgroup memory at index 0 (0: none). Each BUFFER is a file: it is bound at its
// place in the list, and what the kernel left in it is written back. KERNEL may be several names with commas between: the library is
// translated once, each kernel gets the files as they were, and what it left goes to BUFFER.KERNEL; one that cannot run stops no other.
#include <indium/indium.hpp>

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <exception>
#include <fstream>
#include <iterator>
#include <memory>
#include <sstream>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

static std::string readAll(const char* path) {
	std::ifstream in(path, std::ios::binary);
	if (!in) {
		throw std::runtime_error(std::string("cannot read ") + path);
	}
	return std::string((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
}

template<typename T>
static T there(T made, const char* what) {
	if (!made) {
		throw std::runtime_error(std::string("no ") + what);
	}
	return made;
}

static void run(Indium::Device& device, Indium::Library& library, const std::string& name, const std::string& suffix, int argc, char** argv) {
	const size_t threads = std::stoul(argv[3]), group = std::stoul(argv[4]), local = std::stoul(argv[5]);
	auto function = there(library.newFunction(name), "function of that name");
	auto pipeline = there(device.newComputePipelineState(function), "pipeline");

	std::vector<std::shared_ptr<Indium::Buffer>> buffers;
	for (int i = 6; i < argc; ++i) {
		const std::string bytes = readAll(argv[i]);
		buffers.push_back(there(device.newBuffer(bytes.data(), bytes.size(), Indium::ResourceOptions::StorageModeShared), "buffer"));
	}

	auto commands = there(there(device.newCommandQueue(), "command queue")->commandBuffer(), "command buffer");
	auto encoder = there(commands->computeCommandEncoder(), "compute encoder");
	encoder->setComputePipelineState(pipeline);
	for (size_t i = 0; i < buffers.size(); ++i) {
		encoder->setBuffer(buffers[i], 0, i);
	}
	if (local) {
		encoder->setThreadgroupMemoryLength(local, 0);
	}
	encoder->dispatchThreads({ threads, 1, 1 }, { group, 1, 1 });
	encoder->endEncoding();
	commands->commit();
	commands->waitUntilCompleted();

	for (size_t i = 0; i < buffers.size(); ++i) {
		const std::string path = argv[6 + i] + suffix;
		std::ofstream out(path, std::ios::binary);
		out.write(static_cast<const char*>(buffers[i]->contents()), static_cast<std::streamsize>(buffers[i]->length()));
		if (!out.flush()) {
			throw std::runtime_error("cannot write " + path);
		}
	}
}

static bool runAll(int argc, char** argv) {
	const std::string bytes = readAll(argv[1]);
	std::vector<std::string> names;
	std::istringstream list(argv[2]);
	for (std::string name; std::getline(list, name, ',');) {
		names.push_back(name);
	}

	Indium::init(nullptr, 0, false);
	auto device = there(Indium::createSystemDefaultDevice(), "Vulkan device");
	// nothing completes unless somebody polls: FLIndiumMetal.mm has the same thread
	std::thread([device] { for (;;) device->pollEvents(UINT64_MAX); }).detach();
	auto library = there(device->newLibrary(bytes.data(), bytes.size()), "library: it could not be translated");
	if (names.size() == 1) {
		run(*device, *library, names[0], "", argc, argv);
		return true;
	}
	bool all = true;
	for (const auto& name: names) {
		try {
			run(*device, *library, name, "." + name, argc, argv);
		} catch (const std::exception& e) {
			std::fprintf(stderr, "runkernel: %s: %s\n", name.c_str(), e.what());
			all = false;
		}
	}
	return all;
}

int main(int argc, char** argv) {
	if (argc < 7) {
		std::fprintf(stderr, "usage: runkernel LIBRARY KERNEL THREADS GROUP LOCAL_BYTES BUFFER...\n");
		return 2;
	}
	int code = 1;
	try {
		if (runAll(argc, argv)) {
			std::puts("ran");
			code = 0;
		}
	} catch (const std::exception& e) {
		std::fprintf(stderr, "runkernel: %s\n", e.what());
	}
	std::fflush(nullptr);
	std::_Exit(code);   // the polling thread never ends
}
