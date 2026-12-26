#include <metal_stdlib>
using namespace metal;

// Kernels that are refused today, or were. Refused is seen (the app gets no function); a wrong value is not. test_kernel_values.py lets
// each of these be refused or right, and nothing between.
struct Item {
    float4 color;
    float at;
    int next;
};
#define SEARCH const device Item *items [[buffer(0)]], constant int &count [[buffer(1)]], device float4 *out [[buffer(2)]], uint i [[thread_position_in_grid]]
#define NOT_THERE float4(-1.0f, float(i), 0.0f, 1.0f)

// a pointer that stays empty when nothing is found
kernel void search_keeps_a_pointer(SEARCH) {
    const device Item *found = nullptr;
    for (int k = 0; k < count; ++k) {
        if (items[k].at == float(i)) { found = &items[k]; break; }
    }
    out[i] = found ? found->color : NOT_THERE;
}

// the value itself, read through the pointer of the element that was found
kernel void search_keeps_the_value(SEARCH) {
    float4 c = NOT_THERE;
    for (int k = 0; k < count; ++k) {
        if (items[k].at == float(i)) { c = items[k].color; break; }
    }
    out[i] = c;
}

// a pointer that goes along with the loop
kernel void search_steps_a_pointer(SEARCH) {
    const device Item *p = items;
    int k = 0;
    for (; k < count; ++k, ++p) {
        if (p->at == float(i)) break;
    }
    out[i] = k < count ? p->color : NOT_THERE;
}

// the next element comes from memory
kernel void search_follows_a_list(SEARCH) {
    int k = 0;
    while (k >= 0 && items[k].at != float(i)) k = items[k].next;
    out[i] = k >= 0 ? items[k].color : NOT_THERE;
}
