/* What a player tells the lock screen, and the buttons there, for `frostline device now-playing`.
 *
 * An app says what it plays to MPNowPlayingInfoCenter and takes play, pause, the next track and the rest from MPRemoteCommandCenter. On an iPhone
 * the lock screen, Control Center, headphones and the car are at the other end. Here the app is asked itself, and a press is given to the
 * app's own handlers by MediaPlayer's own way of delivering one, with an event of Apple's class. An app that does not use MediaPlayer is
 * not made to load it. */
#import <Foundation/Foundation.h>
#import <MediaPlayer/MediaPlayer.h>
#include <objc/message.h>

@interface MPRemoteCommandStatus : NSObject
- (NSInteger)statusCode;
@end
@interface MPRemoteCommand (Frostline)
- (BOOL)hasTargets;
- (MPRemoteCommandEvent *)newCommandEvent;
- (MPRemoteCommandEvent *)newCommandEventWithPositionTime:(double)seconds;
- (MPRemoteCommandEvent *)newCommandEventWithInterval:(double)seconds;
- (MPRemoteCommandEvent *)newCommandEventWithPlaybackRate:(float)rate;
- (void)invokeCommandWithEvent:(MPRemoteCommandEvent *)event completion:(void (^)(id statuses))done;
@end

static NSDictionary *buttons(void) {      // the command's word for it, and the property
    return @{@"play": @"playCommand", @"pause": @"pauseCommand", @"toggle": @"togglePlayPauseCommand", @"stop": @"stopCommand", @"next": @"nextTrackCommand",
             @"previous": @"previousTrackCommand", @"forward": @"skipForwardCommand", @"back": @"skipBackwardCommand", @"seek": @"changePlaybackPositionCommand",
             @"rate": @"changePlaybackRateCommand", @"like": @"likeCommand", @"dislike": @"dislikeCommand", @"bookmark": @"bookmarkCommand"};
}
static id number(id v) { return [v isKindOfClass:NSNumber.class] && isfinite([v doubleValue]) ? v : nil; }
static id words(id v) {
    if (![v isKindOfClass:NSString.class]) return nil;
    return [v length] > 300 ? [v substringToIndex:[v rangeOfComposedCharacterSequenceAtIndex:300].location] : v;
}

static void list(MPRemoteCommandCenter *center, NSMutableDictionary *out) {
    Class k = objc_getClass("MPNowPlayingInfoCenter");
    MPNowPlayingInfoCenter *told = (MPNowPlayingInfoCenter *)[k defaultCenter];
    NSDictionary *info = told.nowPlayingInfo;
    if (info.count) {
        NSMutableDictionary *v = [NSMutableDictionary new];
        v[@"title"] = words(info[@"title"]);
        v[@"artist"] = words(info[@"artist"]);
        v[@"album"] = words(info[@"albumTitle"]);
        v[@"duration"] = number(info[@"playbackDuration"]);
        v[@"elapsed"] = number(info[@"MPNowPlayingInfoPropertyElapsedPlaybackTime"]);
        v[@"rate"] = number(info[@"MPNowPlayingInfoPropertyPlaybackRate"]);
        if (number(info[@"MPNowPlayingInfoPropertyIsLiveStream"])) v[@"live"] = @([info[@"MPNowPlayingInfoPropertyIsLiveStream"] boolValue]);
        v[@"artwork"] = info[@"artwork"] ? @YES : @NO;
        out[@"playing"] = v;
    }
    NSMutableArray *all = [NSMutableArray new];
    NSDictionary *names = buttons();
    for (NSString *name in [names.allKeys sortedArrayUsingSelector:@selector(compare:)]) {
        MPRemoteCommand *c = [center valueForKey:names[name]];
        if (![c respondsToSelector:@selector(hasTargets)] || !c.hasTargets) continue;
        NSMutableDictionary *one = [@{@"button": name, @"enabled": @(c.enabled)} mutableCopy];
        if ([c respondsToSelector:@selector(preferredIntervals)]) one[@"seconds"] = number([(MPSkipIntervalCommand *)c preferredIntervals].firstObject);
        [all addObject:one];
    }
    out[@"buttons"] = all;
}

/* The host's commands. playing-list; playing-press {"button", "value"?} */
void fl_playing_command(NSString *verb, NSString *argument, NSMutableDictionary *result) {
    Class k = objc_getClass("MPRemoteCommandCenter");
    if (!k || !objc_getClass("MPNowPlayingInfoCenter")) { result[@"status"] = @"not-linked"; return; }
    NSDictionary *asked = argument.length ? [NSJSONSerialization JSONObjectWithData:[argument dataUsingEncoding:NSUTF8StringEncoding] options:0 error:NULL] : nil;
    NSMutableDictionary *out = [NSMutableDictionary new];
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    dispatch_async(dispatch_get_main_queue(), ^{
        MPRemoteCommandCenter *center = [k sharedCommandCenter];
        if (![verb isEqual:@"playing-press"]) {
            list(center, out);
            out[@"status"] = @"ok";
            dispatch_semaphore_signal(done);
            return;
        }
        NSString *name = [asked isKindOfClass:NSDictionary.class] ? asked[@"button"] : nil, *property = [name isKindOfClass:NSString.class] ? buttons()[name] : nil;
        NSNumber *value = number([asked isKindOfClass:NSDictionary.class] ? asked[@"value"] : nil);
        MPRemoteCommand *c = property ? [center valueForKey:property] : nil;
        MPRemoteCommandEvent *event = nil;
        if (![c respondsToSelector:@selector(invokeCommandWithEvent:completion:)]) out[@"status"] = @"unknown-command";
        else if (!c.hasTargets) out[@"status"] = @"no-target";
        else if (!c.enabled) out[@"status"] = @"disabled";
        else if ([name isEqual:@"seek"]) event = [c newCommandEventWithPositionTime:value.doubleValue];
        else if ([name isEqual:@"rate"]) event = [c newCommandEventWithPlaybackRate:value.floatValue];
        else if ([c respondsToSelector:@selector(newCommandEventWithInterval:)])
            event = [c newCommandEventWithInterval:value ? value.doubleValue : [(MPSkipIntervalCommand *)c preferredIntervals].firstObject.doubleValue ?: 15];
        else event = [c newCommandEvent];
        if (!event) {
            out[@"status"] = out[@"status"] ?: @"unknown-command";
            dispatch_semaphore_signal(done);
            return;
        }
        [c invokeCommandWithEvent:event completion:^(id statuses) {
            NSMutableArray *v = [NSMutableArray new];
            for (MPRemoteCommandStatus *s in [statuses isKindOfClass:NSArray.class] ? statuses : @[])
                if ([s respondsToSelector:@selector(statusCode)] && v.count < 8) [v addObject:@(s.statusCode)];
            out[@"said"] = v;
            out[@"status"] = @"ok";
            dispatch_semaphore_signal(done);
        }];
    });
    if (dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC))) { result[@"status"] = @"timeout"; return; }
    [result addEntriesFromDictionary:out];
}
