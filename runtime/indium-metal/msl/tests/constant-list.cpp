// One list of function constants, used again for the next variant of a kernel (fl_constant_list.h, which the Metal layer keeps for each
// MTLFunctionConstantValues). Every variant is translated, run and compared.
//   constant-list FILE.metallib      prints a line for each case; exit 1: one is wrong, exit 2: could not run
#include "../../fl_constant_list.h"

#include <indium/indium.hpp>

#include <array>
#include <atomic>
#include <cstdio>
#include <fstream>
#include <functional>
#include <iterator>
#include <thread>

using Numbers = std::array<float, 5>;   // count, scale, flip, below, small

namespace {

void byIndex(fl_constant_list &list, const Numbers &n) {
    uint32_t count = n[0];
    int32_t below = n[3];
    __fp16 small = n[4];
    uint8_t flip = n[2] != 0;
    list.set(0, "", &count, sizeof count);
    list.set(1, "", &n[1], sizeof n[1]);
    list.set(2, "", &flip, sizeof flip);
    list.set(3, "", &below, sizeof below);
    list.set(4, "", &small, sizeof small);
}

void byName(fl_constant_list &list, const Numbers &n) {
    uint32_t count = n[0];
    int32_t below = n[3];
    __fp16 small = n[4];
    uint8_t flip = n[2] != 0;
    list.set(SIZE_MAX, "count", &count, sizeof count);
    list.set(SIZE_MAX, "scale", &n[1], sizeof n[1]);
    list.set(SIZE_MAX, "flip", &flip, sizeof flip);
    list.set(SIZE_MAX, "below", &below, sizeof below);
    list.set(SIZE_MAX, "small", &small, sizeof small);
}

}

int main(int argc, char **argv) {
    std::ifstream file(argc == 2 ? argv[1] : "", std::ios::binary);
    std::vector<char> bytes((std::istreambuf_iterator<char>(file)), {});
    Indium::init(nullptr, 0, false);
    if (bytes.empty() || Indium::copyAllDevices().empty()) { std::fprintf(stderr, "no library or no Vulkan device\n"); return 2; }
    int wrong = 0;
    {
        auto device = Indium::createSystemDefaultDevice();
        std::atomic<bool> polling { true };
        std::thread poll([&] { while (polling) device->pollEvents(100000000); });
        auto queue = device->newCommandQueue();
        auto library = device->newLibrary(bytes.data(), bytes.size());
        // what the kernel writes that is made with LIST now
        auto check = [&](const std::string &what, const fl_constant_list &list, const Numbers &want) {
            std::vector<Indium::FunctionConstantValue> values;
            for (auto &c : list.all) { Indium::FunctionConstantValue v; v.index = c.index; v.name = c.name; v.bytes = c.bytes; values.push_back(v); }
            auto function = library ? library->newFunction("constants", values) : nullptr;
            auto pipeline = function ? device->newComputePipelineState(function) : nullptr;
            Numbers got; got.fill(-1);
            if (pipeline) {
                auto out = device->newBuffer(got.data(), sizeof got, Indium::ResourceOptions::StorageModeShared);
                auto commands = queue->commandBuffer();
                auto encoder = commands->computeCommandEncoder();
                encoder->setComputePipelineState(pipeline);
                encoder->setBuffer(out, 0, 0);
                encoder->dispatchThreadgroups(Indium::Size { 1, 1, 1 }, Indium::Size { 1, 1, 1 });
                encoder->endEncoding();
                commands->commit();
                commands->waitUntilCompleted();
                std::copy_n(static_cast<const float *>(out->contents()), got.size(), got.begin());
            }
            std::string numbers;
            for (size_t i = 0; i < got.size(); ++i) numbers += " " + std::to_string(got[i]) + (got[i] == want[i] ? "" : " (not " + std::to_string(want[i]) + ")");
            std::printf("%s: %s\n", what.c_str(), got == want ? "right" : ("wrong:" + numbers).c_str());
            wrong += got != want;
        };
        const Numbers one { 1, 1.5f, 0, -1, 0.25f }, two { 2, 2.5f, 1, -2, 0.5f }, three { 3, 3.5f, 0, -3, 0.75f };
        const std::pair<const char *, void (*)(fl_constant_list &, const Numbers &)> ways[] = { { "by index", byIndex }, { "by name", byName } };
        for (auto &[name, set] : ways) {
            fl_constant_list list;
            set(list, one); check(std::string("one, ") + name, list, one);
            set(list, two); check(std::string("two, ") + name, list, two);
            set(list, three); check(std::string("three, ") + name, list, three);
            const uint32_t count = 9;
            if (set == byIndex) list.set(0, "", &count, sizeof count); else list.set(SIZE_MAX, "count", &count, sizeof count);
            check(std::string("one of five set again, ") + name, list, { 9, 3.5f, 0, -3, 0.75f });
            fl_constant_list copy = list;
            set(copy, two); check(std::string("a copy that goes its own way, ") + name, copy, two);
            check(std::string("and the list it is from, ") + name, list, { 9, 3.5f, 0, -3, 0.75f });
            list.reset(); set(list, one); check(std::string("after reset, ") + name, list, one);
        }
        {   // the index counts, whichever came last
            fl_constant_list list; byName(list, one); byIndex(list, two); check("by name, then by index", list, two);
            list.reset(); byIndex(list, two); byName(list, one); check("by index, then by name", list, two);
            byIndex(list, three); check("and by index once more", list, three);
            list.reset(); byName(list, one); const uint32_t count = 9; list.set(0, "", &count, sizeof count); byName(list, two);
            check("one by index, the others by name", list, { 9, 2.5f, 1, -2, 0.5f });
        }
        polling = false;
        device->wakeupEventLoop();
        poll.join();
    }
    Indium::finit();
    return wrong ? 1 : 0;
}
