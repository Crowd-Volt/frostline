// ServiceProbe: asks iOS's own background services what an ordinary app asks of them and says each answer on standard error, one line a question:
//   SVC <question> <answer> (<milliseconds> ms)
// Which questions: --ask calendar,reminders,... (all: every one; calls@20: that one 20 s later, its answer named so too, asked with the same
// store object as the first time, as an app that keeps one). Without --ask it asks nothing, so the same app is the one that must cost nothing.
// Built and judged by check.py beside it. Our own code; Apple's frameworks are used by their public names.
#import <Accounts/Accounts.h>
#import <AuthenticationServices/AuthenticationServices.h>
#import <CallKit/CallKit.h>
#import <CryptoTokenKit/CryptoTokenKit.h>
#import <DeviceCheck/DeviceCheck.h>
#import <EventKit/EventKit.h>
#import <GameKit/GameKit.h>
#import <HealthKit/HealthKit.h>
#import <ScreenTime/ScreenTime.h>
#import <Security/Security.h>
#import <ShazamKit/ShazamKit.h>
#import <StoreKit/StoreKit.h>
#import <UIKit/UIKit.h>
#import <VideoSubscriberAccount/VideoSubscriberAccount.h>

#pragma clang diagnostic ignored "-Wdeprecated-declarations"
#pragma clang diagnostic ignored "-Wunguarded-availability-new"   // asked at run time: @available needs clang's own runtime library

static double now(void) { return NSProcessInfo.processInfo.systemUptime * 1000; }
static NSString *wrong(NSError *e) { return e ? [NSString stringWithFormat:@"error %@ %ld", e.domain, (long)e.code] : @"no error"; }

// One question: said once, by whoever answers first; 40 s without an answer is said too.
@interface Question : NSObject
@property(nonatomic, copy) NSString *name;
@property(nonatomic) double began;
@property(atomic) BOOL said;
@end
@implementation Question
- (void)say:(NSString *)format, ... {
  va_list a;
  va_start(a, format);
  NSString *text = [[NSString alloc] initWithFormat:format arguments:a];
  va_end(a);
  @synchronized(self) {
    if (self.said) return;
    self.said = YES;
  }
  fprintf(stderr, "SVC %s %s (%.0f ms)\n", self.name.UTF8String, [text stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String, now() - self.began);
}
@end

@interface Probe : UIResponder <UIApplicationDelegate, SKProductsRequestDelegate, ASAuthorizationControllerDelegate, ASAuthorizationControllerPresentationContextProviding, CXProviderDelegate, HKWorkoutSessionDelegate>
@property(nonatomic, strong) UIWindow *window;
@property(nonatomic, strong) NSMutableArray *kept;
@property(nonatomic, strong) EKEventStore *events;
@property(nonatomic, strong) HKHealthStore *body;
@property(nonatomic, strong) Question *products, *passkey, *workout;
@end

@implementation Probe

- (EKEventStore *)events { return _events ?: (_events = [EKEventStore new]); }
- (HKHealthStore *)body { return _body ?: (_body = [HKHealthStore new]); }

- (void)calendar:(Question *)q {
  EKEventStore *store = self.events;
  long before = (long)[EKEventStore authorizationStatusForEntityType:EKEntityTypeEvent];
  [store requestFullAccessToEventsWithCompletion:^(BOOL yes, NSError *e) {
    if (!yes) return [q say:@"status %ld, access refused, %@", before, wrong(e)];
    EKEvent *event = [EKEvent eventWithEventStore:store];
    event.title = [NSString stringWithFormat:@"Frostline %@", NSUUID.UUID.UUIDString];
    event.startDate = [NSDate dateWithTimeIntervalSinceNow:3600];
    event.endDate = [NSDate dateWithTimeIntervalSinceNow:7200];
    event.calendar = store.defaultCalendarForNewEvents;
    NSError *save = nil;
    BOOL saved = [store saveEvent:event span:EKSpanThisEvent commit:YES error:&save];
    NSPredicate *day = [store predicateForEventsWithStartDate:NSDate.date endDate:[NSDate dateWithTimeIntervalSinceNow:86400] calendars:nil];
    BOOL found = NO;
    for (EKEvent *o in [[EKEventStore new] eventsMatchingPredicate:day]) found |= [o.title isEqualToString:event.title];
    [q say:@"status %ld, saved %d, read back %d, %@", before, saved, found, wrong(save)];
  }];
}

- (void)reminders:(Question *)q {
  EKEventStore *store = self.events;
  [store requestFullAccessToRemindersWithCompletion:^(BOOL yes, NSError *e) {
    if (!yes) return [q say:@"access refused, %@", wrong(e)];
    EKReminder *r = [EKReminder reminderWithEventStore:store];
    r.title = [NSString stringWithFormat:@"Frostline %@", NSUUID.UUID.UUIDString];
    r.calendar = store.defaultCalendarForNewReminders;
    NSError *save = nil;
    BOOL saved = [store saveReminder:r commit:YES error:&save];
    [store fetchRemindersMatchingPredicate:[store predicateForRemindersInCalendars:nil] completion:^(NSArray<EKReminder *> *all) {
      BOOL found = NO;
      for (EKReminder *o in all) found |= [o.title isEqualToString:r.title];
      [q say:@"saved %d, read back %d, %@", saved, found, wrong(save)];
    }];
  }];
}

- (void)health:(Question *)q {
  if (!HKHealthStore.isHealthDataAvailable) return [q say:@"no health data on this device"];
  HKHealthStore *store = self.body;
  HKQuantityType *steps = [HKQuantityType quantityTypeForIdentifier:HKQuantityTypeIdentifierStepCount];
  [store getRequestStatusForAuthorizationToShareTypes:[NSSet setWithObject:steps] readTypes:[NSSet setWithObject:steps] completion:^(HKAuthorizationRequestStatus status, NSError *e) {
    [q say:@"request status %ld, %@", (long)status, wrong(e)];
  }];
}

// The whole way of a fitness app: the question with Health's own sheet (someone, or a script, answers it), one count saved, the sum read back.
- (void)steps:(Question *)q {
  HKHealthStore *store = self.body;
  HKQuantityType *steps = [HKQuantityType quantityTypeForIdentifier:HKQuantityTypeIdentifierStepCount];
  [store requestAuthorizationToShareTypes:[NSSet setWithObject:steps] readTypes:[NSSet setWithObject:steps] completion:^(BOOL asked, NSError *e) {
    if (!asked || [store authorizationStatusForType:steps] != HKAuthorizationStatusSharingAuthorized)
      return [q say:@"asked %d, may share %ld, %@", asked, (long)[store authorizationStatusForType:steps], wrong(e)];
    NSDate *end = NSDate.date, *start = [end dateByAddingTimeInterval:-60];
    HKQuantitySample *one = [HKQuantitySample quantitySampleWithType:steps quantity:[HKQuantity quantityWithUnit:HKUnit.countUnit doubleValue:42] startDate:start endDate:end];
    [store saveObject:one withCompletion:^(BOOL saved, NSError *f) {
      NSPredicate *mine = [HKQuery predicateForSamplesWithStartDate:start endDate:end options:HKQueryOptionNone];
      [store executeQuery:[[HKStatisticsQuery alloc] initWithQuantityType:steps quantitySamplePredicate:mine options:HKStatisticsOptionCumulativeSum completionHandler:^(HKStatisticsQuery *s, HKStatistics *sum, NSError *g) {
        [q say:@"saved %d %@, sum read back %.0f %@", saved, wrong(f), [sum.sumQuantity doubleValueForUnit:HKUnit.countUnit], wrong(g)];
      }]];
    }];
  }];
}

// What this app saved so far is still there: the events and reminders by their titles, the steps of the last day.
- (void)left:(Question *)q {
  EKEventStore *store = self.events;
  [store requestFullAccessToEventsWithCompletion:^(BOOL yes, NSError *e) {
    long events = 0;
    NSPredicate *day = [store predicateForEventsWithStartDate:[NSDate dateWithTimeIntervalSinceNow:-86400] endDate:[NSDate dateWithTimeIntervalSinceNow:86400] calendars:nil];
    for (EKEvent *o in [store eventsMatchingPredicate:day]) events += [o.title hasPrefix:@"Frostline "];
    [store requestFullAccessToRemindersWithCompletion:^(BOOL too, NSError *f) {
      [store fetchRemindersMatchingPredicate:[store predicateForRemindersInCalendars:nil] completion:^(NSArray<EKReminder *> *all) {
        long reminders = 0;
        for (EKReminder *o in all) reminders += [o.title hasPrefix:@"Frostline "];
        [q say:@"events %ld, reminders %ld", events, reminders];
      }];
    }];
  }];
}
- (void)walked:(Question *)q {
  HKQuantityType *steps = [HKQuantityType quantityTypeForIdentifier:HKQuantityTypeIdentifierStepCount];
  NSPredicate *day = [HKQuery predicateForSamplesWithStartDate:[NSDate dateWithTimeIntervalSinceNow:-86400] endDate:NSDate.date options:HKQueryOptionNone];
  [self.body executeQuery:[[HKStatisticsQuery alloc] initWithQuantityType:steps quantitySamplePredicate:day options:HKStatisticsOptionCumulativeSum completionHandler:^(HKStatisticsQuery *s, HKStatistics *sum, NSError *e) {
    [q say:@"sum %.0f, %@", [sum.sumQuantity doubleValueForUnit:HKUnit.countUnit], wrong(e)];
  }]];
}

- (void)enclave:(Question *)q {
  BOOL there = [[TKTokenWatcher new].tokenIDs containsObject:@"com.apple.setoken"];  // ctkd's; CryptoKit's SecureEnclave.isAvailable is false without it
  CFErrorRef e = NULL;
  SecAccessControlRef rule = SecAccessControlCreateWithFlags(NULL, kSecAttrAccessibleWhenUnlockedThisDeviceOnly, kSecAccessControlPrivateKeyUsage, NULL);
  NSDictionary *want = @{
    (id)kSecAttrKeyType : (id)kSecAttrKeyTypeECSECPrimeRandom,
    (id)kSecAttrKeySizeInBits : @256,
    (id)kSecAttrTokenID : (id)kSecAttrTokenIDSecureEnclave,
    (id)kSecPrivateKeyAttrs : @{(id)kSecAttrIsPermanent : @NO, (id)kSecAttrAccessControl : (__bridge id)rule},
  };
  SecKeyRef key = SecKeyCreateRandomKey((__bridge CFDictionaryRef)want, &e);
  if (!key) return [q say:@"available %d, no key, %@", there, wrong((__bridge NSError *)e)];
  NSData *text = [@"a letter" dataUsingEncoding:NSUTF8StringEncoding];
  NSData *sign = CFBridgingRelease(SecKeyCreateSignature(key, kSecKeyAlgorithmECDSASignatureMessageX962SHA256, (__bridge CFDataRef)text, &e));
  SecKeyRef open = SecKeyCopyPublicKey(key);
  BOOL right = sign && SecKeyVerifySignature(open, kSecKeyAlgorithmECDSASignatureMessageX962SHA256, (__bridge CFDataRef)text, (__bridge CFDataRef)sign, NULL);
  BOOL leaves = SecKeyCopyExternalRepresentation(key, NULL) != NULL;
  [q say:@"available %d, key made, signature right %d, the private key leaves the enclave %d", there, right, leaves];
}

- (void)accounts:(Question *)q {
  ACAccountStore *store = [ACAccountStore new];
  ACAccountType *type = [store accountTypeWithAccountTypeIdentifier:@"com.apple.facebook"];
  [q say:@"account type %d", type != nil];
}

- (void)appleid:(Question *)q {
  ASAuthorizationAppleIDProvider *p = [ASAuthorizationAppleIDProvider new];
  [self.kept addObject:p];
  [p getCredentialStateForUserID:@"000000.frostline.0000" completion:^(ASAuthorizationAppleIDProviderCredentialState state, NSError *e) {
    [q say:@"state %ld, %@", (long)state, wrong(e)];
  }];
}

- (void)passkey:(Question *)q {
  self.passkey = q;
  ASAuthorizationPlatformPublicKeyCredentialProvider *p = [[ASAuthorizationPlatformPublicKeyCredentialProvider alloc] initWithRelyingPartyIdentifier:@"example.com"];
  ASAuthorizationController *c = [[ASAuthorizationController alloc] initWithAuthorizationRequests:@[ [p createCredentialAssertionRequestWithChallenge:[@"challenge" dataUsingEncoding:NSUTF8StringEncoding]] ]];
  c.delegate = self;
  c.presentationContextProvider = self;
  [self.kept addObject:c];
  [c performRequestsWithOptions:ASAuthorizationControllerRequestOptionPreferImmediatelyAvailableCredentials];
}
- (ASPresentationAnchor)presentationAnchorForAuthorizationController:(ASAuthorizationController *)c { return self.window; }
- (void)authorizationController:(ASAuthorizationController *)c didCompleteWithError:(NSError *)e { [self.passkey say:@"%@", wrong(e)]; }
- (void)authorizationController:(ASAuthorizationController *)c didCompleteWithAuthorization:(ASAuthorization *)a { [self.passkey say:@"a credential that nobody made"]; }

- (void)products:(Question *)q {
  self.products = q;
  SKProductsRequest *r = [[SKProductsRequest alloc] initWithProductIdentifiers:[NSSet setWithObject:@"dev.frostline.serviceprobe.month"]];
  r.delegate = self;
  [self.kept addObject:r];
  [r start];
}
- (void)productsRequest:(SKProductsRequest *)r didReceiveResponse:(SKProductsResponse *)a {
  [self.products say:@"%lu products, %lu unknown, may pay %d", (unsigned long)a.products.count, (unsigned long)a.invalidProductIdentifiers.count, SKPaymentQueue.canMakePayments];
}
- (void)request:(SKRequest *)r didFailWithError:(NSError *)e { [self.products say:@"%@, under it %@", wrong(e), wrong(e.userInfo[NSUnderlyingErrorKey])]; }

- (void)games:(Question *)q {
  [GKLeaderboard loadLeaderboardsWithIDs:nil completionHandler:^(NSArray *boards, NSError *e) { [q say:@"%lu leaderboards, %@", (unsigned long)boards.count, wrong(e)]; }];
}

- (void)devicecheck:(Question *)q {
  if (!DCDevice.currentDevice.supported) fprintf(stderr, "SVC-NOTE devicecheck says unsupported\n");
  [DCDevice.currentDevice generateTokenWithCompletionHandler:^(NSData *token, NSError *e) { [q say:@"token %d, %@", token != nil, wrong(e)]; }];
}

- (void)tv:(Question *)q {
  VSUserAccountManager *m = VSUserAccountManager.sharedUserAccountManager;
  VSUserAccount *a = [[VSUserAccount alloc] initWithAccountType:VSUserAccountTypeFree updateURL:nil];
  [m updateUserAccount:a completion:^(NSError *e) { [q say:@"%@", wrong(e)]; }];
}

- (void)screentime:(Question *)q {
  NSError *e = nil;
  STWebHistory *h = [[STWebHistory alloc] initWithBundleIdentifier:NSBundle.mainBundle.bundleIdentifier error:&e];
  if (!h) return [q say:@"no history, %@", wrong(e)];
  [self.kept addObject:h];
  [h fetchAllHistoryWithCompletionHandler:^(NSSet<NSURL *> *urls, NSError *f) { [q say:@"%ld addresses, %@", urls ? (long)urls.count : -1, wrong(f)]; }];
}

- (void)shazam:(Question *)q {
  SHMediaItem *item = [SHMediaItem mediaItemWithProperties:@{SHMediaItemTitle : @"Frostline", SHMediaItemShazamID : @"1"}];
  [SHMediaLibrary.defaultLibrary addMediaItems:@[ item ] completionHandler:^(NSError *e) { [q say:@"%@", wrong(e)]; }];
}

- (CXProvider *)provider {
  CXProviderConfiguration *set = [CXProviderConfiguration new];
  set.supportedHandleTypes = [NSSet setWithObject:@(CXHandleTypeGeneric)];
  set.supportsVideo = NO;
  set.maximumCallsPerCallGroup = 1;
  CXProvider *p = [[CXProvider alloc] initWithConfiguration:set];
  [p setDelegate:self queue:nil];
  [self.kept addObject:p];
  return p;
}
- (void)calls:(Question *)q {
  CXProvider *p = [self provider];
  CXCallUpdate *who = [CXCallUpdate new];
  who.remoteHandle = [[CXHandle alloc] initWithType:CXHandleTypeGeneric value:@"Frostline"];
  who.localizedCallerName = @"Frostline";
  who.hasVideo = NO;
  NSUUID *call = NSUUID.UUID;
  [p reportNewIncomingCallWithUUID:call update:who completion:^(NSError *e) {
    [q say:@"coming in: %@", wrong(e)];
    if (!e) [p reportCallWithUUID:call endedAtDate:nil reason:CXCallEndedReasonRemoteEnded];
  }];
}
- (void)dial:(Question *)q {
  [self provider];
  CXCallController *c = [[CXCallController alloc] initWithQueue:dispatch_get_main_queue()];
  [self.kept addObject:c];
  NSUUID *call = NSUUID.UUID;
  CXStartCallAction *start = [[CXStartCallAction alloc] initWithCallUUID:call handle:[[CXHandle alloc] initWithType:CXHandleTypeGeneric value:@"Frostline"]];
  [c requestTransactionWithAction:start completion:^(NSError *e) {
    [q say:@"going out: %@", wrong(e)];
    if (!e) [c requestTransactionWithAction:[[CXEndCallAction alloc] initWithCallUUID:call] completion:^(NSError *f) {}];
  }];
}
- (void)providerDidReset:(CXProvider *)p {}
- (void)provider:(CXProvider *)p performStartCallAction:(CXStartCallAction *)a { [a fulfill]; }
- (void)provider:(CXProvider *)p performEndCallAction:(CXEndCallAction *)a { [a fulfill]; }

- (void)workout:(Question *)q {
  if (NSProcessInfo.processInfo.operatingSystemVersion.majorVersion < 26) return [q say:@"needs iOS 26"];
  HKHealthStore *store = [HKHealthStore new];
  HKWorkoutConfiguration *ride = [HKWorkoutConfiguration new];
  ride.activityType = HKWorkoutActivityTypeCycling;
  ride.locationType = HKWorkoutSessionLocationTypeIndoor;
  NSError *e = nil;
  HKWorkoutSession *s = [[HKWorkoutSession alloc] initWithHealthStore:store configuration:ride error:&e];
  if (!s) return [q say:@"no session, %@", wrong(e)];
  s.delegate = self;
  self.workout = q;
  [self.kept addObjectsFromArray:@[ store, s ]];
  [s startActivityWithDate:NSDate.date];
}
- (void)workoutSession:(HKWorkoutSession *)s didChangeToState:(HKWorkoutSessionState)to fromState:(HKWorkoutSessionState)from date:(NSDate *)date {
  if (to != HKWorkoutSessionStateRunning) return;
  [self.workout say:@"runs"];
  [s end];
}
- (void)workoutSession:(HKWorkoutSession *)s didFailWithError:(NSError *)e { [self.workout say:@"does not run, %@", wrong(e)]; }

- (void)ask:(NSArray<NSString *> *)names {
  if (!self.kept) self.kept = [NSMutableArray array];
  for (NSString *name in names) {
    NSArray *parts = [name componentsSeparatedByString:@"@"];
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (parts.count == 2 ? [parts[1] intValue] : 0) * NSEC_PER_SEC), dispatch_get_main_queue(), ^{ [self ask:parts[0] as:name]; });
  }
}
- (void)ask:(NSString *)question as:(NSString *)name {
  SEL s = NSSelectorFromString([question stringByAppendingString:@":"]);
  Question *q = [Question new];
  q.name = name;
  q.began = now();
  if (![self respondsToSelector:s]) return [q say:@"NO SUCH QUESTION"];
  fprintf(stderr, "SVC-ASK %s\n", name.UTF8String);
  dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 40 * NSEC_PER_SEC), dispatch_get_global_queue(0, 0), ^{ [q say:@"NO ANSWER in 40 s"]; });
  @try {
    ((void (*)(id, SEL, id))[self methodForSelector:s])(self, s, q);
  } @catch (NSException *x) { [q say:@"exception %@: %@", x.name, x.reason]; }
}

- (BOOL)application:(UIApplication *)app didFinishLaunchingWithOptions:(NSDictionary *)options {
  self.window = [[UIWindow alloc] initWithFrame:UIScreen.mainScreen.bounds];
  self.window.rootViewController = [UIViewController new];
  self.window.rootViewController.view.backgroundColor = UIColor.systemTealColor;
  UILabel *l = [[UILabel alloc] initWithFrame:CGRectInset(UIScreen.mainScreen.bounds, 24, 200)];
  l.text = @"Service probe";
  l.font = [UIFont systemFontOfSize:32 weight:UIFontWeightSemibold];
  l.textAlignment = NSTextAlignmentCenter;
  [self.window.rootViewController.view addSubview:l];
  [self.window makeKeyAndVisible];
  NSArray *args = NSProcessInfo.processInfo.arguments;
  NSUInteger at = [args indexOfObject:@"--ask"];
  if (at != NSNotFound && at + 1 < args.count) {
    NSArray *names = [args[at + 1] componentsSeparatedByString:@","];
    if ([names isEqual:@[ @"all" ]]) names = @[ @"accounts", @"appleid", @"calendar", @"calls", @"devicecheck", @"dial", @"enclave", @"games", @"health", @"passkey", @"products", @"reminders", @"screentime", @"shazam", @"steps", @"tv", @"workout" ];
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC), dispatch_get_main_queue(), ^{ [self ask:names]; });
  }
  fprintf(stderr, "SVC-READY\n");
  return YES;
}
@end

int main(int argc, char **argv) {
  @autoreleasepool { return UIApplicationMain(argc, argv, nil, @"Probe"); }
}
