/* PhoneHas: what an ordinary app asks of an iPhone, one question for each word on its command line (frostline up PhoneHas.app
 * --app-arg location --app-arg button). Every answer is one line "HAS <question> <what came>", in the log and on the screen.
 * It never asks for a permission by itself, but for the word "ask". phone_has.py builds it and says which line is not right.
 *
 *   location    the right to the place as the app finds it at its first line, and each fix or error
 *   ask         asks for the place while the app is used
 *   button      the system's location button: its size, and what a tap on it does
 *   share       the share sheet, for a text and a link
 *   picker      the photo picker
 *   snapshot    a picture of a map: how many colours it has (one or two = an empty one, about 55 = only the loading grid)
 *   voices      how many voices there are, and how many sound frames a sentence gives
 *   thumbs      small pictures of a PNG, a PDF and a text file
 *   apple       the system's button to sign in with Apple, drawn: its size and how many colours it has (its logo and words on black) */
#import <AVFoundation/AVFoundation.h>
#import <AuthenticationServices/AuthenticationServices.h>
#import <CoreLocation/CoreLocation.h>
#import <CoreLocationUI/CoreLocationUI.h>
#import <MapKit/MapKit.h>
#import <PhotosUI/PhotosUI.h>
#import <QuickLookThumbnailing/QuickLookThumbnailing.h>
#import <UIKit/UIKit.h>

@interface PhoneHas : UIResponder <UIApplicationDelegate, CLLocationManagerDelegate, PHPickerViewControllerDelegate>
@property(nonatomic, strong) UIWindow *window;
@property(nonatomic, strong) UILabel *lines;
@property(nonatomic, strong) UIStackView *stack;
@property(nonatomic, strong) CLLocationManager *place;
@property(nonatomic, strong) AVSpeechSynthesizer *speaker;
@property(nonatomic, strong) MKMapSnapshotter *map;
@end

static PhoneHas *app;

static void has(NSString *format, ...) NS_FORMAT_FUNCTION(1, 2);
static void has(NSString *format, ...) {
  va_list list;
  va_start(list, format);
  NSString *line = [[NSString alloc] initWithFormat:format arguments:list];
  va_end(list);
  NSLog(@"HAS %@", line);
  dispatch_async(dispatch_get_main_queue(), ^{
    app.lines.text = app.lines.text.length ? [app.lines.text stringByAppendingFormat:@"\n%@", line] : line;
  });
}

static NSString *said(NSError *error) {
  NSMutableString *words = [NSMutableString stringWithString:@"error"];
  for (NSError *e = error; e; e = e.userInfo[NSUnderlyingErrorKey]) [words appendFormat:@" %@ %ld", e.domain, (long)e.code];
  return words;
}

/* the colours of an image, counted in steps of 8 so that noise is not many colours */
static NSUInteger colours(CGImageRef image) {
  size_t w = CGImageGetWidth(image), h = CGImageGetHeight(image);
  NSMutableData *pixels = [NSMutableData dataWithLength:w * h * 4];
  CGColorSpaceRef space = CGColorSpaceCreateDeviceRGB();
  CGContextRef to = CGBitmapContextCreate(pixels.mutableBytes, w, h, 8, w * 4, space, (CGBitmapInfo)kCGImageAlphaPremultipliedLast);
  CGContextDrawImage(to, CGRectMake(0, 0, w, h), image);
  const uint8_t *p = pixels.bytes;
  NSMutableSet *seen = [NSMutableSet set];
  for (size_t i = 0; i < w * h; i += 3) [seen addObject:@((p[i * 4] >> 3) << 10 | (p[i * 4 + 1] >> 3) << 5 | p[i * 4 + 2] >> 3)];
  CGContextRelease(to);
  CGColorSpaceRelease(space);
  return seen.count;
}

@implementation PhoneHas
- (BOOL)application:(UIApplication *)application didFinishLaunchingWithOptions:(NSDictionary *)options {
  app = self;
  NSArray<NSString *> *words = NSProcessInfo.processInfo.arguments;
  self.lines = [UILabel new];
  self.lines.numberOfLines = 0;
  self.lines.font = [UIFont monospacedSystemFontOfSize:13 weight:UIFontWeightRegular];
  self.stack = [[UIStackView alloc] initWithArrangedSubviews:@[ self.lines ]];
  self.stack.axis = UILayoutConstraintAxisVertical;
  self.stack.alignment = UIStackViewAlignmentLeading;
  self.stack.spacing = 24;
  self.stack.translatesAutoresizingMaskIntoConstraints = NO;
  UIViewController *root = [UIViewController new];
  root.view.backgroundColor = UIColor.systemBackgroundColor;
  [root.view addSubview:self.stack];
  UILayoutGuide *safe = root.view.safeAreaLayoutGuide;
  [NSLayoutConstraint activateConstraints:@[
    [self.stack.topAnchor constraintEqualToAnchor:safe.topAnchor constant:16],
    [self.stack.leadingAnchor constraintEqualToAnchor:safe.leadingAnchor constant:16],
    [self.stack.trailingAnchor constraintEqualToAnchor:safe.trailingAnchor constant:-16],
  ]];
  self.window = [[UIWindow alloc] initWithFrame:UIScreen.mainScreen.bounds];
  self.window.rootViewController = root;
  [self.window makeKeyAndVisible];

  if ([words containsObject:@"location"] || [words containsObject:@"ask"]) [self location:[words containsObject:@"ask"]];
  if ([words containsObject:@"button"]) [self button];
  if ([words containsObject:@"snapshot"]) [self snapshot];
  if ([words containsObject:@"voices"]) [self voices];
  if ([words containsObject:@"thumbs"]) [self thumbs];
  if ([words containsObject:@"apple"]) [self apple];
  if ([words containsObject:@"share"] || [words containsObject:@"picker"]) {
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC), dispatch_get_main_queue(), ^{ [self present:words]; });
  }
  return YES;
}

- (void)present:(NSArray<NSString *> *)words {
  UIViewController *up;
  if ([words containsObject:@"share"]) {
    NSURL *link = [NSURL URLWithString:@"https://example.com/a/page"];
    up = [[UIActivityViewController alloc] initWithActivityItems:@[ @"A page to share", link ] applicationActivities:nil];
  } else {
    PHPickerConfiguration *how = [PHPickerConfiguration new];
    how.filter = PHPickerFilter.imagesFilter;
    PHPickerViewController *picker = [[PHPickerViewController alloc] initWithConfiguration:how];
    picker.delegate = self;
    up = picker;
  }
  [self.window.rootViewController presentViewController:up animated:YES completion:^{ has(@"presented %@", up.class); }];
}
- (void)picker:(PHPickerViewController *)picker didFinishPicking:(NSArray<PHPickerResult *> *)results {
  has(@"picker %lu picked", (unsigned long)results.count);
  if (results.count) {
    [results[0].itemProvider loadObjectOfClass:UIImage.class completionHandler:^(id<NSItemProviderReading> got, NSError *error) {
      UIImage *image = (UIImage *)got;
      if (image) has(@"picker.image %.0fx%.0f colours %lu", image.size.width, image.size.height, (unsigned long)colours(image.CGImage));
      else has(@"picker.image %@", said(error));
    }];
  }
  [picker dismissViewControllerAnimated:YES completion:nil];
}

- (void)location:(BOOL)ask {
  self.place = [CLLocationManager new];
  has(@"location.first %d", self.place.authorizationStatus);   /* the app's first line, before any delegate call */
  self.place.delegate = self;
  if (ask) [self.place requestWhenInUseAuthorization];
}
- (void)locationManagerDidChangeAuthorization:(CLLocationManager *)manager {
  CLAuthorizationStatus now = manager.authorizationStatus;
  has(@"location.now %d", now);
  if (now == kCLAuthorizationStatusAuthorizedWhenInUse || now == kCLAuthorizationStatusAuthorizedAlways) [manager startUpdatingLocation];
}
- (void)locationManager:(CLLocationManager *)manager didUpdateLocations:(NSArray<CLLocation *> *)locations {
  has(@"location.fix %.4f %.4f", locations.lastObject.coordinate.latitude, locations.lastObject.coordinate.longitude);
  [manager stopUpdatingLocation];
}
- (void)locationManager:(CLLocationManager *)manager didFailWithError:(NSError *)error { has(@"location.%@", said(error)); }

- (void)button {
  CLLocationButton *button = [[CLLocationButton alloc] initWithFrame:CGRectMake(0, 0, 220, 50)];
  button.icon = CLLocationButtonIconArrowFilled;
  button.label = CLLocationButtonLabelCurrentLocation;
  button.cornerRadius = 10;
  CGSize size = [button sizeThatFits:CGSizeMake(1000, 1000)];
  has(@"button.size %.0f %.0f", size.width, size.height);
  [button addTarget:self action:@selector(tapped) forControlEvents:UIControlEventTouchUpInside];
  [self.stack addArrangedSubview:button];
}
- (void)tapped {
  has(@"button.tapped");
  if (!self.place) [self location:NO];
}

- (void)snapshot {
  MKMapSnapshotOptions *what = [MKMapSnapshotOptions new];
  what.region = MKCoordinateRegionMakeWithDistance(CLLocationCoordinate2DMake(38.7223, -9.1393), 3000, 3000);
  what.size = CGSizeMake(200, 200);
  self.map = [[MKMapSnapshotter alloc] initWithOptions:what];
  [self.map startWithCompletionHandler:^(MKMapSnapshot *shot, NSError *error) {
    if (!shot) {
      has(@"snapshot %@", said(error));
      return;
    }
    has(@"snapshot %.0fx%.0f colours %lu", shot.image.size.width, shot.image.size.height, (unsigned long)colours(shot.image.CGImage));
    [self.stack addArrangedSubview:[[UIImageView alloc] initWithImage:shot.image]];
  }];
}

- (void)voices {
  NSArray<AVSpeechSynthesisVoice *> *all = AVSpeechSynthesisVoice.speechVoices;
  AVSpeechSynthesisVoice *english = [AVSpeechSynthesisVoice voiceWithLanguage:@"en-US"];
  has(@"voices %lu en-US %@", (unsigned long)all.count, english ? english.name : @"none");
  AVSpeechUtterance *words = [AVSpeechUtterance speechUtteranceWithString:@"Turn left in two hundred metres."];
  words.voice = english;
  self.speaker = [AVSpeechSynthesizer new];
  __block NSUInteger frames = 0;
  __block float loudest = 0;
  __block BOOL ended = NO;
  [self.speaker writeUtterance:words toBufferCallback:^(AVAudioBuffer *buffer) {
    AVAudioPCMBuffer *sound = (AVAudioPCMBuffer *)buffer;
    if (ended) return;
    if (![sound isKindOfClass:AVAudioPCMBuffer.class] || !sound.frameLength) {
      ended = YES;
      has(@"voices.sound frames %lu %@", (unsigned long)frames, loudest > 0.01f ? @"loud" : @"silent");
      return;
    }
    frames += sound.frameLength;
    for (AVAudioFrameCount i = 0; i < sound.frameLength; i += 8) {
      float v = sound.floatChannelData ? sound.floatChannelData[0][i] : sound.int16ChannelData ? sound.int16ChannelData[0][i] / 32768.0f : 0;
      loudest = MAX(loudest, fabsf(v));
    }
  }];
}

- (void)thumbs {
  NSURL *folder = [NSURL fileURLWithPath:NSTemporaryDirectory()];
  CGRect page = CGRectMake(0, 0, 400, 400);
  void (^draw)(void) = ^{
    [UIColor.systemOrangeColor setFill];
    UIRectFill(page);
    [@"QL" drawAtPoint:CGPointMake(90, 110) withAttributes:@{NSFontAttributeName : [UIFont boldSystemFontOfSize:150]}];
  };
  NSURL *png = [folder URLByAppendingPathComponent:@"has.png"], *pdf = [folder URLByAppendingPathComponent:@"has.pdf"], *text = [folder URLByAppendingPathComponent:@"has.txt"];
  [[[[UIGraphicsImageRenderer alloc] initWithSize:page.size] PNGDataWithActions:^(UIGraphicsImageRendererContext *c) { draw(); }] writeToURL:png atomically:YES];
  [[[[UIGraphicsPDFRenderer alloc] initWithBounds:page] PDFDataWithActions:^(UIGraphicsPDFRendererContext *c) {
    [c beginPage];
    draw();
  }] writeToURL:pdf atomically:YES];
  [@"A line of text.\nAnd another one.\n" writeToURL:text atomically:YES encoding:NSUTF8StringEncoding error:nil];
  for (NSURL *file in @[ png, pdf, text ]) {
    QLThumbnailGenerationRequest *ask = [[QLThumbnailGenerationRequest alloc] initWithFileAtURL:file size:CGSizeMake(64, 64) scale:1 representationTypes:QLThumbnailGenerationRequestRepresentationTypeThumbnail];
    [QLThumbnailGenerator.sharedGenerator generateBestRepresentationForRequest:ask completionHandler:^(QLThumbnailRepresentation *got, NSError *error) {
      if (got) has(@"thumbs.%@ %.0fx%.0f colours %lu", file.pathExtension, got.UIImage.size.width, got.UIImage.size.height, (unsigned long)colours(got.CGImage));
      else has(@"thumbs.%@ %@", file.pathExtension, said(error));
    }];
  }
}

- (void)apple {
  ASAuthorizationAppleIDButton *button = [ASAuthorizationAppleIDButton buttonWithType:ASAuthorizationAppleIDButtonTypeSignIn style:ASAuthorizationAppleIDButtonStyleBlack];
  button.frame = CGRectMake(0, 0, 240, 48);
  UIImage *drawn = [[[UIGraphicsImageRenderer alloc] initWithSize:button.bounds.size] imageWithActions:^(UIGraphicsImageRendererContext *c) {
    [button layoutIfNeeded];
    [button.layer renderInContext:c.CGContext];
  }];
  has(@"apple.button %.0fx%.0f colours %lu", drawn.size.width, drawn.size.height, (unsigned long)colours(drawn.CGImage));
  [self.stack addArrangedSubview:button];
}
@end

int main(int argc, char **argv) {
  @autoreleasepool { return UIApplicationMain(argc, argv, nil, @"PhoneHas"); }
}
