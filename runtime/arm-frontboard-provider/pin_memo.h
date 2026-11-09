/* Lab 4 L4-0070: memoized pin lookups for the per-frame owned path (DisplayHost only).
 *
 * MEASURED (lab 4, Wikipedia Explore scroll): every presented frame ran two owned scene captures (1.2 ms each)
 * plus the renderer's pin checks. Each pinned getter call re-ran dladdr() (a linear dyld_sim image walk under
 * Darling) and built two NSMethodSignatures. Those results cannot change for the same inputs:
 *   - dladdr of an address inside a loaded image is fixed while that image stays mapped; the images checked here
 *     (FrontBoardServices, QuartzCore, UIKit and other Objective-C images) are never unloaded by this process;
 *   - a signature comparison for (receiver class, selector, wanted types) is fixed while the resolved IMP is.
 * So only POSITIVE results are memoized, and the signature memo is keyed by the IMP that
 * class_getMethodImplementation resolves on every call: a swizzled, replaced or newly forwarded method resolves
 * a different IMP, misses the memo and is checked in full again. Negative results are never memoized.
 * Every pin (image hash, IMP offset, base-class origin, types) is still compared on every call. */
#ifndef CV_PIN_MEMO_H
#define CV_PIN_MEMO_H
#include <dlfcn.h>
#include <pthread.h>
#include <objc/runtime.h>
#include <objc/message.h>
static pthread_mutex_t cvPinMemoLock=PTHREAD_MUTEX_INITIALIZER;
#define CV_PIN_MEMO_SLOTS 1024u
static struct { const void *addr; Dl_info info; } cvDlMemo[CV_PIN_MEMO_SLOTS];
static struct { Class cls; SEL sel; const char *types; IMP imp; } cvSigMemo[CV_PIN_MEMO_SLOTS];
static inline unsigned cvPinHash(uintptr_t a, uintptr_t b) {
    uint64_t h=(uint64_t)a*0x9e3779b97f4a7c15ull ^ (uint64_t)b*0xc2b2ae3d27d4eb4full; return (unsigned)(h>>40)&(CV_PIN_MEMO_SLOTS-1);
}
static int cvMemoDladdr(const void *addr, Dl_info *info) {
    if (!addr || !info) return dladdr(addr,info);
    unsigned h=cvPinHash((uintptr_t)addr,0);
    pthread_mutex_lock(&cvPinMemoLock);
    for (unsigned k=0;k<8;k++) { unsigned s=(h+k)&(CV_PIN_MEMO_SLOTS-1);
        if (cvDlMemo[s].addr==addr) { *info=cvDlMemo[s].info; pthread_mutex_unlock(&cvPinMemoLock); return 1; }
        if (!cvDlMemo[s].addr) break; }
    pthread_mutex_unlock(&cvPinMemoLock);
    Dl_info fresh={0}; int ok=dladdr(addr,&fresh);
    if (ok && fresh.dli_fbase) {
        pthread_mutex_lock(&cvPinMemoLock);
        for (unsigned k=0;k<8;k++) { unsigned s=(h+k)&(CV_PIN_MEMO_SLOTS-1);
            if (!cvDlMemo[s].addr) { cvDlMemo[s].info=fresh; cvDlMemo[s].addr=addr; break; } }
        pthread_mutex_unlock(&cvPinMemoLock);
    }
    *info=fresh; return ok;
}
/* Returns YES when (class, sel, types) was verified before for the IMP that resolves NOW. */
static BOOL cvSigMemoHit(id object, SEL sel, const char *types, IMP *impOut) {
    Class cls=object ? object_getClass(object) : Nil; IMP imp=cls ? class_getMethodImplementation(cls,sel) : NULL;
    *impOut=imp;
    if (!imp || imp==(IMP)_objc_msgForward) return NO;
    unsigned h=cvPinHash((uintptr_t)cls,(uintptr_t)sel);BOOL hit=NO;
    pthread_mutex_lock(&cvPinMemoLock);
    for (unsigned k=0;k<8;k++) { unsigned s=(h+k)&(CV_PIN_MEMO_SLOTS-1);
        if (cvSigMemo[s].cls==cls && cvSigMemo[s].sel==sel && cvSigMemo[s].types==types) { hit=cvSigMemo[s].imp==imp; break; }
        if (!cvSigMemo[s].cls) break; }
    pthread_mutex_unlock(&cvPinMemoLock);
    return hit;
}
static void cvSigMemoStore(id object, SEL sel, const char *types, IMP imp) {
    Class cls=object ? object_getClass(object) : Nil;
    if (!cls || !imp || imp==(IMP)_objc_msgForward || class_getMethodImplementation(cls,sel)!=imp) return;
    unsigned h=cvPinHash((uintptr_t)cls,(uintptr_t)sel);
    pthread_mutex_lock(&cvPinMemoLock);
    for (unsigned k=0;k<8;k++) { unsigned s=(h+k)&(CV_PIN_MEMO_SLOTS-1);
        if (!cvSigMemo[s].cls || (cvSigMemo[s].cls==cls && cvSigMemo[s].sel==sel && cvSigMemo[s].types==types)) {
            cvSigMemo[s].sel=sel; cvSigMemo[s].types=types; cvSigMemo[s].imp=imp; cvSigMemo[s].cls=cls; break; } }
    pthread_mutex_unlock(&cvPinMemoLock);
}
#endif
