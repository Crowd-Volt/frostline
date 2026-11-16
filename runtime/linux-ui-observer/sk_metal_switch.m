// lab 3 v61 L3-0332: SpriteKit's Metal switch follows the device (embedded in /bin/LinuxUIObserver.dylib, app child). SpriteKit decides once per process
// (SKGetShouldEnableMetal, a dispatch_once) whether it renders with Metal: the user default SKDefaults.enableMetal (default
// YES) and not "prefers OpenGL". SceneKit's OpenGL renderer asks for its overlay renderer with +[SKSCNRenderer
// rendererWithContext:options:], which sets "prefers OpenGL" and then returns nil whenever that decision already said Metal.
// An app that touches SpriteKit before SceneKit's first overlay draw (Bananas builds its SKScene HUD first) fixed the
// decision at Metal, so the overlay renderer was nil on every frame: the overlay SKScene never updated (no actions, no
// sounds, no HUD). A device whose SpriteKit has no Metal device (MTLCreateSystemDefaultDevice() == nil: SpriteKit draws
// with OpenGL there anyway) registers SKDefaults.enableMetal = NO in the registration domain, the lowest one: an app's
// own SKDefaults still wins. FROSTLINE_SK_METAL_SWITCH=off is the kill switch.
#import <Foundation/Foundation.h>
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

__attribute__((constructor)) static void fl_sk_metal_switch_init(void) {
    const char *k = getenv("FROSTLINE_SK_METAL_SWITCH");
    if (k && !strcmp(k, "off")) return;
    if (!dlopen("/System/Library/Frameworks/SpriteKit.framework/SpriteKit", RTLD_NOLOAD | RTLD_LAZY)) return;   // no SpriteKit in this app
    // lab 3 v115: under the Indium Metal layer, Metal.framework's own MTLCreateSystemDefaultDevice() stays nil but SpriteKit's
    // call is answered by the layer (scope=all): ask the layer first, without creating the device (an initialiser runs this).
    int (*provides)(const char *) = (int (*)(const char *))dlsym(RTLD_DEFAULT, "FLIndiumMetalProvidesDevice");
    if (provides && provides("/System/Library/Frameworks/SpriteKit.framework/SpriteKit")) {
        fprintf(stderr, "frostline-sk-metal-switch: the Indium Metal layer gives SpriteKit a Metal device; SKDefaults unchanged\n");
        return;
    }
    void *mtl = dlopen("/System/Library/Frameworks/Metal.framework/Metal", RTLD_LAZY);
    id (*create)(void) = mtl ? (id (*)(void))dlsym(mtl, "MTLCreateSystemDefaultDevice") : NULL;
    @autoreleasepool {
        id dev = create ? create() : nil;
        if (dev) { fprintf(stderr, "frostline-sk-metal-switch: SpriteKit has a Metal device; SKDefaults unchanged\n"); return; }
        NSDictionary *own = [[NSUserDefaults standardUserDefaults] dictionaryForKey:@"SKDefaults"];
        if (own[@"enableMetal"]) { fprintf(stderr, "frostline-sk-metal-switch: the app sets SKDefaults.enableMetal; unchanged\n"); return; }
        [[NSUserDefaults standardUserDefaults] registerDefaults:@{@"SKDefaults": @{@"enableMetal": @NO}}];
        fprintf(stderr, "frostline-sk-metal-switch: SpriteKit has no Metal device: SKDefaults.enableMetal = NO (registration domain)\n");
    }
}
