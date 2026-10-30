// Genuine offscreen UIKit only. sendActionsForControlEvents is programmatic, not input.
#import <UIKit/UIKit.h>
#import <QuartzCore/QuartzCore.h>
#import <CoreGraphics/CoreGraphics.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <sys/sysctl.h>
#include <unistd.h>

static void phase(const char *name) {
  fprintf(stderr, "ui-frame-phase %s\n", name);
  fflush(stderr);
}

static void images(void) {
  for (uint32_t i = 0; i < _dyld_image_count(); ++i) {
    const struct mach_header *mh = _dyld_get_image_header(i);
    char uuid[33] = "none";
    if (mh && mh->magic == MH_MAGIC_64) {
      const struct load_command *lc = (const void *)((const char *)mh + sizeof(struct mach_header_64));
      for (uint32_t n = 0; n < mh->ncmds; ++n) {
        if (lc->cmd == LC_UUID) {
          const uint8_t *u = ((const struct uuid_command *)lc)->uuid;
          for (int j = 0; j < 16; ++j) snprintf(uuid + j * 2, 3, "%02x", u[j]);
          break;
        }
        lc = (const void *)((const char *)lc + lc->cmdsize);
      }
    }
    printf("ui-frame-image %u %s 0x%llx 0x%llx %s\n", i, uuid,
           (unsigned long long)(uintptr_t)mh,
           (unsigned long long)_dyld_get_image_vmaddr_slide(i), _dyld_get_image_name(i));
  }
  puts("ui-frame-observe");
  fflush(stdout);
  char c;
  while (read(STDIN_FILENO, &c, 1) == 1 && c != '\n') {}
}

@interface FrameTarget : NSObject
@property(nonatomic, strong) UILabel *label;
@property(nonatomic, strong) UIView *view;
@property(nonatomic) NSUInteger count;
- (void)pressed:(UIButton *)sender;
@end
@implementation FrameTarget
- (void)pressed:(UIButton *)sender {
  self.count += 1;
  self.label.text = @"Action received";
  self.view.backgroundColor = [UIColor colorWithRed:0.85 green:0.96 blue:0.88 alpha:1];
  [sender setTitle:@"Done" forState:UIControlStateNormal];
  phase("target-action-received");
}
@end

static int render(UIView *view, const char *path) {
  const size_t width = 320, height = 640, stride = width * 4;
  void *pixels = calloc(height, stride);
  CGColorSpaceRef space = CGColorSpaceCreateDeviceRGB();
  CGContextRef context = CGBitmapContextCreate(pixels, width, height, 8, stride, space,
      kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big);
  if (!pixels || !space || !context) { phase("bitmap-allocation-failed"); return 20; }
  [view setNeedsLayout];
  [view layoutIfNeeded];
  [view.layer displayIfNeeded];
  CGContextTranslateCTM(context, 0, height);
  CGContextScaleCTM(context, 1, -1);
  phase("CALayer-renderInContext-enter");
  [view.layer renderInContext:context];
  CGContextFlush(context);
  phase("CALayer-renderInContext-return");
  FILE *out = fopen(path, "wbx");
  if (!out) { perror(path); return 21; }
  size_t written = fwrite(pixels, 1, height * stride, out);
  int closed = fclose(out);
  CGContextRelease(context);
  CGColorSpaceRelease(space);
  free(pixels);
  if (written != height * stride || closed) return 22;
  printf("ui-frame-bitmap path=%s width=320 height=640 stride=1280 format=RGBA8-premultiplied bytes=%zu\n", path, written);
  fflush(stdout);
  return 0;
}

int main(int argc, char **argv) {
  setbuf(stdout, NULL);
  setbuf(stderr, NULL);
  char release[64] = "unknown";
  size_t size = sizeof(release);
  sysctlbyname("kern.osrelease", release, &size, NULL, 0);
  printf("ui-frame-main nonce=%s osrelease=%s window=none input=programmatic-sendActions\n", argc > 1 ? argv[1] : "", release);
  images();
  phase("autoreleasepool-enter");
  @autoreleasepool {
    phase("UIApplication-init-enter");
    UIApplication *application = [UIApplication sharedApplication];
    if (!application) application = [[UIApplication alloc] init];
    fprintf(stderr, "ui-frame-application %p singleton=%p\n", (__bridge void *)application,
            (__bridge void *)[UIApplication sharedApplication]);
    phase("UIApplication-init-return");
    phase("UIView-init-enter");
    UIView *view = [[UIView alloc] initWithFrame:CGRectMake(0, 0, 320, 640)];
    phase("UIView-init-return");
    view.backgroundColor = [UIColor colorWithRed:0.94 green:0.95 blue:0.98 alpha:1];
    phase("UILabel-init-enter");
    UILabel *label = [[UILabel alloc] initWithFrame:CGRectMake(24, 80, 272, 64)];
    label.text = @"UIKit on Linux";
    label.textColor = UIColor.blackColor;
    label.font = [UIFont systemFontOfSize:25];
    label.textAlignment = NSTextAlignmentCenter;
    [view addSubview:label];
    phase("UIButton-init-enter");
    UIButton *button = [UIButton buttonWithType:UIButtonTypeSystem];
    button.frame = CGRectMake(60, 200, 200, 56);
    button.backgroundColor = UIColor.whiteColor;
    [button setTitle:@"Run action" forState:UIControlStateNormal];
    [button setTitleColor:UIColor.blueColor forState:UIControlStateNormal];
    [view addSubview:button];
    FrameTarget *target = [FrameTarget new];
    target.label = label;
    target.view = view;
    [button addTarget:target action:@selector(pressed:) forControlEvents:UIControlEventTouchUpInside];
    phase("before-render");
    int rc = render(view, "/frames/before.rgba");
    if (rc) return rc;
    phase("programmatic-sendActions-enter");
    [button sendActionsForControlEvents:UIControlEventTouchUpInside];
    fprintf(stderr, "ui-frame-action-count %lu application=%p\n", (unsigned long)target.count, (__bridge void *)application);
    if (target.count != 1) return 23;
    phase("after-render");
    rc = render(view, "/frames/after.rgba");
    if (rc) return rc;
    printf("ui-frame-complete nonce=%s action-count=%lu offscreen=1 actual-window=0 actual-input=0\n", argv[1], (unsigned long)target.count);
    images();
  }
  return 0;
}
