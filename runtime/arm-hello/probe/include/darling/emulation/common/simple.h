// arm-hello native probe: Darling's __simple_fprintf, for Linux
#include <stdio.h>
#define __simple_fprintf(fd, ...) dprintf((fd), __VA_ARGS__)
