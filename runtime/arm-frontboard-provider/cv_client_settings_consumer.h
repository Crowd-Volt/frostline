/* cv_client_settings_consumer.h
 *
 * Read-only, source-only helper for the FIRST unresolved incoming FrontBoard
 * operation: sceneID:didUpdateClientSettingsWithDiff:transitionContext:completion:
 *
 * It does exactly two things, both fully substantiated by the pinned
 * FrontBoardServices image (sha256 a24a988d...):
 *   1. apply the genuine FBSSceneClientSettingsDiff to the host-retained client
 *      settings, using the real dynamic selector ABI; and
 *   2. read the typed FBSSceneLayer values (contextID/renderID/level) out of the
 *      resulting FBSSceneClientSettings.
 *
 * It does NOT attach anything to a display, does not invent a contextID, does
 * not fabricate a success ACK, and does not claim presentation. The binding of
 * a contextID to an owned render target is a separate, still-unproven seam (see
 * operational-handoff.json).
 *
 * Not compiled or linked here; the native owner supplies timing and lane.
 */
#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

typedef struct {
    uint32_t context_id;     /* -[FBSSceneLayer contextID]  I16@0:8  imp 0x4ea54 */
    uint64_t render_id;      /* -[FBSSceneLayer renderID]   Q16@0:8  imp 0x4ea5c */
    double   level;          /* -[FBSSceneLayer level]      d16@0:8  imp 0x4eaf0 */
} CVSceneLayerRecord;

/* Apply `diff` to *io_settings in place (the diff's own
 * settingsByApplyingToMutableCopyOfSettings:).  *io_settings may be nil, in
 * which case a fresh FBSSceneClientSettings mutable copy is produced.  Returns
 * NO and sets *error on any ABI/class mismatch; never calls a raw address. */
BOOL CVClientSettingsApplyDiff(id _Nullable diff,
                               id _Nullable * _Nonnull io_settings,
                               NSError * _Nullable * _Nullable error);

/* Read the ordered FBSSceneLayer set from genuine client settings and return an
 * NSArray<NSDictionary*> of {context,render,level}. Returns nil + *error on any
 * ABI/class mismatch.  Does not mutate settings. */
NSArray<NSDictionary *> * _Nullable CVClientSettingsReadLayers(
        id _Nullable settings, NSError * _Nullable * _Nullable error);

/* Convenience: the same as above but as a C array of records. */
BOOL CVClientSettingsCopyLayerRecords(id _Nullable settings,
                                      CVSceneLayerRecord * _Nullable out,
                                      NSUInteger capacity,
                                      NSUInteger * _Nonnull count,
                                      NSError * _Nullable * _Nullable error);

NS_ASSUME_NONNULL_END
