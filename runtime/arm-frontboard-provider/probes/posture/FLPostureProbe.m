// lab 3 v189: posture probe. Logs what a foldable-aware app can observe on iOS 27.1+: the scene regions
// UIView.reservedRegions(kind:) returns (-[UIView _sceneRegionsWithTypes:(1 << kind)], occlusion = 1, division = 3) and
// the scene size, at first appearance, every 2 s for 30 s, and on every size change. Original lab code; Apple SPI by name only.
#import <UIKit/UIKit.h>
#import <objc/runtime.h>
#import <objc/message.h>
static NSString *FLRegions(UIView *v, NSInteger kind) {
    SEL s = NSSelectorFromString(@"_sceneRegionsWithTypes:");
    if (![v respondsToSelector:s]) return @"(no _sceneRegionsWithTypes:)";
    NSArray *a = ((id (*)(id, SEL, unsigned char))objc_msgSend)(v, s, (unsigned char)(1 << kind));
    NSMutableArray *out = [NSMutableArray array];
    for (id r in a) {
        CGRect f = CGRectZero; SEL fs = NSSelectorFromString(@"_UISceneRegionFrameInView");
        NSString *d = [r description];
        (void)fs; (void)f;
        [out addObject:[d stringByReplacingOccurrencesOfString:@"\n" withString:@" "]];
    }
    return [NSString stringWithFormat:@"%lu %@", (unsigned long)a.count, [out componentsJoinedByString:@" | "]];
}
@interface FLPVC : UIViewController
@property (nonatomic, strong) UILabel *label;
@property (nonatomic) int ticks;
@end
@implementation FLPVC
- (void)viewDidLoad {
    [super viewDidLoad];
    self.view.backgroundColor = [UIColor colorWithRed:0.12 green:0.55 blue:0.35 alpha:1];
    self.label = [[UILabel alloc] initWithFrame:CGRectMake(16, 200, 360, 200)];
    self.label.numberOfLines = 0; self.label.font = [UIFont boldSystemFontOfSize:22]; self.label.textColor = UIColor.whiteColor;
    self.label.accessibilityIdentifier = @"flposture.label";
    [self.view addSubview:self.label];
    Class R = NSClassFromString(@"_UISceneRegion");
    Method m = R ? class_getClassMethod(R, NSSelectorFromString(@"regionWithIdentifier:referenceFrame:type:active:margins:")) : NULL;
    Class S = NSClassFromString(@"UIMutableApplicationSceneSettings");
    fprintf(stderr, "flposture abi region_class=%d factory=%s settings_set=%d settings_get=%d hinge=%d\n", R != Nil,
            m ? method_getTypeEncoding(m) : "(none)", [S instancesRespondToSelector:NSSelectorFromString(@"setSceneRegions:")],
            [NSClassFromString(@"UIApplicationSceneSettings") instancesRespondToSelector:NSSelectorFromString(@"sceneRegions")],
            NSClassFromString(@"UIHingeInteraction") != Nil);
    for (NSString *cn in @[@"UIScene", @"UIWindowScene", @"UIView", @"UIWindow", @"_UISceneRegionClientComponent"]) {
        Class c = NSClassFromString(cn); unsigned n = 0; Method *ms = c ? class_copyMethodList(c, &n) : NULL;
        for (unsigned i = 0; i < n; i++) { const char *sn = sel_getName(method_getName(ms[i]));
            if (strcasestr(sn, "region")) fprintf(stderr, "flposture sel %s -%s %s\n", cn.UTF8String, sn, method_getTypeEncoding(ms[i])); }
        free(ms);
    }
    for (int meta = 1; meta >= 0 && R; meta--) {
        unsigned n = 0; Method *ms = class_copyMethodList(meta ? object_getClass(R) : R, &n);
        for (unsigned i = 0; i < n; i++) fprintf(stderr, "flposture abi %c%s %s\n", meta ? 0x2b : 0x2d, sel_getName(method_getName(ms[i])), method_getTypeEncoding(ms[i]));
        free(ms);
    }
}
- (void)report:(NSString *)why {
    CGSize sz = self.view.bounds.size;
    NSString *occ = FLRegions(self.view, 1), *div = FLRegions(self.view, 3);
    fprintf(stderr, "flposture %s size=%.0fx%.0f occlusion=%s division=%s\n", why.UTF8String, sz.width, sz.height, occ.UTF8String, div.UTF8String);
    { UIWindowScene *w = self.view.window.windowScene; id cl = nil; SEL cs = NSSelectorFromString(@"_sceneRegionClient");
      if ([w respondsToSelector:cs]) cl = ((id (*)(id, SEL))objc_msgSend)(w, cs);
      NSArray *all = [cl respondsToSelector:@selector(sceneRegions)] ? ((id (*)(id, SEL))objc_msgSend)(cl, @selector(sceneRegions)) : nil;
      NSArray *u3 = ((id (*)(id, SEL, unsigned long))objc_msgSend)(self.view, NSSelectorFromString(@"updatedSceneRegionsWithType:"), 3UL);
      fprintf(stderr, "flposture %s client=%s client_regions=%s updated3=%lu\n", why.UTF8String, cl ? object_getClassName(cl) : "nil",
              all ? [[NSString stringWithFormat:@"%lu", (unsigned long)all.count] UTF8String] : "nil", (unsigned long)u3.count); }
    UIWindowScene *ws = self.view.window.windowScene; id fbs = nil, st = nil, rg = nil;
    if ([ws respondsToSelector:NSSelectorFromString(@"_FBSScene")]) fbs = [ws valueForKey:@"_FBSScene"];
    if ([fbs respondsToSelector:@selector(settings)]) st = [fbs performSelector:@selector(settings)];
    if ([st respondsToSelector:NSSelectorFromString(@"sceneRegions")]) rg = ((id (*)(id, SEL))objc_msgSend)(st, NSSelectorFromString(@"sceneRegions"));
    { id spec = [fbs respondsToSelector:NSSelectorFromString(@"specification")] ? ((id (*)(id, SEL))objc_msgSend)(fbs, NSSelectorFromString(@"specification")) : nil;
      id ext = [spec respondsToSelector:NSSelectorFromString(@"defaultExtensions")] ? ((id (*)(id, SEL))objc_msgSend)(spec, NSSelectorFromString(@"defaultExtensions")) : nil;
      NSMutableArray *names = [NSMutableArray array]; for (id e in ext) [names addObject:NSStringFromClass(e)];
      id comp = [fbs respondsToSelector:NSSelectorFromString(@"componentForExtension:ofClass:")] ? ((id (*)(id, SEL, Class, Class))objc_msgSend)(fbs,
          NSSelectorFromString(@"componentForExtension:ofClass:"), NSClassFromString(@"_UISceneRegionExtension"), NSClassFromString(@"_UISceneRegionClientComponent")) : nil;
      fprintf(stderr, "flposture %s spec=%s ext_has_region=%d n_ext=%lu comp=%s\n", why.UTF8String, spec ? object_getClassName(spec) : "nil",
              [names containsObject:@"_UISceneRegionExtension"], (unsigned long)names.count, comp ? object_getClassName(comp) : "nil"); }
    fprintf(stderr, "flposture %s fbs=%s settings=%s settings_regions=%s\n", why.UTF8String, fbs ? object_getClassName(fbs) : "nil",
            st ? object_getClassName(st) : "nil", rg ? [[NSString stringWithFormat:@"%lu", (unsigned long)[rg count]] UTF8String] : "nil");
    self.label.text = [NSString stringWithFormat:@"size %.0fx%.0f\nocclusion %@\ndivision %@", sz.width, sz.height,
                       [occ componentsSeparatedByString:@" "].firstObject, [div componentsSeparatedByString:@" "].firstObject];
}
- (void)viewDidAppear:(BOOL)animated {
    [super viewDidAppear:animated];
    ((void (*)(id, SEL, unsigned char))objc_msgSend)(self.view, NSSelectorFromString(@"_registerForSceneRegionChangesWithTypes:"), (unsigned char)((1 << 1) | (1 << 3)));
    [self report:@"appeared"];
    [NSTimer scheduledTimerWithTimeInterval:2 repeats:YES block:^(NSTimer *t) {
        if (++self.ticks > 15) { [t invalidate]; return; }
        [self report:@"tick"];
    }];
}
- (void)_sceneRegionsDidChange { fprintf(stderr, "flposture regions-did-change\n"); [self report:@"changed"]; }
- (void)viewWillTransitionToSize:(CGSize)size withTransitionCoordinator:(id<UIViewControllerTransitionCoordinator>)c {
    [super viewWillTransitionToSize:size withTransitionCoordinator:c];
    fprintf(stderr, "flposture transition to=%.0fx%.0f\n", size.width, size.height);
    [c animateAlongsideTransition:nil completion:^(id ctx) { (void)ctx; [self report:@"transitioned"]; }];
}
@end
@interface FLPScene : UIResponder <UIWindowSceneDelegate>
@property (nonatomic, strong) UIWindow *window;
@end
@implementation FLPScene
- (void)scene:(UIScene *)scene willConnectToSession:(UISceneSession *)session options:(UISceneConnectionOptions *)options {
    self.window = [[UIWindow alloc] initWithWindowScene:(UIWindowScene *)scene];
    self.window.rootViewController = [FLPVC new];
    [self.window makeKeyAndVisible];
}
@end
@interface FLPApp : UIResponder <UIApplicationDelegate>
@end
@implementation FLPApp
- (UISceneConfiguration *)application:(UIApplication *)a configurationForConnectingSceneSession:(UISceneSession *)s options:(UISceneConnectionOptions *)o {
    UISceneConfiguration *c = [[UISceneConfiguration alloc] initWithName:@"Default" sessionRole:s.role];
    c.delegateClass = FLPScene.class; return c;
}
@end
int main(int argc, char **argv) { @autoreleasepool { return UIApplicationMain(argc, argv, nil, NSStringFromClass(FLPApp.class)); } }
