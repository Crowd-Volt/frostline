/* What an app is told while a question of the system (a permission prompt, any CFUserNotification) stands in front of it: the rules alone, without Apple's
 * frameworks, for system_alert.m and host_scene.m. Tested by canon/stack/runner/tests/test_system_alert_told.py.
 *
 * MEASURED on Apple's simulator (iOS 26.5, an app that prints each word of UIKit and SwiftUI with its time: tests/told-probe):
 *   - Asked in the app's own start (17 to 294 ms after its program began, 11 starts of 11): the app becomes active first and is told that it stops being so 3 to
 *     281 ms later. SpringBoard holds every question back while the start is animated (READ: -[SBUIAnimationController _begin] and __cleanupAnimation call
 *     setForceAlertsToPend:forReason:).
 *   - Answered: the app gets the answer, and is active again 0.42 and 0.44 s after it, when the question has left the glass (2 of 2).
 *   - A question outlives the app that asked. An app that starts under one hears nothing about being active (3 of 3).
 * An app that hides its page when it stops being active, or that begins its work when it is active, goes by these words. */
#ifndef FL_SYSTEM_ALERT_TURN_H
#define FL_SYSTEM_ALERT_TURN_H
/* UIApplicationSceneDeactivationReason, as bits of a scene's settings: systemAnimation (the start) and systemModalAlert (a question) */
#define FL_REASON_START (1ull << 5)
#define FL_REASON_QUESTION (1ull << 12)
/* An app that never draws, or none at all, holds no question back for longer; host_scene.m calls a start over after as many seconds. */
#define FL_QUESTION_HOLD_S 3.0
/* from the answer until the app is told that it is active again */
#define FL_QUESTION_LEAVES_S 0.42
/* A request that comes now: 1 it waits for its turn, 0 it is shown (or, as an UPDATE of the question that STANDS, changes it). */
static inline int fl_question_waits(int stands, int update, unsigned long waiting, int app_starts) {
    return stands ? !update : waiting || app_starts;
}
/* The reasons that a new scene is made with. */
static inline unsigned long long fl_reasons_at_start(int stands) { return FL_REASON_START | (stands ? FL_REASON_QUESTION : 0); }
/* The reasons that are left when its start is over: a question may have been answered before this scene could be told so. */
static inline unsigned long long fl_reasons_when_started(unsigned long long reasons, int stands) {
    return reasons & ~(FL_REASON_START | (stands ? 0 : FL_REASON_QUESTION));
}
#endif
