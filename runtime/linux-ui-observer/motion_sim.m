/* CoreMotion's sensors for third-party apps: accelerometer, gyro, magnetometer and device motion, embedded in
 * LinuxUIObserver.dylib (the launched app's process only).
 *
 * Ported from x86Sim (https://github.com/x86sim/x86sim), host/simmotion/simmotion.m at
 * 629d26c87fa292bdafedea2974c3fece9ad1e837, GPL-3.0-or-later; docs/protocols/MOTION.md there describes the behaviour.
 * Frostline's changes: the sample comes from the observer's command channel (`frostline device motion`, verb
 * sensor-motion) instead of a state file, recordings are not played, the stand-in is on in every app whose bundle id is
 * not Apple's, and the status answer counts what the app read.
 *
 * Apple's simulator gives apps no motion sensors: every public CMMotionManager method forwards to an object that is only
 * set for an iOS app on a Mac, else answers NO or nil, so nothing a phone's daemons do changes what an app reads. This
 * replaces those public methods (push and pull, intervals, active and available flags) in the app's own process. The
 * objects handed to the app are CoreMotion's own, made with the initializers CoreMotion's sensor paths use
 * (CMAccelerometerData, CMGyroData, CMMagnetometerData; CMDeviceMotion from its device-motion sample, which builds the
 * CMAttitude and derives gravity from the quaternion), so Euler angles, rotation matrices, descriptions and coding are
 * Apple's. Their type encodings are checked against the runtime at load: an unknown one leaves CoreMotion alone.
 *
 * Before any `device motion set` (and after `device motion rest`) the device lies face up, still (fl_motion_rest). The
 * sample lives in the app's process: a relaunched app starts at rest again. */
#import <CoreMotion/CoreMotion.h>
#import <Foundation/Foundation.h>
#import <objc/message.h>
#import <objc/runtime.h>
#include <mach/mach_time.h>
#include <os/lock.h>
#include <stdatomic.h>
#include <stdio.h>
#include "fl_motion_sample.h"

typedef struct { float x, y, z; } fl_f3;
typedef struct { double w, x, y, z; } fl_q;
/* CoreMotion's device-motion sample as -[CMDeviceMotion initWithDeviceMotion:internal:timestamp:] takes it: the
 * quaternion goes to -[CMAttitude initWithQuaternion:], which computes gravity from it; the magnetic field is kept only
 * with a calibration level (1..6 = low, low, medium, medium, high, high; 0 = uncalibrated and zero, as with an arbitrary
 * frame). */
typedef struct {
	fl_q quaternion;        /* the attitude: device frame -> reference frame */
	fl_f3 userAcceleration; /* g */
	fl_f3 rotationRate;     /* rad/s */
	fl_f3 magneticField;    /* microtesla, calibrated */
	int magneticFieldCalibrationLevel;
	bool doingYawCorrection, doingBiasEstimation, initialized;
	float heading; /* degrees */
	bool fusedWithVision, usingVisionCorrections;
	int sensorLocation;
} fl_dm;
typedef struct { float headingAccuracy; fl_f3 magnetometerBiasEstimateVariance; float unused[2]; } fl_dm_internal;
/* iOS 26's CoreMotion: the internal part has no trailing floats, so at 16 bytes of floats it goes in registers, not
 * by reference: a different call */
typedef struct { float headingAccuracy; fl_f3 magnetometerBiasEstimateVariance; } fl_dm_internal26;

/* CoreMotion's own initializers. Declared on NSObject so that no CoreMotion class is referenced at link time: the
 * observer links without CoreMotion, and UIKitCore has already loaded it in every app. */
@interface NSObject (FLMotionInit)
- (instancetype)initWithAcceleration:(fl_f3)acceleration andTimestamp:(NSTimeInterval)timestamp;
- (instancetype)initWithRotationRate:(fl_f3)rate andTimestamp:(NSTimeInterval)timestamp;
- (instancetype)initWithMagneticField:(fl_f3)field andTimestamp:(NSTimeInterval)timestamp;
- (instancetype)initWithDeviceMotion:(fl_dm)motion internal:(fl_dm_internal)internal timestamp:(NSTimeInterval)timestamp;
@end

/* ---- the source: what the host sent (sensor-motion) */

static os_unfair_lock g_srclock = OS_UNFAIR_LOCK_INIT;
static bool g_isset;
static fl_motion_sample g_set;
static dispatch_queue_t g_queue;
/* unretained: the constructor sets them inside dyld's initializers, and retaining a class runs its +initialize (raw_class) */
static __unsafe_unretained Class g_accel_class, g_gyro_class, g_mag_class, g_dm_class;
static bool g_dm26;   /* CMDeviceMotion takes fl_dm_internal26 */
static int g_methods = -1;   /* methods replaced; -1 = the stand-in is off */
static const char *g_off = "not-started";   /* why the stand-in is off: a code the host turns into its message */

static fl_motion_sample src_now(void)
{
	os_unfair_lock_lock(&g_srclock);
	fl_motion_sample s = g_isset ? g_set : fl_motion_rest;
	os_unfair_lock_unlock(&g_srclock);
	return s;
}

/* CMLogItem's timestamps: seconds of mach time, as CoreMotion's samples carry */
static double uptime(void)
{
	static mach_timebase_info_data_t tb;
	if (!tb.denom)
		mach_timebase_info(&tb);
	return (double) mach_absolute_time() * tb.numer / tb.denom / 1e9;
}

static fl_f3 f3(const double *v)
{
	return (fl_f3) { (float) v[0], (float) v[1], (float) v[2] };
}

/* ---- the objects */

enum { K_ACCEL, K_GYRO, K_MAG, K_DM, KINDS };
static const char *const kind_names[KINDS] = { "accelerometer", "gyro", "magnetometer", "device_motion" };
static _Atomic long g_delivered[KINDS], g_pulled[KINDS], g_starts[KINDS];

@interface FLMotionSensor : NSObject {
@public
	os_unfair_lock lock;
	int kind;
	double interval;
	bool active;
	NSOperationQueue *queue;
	id handler;
	id last;
	dispatch_source_t timer;
	CMAttitudeReferenceFrame frame;
	double yaw0;
	bool yawSet;
	atomic_int pending;
}
@end
@implementation FLMotionSensor
- (void)dealloc
{
	if (timer)
		dispatch_source_cancel(timer);
}
@end

static id make(FLMotionSensor *s, fl_motion_sample x)
{
	double ts = uptime();
	switch (s->kind) {
	case K_ACCEL: return [[g_accel_class alloc] initWithAcceleration:f3(x.acc) andTimestamp:ts];
	case K_GYRO: return [[g_gyro_class alloc] initWithRotationRate:f3(x.rr) andTimestamp:ts];
	case K_MAG: return [[g_mag_class alloc] initWithMagneticField:f3(x.mf) andTimestamp:ts];
	}
	os_unfair_lock_lock(&s->lock);
	CMAttitudeReferenceFrame frame = s->frame;
	bool north = frame == CMAttitudeReferenceFrameXMagneticNorthZVertical || frame == CMAttitudeReferenceFrameXTrueNorthZVertical;
	/* an arbitrary frame's x is where the device's heading was at the start, as on a device: yaw starts at 0 */
	if (!north && !s->yawSet) {
		s->yaw0 = fl_motion_yaw_of(x.q);
		s->yawSet = true;
	}
	double yaw0 = north ? 0 : s->yaw0;
	os_unfair_lock_unlock(&s->lock);
	double q[4] = { x.q[0], x.q[1], x.q[2], x.q[3] };
	if (yaw0 != 0)
		fl_motion_unyaw(q, yaw0);
	fl_dm m = { .quaternion = { q[0], q[1], q[2], q[3] }, .userAcceleration = f3(x.ua), .rotationRate = f3(x.rr),
		.magneticField = north ? f3(x.mf) : (fl_f3) { 0, 0, 0 }, .magneticFieldCalibrationLevel = north ? 6 : 0,
		.doingYawCorrection = north, .doingBiasEstimation = true, .initialized = true,
		.heading = north ? fl_motion_heading_of(x.q) : -1, .sensorLocation = 0 };
	float acc = north ? 5 : -1;
	if (g_dm26)
		return ((id (*)(id, SEL, fl_dm, fl_dm_internal26, double)) objc_msgSend)([g_dm_class alloc],
			@selector(initWithDeviceMotion:internal:timestamp:), m, (fl_dm_internal26) { .headingAccuracy = acc }, ts);
	fl_dm_internal in = { .headingAccuracy = acc };
	return [[g_dm_class alloc] initWithDeviceMotion:m internal:in timestamp:ts];
}

/* ---- CMMotionManager's methods */

static os_unfair_lock g_mklock = OS_UNFAIR_LOCK_INIT;
static char g_key;

static FLMotionSensor *sensor(id mgr, int kind)
{
	os_unfair_lock_lock(&g_mklock);
	NSArray<FLMotionSensor *> *all = objc_getAssociatedObject(mgr, &g_key);
	if (!all) {
		NSMutableArray *a = [NSMutableArray array];
		for (int k = 0; k < KINDS; k++) {
			FLMotionSensor *s = [FLMotionSensor new];
			s->lock = OS_UNFAIR_LOCK_INIT;
			s->kind = k;
			s->interval = 0.01; /* CMMotionManager's defaults */
			s->frame = CMAttitudeReferenceFrameXArbitraryZVertical;
			[a addObject:s];
		}
		all = a;
		objc_setAssociatedObject(mgr, &g_key, all, OBJC_ASSOCIATION_RETAIN);
	}
	os_unfair_lock_unlock(&g_mklock);
	return all[kind];
}

/* one sample to the handler on its queue; at most two waiting there (a busy main queue would otherwise collect them
 * without bound) */
static void tick(FLMotionSensor *s)
{
	id d = make(s, src_now());
	os_unfair_lock_lock(&s->lock);
	s->last = d;
	NSOperationQueue *q = s->active ? s->queue : nil;
	id h = s->handler;
	os_unfair_lock_unlock(&s->lock);
	if (!q || !h || atomic_load(&s->pending) >= 2)
		return;
	atomic_fetch_add(&s->pending, 1);
	int kind = s->kind;
	__weak FLMotionSensor *ws = s;
	[q addOperationWithBlock:^{
		FLMotionSensor *ss = ws;
		if (ss)
			atomic_fetch_sub(&ss->pending, 1);
		atomic_fetch_add(&g_delivered[kind], 1);
		((void (^)(id, NSError *)) h)(d, nil);
	}];
}

static void retime(FLMotionSensor *s)
{
	uint64_t ns = (uint64_t) (s->interval * 1e9);
	dispatch_source_set_timer(s->timer, dispatch_time(DISPATCH_TIME_NOW, (int64_t) ns), ns, ns / 10);
}

static void start(id mgr, int kind, NSOperationQueue *q, id h, CMAttitudeReferenceFrame frame)
{
	FLMotionSensor *s = sensor(mgr, kind);
	atomic_fetch_add(&g_starts[kind], 1);
	os_unfair_lock_lock(&s->lock);
	s->queue = q;
	s->handler = [h copy]; /* an Objective-C caller may pass a block still on its stack */
	if (!s->active || (kind == K_DM && frame != s->frame))
		s->yawSet = false;
	s->active = true;
	if (kind == K_DM)
		s->frame = frame;
	bool push = q && h;
	dispatch_source_t t = s->timer, old = nil;
	if (push && !t) {
		t = s->timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, g_queue);
		__weak FLMotionSensor *ws = s;
		dispatch_source_set_event_handler(t, ^{
			FLMotionSensor *ss = ws;
			if (ss)
				tick(ss);
		});
		retime(s);
		dispatch_resume(t);
	} else if (!push && t) {
		old = t;
		s->timer = nil;
	}
	os_unfair_lock_unlock(&s->lock);
	if (old)
		dispatch_source_cancel(old);
}

static void stop(id mgr, int kind)
{
	FLMotionSensor *s = sensor(mgr, kind);
	os_unfair_lock_lock(&s->lock);
	dispatch_source_t t = s->timer;
	s->timer = nil;
	s->active = false;
	s->queue = nil;
	s->handler = nil;
	os_unfair_lock_unlock(&s->lock);
	if (t)
		dispatch_source_cancel(t);
}

/* pull: a sample of now while the sensor runs, its last one after a stop, nil before any start */
static id pull(id mgr, int kind)
{
	FLMotionSensor *s = sensor(mgr, kind);
	os_unfair_lock_lock(&s->lock);
	bool on = s->active;
	id last = s->last;
	os_unfair_lock_unlock(&s->lock);
	if (!on)
		return last;
	id d = make(s, src_now());
	os_unfair_lock_lock(&s->lock);
	s->last = d;
	os_unfair_lock_unlock(&s->lock);
	atomic_fetch_add(&g_pulled[kind], 1);
	return d;
}

static double interval(id mgr, int kind)
{
	return sensor(mgr, kind)->interval;
}

/* CoreMotion takes no interval under 0.01 s (100 Hz) */
static void set_interval(id mgr, int kind, double v)
{
	FLMotionSensor *s = sensor(mgr, kind);
	os_unfair_lock_lock(&s->lock);
	s->interval = v < 0.01 ? 0.01 : v;
	if (s->timer)
		retime(s);
	os_unfair_lock_unlock(&s->lock);
}

static bool active(id mgr, int kind)
{
	return sensor(mgr, kind)->active;
}

/* each sensor's methods (device motion's starts, which take a reference frame, are below) */
#define SENSOR(K, N)                                                                                                   \
	static double N##Interval(id self, SEL _cmd) { return interval(self, K); }                                     \
	static void N##SetInterval(id self, SEL _cmd, double v) { set_interval(self, K, v); }                         \
	static BOOL N##Active(id self, SEL _cmd) { return active(self, K); }                                           \
	static id N##Data(id self, SEL _cmd) { return pull(self, K); }                                                 \
	static void N##Stop(id self, SEL _cmd) { stop(self, K); }
#define STARTS(K, N)                                                                                                   \
	static void N##Start(id self, SEL _cmd) { start(self, K, nil, nil, 0); }                                       \
	static void N##StartQ(id self, SEL _cmd, NSOperationQueue *q, id h) { start(self, K, q, h, 0); }
SENSOR(K_ACCEL, accel)
SENSOR(K_GYRO, gyro)
SENSOR(K_MAG, mag)
SENSOR(K_DM, dm)
STARTS(K_ACCEL, accel)
STARTS(K_GYRO, gyro)
STARTS(K_MAG, mag)

static BOOL available(id self, SEL _cmd)
{
	return YES;
}

static void dmStartFrame(id self, SEL _cmd, CMAttitudeReferenceFrame f)
{
	start(self, K_DM, nil, nil, f);
}

static void dmStartFrameQ(id self, SEL _cmd, CMAttitudeReferenceFrame f, NSOperationQueue *q, id h)
{
	start(self, K_DM, q, h, f);
}

static void dmStartQ(id self, SEL _cmd, NSOperationQueue *q, id h)
{
	start(self, K_DM, q, h, CMAttitudeReferenceFrameXArbitraryZVertical);
}

static void dmStart(id self, SEL _cmd)
{
	start(self, K_DM, nil, nil, CMAttitudeReferenceFrameXArbitraryZVertical);
}

static CMAttitudeReferenceFrame dmFrame(id self, SEL _cmd)
{
	return sensor(self, K_DM)->frame;
}

static CMAttitudeReferenceFrame frames(id self, SEL _cmd)
{
	return CMAttitudeReferenceFrameXArbitraryZVertical | CMAttitudeReferenceFrameXArbitraryCorrectedZVertical |
		CMAttitudeReferenceFrameXMagneticNorthZVertical | CMAttitudeReferenceFrameXTrueNorthZVertical;
}

/* ---- the host's command (text_input.m's channel, verb sensor-motion; runs on the main queue) */

/* "set <16 numbers>" (fl_motion_parse), "rest" or "status". Answers the stand-in's state and what the app read: how many
 * times each sensor was started, how many samples its handlers ran and how many pull reads it made. A stand-in that is off
 * answers only why (off: apple-app, no-coremotion or layout). */
void fl_motion_command(NSString *argument, NSMutableDictionary *result)
{
	NSString *arg = argument ?: @"";
	if (g_methods < 0) {
		result[@"status"] = @"ok";
		result[@"off"] = @(g_off);
		return;
	}
	if ([arg hasPrefix:@"set "]) {
		fl_motion_sample s;
		if (!fl_motion_parse([arg substringFromIndex:4].UTF8String, &s)) {
			result[@"status"] = @"usage";
			result[@"reason"] = @"set takes 16 finite numbers in range: q (4), user acceleration, rotation rate, field, acceleration (3 each)";
			return;
		}
		os_unfair_lock_lock(&g_srclock);
		g_set = s;
		g_isset = true;
		os_unfair_lock_unlock(&g_srclock);
	} else if ([arg isEqualToString:@"rest"]) {
		os_unfair_lock_lock(&g_srclock);
		g_isset = false;
		os_unfair_lock_unlock(&g_srclock);
	} else if (![arg isEqualToString:@"status"]) {
		result[@"status"] = @"usage";
		result[@"reason"] = @"sensor-motion takes set, rest or status";
		return;
	}
	fl_motion_sample now = src_now();
	NSMutableDictionary *sensors = [NSMutableDictionary dictionary];
	for (int k = 0; k < KINDS; k++)
		sensors[@(kind_names[k])] = @{ @"starts": @(atomic_load(&g_starts[k])), @"delivered": @(atomic_load(&g_delivered[k])),
					       @"pulled": @(atomic_load(&g_pulled[k])) };
	result[@"status"] = @"ok";
	result[@"mode"] = g_isset ? @"set" : @"rest";
	result[@"methods"] = @(g_methods);
	result[@"sensors"] = sensors;
	result[@"acceleration"] = @[ @(now.acc[0]), @(now.acc[1]), @(now.acc[2]) ];
}

/* ---- loading */

/* objc_getClass without ARC: a Class ARC holds is retained, and retaining a class that has not run its +initialize sends
 * it a message, which runs it (see own_method) */
extern void *raw_class(const char *name) __asm__("_objc_getClass");

/* A class's own method, found without running its +initialize (class_getInstanceMethod would): this runs inside dyld's
 * initializers with its loader lock held, and a +initialize that waits for another thread which needs that lock hangs
 * the app before its first frame */
static Method own_method(void *c, SEL sel)
{
	unsigned n = 0;
	Method *ms = c ? class_copyMethodList((__bridge Class) c, &n) : NULL, found = NULL;
	for (unsigned i = 0; i < n && !found; i++)
		if (method_getName(ms[i]) == sel)
			found = ms[i];
	free(ms);
	return found;
}

/* a method's type encoding without its offsets, as this file declares it; or, given, the other OS version's */
static bool layout_ok2(const char *cls, const char *sel, const char *want, const char *alt, bool *isalt)
{
	Method m = own_method(raw_class(cls), sel_registerName(sel));
	const char *e = m ? method_getTypeEncoding(m) : NULL;
	char b[256];
	size_t n = 0;
	for (const char *p = e ? e : ""; *p && n + 1 < sizeof b; p++)
		if (*p < '0' || *p > '9')
			b[n++] = *p;
	b[n] = 0;
	if (e && !strcmp(b, want))
		return true;
	if (e && alt && !strcmp(b, alt))
		return *isalt = true;
	fprintf(stderr, "frostline-motion: -[%s %s] is %s, not %s: CoreMotion keeps no sensors\n", cls, sel, e ? e : "missing", want);
	return false;
}

static bool layout_ok(const char *cls, const char *sel, const char *want)
{
	return layout_ok2(cls, sel, want, NULL, NULL);
}

__attribute__((constructor)) static void motion_sim_init(void)
{
	const char *bundle = getenv("LINUX_UI_OBSERVER_BUNDLE");
	void *mm = raw_class("CMMotionManager");
	if (!bundle || !*bundle || !strncmp(bundle, "com.apple.", 10)) {   /* third-party apps only: Apple's keep their own */
		g_off = "apple-app";
		return;
	}
	if (!mm) {
		g_off = "no-coremotion";
		return;
	}
	if (!layout_ok("CMAccelerometerData", "initWithAcceleration:andTimestamp:", "@@:{?=fff}d") ||
	    !layout_ok("CMGyroData", "initWithRotationRate:andTimestamp:", "@@:{?=fff}d") ||
	    !layout_ok("CMMagnetometerData", "initWithMagneticField:andTimestamp:", "@@:{?=fff}d") ||
	    !layout_ok2("CMDeviceMotion", "initWithDeviceMotion:internal:timestamp:",
		        "@@:{?={?=dddd}{?=fff}{?=fff}{?=fff}iBBBfBBi}{?=f{?=fff}ff}d",
		        "@@:{?={?=dddd}{?=fff}{?=fff}{?=fff}iBBBfBBi}{?=f{?=fff}}d", &g_dm26)) {
		g_off = "layout";
		return;
	}
	g_accel_class = (__bridge Class) raw_class("CMAccelerometerData");
	g_gyro_class = (__bridge Class) raw_class("CMGyroData");
	g_mag_class = (__bridge Class) raw_class("CMMagnetometerData");
	g_dm_class = (__bridge Class) raw_class("CMDeviceMotion");
	g_queue = dispatch_queue_create("dev.frostline.motion", DISPATCH_QUEUE_SERIAL);
	static const struct { const char *sel; IMP imp; } hooks[] = {
		{ "isAccelerometerAvailable", (IMP) available },
		{ "isAccelerometerActive", (IMP) accelActive },
		{ "accelerometerUpdateInterval", (IMP) accelInterval },
		{ "setAccelerometerUpdateInterval:", (IMP) accelSetInterval },
		{ "accelerometerData", (IMP) accelData },
		{ "startAccelerometerUpdates", (IMP) accelStart },
		{ "startAccelerometerUpdatesToQueue:withHandler:", (IMP) accelStartQ },
		{ "stopAccelerometerUpdates", (IMP) accelStop },
		{ "isGyroAvailable", (IMP) available },
		{ "isGyroActive", (IMP) gyroActive },
		{ "gyroUpdateInterval", (IMP) gyroInterval },
		{ "setGyroUpdateInterval:", (IMP) gyroSetInterval },
		{ "gyroData", (IMP) gyroData },
		{ "startGyroUpdates", (IMP) gyroStart },
		{ "startGyroUpdatesToQueue:withHandler:", (IMP) gyroStartQ },
		{ "stopGyroUpdates", (IMP) gyroStop },
		{ "isMagnetometerAvailable", (IMP) available },
		{ "isMagnetometerActive", (IMP) magActive },
		{ "magnetometerUpdateInterval", (IMP) magInterval },
		{ "setMagnetometerUpdateInterval:", (IMP) magSetInterval },
		{ "magnetometerData", (IMP) magData },
		{ "startMagnetometerUpdates", (IMP) magStart },
		{ "startMagnetometerUpdatesToQueue:withHandler:", (IMP) magStartQ },
		{ "stopMagnetometerUpdates", (IMP) magStop },
		{ "isDeviceMotionAvailable", (IMP) available },
		{ "isDeviceMotionActive", (IMP) dmActive },
		{ "deviceMotionUpdateInterval", (IMP) dmInterval },
		{ "setDeviceMotionUpdateInterval:", (IMP) dmSetInterval },
		{ "deviceMotion", (IMP) dmData },
		{ "startDeviceMotionUpdates", (IMP) dmStart },
		{ "startDeviceMotionUpdatesToQueue:withHandler:", (IMP) dmStartQ },
		{ "startDeviceMotionUpdatesUsingReferenceFrame:", (IMP) dmStartFrame },
		{ "startDeviceMotionUpdatesUsingReferenceFrame:toQueue:withHandler:", (IMP) dmStartFrameQ },
		{ "stopDeviceMotionUpdates", (IMP) dmStop },
		{ "attitudeReferenceFrame", (IMP) dmFrame },
	};
	int n = 0;
	for (size_t i = 0; i < sizeof hooks / sizeof *hooks; i++) {
		Method m = own_method(mm, sel_registerName(hooks[i].sel));
		if (!m) {
			fprintf(stderr, "frostline-motion: CMMotionManager has no %s\n", hooks[i].sel);
			continue;
		}
		method_setImplementation(m, hooks[i].imp);
		n++;
	}
	Method fm = own_method((__bridge void *) object_getClass((__bridge id) mm), @selector(availableAttitudeReferenceFrames));
	if (fm)
		method_setImplementation(fm, (IMP) frames);
	g_methods = n;
	fprintf(stderr, "frostline-motion: CMMotionManager's sensors come from frostline device motion (%d methods)\n", n);
}
