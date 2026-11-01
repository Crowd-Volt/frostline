/* Source proposal only. No FrontBoard ACK/presentation implementation. */
#import <Foundation/Foundation.h>
#import <QuartzCore/QuartzCore.h>
#import "provider_bridge.h"
#import "cv_client_settings_consumer.h"
NS_ASSUME_NONNULL_BEGIN
/* The native owner holds its actual lease/admission retirement lock, validates
 * the full independently captured child audit + generation + mmap/FD identity,
 * calls copy exactly once synchronously, and returns its result. No Apple call
 * occurs inside copy. Never retain/schedule it. Mappings remain until exit.
 * A boolean assertion or an app-supplied resource is NOT this owner contract. */
typedef int (^CVGCAWithLease)(const struct cv_provider_resource *expected,
    audit_token_t child, int (^copy)(const struct cv_provider_resource *live));
@interface CVGenuineCAOutput : NSObject
- (instancetype)init NS_UNAVAILABLE;
+ (instancetype)new NS_UNAVAILABLE;
/* Fresh dedicated provider only; before child creation and any concurrent CA
 * use. Process-private cached local selection forbids a fork-only app child:
 * app needs fresh exec, sanitized env, and genuine remote RegisterClient.
 * Sets CA_FORCE_LOCAL_SERVER only around initialization, removes it on every
 * path; refuses preexisting flag/server. Any init refusal is fatal to this
 * fresh provider. Returns after server+display readiness only: no host context,
 * buffer, layer attachment or FrontBoard is needed. This API neither launches
 * an app nor changes bootstrap. */
- (nullable instancetype)initWithPinnedQuartzCore:(NSString *)path
    width:(uint32_t)width height:(uint32_t)height error:(NSError **)error;
/* Borrowed genuine endpoint, owned receive right NEVER destroy/receive from.
 * Owner publishes COPY_SEND via existing exact com.apple.CARenderServer route.
 * Do NOT start ca_main on this port. Keep this object alive through teardown. */
@property(nonatomic, readonly) mach_port_t borrowedServerPort;
/* Actual virtual-display getters, not the old hardcoded LCD record. All BKS,
 * CADisplay, UIS/lease records must agree with this before app admission. */
@property(nonatomic, readonly, copy) NSDictionary *displaySnapshot;
/* Diagnostic preparation only. Preserves every incoming record and ordinal;
 * verifies numeric token construction. Does not attach, set geometry, reorder,
 * commit, manufacture authoritative rights, or interpret renderID as a seed. */
- (nullable NSArray<NSDictionary *> *)prepareNumericReferences:
    (const CVSceneLayerRecord *)records count:(NSUInteger)count error:(NSError **)error;
/* Deliberately unimplemented: root/renderID, geometry and remote commit/seed
 * completion are unmeasured. Caller must propagate ENOTSUP, never nil ACK. */
- (BOOL)attachSceneLayers:(id)genuineSettings error:(NSError **)error;
/* Only a genuine provider-owned CALayer tree, or independent fixture tree.
 * Uses its own remote CAContext. Never pass an app object/snapshot or foreign
 * contextId to renderLayer. Caller supplies a fixed monotonic deadline; native
 * supervisor MUST kill this owned process by <=30s if private sync/RPC hangs.
 * One flush + synchronize + render, no retries/sleeps. Host synchronize orders
 * OUR context only; it does not establish a foreign application's commit fence.
 * First visible readback may establish baseline (requireChanged:NO); an actual
 * mutation acceptance needs requireChanged:YES and unequal real bytes. Identical
 * or blank output does not get copied. Result always presentation_passed:NO. */
- (nullable NSDictionary *)renderOwnedRoot:(CALayer *)root
    expected:(const struct cv_provider_resource *)resource child:(audit_token_t)child
    withLease:(CVGCAWithLease)withLease requireChanged:(BOOL)requireChanged
    deadlineNS:(uint64_t)deadline error:(NSError **)error;
@end
NS_ASSUME_NONNULL_END
