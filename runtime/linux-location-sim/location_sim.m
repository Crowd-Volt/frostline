/* lab 2 C50: the simulator's simulated location, as CoreSimulator gives it (Simulator > Features > Location,
 * `simctl location`): a provider helper that hands locationd one fixed coordinate through CoreLocation's own
 * CLSimulationManager (the client of locationd's com.apple.locationd.simulation service). DisplayHost starts it as a
 * companion of the hosted locationd job, each time locationd is spawned (LINUX_DISPLAY_JOB_COMPANIONS), so an app that
 * never uses location starts neither.
 *
 *   frostline-locationsim LATITUDE LONGITUDE [ALTITUDE_M] [ACCURACY_M]
 *
 * Writes /frames/locationsim.ready (the coordinate) after locationd took the scenario; stderr frostline-locationsim lines.
 * CLSimulationManager (23F77 CoreLocation): clearSimulatedLocations, appendSimulatedLocation:, flush,
 * startLocationSimulation, locationDeliveryBehavior / locationRepeatBehavior (uint8). Delivery 0 = pass-through, repeat
 * 1 = repeat the last location, so every later request gets the same fix (INFERRED from the property names and the
 * behaviour MEASURED in C50's runs: fixes keep arriving). */
#import <Foundation/Foundation.h>
#import <objc/message.h>
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>

typedef struct { double latitude, longitude; } fl_coord;

int main(int argc, char **argv) {
    @autoreleasepool {
        if (argc < 3) { fprintf(stderr, "frostline-locationsim usage: LAT LON [ALT] [ACC]\n"); return 64; }
        double lat = atof(argv[1]), lon = atof(argv[2]);
        double alt = argc > 3 ? atof(argv[3]) : 0.0, acc = argc > 4 ? atof(argv[4]) : 5.0;
        if (lat < -90 || lat > 90 || lon < -180 || lon > 180 || acc <= 0) { fprintf(stderr, "frostline-locationsim bad coordinate\n"); return 64; }
        if (!dlopen("/System/Library/Frameworks/CoreLocation.framework/CoreLocation", RTLD_NOW)) {
            fprintf(stderr, "frostline-locationsim dlopen %s\n", dlerror()); return 69;
        }
        Class mc = NSClassFromString(@"CLSimulationManager"), lc = NSClassFromString(@"CLLocation");
        if (!mc || !lc) { fprintf(stderr, "frostline-locationsim no CLSimulationManager/CLLocation\n"); return 69; }
        id loc = ((id (*)(id, SEL, fl_coord, double, double, double, NSDate *))objc_msgSend)([lc alloc],
                   sel_registerName("initWithCoordinate:altitude:horizontalAccuracy:verticalAccuracy:timestamp:"),
                   (fl_coord){lat, lon}, alt, acc, acc, [NSDate date]);
        id m = [mc new];
        ((void (*)(id, SEL, unsigned char))objc_msgSend)(m, sel_registerName("setLocationDeliveryBehavior:"), 0);
        ((void (*)(id, SEL, unsigned char))objc_msgSend)(m, sel_registerName("setLocationRepeatBehavior:"), 1);
        ((void (*)(id, SEL))objc_msgSend)(m, sel_registerName("clearSimulatedLocations"));
        ((void (*)(id, SEL, id))objc_msgSend)(m, sel_registerName("appendSimulatedLocation:"), loc);
        ((void (*)(id, SEL))objc_msgSend)(m, sel_registerName("flush"));
        ((void (*)(id, SEL))objc_msgSend)(m, sel_registerName("startLocationSimulation"));
        ((void (*)(id, SEL))objc_msgSend)(m, sel_registerName("flush"));
        /* The proxy calls are asynchronous; keep the connection up long enough for locationd to take them. */
        [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:3.0]];
        fprintf(stderr, "frostline-locationsim set lat=%.6f lon=%.6f alt=%.1f acc=%.1f\n", lat, lon, alt, acc);
        FILE *f = fopen("/frames/locationsim.ready", "w");
        if (f) { fprintf(f, "%.6f,%.6f\n", lat, lon); fclose(f); }
        [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:2.0]];
    }
    return 0;
}
