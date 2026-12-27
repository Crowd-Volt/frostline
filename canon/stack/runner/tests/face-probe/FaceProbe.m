// FaceProbe: an app that asks for a face the ways an ordinary app does, and says each answer on its screen and on standard error:
//   FACE <question> <answer> (<milliseconds> ms)
// Questions are its buttons, or --ask can,unlock,... at the start (unlock@3: that one three seconds later). Without a question it asks nothing.
// Built by build.sh, judged by check.py beside it. Our own code; Apple's frameworks are used by their public names.
#import <LocalAuthentication/LocalAuthentication.h>
#import <Security/Security.h>
#import <UIKit/UIKit.h>

static double now(void) { return NSProcessInfo.processInfo.systemUptime * 1000; }
static NSString *wrong(NSError *e) { return e ? [NSString stringWithFormat:@"error %@ %ld", e.domain, (long)e.code] : @"no error"; }

@interface Probe : UIResponder <UIApplicationDelegate>
@property(nonatomic, strong) UIWindow *window;
@property(nonatomic, strong) UILabel *answer;
@property(nonatomic, strong) LAContext *asked;
@end

@implementation Probe
- (void)say:(NSString *)question since:(double)began answer:(NSString *)text {
  fprintf(stderr, "FACE %s %s (%.0f ms)\n", question.UTF8String, text.UTF8String, now() - began);
  dispatch_async(dispatch_get_main_queue(), ^{ self.answer.text = [NSString stringWithFormat:@"%@: %@", question, text]; });
}

// what the phone can do: the kind of sensor and whether somebody is enrolled
- (void)can {
  double t = now();
  LAContext *c = [LAContext new];
  NSError *face = nil, *owner = nil;
  BOOL a = [c canEvaluatePolicy:LAPolicyDeviceOwnerAuthenticationWithBiometrics error:&face];
  long kind = (long)c.biometryType;
  BOOL b = [[LAContext new] canEvaluatePolicy:LAPolicyDeviceOwnerAuthentication error:&owner];
  [self say:@"can" since:t answer:[NSString stringWithFormat:@"kind %ld, face %d %@, owner %d %@", kind, a, wrong(face), b, wrong(owner)]];
}

- (void)ask:(NSString *)name policy:(LAPolicy)policy {
  double t = now();
  LAContext *c = self.asked = [LAContext new];
  [c evaluatePolicy:policy localizedReason:@"Open the notes" reply:^(BOOL yes, NSError *e) {
    [self say:name since:t answer:[NSString stringWithFormat:@"%d %@", yes, wrong(e)]];
  }];
}
- (void)unlock { [self ask:@"unlock" policy:LAPolicyDeviceOwnerAuthenticationWithBiometrics]; }
- (void)owner { [self ask:@"owner" policy:LAPolicyDeviceOwnerAuthentication]; }
- (void)stop { [self.asked invalidate]; }   // the app takes its own question back

- (NSMutableDictionary *)item {
  return [@{(id)kSecClass: (id)kSecClassGenericPassword, (id)kSecAttrService: @"face-probe", (id)kSecAttrAccount: @"notes"} mutableCopy];
}
// a keychain item that only the enrolled face opens
- (void)save {
  double t = now();
  CFErrorRef e = NULL;
  SecAccessControlRef rule = SecAccessControlCreateWithFlags(NULL, kSecAttrAccessibleWhenUnlockedThisDeviceOnly, kSecAccessControlBiometryCurrentSet, &e);
  OSStatus gone = SecItemDelete((CFDictionaryRef)[self item]);
  NSMutableDictionary *q = [self item];
  q[(id)kSecAttrAccessControl] = CFBridgingRelease(rule);
  q[(id)kSecValueData] = [@"the secret" dataUsingEncoding:NSUTF8StringEncoding];
  OSStatus s = SecItemAdd((CFDictionaryRef)q, NULL);
  [self say:@"save" since:t answer:[NSString stringWithFormat:@"status %d, rule %d, old one %d", (int)s, rule != NULL, (int)gone]];
}
- (void)read:(NSString *)name with:(LAContext *)c {
  double t = now();
  dispatch_async(dispatch_get_global_queue(0, 0), ^{   // the call waits for the person
    NSMutableDictionary *q = [self item];
    q[(id)kSecReturnData] = @YES;
    q[(id)kSecUseAuthenticationContext] = c;
    CFTypeRef out = NULL;
    OSStatus s = SecItemCopyMatching((CFDictionaryRef)q, &out);
    NSString *got = out ? [[NSString alloc] initWithData:CFBridgingRelease(out) encoding:NSUTF8StringEncoding] : @"nothing";
    [self say:name since:t answer:[NSString stringWithFormat:@"status %d, %@", (int)s, got]];
  });
}
- (void)secret {
  LAContext *c = self.asked = [LAContext new];
  c.localizedReason = @"Read the secret";
  [self read:@"secret" with:c];
}
// the same item without a person: the app forbids the question
- (void)quiet {
  LAContext *c = [LAContext new];
  c.interactionNotAllowed = YES;
  [self read:@"quiet" with:c];
}

- (BOOL)application:(UIApplication *)application didFinishLaunchingWithOptions:(NSDictionary *)options {
  self.window = [[UIWindow alloc] initWithFrame:UIScreen.mainScreen.bounds];
  UIViewController *v = [UIViewController new];
  v.view.backgroundColor = UIColor.systemBackgroundColor;
  self.answer = [UILabel new];
  self.answer.text = @"Nothing asked";
  self.answer.numberOfLines = 0;
  self.answer.textAlignment = NSTextAlignmentCenter;
  self.answer.accessibilityIdentifier = @"answer";
  NSMutableArray *rows = [NSMutableArray arrayWithObject:self.answer];
  for (NSArray *b in @[@[@"Can it?", @"can"], @[@"Unlock", @"unlock"], @[@"Unlock or passcode", @"owner"], @[@"Save secret", @"save"], @[@"Read secret", @"secret"], @[@"Read quietly", @"quiet"], @[@"Take it back", @"stop"]]) {
    UIButton *x = [UIButton buttonWithType:UIButtonTypeSystem];
    [x setTitle:b[0] forState:UIControlStateNormal];
    x.titleLabel.font = [UIFont preferredFontForTextStyle:UIFontTextStyleTitle3];
    [x addTarget:self action:NSSelectorFromString(b[1]) forControlEvents:UIControlEventTouchUpInside];
    [rows addObject:x];
  }
  UIStackView *s = [[UIStackView alloc] initWithArrangedSubviews:rows];
  s.axis = UILayoutConstraintAxisVertical;
  s.spacing = 18;
  s.translatesAutoresizingMaskIntoConstraints = NO;
  [v.view addSubview:s];
  [NSLayoutConstraint activateConstraints:@[[s.leadingAnchor constraintEqualToAnchor:v.view.leadingAnchor constant:24], [s.trailingAnchor constraintEqualToAnchor:v.view.trailingAnchor constant:-24],
                                            [s.topAnchor constraintEqualToAnchor:v.view.safeAreaLayoutGuide.topAnchor constant:24]]];
  self.window.rootViewController = v;
  [self.window makeKeyAndVisible];
  NSArray *a = NSProcessInfo.processInfo.arguments;
  NSUInteger i = [a indexOfObject:@"--ask"];
  if (i != NSNotFound && i + 1 < a.count) {
    for (NSString *one in [a[i + 1] componentsSeparatedByString:@","]) {
      NSArray *p = [one componentsSeparatedByString:@"@"];
      SEL sel = NSSelectorFromString(p[0]);
      if (![@[@"can", @"unlock", @"owner", @"save", @"secret", @"quiet", @"stop"] containsObject:p[0]]) continue;
      [self performSelector:sel withObject:nil afterDelay:p.count > 1 ? [p[1] doubleValue] : 0];
    }
  }
  return YES;
}
- (void)applicationWillResignActive:(UIApplication *)a { fprintf(stderr, "FACE-APP inactive\n"); }
- (void)applicationDidBecomeActive:(UIApplication *)a { fprintf(stderr, "FACE-APP active\n"); }
- (void)applicationDidEnterBackground:(UIApplication *)a { fprintf(stderr, "FACE-APP background\n"); }
@end

int main(int argc, char **argv) {
  @autoreleasepool { return UIApplicationMain(argc, argv, nil, @"Probe"); }
}
