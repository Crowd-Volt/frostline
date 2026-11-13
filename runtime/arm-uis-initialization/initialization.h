#import <Foundation/Foundation.h>
#import <CoreGraphics/CoreGraphics.h>
#import <mach/message.h>

NS_ASSUME_NONNULL_BEGIN

/* Source-only fixture for the pinned UIKitServices/BoardServices protocol.
 * The caller supplies an audit token obtained independently from its actual
 * owned child/task, never from an RPC dictionary or an assumed PID. The caller
 * must authenticate the loaded frameworks and keep the finite child lifetime.
 * This target produces initialization configuration only. It creates no RBS
 * identity, foreground assertion, scene, window, input event or semantic ack.
 */
@interface ArmUISInitializationTarget : NSObject

- (nullable instancetype)initWithOwnedChildAuditToken:(audit_token_t)token
                                  framebufferPixels:(CGSize)pixels
                                              scale:(CGFloat)scale
                             freshProviderNamespace:(BOOL)fresh
                                           evidence:(void (^)(NSDictionary *record))evidence
                                              error:(NSError * _Nullable * _Nullable)error;

/* Accepts a genuine BSServiceConnection object from the library's server-side
 * listener, not an xpc_connection_t. Configures its genuine interface/coder and
 * this target; the caller still owns listener adoption and connection activate.
 * One target admits exactly one independently authenticated child connection.
 */
- (BOOL)configureAcceptedConnection:(id)connection
                             error:(NSError * _Nullable * _Nullable)error;

/* Exact selector and completion signature of the pinned
 * UISApplicationSupportXPCServerInterface. UIKitCore normally passes nil. */
- (void)initializeClientWithParameters:(nullable id)parameters
                           completion:(void (^)(id _Nullable context,
                                                NSError * _Nullable error))completion;

- (void)invalidate;

/* lab 3 v75 (L3-0387): give the produced context the identity token of the scene the host will create
 * (UISMutableApplicationInitializationContext setDefaultSceneToken:, the genuine setter), before any client request.
 * Returns nil when applied, else the reason (the context is then unchanged). */
- (nullable NSString *)applyDefaultSceneToken:(id)token;

@end

NS_ASSUME_NONNULL_END
