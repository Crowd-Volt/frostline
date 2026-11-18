// Frostline shader census host tool (lab 3 v137). License: 0BSD (Frostline).
//
//   shcensus translate LIB.metallib OUTDIR [--from K]
//       Iridium-translates every function of the library on its own (as the layer does for large libraries) and writes
//       OUTDIR/<k>.spv. One line per function on stdout, flushed before and after the work so a crash names its function:
//         BEGIN <k> <vertex|fragment|kernel|other> <name>
//         OK <k>                               ARG <k> <buffer|texture|sampler|...> <index> <typeName>  (one per argument)
//         FAIL <k> <reason>
//   shcensus pipeline LIB.metallib HELPER.metallib SPEC [--from K]
//       Creates an Indium pipeline (Vulkan, lavapipe in the census) for each SPEC line:
//         <k> <kind> <name> | <vertex attrs: loc:FORMAT,...> | <colour outputs: loc:PIXELFORMAT,...> | <depth 0|1>
//       A vertex function is paired with HELPER's `flcensus_fragment`, a fragment function with `flcensus_vertex`.
//         PBEGIN <k>    then    POK <k>   or   PFAIL <k> <reason>
// The driver (shadercorpus.py) restarts the tool after a crash with --from <next k> and records CRASH for the function.
#include <indium/indium.hpp>
#include <iridium/air.hpp>
#include <iridium/spirv.hpp>
#include <iridium/iridium.hpp>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <map>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

static uint32_t r32(const char* p) { uint32_t v; memcpy(&v, p, 4); return v; }
static uint16_t r16(const char* p) { uint16_t v; memcpy(&v, p, 2); return v; }
static uint64_t r64(const char* p) { uint64_t v; memcpy(&v, p, 8); return v; }

static std::vector<char> readFile(const char* path) {
	std::ifstream f(path, std::ios::binary);
	if (!f) throw std::runtime_error(std::string("cannot read ") + path);
	return std::vector<char>((std::istreambuf_iterator<char>(f)), {});
}

struct Entry { std::string name; int type; };

// MTLB function list (same walk as lab/src/iricov.cpp)
static std::vector<Entry> listFunctions(const std::vector<char>& d) {
	std::vector<Entry> names;
	if (d.size() < 88 || memcmp(d.data(), "MTLB", 4)) throw std::runtime_error("not a metallib (no MTLB header)");
	uint64_t fl = r64(d.data() + 24);
	if (fl + 4 > d.size()) throw std::runtime_error("function list offset out of range");
	const char* p = d.data() + fl; const char* lim = d.data() + d.size();
	uint32_t n = r32(p); p += 4;
	for (uint32_t i = 0; i < n && p + 4 <= lim; i++) {
		uint32_t gs = r32(p); const char* q = p + 4; const char* end = p + gs;
		if (end > lim) break;
		std::string name; int type = -1;
		while (q + 6 <= end && memcmp(q, "ENDT", 4)) {
			uint16_t ts = r16(q + 4); const char* v = q + 6;
			if (!memcmp(q, "NAME", 4)) name = std::string(v, strnlen(v, ts)); else if (!memcmp(q, "TYPE", 4)) type = (uint8_t)v[0];
			q = v + ts;
		}
		names.push_back({name, type}); p = end;
	}
	return names;
}

static const char* typeName(int t) { return t == 0 ? "vertex" : t == 1 ? "fragment" : t == 2 ? "kernel" : "other"; }

static std::string oneLine(std::string s) {
	for (auto& c: s) if (c == '\n' || c == '\r' || c == '\t') c = ' ';
	if (s.size() > 400) s.resize(400);
	return s;
}

static const char* bindingTypeName(Iridium::BindingType t) {
	switch (t) {
		case Iridium::BindingType::Buffer: return "buffer";
		case Iridium::BindingType::Texture: return "texture";
		case Iridium::BindingType::Sampler: return "sampler";
		default: return "other";
	}
}

static int cmdTranslate(int argc, char** argv) {
	if (argc < 4) { fprintf(stderr, "usage: shcensus translate LIB OUTDIR [--from K]\n"); return 2; }
	int from = (argc >= 6 && !strcmp(argv[4], "--from")) ? atoi(argv[5]) : 1;
	auto d = readFile(argv[2]);
	auto names = listFunctions(d);
	if (!Iridium::init()) { fprintf(stderr, "Iridium init failed\n"); return 1; }
	Iridium::AIR::Library lib(d.data(), d.size());
	int k = 0;
	for (auto& [name, type]: names) {
		k++;
		if (k < from) continue;
		printf("BEGIN %d %s %s\n", k, typeName(type), name.c_str()); fflush(stdout);
		if (type > 2 || type < 0) { printf("SKIP %d\n", k); fflush(stdout); continue; }
		try {
			Iridium::SPIRV::Builder b; Iridium::OutputInfo info;
			b.requireCapability(Iridium::SPIRV::Capability::Shader);
			b.requireCapability(Iridium::SPIRV::Capability::PhysicalStorageBufferAddresses);
			b.setAddressingModel(Iridium::SPIRV::AddressingModel::PhysicalStorageBuffer64);
			b.setMemoryModel(Iridium::SPIRV::MemoryModel::GLSL450);
			b.setVersion(1, 5);
			auto fn = lib.getFunction(name);
			if (!fn) throw std::runtime_error("function not found in the library's module");
			const_cast<Iridium::AIR::Function*>(fn)->analyze(b, info);
			size_t sz = 0; void* out = b.finalize(sz);
			std::ofstream o(std::string(argv[3]) + "/" + std::to_string(k) + ".spv", std::ios::binary);
			o.write((char*)out, sz); free(out);
			for (auto& [fname, fi]: info.functionInfos)
				for (auto& a: fi.arguments)
					printf("ARG %d %s %zu %s\n", k, bindingTypeName(a.type), a.index, oneLine(a.typeName.empty() ? "?" : a.typeName).c_str());
			printf("OK %d\n", k);
		} catch (const std::exception& e) {
			printf("FAIL %d %s\n", k, oneLine(e.what()).c_str());
		}
		fflush(stdout);
	}
	return 0;
}

static std::vector<std::string> split(const std::string& s, char c) {
	std::vector<std::string> out; std::string cur; std::istringstream is(s);
	while (std::getline(is, cur, c)) out.push_back(cur);
	return out;
}
static std::string trim(const std::string& s) {
	size_t a = s.find_first_not_of(' '), b = s.find_last_not_of(' ');
	return a == std::string::npos ? "" : s.substr(a, b - a + 1);
}

static const std::map<std::string, Indium::VertexFormat> VFMT = {
	{"Float", Indium::VertexFormat::Float}, {"Float2", Indium::VertexFormat::Float2}, {"Float3", Indium::VertexFormat::Float3},
	{"Float4", Indium::VertexFormat::Float4}, {"Int", Indium::VertexFormat::Int}, {"Int2", Indium::VertexFormat::Int2},
	{"Int3", Indium::VertexFormat::Int3}, {"Int4", Indium::VertexFormat::Int4}, {"UInt", Indium::VertexFormat::UInt},
	{"UInt2", Indium::VertexFormat::UInt2}, {"UInt3", Indium::VertexFormat::UInt3}, {"UInt4", Indium::VertexFormat::UInt4},
};
static const std::map<std::string, Indium::PixelFormat> PFMT = {
	{"RGBA8Unorm", Indium::PixelFormat::RGBA8Unorm}, {"RGBA32Float", Indium::PixelFormat::RGBA32Float},
	{"RGBA32Sint", Indium::PixelFormat::RGBA32Sint}, {"RGBA32Uint", Indium::PixelFormat::RGBA32Uint},
};

static int cmdPipeline(int argc, char** argv) {
	if (argc < 5) { fprintf(stderr, "usage: shcensus pipeline LIB HELPER SPEC [--from K]\n"); return 2; }
	int from = (argc >= 7 && !strcmp(argv[5], "--from")) ? atoi(argv[6]) : 1;
	auto d = readFile(argv[2]); auto h = readFile(argv[3]);
	std::ifstream spec(argv[4]);
	Indium::init(nullptr, 0, false);
	auto device = Indium::createSystemDefaultDevice();
	if (!device) { fprintf(stderr, "no Indium device (Vulkan ICD?)\n"); return 1; }
	auto lib = device->newLibrary(d.data(), d.size());
	auto helper = device->newLibrary(h.data(), h.size());
	if (!lib || !helper) { fprintf(stderr, "newLibrary failed\n"); return 1; }
	std::string line;
	while (std::getline(spec, line)) {
		auto parts = split(line, '|');
		if (parts.size() < 4) continue;
		std::istringstream head(parts[0]); int k; std::string kind, name; head >> k >> kind >> name;
		if (k < from) continue;
		printf("PBEGIN %d\n", k); fflush(stdout);
		try {
			auto fn = lib->newFunction(name);
			if (!fn) throw std::runtime_error("newFunction returned null");
			if (kind == "kernel") {
				auto pso = device->newComputePipelineState(fn);
				if (!pso) throw std::runtime_error("newComputePipelineState returned null");
			} else {
				Indium::RenderPipelineDescriptor pd {};
				Indium::VertexDescriptor vd; bool anyAttr = false; size_t off = 0;
				if (kind == "vertex") {
					pd.vertexFunction = fn;
					pd.fragmentFunction = helper->newFunction("flcensus_fragment");
					for (auto& a: split(trim(parts[1]), ',')) {
						auto kv = split(trim(a), ':'); if (kv.size() != 2) continue;
						auto it = VFMT.find(kv[1]); if (it == VFMT.end()) throw std::runtime_error("census: no vertex format for " + kv[1]);
						vd.attributes[std::stoul(kv[0])] = { it->second, off, 30 }; off += 16; anyAttr = true;
					}
					if (anyAttr) { vd.layouts[30] = { off, Indium::VertexStepFunction::PerVertex, 1 }; pd.vertexDescriptor = vd; }
					Indium::RenderPipelineColorAttachmentDescriptor ca {}; ca.pixelFormat = Indium::PixelFormat::RGBA8Unorm;
					pd.colorAttachments.push_back(ca);
				} else {
					pd.vertexFunction = helper->newFunction("flcensus_vertex");
					pd.fragmentFunction = fn;
					size_t maxLoc = 0; std::map<size_t, Indium::PixelFormat> outs;
					for (auto& a: split(trim(parts[2]), ',')) {
						auto kv = split(trim(a), ':'); if (kv.size() != 2) continue;
						auto it = PFMT.find(kv[1]); if (it == PFMT.end()) continue;
						outs[std::stoul(kv[0])] = it->second; maxLoc = std::max(maxLoc, (size_t)std::stoul(kv[0]) + 1);
					}
					for (size_t i = 0; i < maxLoc; i++) {
						Indium::RenderPipelineColorAttachmentDescriptor ca {};
						ca.pixelFormat = outs.count(i) ? outs[i] : Indium::PixelFormat::Invalid;
						pd.colorAttachments.push_back(ca);
					}
					if (trim(parts[3]) == "1") pd.depthAttachmentPixelFormat = Indium::PixelFormat::Depth32Float;
				}
				pd.inputPrimitiveTopology = Indium::PrimitiveTopologyClass::Triangle;
				auto pso = device->newRenderPipelineState(pd);
				if (!pso) throw std::runtime_error("newRenderPipelineState returned null");
			}
			printf("POK %d\n", k);
		} catch (const std::exception& e) {
			printf("PFAIL %d %s\n", k, oneLine(e.what()).c_str());
		}
		fflush(stdout);
	}
	return 0;
}

int main(int argc, char** argv) {
	if (argc < 2) { fprintf(stderr, "usage: shcensus translate|pipeline ...\n"); return 2; }
	try {
		if (!strcmp(argv[1], "translate")) return cmdTranslate(argc, argv);
		if (!strcmp(argv[1], "pipeline")) return cmdPipeline(argc, argv);
	} catch (const std::exception& e) {
		printf("FATAL %s\n", oneLine(e.what()).c_str()); return 1;
	}
	fprintf(stderr, "unknown command %s\n", argv[1]); return 2;
}
