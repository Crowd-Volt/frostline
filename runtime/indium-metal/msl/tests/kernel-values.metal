// Small kernels that test_kernel_values.py runs and whose every value it knows. Each looks at one thing flmslc.py and Iridium promise.
#include <metal_stdlib>
using namespace metal;

// 16-bit types are computed wide and stay 16 bits in memory: the fields' places and the neighbours' bytes show it.
struct Narrow {
    half a;
    ushort b;
    short c;
    uchar d;
    half2 e;
};

kernel void narrow_fields(device Narrow *items [[buffer(0)]], device float *sums [[buffer(1)]], uint i [[thread_position_in_grid]]) {
    device Narrow &n = items[i];
    sums[i] = float(n.a) + float(n.b) + float(n.c) + float(n.d) + n.e.x * n.e.y;
    n.a = n.a * 2.0h;
    n.c = short(-n.c);
    n.e = n.e.yx;
}

// Every thread writes its value to the group's memory, all wait, then each reads its neighbour's.
kernel void group_memory(const device uint *in [[buffer(0)]], device uint *out [[buffer(1)]], threadgroup uint *shared [[threadgroup(0)]],
                         uint i [[thread_position_in_grid]], uint at [[thread_position_in_threadgroup]],
                         uint count [[threads_per_threadgroup]]) {
    shared[at] = in[i] * 3u;
    threadgroup_barrier(mem_flags::mem_threadgroup);
    out[i] = shared[(at + 1u) % count];
}

// A grid that is no multiple of the group: the last group is smaller, and no thread runs beside the grid.
kernel void uneven_grid(device uint4 *seen [[buffer(0)]], device atomic_uint *ran [[buffer(1)]], uint i [[thread_position_in_grid]],
                        uint group [[threadgroup_position_in_grid]], uint at [[thread_position_in_threadgroup]],
                        uint count [[threads_per_threadgroup]]) {
    seen[i] = uint4(i, group, at, count);
    atomic_fetch_add_explicit(ran, 1u, memory_order_relaxed);
}

// A switch with a fall-through and a default inside a loop that ends early.
kernel void branches(const device int *in [[buffer(0)]], device int *out [[buffer(1)]], uint i [[thread_position_in_grid]]) {
    int x = in[i], steps = 0;
    while (x > 1) {
        if (++steps > 9) {
            steps = -1;
            break;
        }
        switch (x & 3) {
            case 1: x += 2;   // falls through
            case 3: x = (x - 1) / 2; break;
            case 2: x /= 2; break;
            default: x /= 4; break;
        }
    }
    out[i] = steps;
}

// A comparison picks the element of a vector: the compiler leaves the index a boolean, for the read and for the write.
kernel void index_by_a_comparison(const device float3 *in [[buffer(0)]], device float3 *out [[buffer(1)]], uint i [[thread_position_in_grid]]) {
    float2 v = in[i].xy;
    bool second = in[i].z > 0.5f;
    out[i].x = v[second];
    v[second] = 9.0f;
    out[i].yz = v;
}

// Columns first, a float3 takes 16 bytes, and matrix times vector is not vector times matrix.
struct Turn {
    float3x3 m;
    float3 v;
    float s;
};

struct Stop {
    float4 color;
    float at;
};

// A gradient looks for its colours with a pointer that it steps. The loop has two ways out: the next stop is far enough, or no stop is left.
kernel void gradient(constant Stop *stops [[buffer(0)]], constant int &count [[buffer(1)]], device float4 *out [[buffer(2)]],
                     uint i [[thread_position_in_grid]]) {
    float x = float(i);
    constant Stop *stop = stops;
    int left = count - 2;
    while (left > 0 && x > stop[1].at) { ++stop; --left; }
    out[i] = mix(stop[0].color, stop[1].color, saturate((x - stop[0].at) / (stop[1].at - stop[0].at)));
}

kernel void matrices(const device Turn *in [[buffer(0)]], device packed_float3 *out [[buffer(1)]], uint i [[thread_position_in_grid]]) {
    out[2 * i] = in[i].m * in[i].v * in[i].s;
    out[2 * i + 1] = in[i].v * in[i].m;
}

kernel void rounding(const device float *in [[buffer(0)]], device float4 *out [[buffer(1)]], uint i [[thread_position_in_grid]]) {
    out[i] = float4(round(in[i]), rint(in[i]), trunc(in[i]), floor(in[i]));
}

kernel void bits(const device uint *in [[buffer(0)]], device uint4 *out [[buffer(1)]], uint i [[thread_position_in_grid]]) {
    out[i] = uint4(popcount(in[i]), clz(in[i]), reverse_bits(in[i]), extract_bits(in[i], 5u, 9u));
}
