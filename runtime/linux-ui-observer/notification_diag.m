/* lab 2 C51 DIAGNOSTIC (not a default): a test harness inside the app process for the notification host.
 * With LINUX_UI_OBSERVER_NOTIFICATION_DIAG=1 (run.py --notification-diagnostic, stack token ntdiag), 8 s after load it makes
 * itself the UNUserNotificationCenter delegate (willPresent -> banner|list|sound, as most apps that show foreground banners
 * do), requests authorization, and once granted adds a request with a 5 s time-interval trigger. It logs every step and the
 * delegate's didReceiveNotificationResponse (action identifier, request identifier) as "frostline-notification-diag ..." and
 * writes /Users/runner/tmp/frostline-notification-diag.json. No behaviour of the app itself changes. */
#import <Foundation/Foundation.h>
#import <UserNotifications/UserNotifications.h>
#include <stdio.h>
#include <dlfcn.h>
#include <stdlib.h>

#define ND_LOG(...) fprintf(stderr, "frostline-notification-diag " __VA_ARGS__)

@interface FrostlineNotificationDiag : NSObject <UNUserNotificationCenterDelegate>
@property (nonatomic, strong) NSMutableDictionary *state;
@end

@implementation FrostlineNotificationDiag
- (void)save {
    NSData *j = [NSJSONSerialization dataWithJSONObject:self.state options:0 error:nil];
    [j writeToFile:[NSHomeDirectory() stringByAppendingPathComponent:@"tmp/frostline-notification-diag.json"] atomically:YES];
}
- (void)userNotificationCenter:(UNUserNotificationCenter *)center willPresentNotification:(UNNotification *)notification
         withCompletionHandler:(void (^)(UNNotificationPresentationOptions))completionHandler {
    ND_LOG("will-present id=%s title=%s\n", notification.request.identifier.UTF8String, notification.request.content.title.UTF8String);
    self.state[@"will_present"] = notification.request.identifier; [self save];
    completionHandler(UNNotificationPresentationOptionBanner | UNNotificationPresentationOptionList | UNNotificationPresentationOptionSound);
}
- (void)userNotificationCenter:(UNUserNotificationCenter *)center didReceiveNotificationResponse:(UNNotificationResponse *)response
         withCompletionHandler:(void (^)(void))completionHandler {
    ND_LOG("did-receive-response action=%s id=%s\n", response.actionIdentifier.UTF8String, response.notification.request.identifier.UTF8String);
    self.state[@"response_action"] = response.actionIdentifier; self.state[@"response_id"] = response.notification.request.identifier; [self save];
    completionHandler();
}
@end

static FrostlineNotificationDiag *nd;

__attribute__((constructor)) static void frostline_notification_diag_init(void) {
    const char *e = getenv("LINUX_UI_OBSERVER_NOTIFICATION_DIAG");
    if (!e || strcmp(e, "1")) return;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 8 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
        nd = [FrostlineNotificationDiag new]; nd.state = [NSMutableDictionary dictionary];
        dlopen("/System/Library/Frameworks/UserNotifications.framework/UserNotifications", RTLD_NOW);   /* the observer dylib does not link it */
        UNUserNotificationCenter *c = [NSClassFromString(@"UNUserNotificationCenter") currentNotificationCenter];
        c.delegate = nd;
        ND_LOG("delegate-set\n");
        [c requestAuthorizationWithOptions:(UNAuthorizationOptionAlert | UNAuthorizationOptionSound | UNAuthorizationOptionBadge)
                         completionHandler:^(BOOL granted, NSError *error) {
            ND_LOG("authorization granted=%d error=%s\n", granted, error.description.UTF8String ?: "-");
            nd.state[@"granted"] = @(granted); [nd save];
            if (!granted) return;
            UNMutableNotificationContent *content = [NSClassFromString(@"UNMutableNotificationContent") new];
            content.title = @"Frostline"; content.subtitle = @"Local notification"; content.body = @"Delivered by the notification host 5 s after scheduling.";
            UNNotificationRequest *r = [NSClassFromString(@"UNNotificationRequest") requestWithIdentifier:@"frostline-diag-1" content:content
                trigger:[NSClassFromString(@"UNTimeIntervalNotificationTrigger") triggerWithTimeInterval:5 repeats:NO]];
            [c addNotificationRequest:r withCompletionHandler:^(NSError *err) {
                ND_LOG("added id=frostline-diag-1 error=%s\n", err.description.UTF8String ?: "-");
                nd.state[@"added"] = @(err == nil); [nd save];
                [c getPendingNotificationRequestsWithCompletionHandler:^(NSArray *p) { ND_LOG("pending count=%lu\n", (unsigned long)p.count); }];
            }];
        }];
    });
}
