// SPDX-License-Identifier: GPL-3.0-only
// The app under test: one label and one button. The label says "ready" until the button is tapped, then "tapped".
#import <UIKit/UIKit.h>

@interface FixtureScreen : UIViewController
@property (nonatomic, strong) UILabel *label;
@end
@implementation FixtureScreen
- (void)viewDidLoad {
    [super viewDidLoad];
    self.view.backgroundColor = UIColor.whiteColor;
    self.label = [[UILabel alloc] initWithFrame:CGRectMake(24, 200, 340, 60)];
    self.label.text = @"fixture ready";
    [self.view addSubview:self.label];
    UIButton *button = [UIButton buttonWithType:UIButtonTypeSystem];
    button.frame = CGRectMake(24, 300, 200, 60);
    [button setTitle:@"Tap me" forState:UIControlStateNormal];
    [button addTarget:self action:@selector(tapped) forControlEvents:UIControlEventTouchUpInside];
    [self.view addSubview:button];
}
- (void)tapped {
    self.label.text = @"fixture tapped";
}
@end

@interface FixtureScene : UIResponder <UIWindowSceneDelegate>
@property (nonatomic, strong) UIWindow *window;
@end
@implementation FixtureScene
- (void)scene:(UIScene *)scene willConnectToSession:(UISceneSession *)session options:(UISceneConnectionOptions *)options {
    self.window = [[UIWindow alloc] initWithWindowScene:(UIWindowScene *)scene];
    self.window.rootViewController = [FixtureScreen new];
    [self.window makeKeyAndVisible];
}
@end

@interface FixtureApp : UIResponder <UIApplicationDelegate>
@end
@implementation FixtureApp
- (UISceneConfiguration *)application:(UIApplication *)application
    configurationForConnectingSceneSession:(UISceneSession *)session
                                   options:(UISceneConnectionOptions *)options {
    UISceneConfiguration *configuration = [[UISceneConfiguration alloc] initWithName:@"Default" sessionRole:session.role];
    configuration.delegateClass = FixtureScene.class;
    return configuration;
}
@end

int main(int argc, char **argv) {
    @autoreleasepool {
        return UIApplicationMain(argc, argv, nil, NSStringFromClass(FixtureApp.class));
    }
}
