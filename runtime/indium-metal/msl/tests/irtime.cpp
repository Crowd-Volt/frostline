// SPDX-License-Identifier: 0BSD
// irtime LIBRARY: translates one Metal library to SPIR-V with this tree's Iridium, for the tests here (FL_METAL_IRTIME).
// canon/ci/test_tools.py builds it. Prints `out=ok functions=N` (out=none, and exit 1, when nothing came out); the SPIR-V
// goes to the file IRTIME_OUT names. What Iridium cannot translate it says itself, on stderr.
#include <iridium/iridium.hpp>

#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iterator>
#include <string>

int main(int argc, char** argv) {
	std::ifstream in(argc == 2 ? argv[1] : "", std::ios::binary);
	if (!in) {
		std::fprintf(stderr, "usage: irtime LIBRARY\n");
		return 2;
	}
	const std::string library((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());

	Iridium::init();
	size_t size = 0;
	Iridium::OutputInfo info;
	void* spirv = Iridium::translate(library.data(), library.size(), size, info);
	std::printf("out=%s functions=%zu bytes=%zu\n", spirv ? "ok" : "none", info.functionInfos.size(), size);

	const char* path = std::getenv("IRTIME_OUT");
	if (spirv && path) {
		std::ofstream out(path, std::ios::binary);
		out.write(static_cast<const char*>(spirv), static_cast<std::streamsize>(size));
		if (!out.flush()) {
			std::fprintf(stderr, "irtime: cannot write %s\n", path);
			return 2;
		}
	}
	return spirv ? 0 : 1;
}
