/* A piece that is linked into several of our libraries does its work once in a process.
 *
 * An app's extension loads two of them: FrostlineXPCServiceRole.dylib and, because it may have a screen, FrostlineHostedTree.dylib.
 * Every copy exports the same mark, and dlsym(RTLD_DEFAULT) finds the one of the library that dyld loaded first: the copy that finds
 * its own mark works, the others stay silent. */
#ifndef FL_FIRST_COPY_H
#define FL_FIRST_COPY_H
#include <dlfcn.h>

#define FL_FIRST_COPY(mark)                                                        \
    __attribute__((used, visibility("default"))) char mark = 1;                   \
    static int fl_first_copy(void) {                                              \
        void *first = dlsym(RTLD_DEFAULT, #mark);                                 \
        return !first || first == (void *)&mark;                                  \
    }

#endif
