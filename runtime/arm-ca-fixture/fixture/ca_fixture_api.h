/* ABI recovered from the pinned 23F77 QuartzCore; see clips/api-evidence.json.
 * Private ABI, fixture only. No raw-address calls. ARC required. */
#import <Foundation/Foundation.h>
#import <QuartzCore/QuartzCore.h>
#import <mach/mach.h>
#include <stdbool.h>

typedef CFTypeRef CVRenderBuffer;
typedef struct {
    bool (*start)(void);
    bool (*isRunning)(void);
    mach_port_t (*serverPort)(CFStringRef);
    CVRenderBuffer (*createBuffer)(size_t, size_t);
    CFTypeID (*bufferType)(void);
    size_t (*width)(CVRenderBuffer);
    size_t (*height)(CVRenderBuffer);
    size_t (*rowBytes)(CVRenderBuffer);
    size_t (*dataSize)(CVRenderBuffer);
    void *(*data)(CVRenderBuffer);
    /* x4/x5 are signed 32-bit render offsets, NOT dimensions or flags.
     * Only zero offsets are used. x2 is the actual CALayer ObjC object;
     * QuartzCore itself converts it to its render-layer id. */
    bool (*renderLayer)(mach_port_t, uint32_t, CALayer *, CFTypeRef, int, int);
} CVCAAPI;

@interface CVCAContext : NSObject
+ (instancetype)remoteContextWithOptions:(NSDictionary *)options;
@property(nonatomic, strong) CALayer *layer;
@property(nonatomic, readonly) uint32_t contextId;
- (void)invalidate;
@end

@interface CVWindowServerDisplay : NSObject
@property(nonatomic, readonly) NSString *name;
@property(nonatomic) BOOL disablesUpdates;
- (void)invalidate;
@end
@interface CVVirtualDisplay : CVWindowServerDisplay
- (instancetype)initWithOptions:(NSDictionary *)options;
@end
@interface CVWindowServer : NSObject
+ (instancetype)serverIfRunning;
+ (instancetype)serverWithOptions:(NSDictionary *)options;
@property(nonatomic, readonly) NSArray *displays;
- (void)addDisplay:(CVWindowServerDisplay *)display;
- (void)removeDisplay:(CVWindowServerDisplay *)display;
@end
