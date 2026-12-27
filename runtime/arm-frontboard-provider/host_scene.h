#import <Foundation/Foundation.h>
#import <CoreGraphics/CoreGraphics.h>
#import <mach/message.h>
#import "cv_client_settings_consumer.h"
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
#include "owned_scene_snapshot.h" /* needs -I arm-genuine-ca for owned_portrait_policy.h */
#endif

NS_ASSUME_NONNULL_BEGIN
/* Source candidate, NOT integrated. No library constructors are guessed here.
 * The native owner supplies actual genuine host objects only after it has
 * bound the actual host resource. This class supplies a genuine minimal
 * legacy parameter factory, authenticated transport and finite host record.
 */
typedef BOOL (^CVHostResourceCheck)(id retainedResourceLease, audit_token_t child,
    id genuineDisplayConfiguration, NSError * _Nullable * _Nullable error);

@interface CVFrontBoardHostScene : NSObject
/* Call after authenticating/loading the receipt-pinned framework closure.
 * This implementation rehashes the actual mapped framework files. The child
 * token must come from the existing independent kernel capture, never an RPC.
 * ResourceCheck must verify the still-owned child PID/version, registered CA
 * display/framebuffer generation and actual allocated framebuffer reservation
 * for this child. It certifies a real host target reservation, not attachment
 * of app layers (those arrive after scene creation). An offscreen snapshot
 * result is not a registered display-resource reservation.
 */
- (nullable instancetype)initWithOwnedChildAuditToken:(audit_token_t)child
                                  displayConfiguration:(id)configuration
                                          resourceLease:(id)resourceLease
                                        resourceCheck:(CVHostResourceCheck)resourceCheck
                                             evidence:(void (^)(NSDictionary *record))evidence
                                                error:(NSError * _Nullable * _Nullable)error;

/* Minimal owned-host policy, not a claim of SpringBoard's production defaults.
 * After resourceCheck verifies the real foreground grant, creates genuine
 * FBSSceneIdentity/UIApplicationSceneSpecification/FBSMutableSceneParameters,
 * sets the actual display/frame/foreground/nonoccluded host settings through
 * the pinned FBSSceneSettings protocol, copies immutable parameters and binds.
 * It leaves optional FBSceneClientProcess and transition payload unspecified.
 */
- (BOOL)bindMinimalLegacySceneWithHostIdentifier:(NSString *)identifier
                                         error:(NSError * _Nullable * _Nullable)error;

/* Supply a genuine FBSSceneIdentity and immutable FBSSceneParameters made by
 * a fuller decoded legacy recipe. Settings must already represent
 * the actual granted foreground host state and owned display. No setters on
 * UIApplication, app windows or UIKit lifecycle delegates are used here.
 * Must be called before connection activation; freezes one scene per child.
 * A transition context is deliberately not fabricated or accepted yet.
 */
- (BOOL)bindInitialIdentity:(id)identity parameters:(id)parameters
                     error:(NSError * _Nullable * _Nullable)error;

/* Genuine accepted BSServiceConnection, unactivated and independently bound.
 * Installs FBSWorkspaceServiceSpecification.interface and this target, plus a
 * typed BS message handler that decodes the finite nine-selector server schema
 * and replies to a refusal only when the received message expects a reply.
 * Caller retains the listener, calls activate, retires admission before stop.
 */
- (BOOL)configureAcceptedConnection:(id)connection
                             error:(NSError * _Nullable * _Nullable)error;
/* Opt-in first-frame consumer (default OFF: without one, the one-diff
 * diagnostic bound and every record are unchanged). Install once, before
 * configureAcceptedConnection. It is called synchronously on the BS queue,
 * outside the host monitor, only for a diff that passed the full caller audit,
 * the identity check and the resource check, and whose genuine settings were
 * applied; it receives that diff's full-width FBSSceneLayer records in their
 * original order (index = ordinal) and the bound child. YES = one genuine frame
 * was copied to the owned display. NO + EAGAIN/ENODATA (no changed nonblank
 * genuine output) lets a LATER valid diff attempt again, within a fixed attempt
 * bound; any other error ends attempts. It never alters the diff's transport
 * refusal: the BS reply/no-reply semantics and ENOTSUP (no attachment ACK) stay. */
typedef BOOL (^CVHostFirstFrameConsumer)(const CVSceneLayerRecord *records, NSUInteger count,
    audit_token_t child, NSError * _Nullable * _Nullable error);
- (BOOL)setFirstFrameConsumer:(CVHostFirstFrameConsumer)consumer
                        error:(NSError * _Nullable * _Nullable)error;
/* Opt-in later diagnostic samples (default OFF; requires the first-frame
 * consumer, installed once before configureAcceptedConnection). After the first
 * successful copy, authenticated genuine diffs keep being applied to the retained
 * settings, and the SAME genuine serial BS queue samples the LATEST retained settings at
 * exactly 300, 420 and 540 s after that copy (at most three calls, no retries,
 * sleeps or polling). A sample is not an incoming message: no caller context,
 * message, reply or diff is forged. It is skipped for good once the scene-layer
 * shape or full (context, render, level) tuple changes, a later diff fails to
 * apply, the request cap prevents further updates, resources retire or the host
 * closes. Private producer/resource checks run inside the bridge kernel
 * watchdog, outside the host monitor. YES = one changed genuine readback
 * copied; NO + EAGAIN/ENODATA = no copy (the next scheduled sample still runs);
 * any other error ends sampling. Transport refusals stay unchanged. */
- (BOOL)setLaterFrameConsumer:(CVHostFirstFrameConsumer)consumer
                        error:(NSError * _Nullable * _Nullable)error;
/* Opt-in follow-scene mode for the later consumer (default OFF; after
 * setLaterFrameConsumer:, before configureAcceptedConnection). Authenticated
 * genuine diffs keep being applied after the first copy WHATEVER their layer
 * shape (0, >1, keyboard, other kinds or a new contextID/renderID are honest
 * no-render periods, never a reason to stop retaining settings); sampling ends
 * only on apply failure, the request cap, host retirement or a module retirement
 * error. Each of the same three clocks reads the LATEST genuine ordered records:
 * exactly one non-keyboard level-0 CA-context layer -> the consumer gets that
 * actual record; zero layers -> ENODATA "no-current-layer" without a call; any
 * other shape -> ENOTSUP without a call (nothing filtered). Shape changes are
 * recorded with every layer's actual kind/alignment/IDs/level. */
- (BOOL)enableFollowScene:(NSError * _Nullable * _Nullable)error;
#ifdef ARM_GENUINE_CA_OWNED_PORTRAIT
/* Opt-in NEW owned portrait policy owned_portrait_identity_v1 (default OFF;
 * ARM_GENUINE_CA_OWNED_PORTRAIT builds only). Not an inherited UIKit or
 * SpringBoard policy and no parity claim. Enable once, BEFORE
 * bindMinimalLegacySceneWithHostIdentifier:, which then also sets genuine
 * interfaceOrientation 1 on the NEW mutable settings through the pinned FBS
 * setter and reads back orientation, frame and bounds before freezing the
 * immutable parameters. Owns one C snapshot authority for this host lifetime. */
- (BOOL)enableOwnedPortraitPolicy:(NSError * _Nullable * _Nullable)error;
/* Installed once, after enableFollowScene:, before configureAcceptedConnection.
 * Each of the same three clocks calls it synchronously on the SAME genuine BS
 * queue, outside the host monitor, instead of the legacy single-layer consumer.
 * The consumer arms its kernel watchdog BEFORE calling
 * captureOwnedSnapshot:after:authority:error:, renders, and returns the before
 * and after snapshots it captured. Host credit requires copied, equal before
 * and after snapshots and an unchanged authority epoch. */
typedef BOOL (^CVHostOwnedSnapshotConsumer)(CVFrontBoardHostScene *host, NSUInteger sample,
    NSDictionary * _Nullable * _Nonnull row, NSError * _Nullable * _Nullable error);
- (BOOL)setOwnedSnapshotConsumer:(CVHostOwnedSnapshotConsumer)consumer
                           error:(NSError * _Nullable * _Nullable)error;
/* For the consumer only, inside its armed watchdog. Reads the retained immutable
 * server settings frame/bounds/interfaceOrientation, the owned display scale
 * and EVERY ordered layer of the latest genuine client settings at the current
 * authority epoch (pinned getters; no filtering, sorting or truncation; more
 * than eight layers is ENOTSUP with the actual count). after:NO publishes the
 * capture into the C authority; after:YES only re-reads it for comparison.
 * Returns 0 and an independent copy plus the authority pointer, which stays
 * valid while the caller retains this host. */
- (BOOL)ownedChangePending;   /* canon4.11: an unbound scene change (pacing gate) */
- (int)captureOwnedSnapshot:(CVOwnedSceneSnapshot *)out after:(BOOL)after
                  authority:(CVOwnedSceneAuthority * _Nullable * _Nonnull)authority
                  layerCount:(NSUInteger *)layerCount error:(NSError * _Nullable * _Nullable)error;
#endif
- (NSDictionary *)snapshot;
/* Read-only HID binding for the ONE created scene of this exact child: copies
 * of the frozen identity's genuine identifier/internalWorkspaceIdentifier and
 * the retained display configuration's genuine hardwareIdentifier, plus the
 * genuine FBSSceneIdentityToken stringRepresentation made by the genuine factory
 * from the supplied provider-owned workspace listener endpoint (absent/failed
 * token is reported by errno, never synthesized). Resources and identity are
 * checked before and after; no state changes. Keys match hid_delivery.h. */
- (nullable NSDictionary *)copyHIDBindingForChild:(audit_token_t)child
                                workspaceEndpoint:(nullable id)endpoint
                                            error:(NSError * _Nullable * _Nullable)error;
/* lab 2 C18: send a genuine open-URL scene action (UIOpenURLAction, else UISOpenURLAction) for url to the created scene, through
 * the workspace connection's remote target (FBSWorkspaceServiceServerInterface sceneID:sendActions:toExtension:completion:).
 * Returns 0 when sent, EAGAIN before the scene exists. */
- (int)deliverOpenURL:(NSURL *)url;
- (nullable id)currentSceneSettings;
- (int)setSceneForeground:(BOOL)foreground why:(NSString *)why;   /* lab 2 C106: the host's Home / return */
- (int)setDeactivationReasons:(unsigned long long)mask on:(BOOL)on why:(NSString *)why;   /* lab 2 t120: SpringBoard's alert */
- (BOOL)isStarting;   /* made inactive for its start and not told yet that it is active */
/* lab 2 C51: send genuine scene actions (e.g. UIWillPresentNotificationAction, UINotificationResponseAction) to the created
 * scene through the same workspace remote target. Returns 0 when sent, EAGAIN before the scene exists. */
- (int)deliverActions:(NSSet *)actions;
/* lab 2 C170: this scene follows the device orientation published in FRAMES/device-orientation (XCUIDevice via C164,
 * `frostline rotate`); only a foreground scene turns its interface. FROSTLINE_DEVICE_ORIENTATION=0: off. */
- (void)followDeviceOrientation;
/* lab 2 C184: this scene's launch orientation comes from the Info.plist beside this executable (the C90 rule) instead of the
 * process's value; before bind only (NO after) */
- (BOOL)useLaunchOrientationOfExecutable:(NSString *)executable;
/* lab 2 t134: this scene follows the appearance published in FRAMES/appearance (`frostline appearance`). FROSTLINE_LIVE_APPEARANCE=0: off. */
- (void)followAppearance;
- (void)invalidate;
@end
NS_ASSUME_NONNULL_END
