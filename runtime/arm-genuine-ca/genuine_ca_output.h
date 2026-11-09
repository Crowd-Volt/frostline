/* Source proposal only. No FrontBoard ACK/presentation implementation. */
#import <Foundation/Foundation.h>
#import <QuartzCore/QuartzCore.h>
#import "provider_bridge.h"
#include "owned_portrait_policy.h"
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
/* L4-0027 frame pacing (FROSTLINE_FRAME_PACING=damage|diag): YES when the next hosted sample should render: a hosted
 * or host CA context has a new changed seed, the last render changed pixels (animations settle), or 1 s passed. */
- (BOOL)pacingWantsFrame;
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
/* Default OFF: caller must explicitly opt in for this first visible frame in a
 * fresh, trusted private provider and authenticated child/scene scope. Pass the
 * ordered C records AFTER genuine audited FBS settings decode, never diagnostic
 * JSON. The caller must establish that this is one viewport-aligned CA layer:
 * CVSceneLayerRecord alone carries no layer type, transform or scene identity.
 * Accepts exactly one nonzero contextID at finite level 0; preserves full32/64
 * IDs and ordinal 0. All other counts/levels are refused, never filtered.
 *
 * Builds only an unpainted provider root + genuine numeric CALayerHost using
 * actual retained display bounds/scale. The existing renderOwnedRoot method
 * owns context, render, buffer, validation and lease-protected RGBA copy.
 * One first nonblank readback can establish the baseline; this method supplies
 * no producer freshness/fence proof. Host synchronize orders our context only.
 * Caller retains producer root/readiness through copy; renderID is provenance,
 * not a seed/fence or a parameter to CALayerHost. No arbitrary server PID/context
 * ownership, routing/security parity, FBS completion, app presentation, mutation,
 * continuous presentation or input support is established. After a no-copy
 * blank/unchanged readback (ENODATA/EAGAIN), only a LATER accepted genuine FBS
 * diff may trigger another call with the SAME immutable tuple/child/generation.
 * The module cannot authenticate that event: the caller owns that admission.
 * No polling, blind retries, rebinding or synthetic ACK. One successful copy is
 * terminal; other failures require provider retirement.
 * The owner invokes this OUTSIDE its copy/retirement lock; withLease acquires
 * that lock only for the existing synchronous C copy callback. */
- (nullable NSDictionary *)renderFirstHostedSceneFrame:(const CVSceneLayerRecord *)records
    count:(NSUInteger)count enabled:(BOOL)enabled
    expected:(const struct cv_provider_resource *)resource child:(audit_token_t)child
    withLease:(CVGCAWithLease)withLease deadlineNS:(uint64_t)deadline error:(NSError **)error;
/* Default OFF: one finite later snapshot, ONLY after this object's genuine
 * renderFirstHostedSceneFrame succeeded. The first API remains one-copy terminal.
 * Same exactly-one ordered CID/full64 renderID/level-0 record, full child audit,
 * generation, resource/viewport and retained own root/context; no new namespace,
 * rebinding or root creation. renderID stays provenance, never a fence: numeric
 * CALayerHost follows that context's current server root, which is not verified
 * against the supplied renderID. Caller retains the latest accepted genuine FBS
 * snapshot, authenticates the scene and live audit/lease, and schedules only a
 * finite set of later samples. Pass the SAME actual owner lease/retirement gate;
 * callback object identity is not evidence of ownership. No timer/retry/loop.
 * Existing renderOwnedRoot(requireChanged:YES) alone renders/validates/copies.
 * Its blank/unchanged readback gate returns ENODATA/EAGAIN with no destination
 * copy; only a later owner-scheduled sample may try again. Every other admitted
 * failure/exception retires this update path. Disabled/busy calls do not consume
 * it. Concurrent first/update calls are refused. No foreign commit fence, PID
 * ownership, producer-root renderID verification, app presentation, continuous
 * display or input claim follows from changed readback. Owner calls outside its
 * lease lock and spans ALL private calls with its existing 25s kernel watchdog;
 * cooperative deadline must be live and <=25s, external hard stop <=30s. */
- (nullable NSDictionary *)renderNextHostedSceneFrame:(const CVSceneLayerRecord *)records
    count:(NSUInteger)count enabled:(BOOL)enabled
    expected:(const struct cv_provider_resource *)resource child:(audit_token_t)child
    withLease:(CVGCAWithLease)withLease deadlineNS:(uint64_t)deadline error:(NSError **)error;
/* Default OFF. One current-scene snapshot per finite owner clock, after a
 * successful first API copy on this output and the ORIGINAL resource/full child
 * audit/generation/viewport. A validated enabled call irreversibly enters current
 * scene mode and retires immutable-next mode; first stays terminal. Current mode
 * alone can privately bind a new transparent provider root + numeric CALayerHost
 * for the latest actual CID/full64 renderID/level-0 tuple, using the SAME server,
 * display, own CAContext, buffer and last-copied BGRA baseline. Public generic
 * root/generation guards remain enforced; no first/next replacement backdoor.
 *
 * Caller MUST run on the SAME actual BS queue that applies genuine audited FBS
 * diffs, keep applying them through empty/unsupported periods, retain the latest
 * accepted snapshot/epoch, and validate it before/after rendering and inside the
 * live owner lease. Caller rejects non-CA, keyboard or non-viewport geometry with
 * ENOTSUP: CVSceneLayerRecord contains NO kind/geometry/epoch proof. No HID token
 * is rendering input. Pass all actual ordered records, never filter/sort.
 * count 0 (records may be NULL): ENODATA, no render/lease/copy. count >1, zero CID,
 * nonfinite/nonzero level: ENOTSUP, no render/lease/copy. These absence/shape
 * results permit ONLY a later finite owner clock observing actual new settings.
 * Actual blank/unchanged readback ENODATA/EAGAIN also makes no destination copy.
 * Other admitted errors/exceptions (including child/resource/lease/deadline/bind
 * failures) retire current mode. Admitted NSError.userInfo records
 * current_scene_snapshot_retryable / current_scene_snapshot_lane_retired, so an
 * owner-lease ENODATA/EAGAIN cannot masquerade as a recoverable readback gate.
 * Disabled/busy/before-first refusals do not enter
 * it. On bind failure retain both roots, retire, never claim rollback or copy.
 * No loop/retry/timer here. Changed raw bytes and namespace presence prove no
 * latest foreign commit fence, server PID ownership, foreign root renderID,
 * app presentation, continuous display, ACK or input support. The copy result
 * retains those false claims. Invoke outside the copy/retirement lock with a
 * live <=20s monotonic deadline; owner spans ALL private calls with its existing
 * 25s kernel hard watchdog and independently enforces <=30s process hard stop. */
- (nullable NSDictionary *)renderCurrentSceneSnapshot:(const CVSceneLayerRecord * _Nullable)records
    count:(NSUInteger)count enabled:(BOOL)enabled
    expected:(const struct cv_provider_resource *)resource child:(audit_token_t)child
    withLease:(CVGCAWithLease)withLease deadlineNS:(uint64_t)deadline error:(NSError **)error;
/* Default OFF. NEW explicit provider policy owned_portrait_identity_v1, not an
 * inherited UIKit/SpringBoard presentation policy or parity claim. Enter only
 * after this object's REAL first hosted copy, on the same original resource,
 * full child audit/generation, own CAContext/buffer/display and copied baseline.
 * An admitted enabled call irreversibly reserves the existing current lane for
 * this API, including recoverable unsupported/empty sets. Legacy current/next/
 * first/public generic root calls cannot escape it. No public root backdoor.
 *
 * Caller supplies BOTH current actual FBS scene frame/bounds/orientation and
 * every typed ordered record at the SAME nonzero settings/snapshot epoch. No
 * display-to-scene geometry substitution is performed. For actual app admission,
 * owner independently observes genuine getters/provenance, authenticates scene
 * identity + full audit + original FD/inode/mmap/generation under its actual
 * lease, and compares ALL records and geometry/epoch before/after rendering and
 * INSIDE the one C copy gate. No Apple calls under that lock. Epoch is an owner
 * sequence value, NOT producer freshness or a fence. Fixture geometry is explicit
 * controlled test data and establishes no app geometry. Never use diagnostic
 * JSON/historical CIDs as input. Caller retains producer roots through copy.
 *
 * v1 requires policy=1, flags=0, scene frame AND bounds=(0,0,width,height),
 * orientation1, scale1 and explicit scene/layer identity transforms. Every
 * actual layer must be type1, CA, nonkeyboard, alignment0, nonzero CID, finite
 * level and ordinal=index. count<=8, no sorting/truncation/filtering, levels
 * remain provenance. Full64 RID remains provenance: numeric CALayerHost follows
 * current context root without validating RID against it. Empty valid geometry
 * -> recoverable ENODATA; unsupported/missing geometry or set -> recoverable
 * ENOTSUP; neither binds/renders/leases/copies. Later finite owner calls only.
 *
 * Transparent provider root and ALL numeric hosts use the explicit scene
 * geometry. v1 defines clipping enabled, opacity1, identity transforms, all
 * sibling zPositions0, inheritsTiming/ inheritsSecurity/ resizesHostedContext NO
 * through pinned genuine APIs. No pixel/background painting. Whole-root binding
 * removes omitted hosts. Previous + uncertain candidate roots remain retained on
 * failure. At most one own flush/synchronize/render/readback/lease-copy path.
 * Raw unchanged/zero readback makes no copy; compares only last COPIED baseline,
 * so returning to an older historical frame can succeed. No retry/timer here.
 *
 * Admitted errors include owned_portrait_snapshot_retryable and
 * owned_portrait_snapshot_lane_retired. Only shape/absence/raw-readback gates
 * recover; scope/deadline/epoch/bind/lease/exception failures retire permanently.
 * Call OUTSIDE owner lock on actual BS queue, compile with ARC exceptions, live
 * <=20s monotonic deadline, existing independent 25s kernel watchdog covering
 * ALL private work, external process stop<=30s. Unproven producer-root/fence/ownership/
 * presentation/ACK/input claims remain false. */
- (nullable NSDictionary *)renderOwnedPortraitSceneSnapshot:(const CVGCAOwnedPortraitLayer * _Nullable)records
    count:(NSUInteger)count geometry:(const CVGCAOwnedPortraitGeometry * _Nullable)geometry
    snapshotEpoch:(uint64_t)epoch enabled:(BOOL)enabled
    expected:(const struct cv_provider_resource *)resource child:(audit_token_t)child
    withLease:(CVGCAWithLease)withLease deadlineNS:(uint64_t)deadline error:(NSError **)error;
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
