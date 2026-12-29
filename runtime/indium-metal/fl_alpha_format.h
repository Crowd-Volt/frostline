// Metal's A8Unorm: one byte a texel, read as (0, 0, 0, a). Vulkan has no such format here (lavapipe lacks VK_FORMAT_A8_UNORM_KHR), so an A8
// texture is stored as R8Unorm, the same byte, and read through channels that say where each value comes from. A texture and a view must agree
// on that: a view that names A8 itself has no Vulkan format, and every read of it gave alpha 1 whatever the byte was.
// The numbers are Metal's own and Indium's: formats A8Unorm 1, R8Unorm 10; channels Zero 0, One 1, Red 2, Green 3, Blue 4, Alpha 5.
#pragma once
#include <stdbool.h>
#include <stddef.h>

enum { FL_FORMAT_A8 = 1, FL_FORMAT_R8 = 10 };

// FORMAT with the channels CH that the app chose -> the format that is stored; CH become the channels to read the stored one with
static inline size_t fl_stored_format(size_t format, unsigned char ch[4]) {
    if (format != FL_FORMAT_A8) return format;
    for (int i = 0; i < 4; i++) ch[i] = ch[i] == 5 ? 2 : ch[i] >= 2 && ch[i] <= 4 ? 0 : ch[i];
    return FL_FORMAT_R8;
}
// a view of FORMAT over a texture of the format OF needs channels of its own: they are not those that OF is read with
static inline bool fl_view_has_channels(size_t format, size_t of) { return (format == FL_FORMAT_A8) != (of == FL_FORMAT_A8) || format == FL_FORMAT_A8; }
