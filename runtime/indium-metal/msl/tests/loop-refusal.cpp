// SPDX-License-Identifier: 0BSD
// loop-refusal LIBRARY KERNEL: translates one kernel twice, with this tree's passes and without the two that keep a loop whole (a phone
// loads the machine's LLVM, and another one's passes may leave something behind that these take apart). Without them structurizecfg gives
// the way back of a loop a constant condition, so the loop would run once: the kernel has to be refused, and the reason is on stderr.
#include <iridium/dynamic-llvm.hpp>
#include <iridium/iridium.hpp>

#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iterator>
#include <stdexcept>
#include <string>

namespace LLVM = Iridium::DynamicLLVM;

static decltype(&LLVMRunPasses) theirs;
static unsigned removed;

static LLVMErrorRef withoutLoopPasses(LLVMModuleRef module, const char* passes, LLVMTargetMachineRef machine, LLVMPassBuilderOptionsRef options) {
	std::string list = passes;
	const std::string ours = "fix-irreducible,loop-simplify,";
	const size_t at = list.find(ours);   // the passes run in more than one call
	if (at != std::string::npos) {
		list.erase(at, ours.size());
		++removed;
	}
	return theirs(module, list.c_str(), machine, options);
}

int main(int argc, char** argv) {
	std::ifstream in(argc == 3 ? argv[1] : "", std::ios::binary);
	if (!in) {
		std::fprintf(stderr, "usage: loop-refusal LIBRARY KERNEL\n");
		return 2;
	}
	const std::string library((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
	setenv("FROSTLINE_INDIUM_STUB", "0", 1);   // a refused kernel is nothing here, not a stand-in that writes nothing

	const auto translate = [&](const char* how) {
		size_t size = 0;
		Iridium::OutputInfo info;
		void* spirv = Iridium::translateFunction(library.data(), library.size(), argv[2], {}, size, info);
		std::printf("%s: %s\n", how, spirv ? "translated" : "refused");
		std::free(spirv);
	};
	Iridium::init();
	translate("with the passes");
	if (!LLVM::LLVMRunPasses.resolve()) {
		return 2;
	}
	theirs = reinterpret_cast<decltype(theirs)>(LLVM::LLVMRunPasses.pointer);
	LLVM::LLVMRunPasses.pointer = reinterpret_cast<void*>(withoutLoopPasses);
	translate("without");
	if (!removed) {
		std::fprintf(stderr, "loop-refusal: the passes were not asked for\n");
		return 2;
	}
	return 0;
}
