// What an app has set on one MTLFunctionConstantValues, which has no public getters (FLIndiumMetal.mm). An app may use the object
// again for the next variant of a shader: a constant that is set once more has its new value, and reset takes all away. Where one
// constant is set by its index and by its name, the index counts, whichever came last (asked of Apple's own object): the
// translator takes the first that fits, so those with an index stand in front.
// msl/tests/constant-list.cpp makes kernels with it and compares what they write.
#pragma once
#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

struct fl_constant {
    size_t index;   // SIZE_MAX: it was set by its name
    std::string name;
    std::vector<uint8_t> bytes;
};

struct fl_constant_list {
    std::vector<fl_constant> all;
    void set(size_t index, const char *name, const void *bytes, size_t size) {
        fl_constant c { index, name ? name : "", { (const uint8_t *)bytes, (const uint8_t *)bytes + size } };
        auto same = std::find_if(all.begin(), all.end(), [&](const fl_constant &b) { return b.index == index && b.name == c.name; });
        if (same != all.end()) *same = c;
        else all.insert(index == SIZE_MAX ? all.end() : std::find_if(all.begin(), all.end(), [](const fl_constant &b) { return b.index == SIZE_MAX; }), c);
    }
    void reset() { all.clear(); }
};
