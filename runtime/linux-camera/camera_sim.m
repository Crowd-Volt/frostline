// FrostlineCamera.dylib: a camera for third-party apps, fed by `frostline device camera`. Apple's simulator runtime has no
// camera: its CMCapture is a simulator build that hands out one stand-in source with no attributes (AVFCapture lists no
// device from it) and whose FigCaptureSession never runs (StartRunning does nothing). There is no capture
// daemon to stand in for: AVFoundation's capture classes talk to these two in-process Fig objects only, through notifications on
// the local CMNotificationCenter. So this replaces the two at that boundary and leaves AVFoundation as Apple ships it:
//   - the source list returns a back and a front camera (Fig sources of our own class, with FigCaptureSourceAttributes and
//     FigCaptureSourceVideoFormats built from dictionaries as on a device): on iOS 27 -[FigCaptureSourceManager
//     copySourcesWithType:]; on iOS 26, which has no such class, +[AVCaptureFigVideoDevice _newFigCaptureSources], with the
//     attributes as a dictionary and CMCapture's SourceInfoArrayChanged posted when the camera turns on or off;
//   - the simulator session's vtable (one object class, found through FigCaptureSessionCreate) gets our SetConfiguration,
//     StartRunning, StopRunning, still image and section property entries, which run a session whose configuration names our
//     sources (any other configuration still goes to Apple's), and post what AVFCapture waits for: configuration committed /
//     live, started / stopped, a FigLocalQueue per video data and metadata sink (frames as CMSampleBuffers), a CAImageQueue per
//     preview sink (AVCaptureVideoPreviewLayer shows it), the photo sink's capture notifications with the photo's JPEG in an
//     IOSurface.
// Ported from x86Sim's host/simcam/simcam.m (GPL-3.0-or-later; see NOTICE). The frames differ: x86Sim's host streams them over a
// socket from ffmpeg; here they are drawn in the app's own process from what the core last set (`sensor-camera` on the observer's
// command channel, text_input.m): a picture or a video the core put in the device's /frames/camera-in inbox (decoded here with
// ImageIO and AVAssetReader), a QR code drawn from its text (CoreImage's generator) whose text AVCaptureMetadataOutput reports, or
// a test pattern. Nothing listens on a socket and nothing is read but that one inbox file, at the command. The observer dlopens this library at the first
// `sensor-camera` command, in third-party apps only; until the core turns the camera on, no camera is listed, as in Apple's
// simulator. An app lists cameras when it asks: one that asked before the camera was on asks again on its next discovery.
#import <Foundation/Foundation.h>
#import <AVFoundation/AVFoundation.h>
#import <CoreMedia/CoreMedia.h>
#import <CoreVideo/CoreVideo.h>
#import <CoreImage/CoreImage.h>
#import <IOSurface/IOSurfaceRef.h>
#import <QuartzCore/QuartzCore.h>
#import <ImageIO/ImageIO.h>
#import <VideoToolbox/VideoToolbox.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <mach/mach.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <pthread.h>
#include <unistd.h>
#include <errno.h>
#include <math.h>
#include <stdatomic.h>
#include "../linux-ui-observer/fl_app_name.h"

static int g_log;
#define LOG(...) do { if (g_log) { fprintf(stderr, "frostline-camera: " __VA_ARGS__); fputc('\n', stderr); } } while (0)
#define WARN(...) do { fprintf(stderr, "frostline-camera: " __VA_ARGS__); fputc('\n', stderr); } while (0)

// ---- Apple's private entry points and constants, looked up at run time (no SDK stubs for CMCapture / CMCaptureCore)

typedef OSStatus (*DerivedCreateFn)(CFAllocatorRef, const void*, const void*, CFTypeRef*);
static DerivedCreateFn pCMDerivedObjectCreate;
static void* (*pCMBaseObjectGetDerivedStorage)(CFTypeRef);
static const void* (*pCMBaseObjectGetVTable)(CFTypeRef);
static CFTypeRef (*pCMNotificationCenterGetDefaultLocalCenter)(void);
static OSStatus (*pCMNotificationCenterPostNotification)(CFTypeRef, CFStringRef, CFTypeRef, CFTypeRef, uint32_t);
static const void* (*pFigCaptureSourceGetClassID)(void);
static OSStatus (*pFigCaptureSessionCreate)(CFAllocatorRef, void*, void*, CFTypeRef*);
static OSStatus (*pFigLocalQueueCreate)(CFAllocatorRef, int, CFTypeRef*);
static OSStatus (*pFigLocalQueueEnqueue)(CFTypeRef, void*, void*);
static void* (*pFigCaptureGetTCCServer)(void);
static int (*pFigCaptureTCCAccessPreflight)(void*, CFStringRef);
static CFTypeRef (*pCAImageQueueCreate)(uint32_t, uint32_t, uint32_t);
static Boolean (*pCAImageQueueInsertImage)(CFTypeRef, int, uint64_t, uint32_t, void*, void*, double);
static Boolean (*pCAImageQueueInsertImageWithRotation)(CFTypeRef, int, uint64_t, uint32_t, uint32_t, void*, void*, double);
static void (*pCAImageQueueCollect)(CFTypeRef);

static void* sym(const char* name)
{
	void* p = dlsym(RTLD_DEFAULT, name);
	if (!p)
		WARN("missing %s", name);
	return p;
}
static CFStringRef K(const char* name)
{
	CFStringRef* p = (CFStringRef*) dlsym(RTLD_DEFAULT, name);
	if (!p || !*p) {
		WARN("missing constant %s", name);
		return CFSTR("frostline-missing");
	}
	return *p;
}

// notification names and payload keys (CMCapture, CMCaptureCore, CMCaptureDevice, Quagga, TCC)
static CFStringRef kNConfigCommitted, kNConfigLive, kNDidStart, kNDidStop, kNLocalQueue, kNImageQueue, kNDidStartPreviewing,
	kNDidStopPreviewing, kNFirstPreviewFrame, kNPrepared, kNWillBegin, kNWillCapture, kNDidCapture, kNStillComplete, kNReady;
static CFStringRef kPConfigID, kPError, kPSection, kPSettings, kPSurface, kPSurfaceSize, kPCodec, kPFileType, kPMetadata,
	kPPTS, kPHostTime, kPLocalQueue, kPImageQueue, kPRotation, kPIQWidth, kPIQHeight, kPStillW, kPStillH, kPManifest;
static CFStringRef kSAttributes, kSAttributesDict, kSFormats, kSLocked, kFMinRate, kFMaxRate, kFSensorW, kFSensorH, kTCCCamera;
static CFStringRef kBCount, kBArray, kBTimestamp, kBRect, kBCorners, kBDecode, kBType, kBRaw, kBQRVersion, kBQRECC, kBQRMask,
	kBarcodeTypeQR;

static int resolve(void)
{
	pCMDerivedObjectCreate = (DerivedCreateFn) sym("CMDerivedObjectCreate");
	pCMBaseObjectGetDerivedStorage = sym("CMBaseObjectGetDerivedStorage");
	pCMBaseObjectGetVTable = sym("CMBaseObjectGetVTable");
	pCMNotificationCenterGetDefaultLocalCenter = sym("CMNotificationCenterGetDefaultLocalCenter");
	pCMNotificationCenterPostNotification = sym("CMNotificationCenterPostNotification");
	pFigCaptureSourceGetClassID = sym("FigCaptureSourceGetClassID");
	pFigCaptureSessionCreate = sym("FigCaptureSessionCreate");
	pFigLocalQueueCreate = sym("FigLocalQueueCreate");
	pFigLocalQueueEnqueue = sym("FigLocalQueueEnqueue");
	pFigCaptureGetTCCServer = sym("FigCaptureGetTCCServer");
	pFigCaptureTCCAccessPreflight = sym("FigCaptureTCCAccessPreflight");
	pCAImageQueueCreate = sym("CAImageQueueCreate");
	pCAImageQueueInsertImage = sym("CAImageQueueInsertImage");
	pCAImageQueueInsertImageWithRotation = sym("CAImageQueueInsertImageWithRotation");
	pCAImageQueueCollect = sym("CAImageQueueCollect");
	if (!pCMDerivedObjectCreate || !pCMBaseObjectGetDerivedStorage || !pCMBaseObjectGetVTable || !pCMNotificationCenterPostNotification ||
		!pCMNotificationCenterGetDefaultLocalCenter || !pFigCaptureSourceGetClassID || !pFigCaptureSessionCreate || !pFigLocalQueueCreate ||
		!pFigLocalQueueEnqueue)
		return 0;
	kNConfigCommitted = K("kFigCaptureSessionNotification_ConfigurationCommitted");
	kNConfigLive = K("kFigCaptureSessionNotification_ConfigurationDidBecomeLive");
	kNDidStart = K("kFigCaptureSessionNotification_DidStartRunning");
	kNDidStop = K("kFigCaptureSessionNotification_DidStopRunning");
	kNLocalQueue = K("kFigCaptureSessionSinkNotification_LocalQueueUpdated");
	kNImageQueue = K("kFigCaptureSessionVideoPreviewSinkNotification_ImageQueueUpdated");
	kNDidStartPreviewing = K("kFigCaptureSessionPreviewSinkNotification_DidStartPreviewing");
	kNDidStopPreviewing = K("kFigCaptureSessionPreviewSinkNotification_DidStopPreviewing");
	kNFirstPreviewFrame = K("kFigCaptureSessionPreviewSinkNotification_DidDisplayFirstPreviewFrame");
	kNPrepared = K("kFigCaptureSessionIrisStillImageSinkNotification_PreparationComplete");
	kNWillBegin = K("kFigCaptureSessionIrisStillImageSinkNotification_WillBeginCapture");
	kNWillCapture = K("kFigCaptureSessionIrisStillImageSinkNotification_WillCaptureStillImage");
	kNDidCapture = K("kFigCaptureSessionIrisStillImageSinkNotification_DidCaptureStillImage");
	kNStillComplete = K("kFigCaptureSessionIrisStillImageSinkNotification_StillImageComplete");
	kNReady = K("kFigCaptureSessionIrisStillImageSinkNotification_ReadyForResponsiveRequest");
	kPConfigID = K("kFigCaptureSessionNotificationPayloadKey_ConfigurationID");
	kPError = K("kFigCaptureSessionNotificationPayloadKey_ErrorStatus");
	kPSection = K("kFigCaptureSessionNotificationPayloadKey_SectionID");
	kPSettings = K("kFigCaptureSessionNotificationPayloadKey_SettingsID");
	kPSurface = K("kFigCaptureSessionNotificationPayloadKey_Surface");
	kPSurfaceSize = K("kFigCaptureSessionNotificationPayloadKey_SurfaceSize");
	kPCodec = K("kFigCaptureSessionNotificationPayloadKey_PhotoCodec");
	kPFileType = K("kFigCaptureSessionNotificationPayloadKey_PhotoFileType");
	kPMetadata = K("kFigCaptureSessionNotificationPayloadKey_Metadata");
	kPPTS = K("kFigCaptureSessionNotificationPayloadKey_PresentationTimestamp");
	kPHostTime = K("kFigCaptureSessionNotificationPayloadKey_HostTimeUs");
	kPLocalQueue = K("kFigCaptureSessionLocalQueueUpdatedNotificationPayloadKey_LocalQueue");
	kPImageQueue = K("kFigCaptureSessionImageQueueUpdatedNotificationPayloadKey_ImageQueue");
	kPRotation = K("kFigCaptureSessionImageQueueUpdatedNotificationPayloadKey_RotationDegrees");
	kPIQWidth = K("kFigCaptureSessionImageQueueUpdatedNotificationPayloadKey_ImageQueueWidth");
	kPIQHeight = K("kFigCaptureSessionImageQueueUpdatedNotificationPayloadKey_ImageQueueHeight");
	kPStillW = K("kFigCaptureSessionWillBeginCaptureNotificationPayloadKey_StillWidth");
	kPStillH = K("kFigCaptureSessionWillBeginCaptureNotificationPayloadKey_StillHeight");
	kPManifest = K("kFigCaptureSessionWillBeginCaptureNotificationPayloadKey_PhotoManifest");
	// iOS 27 asks for the attributes as an object by the first key, iOS 26 as a dictionary by the second; each has one
	CFStringRef* attr = (CFStringRef*) dlsym(RTLD_DEFAULT, "kFigCaptureSourceProperty_Attributes");
	CFStringRef* dict = (CFStringRef*) dlsym(RTLD_DEFAULT, "kFigCaptureSourceProperty_AttributesDictionary");
	kSAttributes = attr && *attr ? *attr : CFSTR("frostline-missing");
	kSAttributesDict = dict && *dict ? *dict : CFSTR("frostline-missing");
	if (!(attr && *attr) && !(dict && *dict))
		WARN("missing constant kFigCaptureSourceProperty_Attributes(Dictionary)");
	kSFormats = K("kFigCaptureSourceProperty_Formats");
	kSLocked = K("kFigCaptureSourceProperty_LockedForConfiguration");
	kFMinRate = K("kFigSupportedFormat_VideoMinFrameRate");
	kFMaxRate = K("kFigSupportedFormat_VideoMaxFrameRate");
	kFSensorW = K("kFigCaptureStreamVideoFormatKey_SensorWidth");
	kFSensorH = K("kFigCaptureStreamVideoFormatKey_SensorHeight");
	kTCCCamera = K("kTCCServiceCamera");
	kBCount = K("kFigCaptureSampleBufferAttachmentKey_BarcodeMetadataObjectsCount");
	kBArray = K("kFigCaptureSampleBufferAttachmentKey_BarcodeMetadataObjectsArray");
	kBTimestamp = K("kFigBarcodeScannerSampleBufferProcessorMetadata_Timestamp");
	kBRect = K("kFigBarcodeScannerSampleBufferProcessorMetadata_BarcodeRect");
	kBCorners = K("kFigBarcodeScannerSampleBufferProcessorMetadata_BarcodeCorners");
	kBDecode = K("kFigBarcodeScannerSampleBufferProcessorMetadata_BarcodeDecodeData");
	kBType = K("kFigBarcodeScannerSampleBufferProcessorMetadata_BarcodeType");
	kBRaw = K("kFigBarcodeScannerSampleBufferProcessorMetadata_BarcodeRawData");
	kBQRVersion = K("kFigBarcodeScannerSampleBufferProcessorMetadata_QRSymbolVersion");
	kBQRECC = K("kFigBarcodeScannerSampleBufferProcessorMetadata_QRErrorCorrectionLevel");
	kBQRMask = K("kFigBarcodeScannerSampleBufferProcessorMetadata_QRMASK");
	if (!dlsym(RTLD_DEFAULT, "kBarcodeTypeQR"))
		dlopen("/System/Library/PrivateFrameworks/Quagga.framework/Quagga", RTLD_NOW | RTLD_GLOBAL);
	kBarcodeTypeQR = K("kBarcodeTypeQR");
	return 1;
}

// ---- what the camera sees, as the core last set it (`sensor-camera set|off`): under g_scene_lock. generation counts the
// changes, so a stream draws its frame again only after one.

static NSObject* g_scene_lock;
static BOOL g_on;
static CGImageRef g_picture; // retained: the core's picture, at most kPictureMax pixels on its long side
static CGImageRef g_qr;      // retained: the code drawn, one pixel a module
static NSString* g_code;     // the code's text, which AVCaptureMetadataOutput reports
static CGAffineTransform g_turn = {1, 0, 0, 1, 0, 0}; // how g_picture is turned to stand upright: a video's own track says it
@class FLCamVideo;
static FLCamVideo* g_video; // the video g_picture is the present frame of, or nil
static uint64_t g_generation;
static _Atomic uint64_t g_discoveries, g_frames, g_code_frames, g_photos;
static _Atomic int g_streams;
static unsigned long g_base_version, g_class_version; // the FigCaptureSession class patch_session_class found

enum { kPictureMax = 4096, kPictureBytesMax = 32 << 20, kCodeBytesMax = 1024 };

// Whether the core turned the camera on: without it there is no camera, as in Apple's simulator. Asked at each device discovery.
static BOOL cam_on(void)
{
	atomic_fetch_add(&g_discoveries, 1);
	@synchronized(g_scene_lock) { return g_on; }
}

typedef struct {
	BOOL on;
	CGImageRef picture, qr; // retained for the caller
	CGAffineTransform turn; // the picture's
	BOOL moving;		// the picture is a video's frame
	NSString* code;
	uint64_t generation;
} Scene;

static Scene scene_now(void)
{
	Scene s = {0};
	@synchronized(g_scene_lock) {
		s.on = g_on;
		s.picture = g_picture ? CGImageRetain(g_picture) : NULL;
		s.qr = g_qr ? CGImageRetain(g_qr) : NULL;
		s.turn = g_turn, s.moving = g_video != nil;
		s.code = g_code;
		s.generation = g_generation;
	}
	return s;
}

static void scene_release(Scene* s)
{
	if (s->picture)
		CGImageRelease(s->picture);
	if (s->qr)
		CGImageRelease(s->qr);
	s->picture = s->qr = NULL;
}


// The QR version that holds n bytes in byte mode at error correction M (ISO/IEC 18004 table 7), as CoreImage's generator picks
// it; past version 9 the count field is 16 bits, which is all the raw codewords (qr_raw) need to know.
static int qr_version(NSUInteger n)
{
	static const int capacity[] = {14, 26, 42, 62, 84, 106, 122, 152, 180};
	for (int v = 0; v < 9; v++)
		if (n <= (NSUInteger) capacity[v])
			return v + 1;
	return 10;
}

// The code's modules as an image (one pixel a module, its quiet zone included), from CoreImage's generator rendered on the CPU.
// NULL when it cannot: the code is still reported to the metadata output, over the test pattern.
static CGImageRef qr_image(NSString* text)
{
	CIFilter* f = [CIFilter filterWithName:@"CIQRCodeGenerator"];
	if (!f)
		return NULL;
	[f setValue:[text dataUsingEncoding:NSUTF8StringEncoding] forKey:@"inputMessage"];
	[f setValue:@"M" forKey:@"inputCorrectionLevel"];
	CIImage* out = f.outputImage;
	if (!out || CGRectIsEmpty(out.extent) || CGRectIsInfinite(out.extent))
		return NULL;
	CIContext* ctx = [CIContext contextWithOptions:@{kCIContextUseSoftwareRenderer : @YES}];
	return [ctx createCGImage:out fromRect:out.extent];
}

// The core's file from the inbox: name is one the core wrote (NN.EXT), opened without following a link, a regular file of at
// most kPictureBytesMax.
static NSData* file_from_inbox(NSString* name, const char** why)
{
	NSRegularExpression* re = [NSRegularExpression regularExpressionWithPattern:@"^[0-9]{2}\\.(png|jpg|heic|gif|mp4|mov)$" options:0 error:NULL];
	if (![re firstMatchInString:name options:0 range:NSMakeRange(0, name.length)]) {
		*why = "picture-name";
		return NULL;
	}
	NSString* path = [@"/frames/camera-in/" stringByAppendingString:name];
	int fd = open(path.fileSystemRepresentation, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
	struct stat st;
	if (fd < 0 || fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_size <= 0 || st.st_size > kPictureBytesMax) {
		if (fd >= 0)
			close(fd);
		*why = "picture-file";
		return NULL;
	}
	NSMutableData* d = [NSMutableData dataWithLength:(NSUInteger) st.st_size];
	size_t got = 0;
	while (got < d.length) {
		ssize_t k = read(fd, (char*) d.mutableBytes + got, d.length - got);
		if (k < 0 && errno == EINTR)
			continue;
		if (k <= 0)
			break;
		got += (size_t) k;
	}
	close(fd);
	if (got != d.length) {
		*why = "picture-file";
		return NULL;
	}
	return d;
}

// The picture of a file's bytes, decoded by ImageIO to at most kPictureMax pixels on its long side, upright by its EXIF tag.
static CGImageRef picture_from_data(NSData* d, const char** why)
{
	CGImageSourceRef src = CGImageSourceCreateWithData((__bridge CFDataRef) d, NULL);
	CGImageRef img = src ? CGImageSourceCreateThumbnailAtIndex(src, 0, (__bridge CFDictionaryRef) @{
		(__bridge NSString*) kCGImageSourceCreateThumbnailFromImageAlways : @YES,
		(__bridge NSString*) kCGImageSourceCreateThumbnailWithTransform : @YES,
		(__bridge NSString*) kCGImageSourceThumbnailMaxPixelSize : @(kPictureMax),
	}) : NULL;
	if (src)
		CFRelease(src);
	if (!img)
		*why = "picture-unreadable";
	return img;
}

// A video as the camera's picture: read by AVAssetReader in the app's process, frame after frame as the streams ask, and again
// from its beginning at its end. Its clock begins with the first frame a stream asks for and stands still while nobody asks, so
// an app that opens its camera later sees the video from its first frame on. A reader that cannot keep up lets the video run
// slower; it never holds a stream for more than kVideoCatchUp frames.
enum { kVideoCatchUp = 8 };
// AVFoundation's classes are looked up by name, not linked: an app that has not loaded it has no camera (no-capture).
static const double kVideoGap = 0.5; // seconds without a question after which the clock stood still

@interface FLCamVideo : NSObject
@property(nonatomic) CGAffineTransform turn;
@property(nonatomic) double seconds;
@property(nonatomic, readonly) NSURL* file;
@end

@implementation FLCamVideo {
	AVURLAsset* _asset;
	AVAssetTrack* _track;
	AVAssetReader* _reader;
	AVAssetReaderTrackOutput* _output;
	CMSampleBufferRef _next;      // the frame after the present one, once read
	double _began, _asked;	      // host time of the first frame and of the last question
	double _base, _round;	      // the track's first time stamp; how long the rounds before this one were
}

- (void)dealloc
{
	[_reader cancelReading];
	if (_next)
		CFRelease(_next);
	if (_file)
		[NSFileManager.defaultManager removeItemAtURL:_file error:NULL];
}

// From the beginning: a reader reads its track once.
- (BOOL)rewind
{
	[_reader cancelReading];
	_output = [NSClassFromString(@"AVAssetReaderTrackOutput") assetReaderTrackOutputWithTrack:_track
		outputSettings:@{(__bridge NSString*) kCVPixelBufferPixelFormatTypeKey : @(kCVPixelFormatType_32BGRA)}];
	_output.alwaysCopiesSampleData = NO;
	_reader = [NSClassFromString(@"AVAssetReader") assetReaderWithAsset:_asset error:NULL];
	if (!_reader || ![_reader canAddOutput:_output])
		return NO;
	[_reader addOutput:_output];
	return [_reader startReading];
}

// The next sample that holds a picture, or NULL at the end.
- (CMSampleBufferRef)read
{
	for (;;) {
		CMSampleBufferRef s = [_output copyNextSampleBuffer];
		if (!s || (CMSampleBufferGetImageBuffer(s) && CMTIME_IS_NUMERIC(CMSampleBufferGetPresentationTimeStamp(s))))
			return s;
		CFRelease(s);
	}
}

static CGImageRef frame_image(CMSampleBufferRef s)
{
	CGImageRef img = NULL;
	VTCreateCGImageFromCVPixelBuffer(CMSampleBufferGetImageBuffer(s), NULL, &img);
	return img;
}

// The bytes are kept as a file of the app's tmp folder while the video is the scene: AVFoundation reads videos by URL.
- (instancetype)initWithData:(NSData*)d name:(NSString*)name first:(CGImageRef*)first
{
	if (!(self = [super init]))
		return nil;
	NSString* file = [NSString stringWithFormat:@"frostline-camera-%@.%@", NSUUID.UUID.UUIDString, name.pathExtension];
	_file = [NSURL fileURLWithPath:[NSTemporaryDirectory() stringByAppendingPathComponent:file]];
	if (![d writeToURL:_file options:0 error:NULL])
		return nil;
	_asset = [NSClassFromString(@"AVURLAsset") URLAssetWithURL:_file options:nil];
	_track = [_asset tracksWithMediaType:@"vide"].firstObject;
	CGSize size = _track ? _track.naturalSize : CGSizeZero;
	_seconds = CMTimeGetSeconds(_asset.duration);
	if (!(size.width >= 1 && size.height >= 1 && size.width <= kPictureMax && size.height <= kPictureMax && isfinite(_seconds)) || ![self rewind])
		return nil;
	CMSampleBufferRef s = [self read];
	if (!s)
		return nil;
	_base = CMTimeGetSeconds(CMSampleBufferGetPresentationTimeStamp(s));
	*first = frame_image(s);
	CFRelease(s);
	// the turn alone, and only a quarter's: what a camera writes
	CGAffineTransform t = _track.preferredTransform;
	BOOL quarter = (fabs(t.a) == 1 && fabs(t.d) == 1 && !t.b && !t.c) || (fabs(t.b) == 1 && fabs(t.c) == 1 && !t.a && !t.d);
	_turn = quarter ? CGAffineTransformMake(t.a, t.b, t.c, t.d, 0, 0) : CGAffineTransformIdentity;
	return *first ? self : nil;
}

// The frame for the host time now when it is another than the last one returned, or NULL: the present one stays.
- (CGImageRef)frameAt:(double)now
{
	@synchronized(self) {
		if (!_asked)
			_began = now;
		else if (now - _asked > kVideoGap)
			_began += now - _asked;
		_asked = now;
		CMSampleBufferRef due = NULL;
		for (int i = 0; i < kVideoCatchUp; i++) {
			if (!_next && !(_next = [self read])) {
				// the end: the last frame stays its time, in which the next round's first one is read
				_round += MAX(_seconds, 0.05);
				if (![self rewind] || !(_next = [self read]))
					break;
			}
			double at = CMTimeGetSeconds(CMSampleBufferGetPresentationTimeStamp(_next)) - _base + _round;
			if (at > now - _began)
				break;
			if (due)
				CFRelease(due);
			due = _next, _next = NULL;
			if (i == kVideoCatchUp - 1)
				_began = now - at;
		}
		CGImageRef img = due ? frame_image(due) : NULL;
		if (due)
			CFRelease(due);
		return img;
	}
}
@end

// The number of the scene as it is now: a stream draws its frame again when it is another. A video's next frame is a new scene.
// Two streams may ask at once, so a frame becomes the scene before the next one is read: an older one never follows a newer.
static uint64_t scene_generation(void)
{
	FLCamVideo* video;
	@synchronized(g_scene_lock) { video = g_video; }
	@synchronized(video) {
		CGImageRef img = [video frameAt:CACurrentMediaTime()];
		@synchronized(g_scene_lock) {
			if (img && video == g_video) {
				CGImageRef old = g_picture;
				g_picture = img, img = old;
				g_generation++;
			}
			if (img)
				CGImageRelease(img);
			return g_generation;
		}
	}
}

// An app that is killed cannot take its video away: what lies there from before goes, all but the file that is in use
// (text_input.m does the same when an app starts).
static void old_videos_go(NSURL* used)
{
	NSString* tmp = NSTemporaryDirectory();
	for (NSString* name in [NSFileManager.defaultManager contentsOfDirectoryAtPath:tmp error:NULL])
		if ([name hasPrefix:@"frostline-camera-"] && ![name isEqualToString:used.lastPathComponent])
			unlink([tmp stringByAppendingPathComponent:name].fileSystemRepresentation);
}
// ---- sources: AVCaptureDevices come from FigCaptureSource objects (CMBaseObject class FigCaptureSource) whose
// "Attributes" is a FigCaptureSourceAttributes and "Formats" an array of FigCaptureSourceVideoFormat, both made from
// the dictionaries a device's capture stack builds them from (-initWithAttributesDictionary:,
// -initWithFigCaptureStreamFormatDictionary:).

typedef struct {
	uintptr_t version;
	size_t derivedStorageSize;
	void* equal;
	OSStatus (*invalidate)(CFTypeRef);
	void (*finalize)(CFTypeRef);
	CFStringRef (*copyDebugDescription)(CFTypeRef);
	OSStatus (*copyProperty)(CFTypeRef, CFStringRef, CFAllocatorRef, void*);
	OSStatus (*setProperty)(CFTypeRef, CFStringRef, CFTypeRef);
	void* reserved[8];
} BaseClass;

typedef struct {
	uintptr_t version;
	OSStatus (*lockForConfiguration)(CFTypeRef);
	OSStatus (*unlockForConfiguration)(CFTypeRef);
	OSStatus (*checkTCCAccess)(CFTypeRef);
	void* reserved[16];
} SourceClass;

// FigCaptureSession's class (kFigCaptureSessionSimulator_FigCaptureSessionSimulatorClass in iOS 27.2's CMCapture)
typedef struct {
	uintptr_t version;
	OSStatus (*setSectionProperty)(CFTypeRef, CFStringRef, CFStringRef, CFTypeRef);
	OSStatus (*copySectionProperty)(CFTypeRef, CFStringRef, CFStringRef, CFAllocatorRef, void*);
	OSStatus (*setConfiguration)(CFTypeRef, id);
	OSStatus (*startRunning)(CFTypeRef);
	OSStatus (*stopRunning)(CFTypeRef);
	void* fileSink[4];
	OSStatus (*stillImageSinkCaptureImage)(CFTypeRef, CFStringRef, id);
	OSStatus (*stillImageSinkPrepareToCaptureBracket)(CFTypeRef, CFStringRef, id);
	OSStatus (*irisStillImageSinkCaptureImage)(CFTypeRef, CFStringRef, id);
	OSStatus (*irisStillImageSinkPrepareToCapture)(CFTypeRef, CFStringRef, id);
} SessionClass;

typedef struct {
	uintptr_t reserved;
	const BaseClass* base;
	const void* derived;
} VTable;

enum { kErrValueNotAvailable = -12783, kErrNotAuthorized = -12782 };

@interface FLCamSource : NSObject
@property(nonatomic) int position; // 1 back, 2 front (AVCaptureDevicePosition)
@property(nonatomic, copy) NSString* uniqueID;
@property(nonatomic, strong) id attributes;          // a FigCaptureSourceAttributes (iOS 27)
@property(nonatomic, strong) NSDictionary* attributesDict; // the same as a dictionary (iOS 26 has no such class)
@property(nonatomic, strong) NSArray* formats;
@property(nonatomic, strong) NSMutableDictionary* props;
@property(atomic) int locks; // LockForConfiguration nesting: AVCaptureFigVideoDevice -isLockedForConfiguration asks for it
@end
@implementation FLCamSource
@end

static FLCamSource* source_of(CFTypeRef obj)
{
	void** st = pCMBaseObjectGetDerivedStorage(obj);
	return st ? (__bridge FLCamSource*) *st : nil;
}

static OSStatus src_invalidate(CFTypeRef obj) { return 0; }
static void src_finalize(CFTypeRef obj)
{
	void** st = pCMBaseObjectGetDerivedStorage(obj);
	if (st && *st) {
		CFRelease(*st);
		*st = NULL;
	}
}
static CFStringRef src_desc(CFTypeRef obj)
{
	return CFStringCreateWithFormat(NULL, NULL, CFSTR("<virtual camera %@>"), (__bridge CFStringRef) source_of(obj).uniqueID);
}
static OSStatus src_copyProperty(CFTypeRef obj, CFStringRef key, CFAllocatorRef a, void* out)
{
	FLCamSource* s = source_of(obj);
	id v = nil;
	if (CFEqual(key, kSAttributes) && s.attributes)
		v = s.attributes;
	else if (CFEqual(key, kSAttributesDict))
		v = s.attributesDict;
	else if (CFEqual(key, kSLocked))
		v = @(s.locks > 0);
	else if (CFEqual(key, kSFormats))
		v = s.formats;
	else
		@synchronized(s) { v = s.props[(__bridge NSString*) key]; }
	if (g_log > 1)
		LOG("source %s copyProperty %s -> %s", s.uniqueID.UTF8String, [(__bridge NSString*) key UTF8String], v ? "value" : "none");
	*(CFTypeRef*) out = v ? CFBridgingRetain(v) : NULL;
	return v ? 0 : kErrValueNotAvailable;
}
static OSStatus src_setProperty(CFTypeRef obj, CFStringRef key, CFTypeRef value)
{
	FLCamSource* s = source_of(obj);
	LOG("source %s setProperty %s", s.uniqueID.UTF8String, [(__bridge NSString*) key UTF8String]);
	@synchronized(s) { s.props[(__bridge NSString*) key] = (__bridge id) value; }
	return 0;
}
static OSStatus src_lock(CFTypeRef obj)
{
	FLCamSource* s = source_of(obj);
	@synchronized(s) { s.locks++; }
	return 0;
}
static OSStatus src_unlock(CFTypeRef obj)
{
	FLCamSource* s = source_of(obj);
	@synchronized(s) {
		if (s.locks > 0)
			s.locks--;
	}
	return 0;
}
static OSStatus src_tcc(CFTypeRef obj)
{
	if (!pFigCaptureTCCAccessPreflight || !pFigCaptureGetTCCServer)
		return 0;
	return pFigCaptureTCCAccessPreflight(pFigCaptureGetTCCServer(), kTCCCamera) == 0 ? 0 : kErrNotAuthorized;
}

static const BaseClass kSrcBase = {2, sizeof(void*), NULL, src_invalidate, src_finalize, src_desc, src_copyProperty, src_setProperty};
static const SourceClass kSrcClass = {1, src_lock, src_unlock, src_tcc};
static const VTable kSrcVTable = {0, &kSrcBase, &kSrcClass};

// The formats: 4:3 and 16:9 at the sizes apps ask presets for, each as 420v and 420f, 1-30 fps. The sensor is mounted
// in landscape as on an iPhone: buffers are landscape and a portrait preview turns them by 90 degrees (the host renders
// the scene that way, so it shows upright in a portrait app).
static NSArray* make_formats(int position)
{
	struct { int w, h; NSArray* presets; BOOL def; } dims[] = {
		{640, 480, @[@"AVCaptureSessionPreset640x480", @"AVCaptureSessionPresetLow", @"AVCaptureSessionPresetMedium"], NO},
		{1280, 720, @[@"AVCaptureSessionPreset1280x720", @"AVCaptureSessionPresetiFrame960x540", @"AVCaptureSessionPresetiFrame1280x720"], NO},
		{1920, 1080, @[@"AVCaptureSessionPresetHigh", @"AVCaptureSessionPreset1920x1080", @"AVCaptureSessionPresetInputPriority"], NO},
		{1920, 1440, @[@"AVCaptureSessionPresetPhoto"], YES},
	};
	Class cls = objc_getClass("FigCaptureSourceVideoFormat");
	NSMutableArray* out = [NSMutableArray array];
	int index = 0;
	for (size_t i = 0; i < sizeof dims / sizeof dims[0]; i++) {
		for (int full = 0; full < 2; full++) {
			OSType pf = full ? kCVPixelFormatType_420YpCbCr8BiPlanarFullRange : kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange;
			NSMutableDictionary* d = [@{
				@"Name" : [NSString stringWithFormat:@"frostline_%s_%dx%d", position == 2 ? "front" : "back", dims[i].w, dims[i].h],
				(__bridge NSString*) kCVPixelBufferPixelFormatTypeKey : @(pf),
				(__bridge NSString*) kCVPixelBufferWidthKey : @(dims[i].w),
				(__bridge NSString*) kCVPixelBufferHeightKey : @(dims[i].h),
				@"Index" : @(index++),
				(__bridge NSString*) kFMinRate : @1.0f,
				(__bridge NSString*) kFMaxRate : @30.0f,
				@"VideoDefaultMinFrameRate" : @30.0f,
				@"VideoDefaultMaxFrameRate" : @30.0f,
				(__bridge NSString*) kFSensorW : @4032,
				(__bridge NSString*) kFSensorH : @3024,
				// degrees; 0 / 180 would be a sensor mounted in portrait (AVCaptureIsSensorMountedInPortraitOrientation)
				@"SensorOrientation" : @90,
				@"AVCaptureSessionPresets" : dims[i].presets,
			} mutableCopy];
			if (dims[i].def && full)
				d[@"DefaultActiveFormat"] = @YES;
			id f = ((id (*)(id, SEL, id)) objc_msgSend)([cls alloc], sel_registerName("initWithFigCaptureStreamFormatDictionary:"), d);
			if (f)
				[out addObject:f];
		}
	}
	return out;
}

static NSArray* g_sources; // of CFTypeRef (bridged), the back and front cameras

static CFTypeRef make_source(int position)
{
	NSString* uid = [NSString stringWithFormat:@"com.apple.avfoundation.avcapturedevice.built-in_video:%d", position == 2 ? 1 : 0];
	NSDictionary* attrs = @{
		@"UniqueID" : uid,
		@"ModelID" : uid,
		@"Manufacturer" : @"Apple Inc.",
		@"LocalizedName" : position == 2 ? @"Front Camera" : @"Back Camera",
		@"NonLocalizedName" : position == 2 ? @"Front Camera" : @"Back Camera",
		@"Position" : @(position),
		@"DeviceType" : @2, // FigCaptureSourceDeviceType wide angle (AVCaptureDeviceTypeBuiltInWideAngleCamera)
		@"SourceType" : @1,
		@"FocalLength" : @6.86f,
		@"LensAperture" : @1.78f,
		@"AvailableNonObjectDetectionMetadataIdentifiers" : @[@"mdta/com.apple.quicktime.detected-machine-readable-code.QR"],
	};
	FLCamSource* s = [FLCamSource new];
	s.position = position;
	s.uniqueID = uid;
	Class attrClass = objc_getClass("FigCaptureSourceAttributes");
	if (attrClass)
		s.attributes = ((id (*)(id, SEL, id)) objc_msgSend)([attrClass alloc], sel_registerName("initWithAttributesDictionary:"), attrs);
	s.attributesDict = attrs;
	s.formats = make_formats(position);
	s.props = [NSMutableDictionary dictionary];
	CFTypeRef obj = NULL;
	OSStatus err = pCMDerivedObjectCreate(kCFAllocatorDefault, &kSrcVTable, pFigCaptureSourceGetClassID(), &obj);
	if (err || !obj) {
		WARN("CMDerivedObjectCreate (source): %d", (int) err);
		return NULL;
	}
	*(void**) pCMBaseObjectGetDerivedStorage(obj) = (void*) CFBridgingRetain(s);
	LOG("source %s: %lu formats", uid.UTF8String, (unsigned long) s.formats.count);
	return obj;
}

static FLCamSource* our_source(id src)
{
	for (id o in g_sources)
		if (o == src)
			return source_of((__bridge CFTypeRef) o);
	return nil;
}

typedef id (*CopySourcesFn)(id, SEL, int) NS_RETURNS_RETAINED;
static CopySourcesFn orig_copySources;
// copySourcesWithType: hands its caller a retained array (the copy family)
static id hook_copySources(id self, SEL sel, int type) NS_RETURNS_RETAINED;
static id our_sources(void) NS_RETURNS_RETAINED;
static id our_sources(void)
{
	static dispatch_once_t once;
	dispatch_once(&once, ^{
		NSMutableArray* a = [NSMutableArray array];
		for (int pos = 1; pos <= 2; pos++) {
			CFTypeRef s = make_source(pos);
			if (s)
				[a addObject:CFBridgingRelease(s)];
		}
		g_sources = a;
	});
	// copy: the caller owns the result
	return [g_sources copy];
}

static id hook_copySources(id self, SEL sel, int type)
{
	if (type == 1 && cam_on())
		return our_sources();
	return orig_copySources(self, sel, type);
}

// iOS 26 has no FigCaptureSourceManager: +[AVCaptureFigVideoDevice _newFigCaptureSources] asks CMCapture's
// FigCaptureSourceCopySources(1) (video), which in the simulator returns the one stand-in source (new: retained)
typedef id (*NewSourcesFn)(id, SEL) NS_RETURNS_RETAINED;
static NewSourcesFn orig_newSources;
static id hook_newSources(id cls, SEL sel) NS_RETURNS_RETAINED;
static id hook_newSources(id cls, SEL sel)
{
	if (cam_on())
		return our_sources();
	return orig_newSources(cls, sel);
}

// iOS 26's AVFCapture lists video devices once and lists them again on CMCapture's SourceInfoArrayChanged (any object,
// no payload), then posts AVCaptureDeviceWasConnected / Disconnected: so an app that looked before the camera
// came on (or went off) sees the change, as on a device when a camera is attached
static void sources_changed(BOOL was_on)
{
	BOOL on;
	@synchronized(g_scene_lock) { on = g_on; }
	if (!orig_newSources || on == was_on)
		return;
	static CFStringRef name;
	if (!name)
		name = K("kFigCaptureSourceNotification_SourceInfoArrayChanged");
	pCMNotificationCenterPostNotification(pCMNotificationCenterGetDefaultLocalCenter(), name, kCFBooleanTrue, NULL, 0);
}

// ---- frames: drawn here from the scene (x86Sim's host renders them with ffmpeg; this draws them the same way round)

@class FLCamSession;
static void session_deliver(FLCamSession* s, CVPixelBufferRef pb, NSDictionary* meta, CMTime pts);
static CVPixelBufferRef convert(CVPixelBufferRef src, OSType fmt, int w, int h);

@interface FLCamStream : NSObject
@property(nonatomic) int width, height, fps, position;
@property(nonatomic) int rotation; // what the video data output's connection asks: degrees clockwise from the sensor's
@property(nonatomic) BOOL mirrored;
@property(nonatomic) OSType format;
@property(nonatomic, weak) FLCamSession* session;
@property(atomic) BOOL stopped;
- (void)start;
- (void)stop;
@end

static void bars(CGContextRef ctx, CGRect r)
{
	// a test pattern: seven bars (white, yellow, cyan, green, magenta, red, blue)
	static const CGFloat c[7][3] = {{1, 1, 1}, {1, 1, 0}, {0, 1, 1}, {0, 1, 0}, {1, 0, 1}, {1, 0, 0}, {0, 0, 1}};
	CGFloat w = r.size.width / 7;
	for (int i = 0; i < 7; i++) {
		CGContextSetRGBFillColor(ctx, c[i][0] * 0.75, c[i][1] * 0.75, c[i][2] * 0.75, 1);
		CGContextFillRect(ctx, CGRectMake(r.origin.x + i * w, r.origin.y, w + 1, r.size.height));
	}
}

// One frame of the scene, as the stream asks for it: the scene fills a portrait frame (cropped), which is turned a quarter
// counterclockwise into the landscape sensor's frame, then as the connection asks (clockwise by rotation, then mirrored), as
// x86Sim's frame server draws it: so the scene shows upright in a portrait preview, as a phone held upright sees it. *meta is the
// code in view with its corners in the frame's pixels (the frame server's QR reader's answer), or nil.
static CVPixelBufferRef render_frame(FLCamStream* st, NSDictionary* __autoreleasing* meta)
{
	*meta = nil;
	int W = st.width, H = st.height;
	int theta = (((st.rotation - 90) % 360) + 360) % 360;
	double sw = theta % 180 ? H : W, sh = theta % 180 ? W : H;
	CVPixelBufferRef bgra = NULL;
	if (CVPixelBufferCreate(NULL, (size_t) W, (size_t) H, kCVPixelFormatType_32BGRA,
			(__bridge CFDictionaryRef) @{(__bridge NSString*) kCVPixelBufferIOSurfacePropertiesKey : @{}}, &bgra))
		return NULL;
	Scene sc = scene_now();
	CVPixelBufferLockBaseAddress(bgra, 0);
	CGColorSpaceRef cs = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
	CGContextRef ctx = CGBitmapContextCreate(CVPixelBufferGetBaseAddress(bgra), (size_t) W, (size_t) H, 8, CVPixelBufferGetBytesPerRow(bgra), cs,
		kCGImageAlphaPremultipliedFirst | kCGBitmapByteOrder32Little);
	CGColorSpaceRelease(cs);
	if (ctx) {
		CGContextSetRGBFillColor(ctx, 0, 0, 0, 1);
		CGContextFillRect(ctx, CGRectMake(0, 0, W, H));
		// pixels, y down, from the frame's middle; then the scene's turn: a point of the scene (from its middle, y down) lands at
		// t(point) in the frame
		CGContextTranslateCTM(ctx, 0, H);
		CGContextScaleCTM(ctx, 1, -1);
		CGAffineTransform t = CGAffineTransformMakeTranslation(W / 2.0, H / 2.0);
		if (st.mirrored)
			t = CGAffineTransformScale(t, -1, 1);
		t = CGAffineTransformRotate(t, theta * M_PI / 180);
		CGContextConcatCTM(ctx, t);
		CGRect scene = CGRectMake(-sw / 2, -sh / 2, sw, sh);
		double side = MIN(sw, sh) / 2;
		if (sc.on && sc.picture) {
			CGRect box = CGRectMake(-(CGFloat) CGImageGetWidth(sc.picture) / 2, -(CGFloat) CGImageGetHeight(sc.picture) / 2,
				CGImageGetWidth(sc.picture), CGImageGetHeight(sc.picture));
			CGSize up = CGRectApplyAffineTransform(box, sc.turn).size;
			double k = MAX(sw / up.width, sh / up.height);
			CGContextSaveGState(ctx);
			CGContextScaleCTM(ctx, k, k);
			CGContextConcatCTM(ctx, sc.turn);
			CGContextScaleCTM(ctx, 1, -1); // images draw y up
			CGContextSetInterpolationQuality(ctx, sc.moving ? kCGInterpolationLow : kCGInterpolationHigh);
			CGContextDrawImage(ctx, box, sc.picture);
			CGContextRestoreGState(ctx);
		} else if (sc.on && sc.qr) {
			CGContextSetRGBFillColor(ctx, 1, 1, 1, 1);
			CGContextFillRect(ctx, scene);
			CGContextSaveGState(ctx);
			CGContextScaleCTM(ctx, 1, -1);
			CGContextSetInterpolationQuality(ctx, kCGInterpolationNone);
			CGContextSetShouldAntialias(ctx, false);
			CGContextDrawImage(ctx, CGRectMake(-side / 2, -side / 2, side, side), sc.qr);
			CGContextRestoreGState(ctx);
		} else if (sc.on) {
			bars(ctx, scene);
		}
		CGContextRelease(ctx);
		if (sc.on && sc.code) {
			// the code's corners as a reader finds them (top left, top right, bottom right, bottom left of the scene): the drawn
			// code's, or the middle of the picture's, which holds the code it shows
			CGPoint q[4] = {{-side / 2, -side / 2}, {side / 2, -side / 2}, {side / 2, side / 2}, {-side / 2, side / 2}};
			NSMutableArray* corners = [NSMutableArray array];
			for (int i = 0; i < 4; i++) {
				CGPoint p = CGPointApplyAffineTransform(q[i], t);
				[corners addObject:@[@(p.x), @(p.y)]];
			}
			NSUInteger n = [sc.code lengthOfBytesUsingEncoding:NSUTF8StringEncoding];
			*meta = @{@"codes" : @[@{@"type" : @"qr", @"text" : sc.code, @"version" : @(qr_version(n)), @"ecc" : @1, @"mask" : @0, @"corners" : corners}]};
		}
	}
	CVPixelBufferUnlockBaseAddress(bgra, 0);
	scene_release(&sc);
	if (!ctx) {
		CVPixelBufferRelease(bgra);
		return NULL;
	}
	CVPixelBufferRef out = bgra;
	if (st.format != kCVPixelFormatType_32BGRA) {
		out = convert(bgra, st.format, W, H);
		CVPixelBufferRelease(bgra);
		if (!out)
			return NULL;
	}
	CVBufferSetAttachment(out, kCVImageBufferColorPrimariesKey, kCVImageBufferColorPrimaries_ITU_R_709_2, kCVAttachmentMode_ShouldPropagate);
	CVBufferSetAttachment(out, kCVImageBufferTransferFunctionKey, kCVImageBufferTransferFunction_ITU_R_709_2, kCVAttachmentMode_ShouldPropagate);
	CVBufferSetAttachment(out, kCVImageBufferYCbCrMatrixKey, kCVImageBufferYCbCrMatrix_ITU_R_709_2, kCVAttachmentMode_ShouldPropagate);
	return out;
}

@implementation FLCamStream {
	dispatch_source_t _timer;
	CVPixelBufferRef _frame;
	NSDictionary* _meta;
	uint64_t _generation, _ticks;
}

- (void)dealloc
{
	if (_timer && !self.stopped) {
		dispatch_source_cancel(_timer);
		atomic_fetch_sub(&g_streams, 1);
	}
	if (_frame)
		CVPixelBufferRelease(_frame);
}

// One tick: the frame drawn again after the scene changed, then to every sink. The same buffer goes out until the scene
// changes (a still scene; a sink that keeps a buffer keeps one nothing writes again). The code goes to the metadata sinks ten
// times a second while it is in view, as a reader's answers would.
- (void)tick
{
	if (self.stopped)
		return;
	uint64_t g = scene_generation();
	if (!_frame || g != _generation) {
		NSDictionary* meta = nil;
		CVPixelBufferRef f = render_frame(self, &meta);
		if (!f)
			return;
		if (_frame)
			CVPixelBufferRelease(_frame);
		_frame = f, _meta = meta, _generation = g;
		LOG("frame %dx%d %08x rotation %d%s: %s", self.width, self.height, self.format, self.rotation, self.mirrored ? " mirrored" : "",
			meta ? "a code in view" : "no code");
	}
	FLCamSession* s = self.session;
	if (!s)
		return;
	NSDictionary* meta = _meta && _ticks++ % (NSUInteger) MAX(1, self.fps / 10) == 0 ? _meta : nil;
	@autoreleasepool {
		session_deliver(s, _frame, meta, CMClockGetTime(CMClockGetHostTimeClock()));
	}
	atomic_fetch_add(&g_frames, 1);
	if (meta)
		atomic_fetch_add(&g_code_frames, 1);
}

- (void)start
{
	dispatch_queue_t q = dispatch_queue_create("dev.frostline.camera.stream", DISPATCH_QUEUE_SERIAL);
	_timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, q);
	uint64_t every = NSEC_PER_SEC / (uint64_t) MAX(1, self.fps);
	dispatch_source_set_timer(_timer, dispatch_time(DISPATCH_TIME_NOW, 0), every, every / 10);
	__weak FLCamStream* weak = self;
	dispatch_source_set_event_handler(_timer, ^{
		[weak tick];
	});
	atomic_fetch_add(&g_streams, 1);
	LOG("stream %dx%d at %d fps", self.width, self.height, self.fps);
	dispatch_resume(_timer);
}

- (void)stop
{
	if (self.stopped)
		return;
	self.stopped = YES;
	if (_timer) {
		dispatch_source_cancel(_timer);
		atomic_fetch_sub(&g_streams, 1);
	}
	LOG("stream stopped");
}
@end
// ---- the session

enum { kSinkPreview = 1, kSinkStill = 3, kSinkVideoData = 6, kSinkMetadata = 8, kSinkIris = 10 };

#pragma pack(push, 4)
// a FigLocalQueue message (CMCapture's FigLocalQueueEnqueue copies 20 bytes; type 3 = a sample buffer at offset 4,
// which AVCaptureVideoDataOutput / AVCaptureMetadataOutput -_handleLocalQueueMessage: hand to -_processSampleBuffer:)
typedef struct {
	int32_t type;
	CFTypeRef object;
	int32_t reserved[2];
} LocalQueueMessage;
#pragma pack(pop)

@interface FLCamSink : NSObject
@property(nonatomic, copy) NSString* sinkID;
@property(nonatomic) int type;
@property(nonatomic, strong) id connection;
@property(nonatomic) CFTypeRef queue; // FigLocalQueue or CAImageQueue, retained
@property(atomic) BOOL shown;
@property(atomic) BOOL hadCodes;
@property(nonatomic) uint32_t flip; // a preview's CAImageQueue image flags: its mirroring against the stream's
@end
@implementation FLCamSink
- (void)dealloc
{
	if (_queue)
		CFRelease(_queue);
}
@end

@interface FLCamSession : NSObject
@property(nonatomic) CFTypeRef ref; // not retained: the FigCaptureSession that owns this
@property(nonatomic, strong) dispatch_queue_t notifyQueue, workQueue, photoQueue;
@property(nonatomic, strong) id config;
@property(atomic) BOOL running;
@property(atomic) BOOL dead; // its FigCaptureSession is invalidated or gone: nothing more is posted for it
@property(atomic, strong) NSArray<FLCamSink*>* sinks;
@property(nonatomic, strong) FLCamSource* source;
@property(nonatomic, strong) FLCamStream* stream;
@property(nonatomic) CVPixelBufferRef latest; // retained, under @synchronized
@property(nonatomic) CMTime latestPTS;
@end
@implementation FLCamSession
- (void)dealloc
{
	if (_latest)
		CVPixelBufferRelease(_latest);
}
@end

static CFMutableDictionaryRef g_sessions; // FigCaptureSession pointer (not retained) -> FLCamSession; under g_lock
static NSObject* g_lock;
static BaseClass g_origSessionBase;
static SessionClass g_origSession;

static FLCamSession* session_for(CFTypeRef ref)
{
	@synchronized(g_lock) { return (__bridge FLCamSession*) CFDictionaryGetValue(g_sessions, ref); }
}

// On this thread, before the Fig call returns, as a capture server's notification comes before its reply: a running
// session's ConfigurationDidBecomeLive, which AVCaptureSession then waits for in the main run loop. Its handler is
// queued there first and the wait ends at once; posted later, UIKit's pending update runs in that wait instead and can
// re-enter a SwiftUI preview's makeUIView, which stalls on the session's graph lock until AVFoundation's timeout.
static void post_now(FLCamSession* s, CFStringRef name, NSDictionary* payload)
{
	if (g_log > 1)
		LOG("post %s %s", [(__bridge NSString*) name UTF8String], payload.description.UTF8String);
	else
		LOG("post %s", [(__bridge NSString*) name UTF8String]);
	pCMNotificationCenterPostNotification(pCMNotificationCenterGetDefaultLocalCenter(), name, s.ref, (__bridge CFTypeRef) payload, 0);
}

static void post(FLCamSession* s, CFStringRef name, NSDictionary* payload)
{
	CFTypeRef ref = s.ref;
	if (s.dead)
		return;
	CFRetain(ref);
	dispatch_async(s.notifyQueue, ^{
		post_now(s, name, payload);
		CFRelease(ref);
	});
}

static id msg(id o, const char* sel) { return o && [o respondsToSelector:sel_registerName(sel)] ? ((id (*)(id, SEL)) objc_msgSend)(o, sel_registerName(sel)) : nil; }
static long long msg_ll(id o, const char* sel) { return o && [o respondsToSelector:sel_registerName(sel)] ? ((long long (*)(id, SEL)) objc_msgSend)(o, sel_registerName(sel)) : 0; }
static int msg_i(id o, const char* sel) { return o && [o respondsToSelector:sel_registerName(sel)] ? ((int (*)(id, SEL)) objc_msgSend)(o, sel_registerName(sel)) : 0; }
static BOOL msg_b(id o, const char* sel) { return o && [o respondsToSelector:sel_registerName(sel)] ? ((BOOL (*)(id, SEL)) objc_msgSend)(o, sel_registerName(sel)) : NO; }

// the configuration's connections whose source is one of ours (nil: none, the session stays Apple's)
static NSArray* our_connections(id config, FLCamSource* __strong* src)
{
	NSMutableArray* out = [NSMutableArray array];
	for (id c in msg(config, "connectionConfigurations")) {
		FLCamSource* s = our_source(msg(msg(c, "sourceConfiguration"), "source"));
		if (!s)
			continue;
		if (src)
			*src = s;
		[out addObject:c];
	}
	return out.count ? out : nil;
}

static int sink_type(id connection) { return msg_i(msg(connection, "sinkConfiguration"), "sinkType"); }
static NSString* sink_id(id connection) { return msg(msg(connection, "sinkConfiguration"), "sinkID"); }

// What the frame stream must be: a video data output's size and pixel format when there is one (its connection's
// output size and format, as AVCaptureVideoDataOutput's videoSettings and the session preset resolve them), else the
// source format's size. The preview and photo sinks use the same frames.
static void stream_shape(NSArray* conns, int* w, int* h, OSType* fmt, int* rot, BOOL* mirror)
{
	*w = 1920, *h = 1080, *fmt = kCVPixelFormatType_32BGRA, *rot = 0, *mirror = NO;
	BOOL vdo = NO;
	for (id c in conns) {
		id req = msg(msg(c, "sourceConfiguration"), "requiredFormat");
		if (req && !vdo) {
			long long d = msg_ll(req, "dimensions");
			if ((int) d > 0 && (int) (d >> 32) > 0)
				*w = (int) d, *h = (int) (d >> 32);
		}
		if (sink_type(c) == kSinkVideoData) {
			int ow = msg_i(c, "outputWidth"), oh = msg_i(c, "outputHeight");
			OSType of = (OSType) msg_i(c, "outputFormat");
			if (ow > 0 && oh > 0)
				*w = ow, *h = oh;
			if (of)
				*fmt = of;
			// the connection's videoRotationAngle / isVideoMirrored: the capture server turns the buffers (iOS 17)
			*rot = ((msg_i(c, "rotationDegrees") % 360) + 360) % 360;
			*mirror = msg_b(c, "mirroringEnabled");
			vdo = YES;
		}
	}
	// the host's NV12 / BGRA: other formats come as the nearest of the two
	if (*fmt != kCVPixelFormatType_420YpCbCr8BiPlanarFullRange && *fmt != kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange)
		*fmt = kCVPixelFormatType_32BGRA;
	*w &= ~1, *h &= ~1;
}

static void sinks_start(FLCamSession* s)
{
	for (FLCamSink* k in s.sinks) {
		if (k.type == kSinkVideoData || k.type == kSinkMetadata) {
			CFTypeRef q = NULL;
			OSStatus e = pFigLocalQueueCreate(kCFAllocatorDefault, 14, &q);
			if (e || !q) {
				WARN("FigLocalQueueCreate: %d", (int) e);
				continue;
			}
			k.queue = q;
			post(s, kNLocalQueue, @{(__bridge NSString*) kPSection : k.sinkID, (__bridge NSString*) kPLocalQueue : (__bridge id) q});
		} else if (k.type == kSinkPreview && pCAImageQueueCreate) {
			int w = s.stream.width, h = s.stream.height;
			CFTypeRef q = pCAImageQueueCreate((uint32_t) w, (uint32_t) h, 4);
			if (!q) {
				WARN("CAImageQueueCreate failed");
				continue;
			}
			k.queue = q;
			k.shown = NO;
			// a mirrored preview (the front camera's, by default) from frames that are not, or the other way round: the
			// image queue flips them: its flag 1 mirrors a landscape frame the layer turns upright left to right (2 would
			// turn it upside down), 2 a frame that comes upright
			BOOL mirror = msg_b(k.connection, "mirroringEnabled") != s.stream.mirrored;
			k.flip = mirror ? (s.stream.rotation % 180 ? 2 : 1) : 0;
			post(s, kNImageQueue, @{
				(__bridge NSString*) kPSection : k.sinkID,
				(__bridge NSString*) kPImageQueue : (__bridge id) q,
				// the frames are turned as the video data output's connection asks (the stream's); the layer turns them
				// the rest of the way to its own connection's angle
				(__bridge NSString*) kPRotation : @((float) s.stream.rotation),
				(__bridge NSString*) kPIQWidth : @((float) w),
				(__bridge NSString*) kPIQHeight : @((float) h),
			});
			post(s, kNDidStartPreviewing, @{(__bridge NSString*) kPSection : k.sinkID});
		}
	}
}

static void sinks_stop(FLCamSession* s)
{
	for (FLCamSink* k in s.sinks)
		if (k.type == kSinkPreview && k.queue)
			post(s, kNDidStopPreviewing, @{(__bridge NSString*) kPSection : k.sinkID});
}

// (re)build the sinks and the stream from the configuration; on the work queue
static void session_apply(FLCamSession* s)
{
	FLCamSource* src = nil;
	NSArray* conns = our_connections(s.config, &src);
	s.source = src;
	NSMutableArray* sinks = [NSMutableArray array];
	for (id c in conns) {
		if ([c respondsToSelector:sel_registerName("enabled")] && !msg_b(c, "enabled"))
			continue;
		FLCamSink* k = [FLCamSink new];
		k.sinkID = sink_id(c);
		k.type = sink_type(c);
		k.connection = c;
		if (k.sinkID)
			[sinks addObject:k];
		LOG("sink type %d: %dx%d %08x rotation %d%s", k.type, msg_i(c, "outputWidth"), msg_i(c, "outputHeight"), msg_i(c, "outputFormat"),
			msg_i(c, "rotationDegrees"), msg_b(c, "mirroringEnabled") ? " mirrored" : "");
		if (g_log > 1)
			LOG("%s", [c description].UTF8String);
	}
	int w, h, rot;
	BOOL mirror;
	OSType fmt;
	stream_shape(conns, &w, &h, &fmt, &rot, &mirror);
	FLCamStream* old = s.stream;
	if (old && (old.width != w || old.height != h || old.format != fmt || old.position != src.position || old.rotation != rot ||
				   old.mirrored != mirror || !s.running)) {
		[old stop];
		s.stream = nil;
	}
	s.sinks = sinks;
	if (!s.running)
		return;
	if (!s.stream) {
		FLCamStream* st = [FLCamStream new];
		st.width = w, st.height = h, st.format = fmt, st.fps = 30, st.position = src.position, st.rotation = rot, st.mirrored = mirror;
		st.session = s;
		s.stream = st;
		[st start];
	}
	sinks_start(s);
}

static void enqueue_sample(CFTypeRef q, CMSampleBufferRef sb)
{
	LocalQueueMessage m = {3, sb, {0, 0}};
	pFigLocalQueueEnqueue(q, &m, NULL);
}

static CMSampleBufferRef make_sample(CVPixelBufferRef pb, CMTime pts)
{
	CMVideoFormatDescriptionRef fd = NULL;
	if (CMVideoFormatDescriptionCreateForImageBuffer(NULL, pb, &fd))
		return NULL;
	CMSampleTimingInfo t = {.duration = CMTimeMake(1, 30), .presentationTimeStamp = pts, .decodeTimeStamp = kCMTimeInvalid};
	CMSampleBufferRef sb = NULL;
	CMSampleBufferCreateReadyWithImageBuffer(NULL, pb, fd, &t, &sb);
	CFRelease(fd);
	return sb;
}

// A turn of the sensor's image as a connection asks for it: clockwise by "rot" degrees, then mirrored left to right;
// as a 2x2 matrix on (x right, y down)
typedef struct {
	int a, b, c, d;
} Mat;
static Mat mat_mul(Mat p, Mat q) { return (Mat){p.a * q.a + p.b * q.c, p.a * q.b + p.b * q.d, p.c * q.a + p.d * q.c, p.c * q.b + p.d * q.d}; }
static Mat turn(int rot, BOOL mirror)
{
	Mat r = {1, 0, 0, 1};
	for (int k = ((rot % 360) + 360) % 360 / 90; k > 0; k--)
		r = mat_mul((Mat){0, -1, 1, 0}, r);
	return mirror ? mat_mul((Mat){-1, 0, 0, 1}, r) : r;
}
static Mat mat_inv(Mat m) { return (Mat){m.a, m.c, m.b, m.d}; } // orthogonal

static NSData* qr_raw(NSString* text, int version)
{
	// the QR data codewords for one byte-mode segment (mode 0100, an 8-bit count up to version 9, else 16 bits, the
	// bytes, terminator): what MRCDescriptorDecodePayload decodes AVMetadataMachineReadableCodeObject.stringValue from
	NSData* b = [text dataUsingEncoding:NSUTF8StringEncoding];
	NSMutableData* out = [NSMutableData data];
	uint32_t acc = 0;
	int nbits = 0;
	uint32_t vals[4] = {4, (uint32_t) b.length, 0, 0};
	int lens[4] = {4, version <= 9 ? 8 : 16, 0, 0};
	for (int part = 0; part < 4; part++) {
		NSUInteger count = part == 2 ? b.length : 1;
		for (NSUInteger i = 0; i < count; i++) {
			uint32_t v = part == 2 ? ((const uint8_t*) b.bytes)[i] : vals[part];
			int n = part == 2 ? 8 : (part == 3 ? 4 : lens[part]);
			for (int bit = n - 1; bit >= 0; bit--) {
				acc = acc << 1 | ((v >> bit) & 1);
				if (++nbits == 8) {
					uint8_t c = (uint8_t) acc;
					[out appendBytes:&c length:1];
					acc = 0, nbits = 0;
				}
			}
		}
	}
	if (nbits) {
		uint8_t c = (uint8_t) (acc << (8 - nbits));
		[out appendBytes:&c length:1];
	}
	return out;
}

// A point of the stream's frame (normalized) in the sensor's own frame, where AVMetadataObject bounds are
static CGPoint to_sensor(double x, double y, int rot, BOOL mirror)
{
	Mat m = mat_inv(turn(rot, mirror));
	double cx = x - 0.5, cy = y - 0.5;
	return CGPointMake(m.a * cx + m.b * cy + 0.5, m.c * cx + m.d * cy + 0.5);
}

static NSArray* barcode_objects(NSDictionary* meta, size_t w, size_t h, CMTime pts, int rot, BOOL mirror)
{
	NSMutableArray* out = [NSMutableArray array];
	NSDictionary* ts = CFBridgingRelease(CMTimeCopyAsDictionary(pts, NULL));
	for (NSDictionary* c in meta[@"codes"]) {
		NSArray* pts4 = c[@"corners"];
		if (pts4.count != 4 || ![c[@"text"] isKindOfClass:[NSString class]])
			continue;
		double minx = 1, miny = 1, maxx = 0, maxy = 0;
		NSMutableArray* corners = [NSMutableArray array];
		for (NSArray* p in pts4) {
			CGPoint q = to_sensor([p[0] doubleValue] / (double) w, [p[1] doubleValue] / (double) h, rot, mirror);
			minx = MIN(minx, q.x), miny = MIN(miny, q.y), maxx = MAX(maxx, q.x), maxy = MAX(maxy, q.y);
			[corners addObject:CFBridgingRelease(CGPointCreateDictionaryRepresentation(q))];
		}
		int version = [c[@"version"] intValue] ?: 1;
		NSDictionary* decode = @{
			(__bridge NSString*) kBType : (__bridge NSString*) kBarcodeTypeQR,
			(__bridge NSString*) kBRaw : qr_raw(c[@"text"], version),
			(__bridge NSString*) kBQRVersion : @(version),
			(__bridge NSString*) kBQRECC : @([c[@"ecc"] intValue]),
			(__bridge NSString*) kBQRMask : @([c[@"mask"] intValue]),
		};
		[out addObject:@{
			(__bridge NSString*) kBTimestamp : ts,
			(__bridge NSString*) kBRect : CFBridgingRelease(CGRectCreateDictionaryRepresentation(CGRectMake(minx, miny, maxx - minx, maxy - miny))),
			(__bridge NSString*) kBCorners : corners,
			(__bridge NSString*) kBDecode : decode,
			@"FrostlineText" : c[@"text"],
		}];
	}
	return out;
}

// a frame from the stream thread: to every sink
static void session_deliver(FLCamSession* s, CVPixelBufferRef pb, NSDictionary* meta, CMTime pts)
{
	@synchronized(s) {
		if (s.latest)
			CVPixelBufferRelease(s.latest);
		s.latest = CVPixelBufferRetain(pb);
		s.latestPTS = pts;
	}
	if (!s.running || s.dead)
		return;
	CMSampleBufferRef sb = NULL;
	for (FLCamSink* k in s.sinks) {
		if (!k.queue)
			continue;
		if (k.type == kSinkVideoData) {
			if (!sb)
				sb = make_sample(pb, pts);
			if (sb)
				enqueue_sample(k.queue, sb);
		} else if (k.type == kSinkMetadata && meta) {
			NSArray* codes = barcode_objects(meta, CVPixelBufferGetWidth(pb), CVPixelBufferGetHeight(pb), pts, s.stream.rotation, s.stream.mirrored);
			if (!codes.count && !k.hadCodes)
				continue;
			k.hadCodes = codes.count != 0;
			if (!sb)
				sb = make_sample(pb, pts);
			CMSampleBufferRef m = NULL;
			if (sb && !CMSampleBufferCreateCopy(NULL, sb, &m) && m) {
				CMSetAttachment(m, kBCount, (__bridge CFTypeRef) @(codes.count), kCMAttachmentMode_ShouldNotPropagate);
				CMSetAttachment(m, kBArray, (__bridge CFTypeRef) codes, kCMAttachmentMode_ShouldNotPropagate);
				enqueue_sample(k.queue, m);
				CFRelease(m);
				LOG("metadata: %lu code(s)%s%s", (unsigned long) codes.count, codes.count ? " " : "",
					codes.count ? [codes[0][@"FrostlineText"] UTF8String] : "");
			}
		} else if (k.type == kSinkPreview) {
			IOSurfaceRef surf = CVPixelBufferGetIOSurface(pb);
			if (!surf)
				continue;
			pCAImageQueueCollect(k.queue);
			Boolean in = k.flip && pCAImageQueueInsertImageWithRotation
				? pCAImageQueueInsertImageWithRotation(k.queue, 2, IOSurfaceGetID(surf), 0, k.flip, NULL, NULL, CACurrentMediaTime())
				: pCAImageQueueInsertImage(k.queue, 2, IOSurfaceGetID(surf), 0, NULL, NULL, CACurrentMediaTime());
			if (in && !k.shown) {
				k.shown = YES;
				post(s, kNFirstPreviewFrame, @{(__bridge NSString*) kPSection : k.sinkID});
			}
		}
	}
	if (sb)
		CFRelease(sb);
}

// ---- photos (AVCapturePhotoOutput's iris still image sink)

// The orientation tag of a photo whose pixels are the stream's frame (turned rs / ms) and which the photo settings want
// turned rp / mp: the photo shows upright as an iPhone's does, its pixels as they came (the tag turns them)
static int exif_orientation(int rs, BOOL ms, int rp, BOOL mp)
{
	static const Mat exif[9] = {{0}, {1, 0, 0, 1}, {-1, 0, 0, 1}, {-1, 0, 0, -1}, {1, 0, 0, -1}, {0, 1, 1, 0}, {0, -1, 1, 0}, {0, -1, -1, 0}, {0, 1, -1, 0}};
	Mat t = mat_mul(turn(rp, mp), mat_inv(turn(rs, ms)));
	for (int n = 1; n <= 8; n++)
		if (!memcmp(&exif[n], &t, sizeof t))
			return n;
	return 1;
}

static CGImageRef image_of(CVPixelBufferRef pb, int w, int h)
{
	CGImageRef img = NULL;
	if (VTCreateCGImageFromCVPixelBuffer(pb, NULL, &img) || !img)
		return NULL;
	if (w <= 0 || h <= 0 || ((size_t) w == CGImageGetWidth(img) && (size_t) h == CGImageGetHeight(img)))
		return img;
	// another size (the photo's dimensions): fill it, cropping the middle
	CGColorSpaceRef cs = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
	CGContextRef ctx = CGBitmapContextCreate(NULL, (size_t) w, (size_t) h, 8, 0, cs, kCGImageAlphaNoneSkipFirst | kCGBitmapByteOrder32Little);
	CGColorSpaceRelease(cs);
	if (!ctx)
		return img;
	double sx = (double) w / CGImageGetWidth(img), sy = (double) h / CGImageGetHeight(img), sc = MAX(sx, sy);
	double dw = CGImageGetWidth(img) * sc, dh = CGImageGetHeight(img) * sc;
	CGContextSetInterpolationQuality(ctx, kCGInterpolationHigh);
	CGContextDrawImage(ctx, CGRectMake((w - dw) / 2, (h - dh) / 2, dw, dh), img);
	CGImageRelease(img);
	img = CGBitmapContextCreateImage(ctx);
	CGContextRelease(ctx);
	return img;
}

static IOSurfaceRef blob_surface(NSData* d)
{
	IOSurfaceRef s = IOSurfaceCreate((__bridge CFDictionaryRef) @{
		(__bridge NSString*) kIOSurfaceWidth : @(d.length),
		(__bridge NSString*) kIOSurfaceHeight : @1,
		(__bridge NSString*) kIOSurfaceBytesPerElement : @1,
		(__bridge NSString*) kIOSurfaceBytesPerRow : @(d.length),
		(__bridge NSString*) kIOSurfaceAllocSize : @(d.length),
	});
	if (!s)
		return NULL;
	IOSurfaceLock(s, 0, NULL);
	memcpy(IOSurfaceGetBaseAddress(s), d.bytes, d.length);
	IOSurfaceUnlock(s, 0, NULL);
	return s;
}

static CVPixelBufferRef convert(CVPixelBufferRef src, OSType fmt, int w, int h)
{
	CVPixelBufferRef dst = NULL;
	if (CVPixelBufferCreate(NULL, (size_t) w, (size_t) h, fmt, (__bridge CFDictionaryRef) @{(__bridge NSString*) kCVPixelBufferIOSurfacePropertiesKey : @{}}, &dst))
		return NULL;
	VTPixelTransferSessionRef t = NULL;
	if (VTPixelTransferSessionCreate(NULL, &t) || VTPixelTransferSessionTransferImage(t, src, dst)) {
		CVPixelBufferRelease(dst);
		dst = NULL;
	}
	if (t) {
		VTPixelTransferSessionInvalidate(t);
		CFRelease(t);
	}
	return dst;
}

static void photo_capture(FLCamSession* s, NSString* sinkID, id settings)
{
	long long sid = msg_ll(settings, "settingsID");
	NSDictionary* ids = @{(__bridge NSString*) kPSection : sinkID, (__bridge NSString*) kPSettings : @(sid)};
	CVPixelBufferRef pb = NULL;
	CMTime pts = kCMTimeInvalid;
	for (int i = 0; i < 300 && !pb; i++) {
		@synchronized(s) {
			if (s.latest)
				pb = CVPixelBufferRetain(s.latest), pts = s.latestPTS;
		}
		if (!pb)
			usleep(10000);
	}
	int w = msg_i(settings, "outputWidth"), h = msg_i(settings, "outputHeight");
	OSType codec = (OSType) msg_i(settings, "outputFormat");
	int fileType = msg_i(settings, "outputFileType");
	int rotation = msg_i(settings, "outputRotationDegrees");
	BOOL mirrored = msg_b(settings, "outputMirroring");
	if (pb && (w <= 0 || h <= 0))
		w = (int) CVPixelBufferGetWidth(pb), h = (int) CVPixelBufferGetHeight(pb);
	LOG("photo %lld: %dx%d codec %08x file type %08x rotation %d%s", sid, w, h, codec, fileType, rotation, mirrored ? " mirrored" : "");
	NSMutableDictionary* begin = [ids mutableCopy];
	begin[(__bridge NSString*) kPStillW] = @(w);
	begin[(__bridge NSString*) kPStillH] = @(h);
	begin[(__bridge NSString*) kPManifest] = @[@0];
	if (!pb)
		begin[(__bridge NSString*) kPError] = @(-11800);
	post(s, kNWillBegin, begin);
	if (!pb) {
		post(s, kNReady, ids);
		return;
	}
	post(s, kNWillCapture, ids);
	post(s, kNDidCapture, ids);
	int orient = exif_orientation(s.stream.rotation, s.stream.mirrored, rotation, mirrored);
	// the photo's pixels are the stream's frame: turned a quarter from the sensor's (a portrait video data output), the
	// photo's size (the sensor's way round, as AVCaptureResolvedPhotoSettings has it) turns with them
	int pw = w, ph = h;
	if (s.stream.rotation % 180)
		pw = h, ph = w;
	NSDictionary* exif = @{
		(__bridge NSString*) kCGImagePropertyExifDictionary : @{
			(__bridge NSString*) kCGImagePropertyExifLensMake : @"Apple",
			(__bridge NSString*) kCGImagePropertyExifLensModel : s.source.position == 2 ? @"Virtual front camera" : @"Virtual back camera",
			(__bridge NSString*) kCGImagePropertyExifPixelXDimension : @(pw),
			(__bridge NSString*) kCGImagePropertyExifPixelYDimension : @(ph),
		},
		(__bridge NSString*) kCGImagePropertyTIFFDictionary : @{
			(__bridge NSString*) kCGImagePropertyTIFFMake : @"Apple",
			(__bridge NSString*) kCGImagePropertyTIFFModel : @"Frostline",
			(__bridge NSString*) kCGImagePropertyTIFFOrientation : @(orient),
		},
		(__bridge NSString*) kCGImagePropertyOrientation : @(orient),
	};
	NSMutableDictionary* done = [ids mutableCopy];
	done[(__bridge NSString*) kPCodec] = @(codec);
	done[(__bridge NSString*) kPFileType] = @(fileType);
	done[(__bridge NSString*) kPMetadata] = exif;
	done[(__bridge NSString*) kPPTS] = CFBridgingRelease(CMTimeCopyAsDictionary(pts, NULL));
	IOSurfaceRef surface = NULL;
	size_t size = 0;
	if (codec == 'jpeg' || codec == 'hvc1' || codec == 'heic') {
		CGImageRef img = image_of(pb, pw, ph);
		NSMutableData* d = [NSMutableData data];
		CFStringRef type = codec == 'jpeg' ? CFSTR("public.jpeg") : CFSTR("public.heic");
		CGImageDestinationRef dst = img ? CGImageDestinationCreateWithData((__bridge CFMutableDataRef) d, type, 1, NULL) : NULL;
		if (dst) {
			NSMutableDictionary* p = [exif mutableCopy];
			p[(__bridge NSString*) kCGImageDestinationLossyCompressionQuality] = @0.9;
			CGImageDestinationAddImage(dst, img, (__bridge CFDictionaryRef) p);
			if (!CGImageDestinationFinalize(dst))
				d.length = 0;
			CFRelease(dst);
		}
		if (img)
			CGImageRelease(img);
		if (d.length) {
			surface = blob_surface(d);
			size = d.length;
		}
		LOG("photo %lld: %lu bytes of %s", sid, (unsigned long) d.length, codec == 'jpeg' ? "JPEG" : "HEIF");
	} else if (codec) {
		// uncompressed (the settings' pixel format): the buffer in that format and size
		CVPixelBufferRef out = convert(pb, codec, pw, ph);
		if (out) {
			surface = CVPixelBufferGetIOSurface(out);
			if (surface) {
				CFRetain(surface);
				size = IOSurfaceGetAllocSize(surface);
			}
			CVPixelBufferRelease(out);
		}
	}
	CVPixelBufferRelease(pb);
	if (surface) {
		done[(__bridge NSString*) kPSurface] = (__bridge id) surface;
		done[(__bridge NSString*) kPSurfaceSize] = @(size);
		done[(__bridge NSString*) kPError] = @0;
		CFRelease(surface);
	} else {
		done[(__bridge NSString*) kPError] = @(-11800);
	}
	post(s, kNStillComplete, done);
	atomic_fetch_add(&g_photos, 1);
	// the request ends (didFinishCaptureForResolvedSettings) once the photo is delivered and the output may take the
	// next one: AVCapturePhotoOutput -_handleReadyForResponsiveRequestWithPayload:forRequest:
	post(s, kNReady, ids);
}

// ---- the session vtable entries (Apple's simulator session class, patched): ours when the configuration names one of
// our sources, else Apple's

static FLCamSession* session_new(CFTypeRef ref)
{
	FLCamSession* s = [FLCamSession new];
	s.ref = ref;
	// the session's own notification queue (its derived storage: an invalidated flag, then the queue), so our
	// notifications keep order with any Apple's code posts
	void** st = pCMBaseObjectGetDerivedStorage(ref);
	dispatch_queue_t q = st ? (__bridge dispatch_queue_t) st[1] : nil;
	s.notifyQueue = q ?: dispatch_queue_create("dev.frostline.camera.notify", DISPATCH_QUEUE_SERIAL);
	s.workQueue = dispatch_queue_create("dev.frostline.camera.session", DISPATCH_QUEUE_SERIAL);
	s.photoQueue = dispatch_queue_create("dev.frostline.camera.photo", DISPATCH_QUEUE_SERIAL);
	@synchronized(g_lock) { CFDictionarySetValue(g_sessions, ref, (__bridge void*) s); }
	return s;
}

static void session_drop(CFTypeRef ref)
{
	FLCamSession* s = session_for(ref);
	if (!s)
		return;
	s.dead = YES;
	s.running = NO;
	[s.stream stop];
	s.stream.session = nil;
	@synchronized(g_lock) { CFDictionaryRemoveValue(g_sessions, ref); }
}

static OSStatus ses_setConfiguration(CFTypeRef ref, id config)
{
	FLCamSession* s = session_for(ref);
	if (!our_connections(config, NULL)) {
		if (s) {
			dispatch_sync(s.workQueue, ^{
				[s.stream stop];
				s.stream = nil;
			});
			session_drop(ref);
		}
		return g_origSession.setConfiguration(ref, config);
	}
	if (!s)
		s = session_new(ref);
	long long cid = msg_ll(config, "configurationID");
	LOG("configuration %lld", cid);
	dispatch_sync(s.workQueue, ^{
		s.config = config;
		post(s, kNConfigCommitted, @{(__bridge NSString*) kPConfigID : @(cid), (__bridge NSString*) kPError : @0});
		if (s.running) {
			post_now(s, kNConfigLive, @{(__bridge NSString*) kPConfigID : @(cid)});
			session_apply(s);
		}
	});
	return 0;
}

static OSStatus ses_startRunning(CFTypeRef ref)
{
	FLCamSession* s = session_for(ref);
	if (!s)
		return g_origSession.startRunning(ref);
	LOG("start");
	dispatch_sync(s.workQueue, ^{
		s.running = YES;
		post(s, kNDidStart, @{(__bridge NSString*) kPError : @0, (__bridge NSString*) kPHostTime : @((long long) (CACurrentMediaTime() * 1e6))});
		post(s, kNConfigLive, @{(__bridge NSString*) kPConfigID : @(msg_ll(s.config, "configurationID"))});
		session_apply(s);
	});
	return 0;
}

static OSStatus ses_stopRunning(CFTypeRef ref)
{
	FLCamSession* s = session_for(ref);
	if (!s)
		return g_origSession.stopRunning(ref);
	LOG("stop");
	dispatch_sync(s.workQueue, ^{
		s.running = NO;
		[s.stream stop];
		s.stream = nil;
		sinks_stop(s);
		post(s, kNDidStop, @{(__bridge NSString*) kPError : @0});
	});
	return 0;
}

static OSStatus ses_irisCapture(CFTypeRef ref, CFStringRef sinkID, id settings)
{
	FLCamSession* s = session_for(ref);
	if (!s)
		return g_origSession.irisStillImageSinkCaptureImage(ref, sinkID, settings);
	NSString* sink = (__bridge NSString*) sinkID;
	dispatch_async(s.photoQueue, ^{
		@autoreleasepool {
			photo_capture(s, sink, settings);
		}
	});
	return 0;
}

static OSStatus ses_irisPrepare(CFTypeRef ref, CFStringRef sinkID, id prepared)
{
	FLCamSession* s = session_for(ref);
	if (!s)
		return g_origSession.irisStillImageSinkPrepareToCapture(ref, sinkID, prepared);
	post(s, kNPrepared, @{(__bridge NSString*) kPSection : (__bridge NSString*) sinkID, (__bridge NSString*) kPSettings : @(msg_ll(prepared, "settingsID")), (__bridge NSString*) kPError : @0});
	return 0;
}

static OSStatus ses_setSectionProperty(CFTypeRef ref, CFStringRef section, CFStringRef key, CFTypeRef value)
{
	if (!session_for(ref))
		return g_origSession.setSectionProperty(ref, section, key, value);
	LOG("section %s set %s", [(__bridge NSString*) section UTF8String], [(__bridge NSString*) key UTF8String]);
	return 0;
}

static OSStatus ses_copySectionProperty(CFTypeRef ref, CFStringRef section, CFStringRef key, CFAllocatorRef a, void* out)
{
	if (!session_for(ref))
		return g_origSession.copySectionProperty(ref, section, key, a, out);
	*(CFTypeRef*) out = NULL;
	return kErrValueNotAvailable;
}

static OSStatus ses_setProperty(CFTypeRef ref, CFStringRef key, CFTypeRef value)
{
	if (!session_for(ref))
		return g_origSessionBase.setProperty(ref, key, value);
	LOG("session set %s", [(__bridge NSString*) key UTF8String]);
	return 0;
}

static OSStatus ses_copyProperty(CFTypeRef ref, CFStringRef key, CFAllocatorRef a, void* out)
{
	if (!session_for(ref))
		return g_origSessionBase.copyProperty(ref, key, a, out);
	*(CFTypeRef*) out = NULL;
	return kErrValueNotAvailable;
}

static OSStatus ses_invalidate(CFTypeRef ref)
{
	session_drop(ref);
	return g_origSessionBase.invalidate ? g_origSessionBase.invalidate(ref) : 0;
}

static void ses_finalize(CFTypeRef ref)
{
	session_drop(ref);
	if (g_origSessionBase.finalize)
		g_origSessionBase.finalize(ref);
}

// one pointer in a read-only page of the dyld shared cache (CMCapture's __DATA_CONST)
static int patch(void* slot, void* value)
{
	vm_address_t page = (vm_address_t) slot & ~((vm_address_t) vm_page_size - 1);
	if (vm_protect(mach_task_self(), page, vm_page_size, FALSE, VM_PROT_READ | VM_PROT_WRITE | VM_PROT_COPY) != KERN_SUCCESS &&
		vm_protect(mach_task_self(), page, vm_page_size, FALSE, VM_PROT_READ | VM_PROT_WRITE) != KERN_SUCCESS &&
		mprotect((void*) page, vm_page_size, PROT_READ | PROT_WRITE) != 0)
		return -1;
	*(void**) slot = value;
	return 0;
}

static int patch_session_class(void)
{
	char token[32] = {0};
	CFTypeRef tmp = NULL;
	OSStatus e = pFigCaptureSessionCreate(kCFAllocatorDefault, token, NULL, &tmp);
	if (e || !tmp) {
		WARN("FigCaptureSessionCreate: %d", (int) e);
		return 0;
	}
	const VTable* vt = pCMBaseObjectGetVTable(tmp);
	BaseClass* base = (BaseClass*) vt->base;
	SessionClass* cls = (SessionClass*) vt->derived;
	g_base_version = base ? base->version : 0;
	g_class_version = cls ? cls->version : 0;
	if (!base || !cls || base->version < 2 || cls->version != 1 || !cls->setConfiguration || !cls->startRunning) {
		WARN("unexpected FigCaptureSession class (base v%lu, class v%lu): no virtual camera", base ? (unsigned long) base->version : 0UL, cls ? (unsigned long) cls->version : 0UL);
		CFRelease(tmp);
		return 0;
	}
	g_origSessionBase = *base;
	g_origSession = *cls;
	int bad = 0;
	bad |= patch(&base->invalidate, (void*) ses_invalidate);
	bad |= patch(&base->finalize, (void*) ses_finalize);
	bad |= patch(&base->copyProperty, (void*) ses_copyProperty);
	bad |= patch(&base->setProperty, (void*) ses_setProperty);
	bad |= patch(&cls->setSectionProperty, (void*) ses_setSectionProperty);
	bad |= patch(&cls->copySectionProperty, (void*) ses_copySectionProperty);
	bad |= patch(&cls->setConfiguration, (void*) ses_setConfiguration);
	bad |= patch(&cls->startRunning, (void*) ses_startRunning);
	bad |= patch(&cls->stopRunning, (void*) ses_stopRunning);
	bad |= patch(&cls->irisStillImageSinkCaptureImage, (void*) ses_irisCapture);
	bad |= patch(&cls->irisStillImageSinkPrepareToCapture, (void*) ses_irisPrepare);
	CFRelease(tmp);
	if (bad) {
		WARN("could not patch the FigCaptureSession class: %s", strerror(errno));
		return 0;
	}
	return 1;
}

// ---- AVFCapture's simulator build has no writer for compressed photos: -[AVCapturePhoto fileDataRepresentation]
// returns nil for a JPEG (only uncompressed and Sushi RAW photos have a path there). The photo's JPEG is ours, so
// its bytes are the file: the photo surface (AVCapturePhotoInternal +32) and its size (+40).

static NSData* photo_bytes(id photo)
{
	Ivar iv = class_getInstanceVariable(object_getClass(photo), "_internal");
	if (!iv)
		iv = class_getInstanceVariable(objc_getClass("AVCapturePhoto"), "_internal");
	char* internal = iv ? (__bridge void*) object_getIvar(photo, iv) : NULL;
	if (!internal)
		return nil;
	IOSurfaceRef surf = *(IOSurfaceRef*) (internal + 32);
	size_t size = *(size_t*) (internal + 40);
	if (!surf || !size || size > IOSurfaceGetAllocSize(surf))
		return nil;
	IOSurfaceLock(surf, kIOSurfaceLockReadOnly, NULL);
	const uint8_t* b = IOSurfaceGetBaseAddress(surf);
	// a JPEG (FF D8) or an HEIF (....ftyp) of ours, nothing else
	NSData* d = (b && size > 12 && ((b[0] == 0xFF && b[1] == 0xD8) || !memcmp(b + 4, "ftyp", 4))) ? [NSData dataWithBytes:b length:size] : nil;
	IOSurfaceUnlock(surf, kIOSurfaceLockReadOnly, NULL);
	return d;
}

static id (*orig_fileData)(id, SEL);
static id hook_fileData(id self, SEL sel)
{
	id d = orig_fileData(self, sel);
	return d ?: photo_bytes(self);
}

static id (*orig_fileDataCustom)(id, SEL, id);
static id hook_fileDataCustom(id self, SEL sel, id customizer)
{
	id d = orig_fileDataCustom(self, sel, customizer);
	return d ?: photo_bytes(self);
}

static CGImageRef (*orig_cgImage)(id, SEL);
static CGImageRef hook_cgImage(id self, SEL sel)
{
	CGImageRef r = orig_cgImage(self, sel);
	if (r)
		return r;
	NSData* d = photo_bytes(self);
	CGImageSourceRef src = d ? CGImageSourceCreateWithData((__bridge CFDataRef) d, NULL) : NULL;
	if (!src)
		return NULL;
	CGImageRef img = CGImageSourceCreateImageAtIndex(src, 0, NULL);
	CFRelease(src);
	return img ? (CGImageRef) CFAutorelease(img) : NULL;
}

// The machine-readable code object: its string is our reader's text (key FrostlineText in the Fig dictionary), set
// decoded on the object (AVMetadataMachineReadableCodeObjectInternal), which stringValue returns as is
static id (*orig_mrc)(id, SEL, id, id);
static id hook_mrc(id cls, SEL sel, id dict, id input)
{
	id o = orig_mrc(cls, sel, dict, input);
	NSString* text = [dict isKindOfClass:[NSDictionary class]] ? dict[@"FrostlineText"] : nil;
	Ivar iv = o && text ? class_getInstanceVariable(object_getClass(o), "_internal") : NULL;
	id internal = iv ? object_getIvar(o, iv) : nil;
	if (internal && [internal respondsToSelector:sel_registerName("setStringValue:")]) {
		((void (*)(id, SEL, id)) objc_msgSend)(internal, sel_registerName("setStringValue:"), text);
		if ([internal respondsToSelector:sel_registerName("setDecoded:")])
			((void (*)(id, SEL, BOOL)) objc_msgSend)(internal, sel_registerName("setDecoded:"), YES);
	}
	return o;
}

static IMP swizzle(Class c, const char* name, IMP imp, BOOL meta)
{
	Method m = meta ? class_getClassMethod(c, sel_registerName(name)) : class_getInstanceMethod(c, sel_registerName(name));
	if (!m) {
		WARN("no %c[%s %s]", meta ? '+' : '-', c ? class_getName(c) : "?", name);
		return NULL;
	}
	return method_setImplementation(m, imp);
}


// ---- the core's command (`sensor-camera`, from the observer's command channel on the main queue)

static const char* g_off;  // why there is no camera in this app for good (apple-app, layout), or NULL
static BOOL g_ready;       // CMCapture patched

// CMCapture patched once it is loaded (an app that uses AVFoundation's capture classes has it from launch). NO, with *why, when
// it is not loaded yet (no-capture: asked again at the next command) or cannot be patched (layout: for good).
static BOOL camera_ready(const char** why)
{
	if (g_ready)
		return YES;
	if (g_off) {
		*why = g_off;
		return NO;
	}
	Class manager = objc_getClass("FigCaptureSourceManager"), video = objc_getClass("AVCaptureFigVideoDevice");
	if (!dlsym(RTLD_DEFAULT, "FigCaptureSessionCreate") || !(manager || video)) {
		*why = "no-capture";
		return NO;
	}
	if (!resolve() || !patch_session_class()) {
		g_off = *why = "layout";
		return NO;
	}
	if (manager) // iOS 27
		orig_copySources = (CopySourcesFn) swizzle(manager, "copySourcesWithType:", (IMP) hook_copySources, NO);
	else // iOS 26
		orig_newSources = (NewSourcesFn) swizzle(video, "_newFigCaptureSources", (IMP) hook_newSources, YES);
	if (!orig_copySources && !orig_newSources) {
		g_off = *why = "layout";
		return NO;
	}
	Class photo = objc_getClass("AVCapturePhoto");
	if (photo) {
		orig_fileData = (id (*)(id, SEL)) swizzle(photo, "fileDataRepresentation", (IMP) hook_fileData, NO);
		orig_fileDataCustom = (id (*)(id, SEL, id)) swizzle(photo, "fileDataRepresentationWithCustomizer:", (IMP) hook_fileDataCustom, NO);
		if (class_getInstanceMethod(photo, sel_registerName("CGImageRepresentation")))
			orig_cgImage = (CGImageRef (*)(id, SEL)) swizzle(photo, "CGImageRepresentation", (IMP) hook_cgImage, NO);
	}
	Class mrc = objc_getClass("AVMetadataMachineReadableCodeObject");
	if (mrc)
		orig_mrc = (id (*)(id, SEL, id, id)) swizzle(mrc, "machineReadableCodeObjectWithFigEmbeddedCaptureDeviceMachineReadableCodeDictionary:input:", (IMP) hook_mrc, YES);
	g_ready = YES;
	WARN("ready (FigCaptureSession base v%lu, class v%lu)", g_base_version, g_class_version);
	return YES;
}

static NSString* code_from_hex(NSString* hex)
{
	if (hex.length == 0 || hex.length % 2 || hex.length > 2 * kCodeBytesMax)
		return nil;
	NSMutableData* d = [NSMutableData dataWithLength:hex.length / 2];
	uint8_t* b = d.mutableBytes;
	for (NSUInteger i = 0; i < hex.length; i += 2) {
		unsigned v = 0;
		for (NSUInteger j = i; j < i + 2; j++) {
			unichar c = [hex characterAtIndex:j];
			int n = c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : -1;
			if (n < 0)
				return nil;
			v = v << 4 | (unsigned) n;
		}
		b[i / 2] = (uint8_t) v;
	}
	NSString* s = [[NSString alloc] initWithData:d encoding:NSUTF8StringEncoding];
	return s.length ? s : nil;
}

static void camera_state(NSMutableDictionary* result)
{
	@synchronized(g_scene_lock) {
		result[@"mode"] = g_on ? @"on" : @"off";
		if (g_picture) {
			CGSize up = CGRectApplyAffineTransform(CGRectMake(0, 0, CGImageGetWidth(g_picture), CGImageGetHeight(g_picture)), g_turn).size;
			result[@"picture"] = @[@((int) up.width), @((int) up.height)];
		}
		if (g_video)
			result[@"video_ms"] = @((int64_t) (MIN(g_video.seconds, 86400) * 1000));
		result[@"code"] = @((BOOL) (g_code != nil));
		result[@"code_drawn"] = @((BOOL) (g_qr != NULL));
	}
	result[@"streams"] = @(atomic_load(&g_streams));
	result[@"discoveries"] = @(atomic_load(&g_discoveries));
	result[@"delivered"] = @(atomic_load(&g_frames));
	result[@"with_code"] = @(atomic_load(&g_code_frames));
	result[@"photos"] = @(atomic_load(&g_photos));
}

// "set CODE PICTURE" (CODE the code's text in lowercase hex or "-"; PICTURE an inbox name or "-"; neither: the test pattern),
// "off", or "status". Every answer is status ok; one without the camera says why in off (apple-app, no-capture, layout) and one
// whose set did not take says why in refused (picture-name, picture-file, picture-unreadable, video-unreadable, code, usage).
__attribute__((visibility("default"))) void fl_camera_command(NSString* argument, NSMutableDictionary* result);
void fl_camera_command(NSString* argument, NSMutableDictionary* result)
{
	result[@"status"] = @"ok";
	static dispatch_once_t once;
	dispatch_once(&once, ^{
		g_scene_lock = [NSObject new];
		g_lock = [NSObject new];
		g_sessions = CFDictionaryCreateMutable(NULL, 0, NULL, &kCFTypeDictionaryValueCallBacks);
		if (!fl_app_is_theirs()) // third-party apps only: Apple's keep their own
			g_off = "apple-app";
	});
	NSArray* words = [argument componentsSeparatedByString:@" "];
	NSString* change = words.firstObject ?: @"";
	if ([change isEqualToString:@"log"] && words.count == 2) {
		g_log = [words[1] intValue];
		camera_state(result);
		return;
	}
	const char* why = NULL;
	if (!camera_ready(&why)) {
		result[@"off"] = @(why);
		return;
	}
	BOOL was_on;
	@synchronized(g_scene_lock) { was_on = g_on; }
	if ([change isEqualToString:@"set"] && words.count == 3) {
		NSString* code = nil;
		CGImageRef picture = NULL, qr = NULL;
		if (![words[1] isEqualToString:@"-"] && !(code = code_from_hex(words[1]))) {
			result[@"refused"] = @"code";
			camera_state(result);
			return;
		}
		FLCamVideo* video = nil;
		if (![words[2] isEqualToString:@"-"]) {
			NSData* d = file_from_inbox(words[2], &why);
			if (d && ([words[2] hasSuffix:@".mp4"] || [words[2] hasSuffix:@".mov"])) {
				if (!(video = [[FLCamVideo alloc] initWithData:d name:words[2] first:&picture]))
					why = "video-unreadable";
			} else if (d) {
				picture = picture_from_data(d, &why);
			}
			if (!picture || why) {
				if (picture)
					CGImageRelease(picture);
				result[@"refused"] = @(why ?: "picture-unreadable");
				camera_state(result);
				return;
			}
		}
		if (code && !picture)
			qr = qr_image(code);
		@synchronized(g_scene_lock) {
			if (g_picture)
				CGImageRelease(g_picture);
			if (g_qr)
				CGImageRelease(g_qr);
			g_picture = picture, g_qr = qr, g_code = code, g_on = YES;
			g_video = video, g_turn = video ? video.turn : CGAffineTransformIdentity;
			g_generation++;
		}
		old_videos_go(video.file);
		LOG("set: %s%s", video ? "a video" : picture ? "a picture" : qr ? "a code" : "the test pattern", code ? " with a code" : "");
	} else if ([change isEqualToString:@"off"] && words.count == 1) {
		@synchronized(g_scene_lock) {
			if (g_picture)
				CGImageRelease(g_picture);
			if (g_qr)
				CGImageRelease(g_qr);
			g_picture = g_qr = NULL, g_code = nil, g_on = NO;
			g_video = nil, g_turn = CGAffineTransformIdentity;
			g_generation++;
		}
		old_videos_go(nil);
	} else if (!([change isEqualToString:@"status"] && words.count == 1)) {
		result[@"refused"] = @"usage";
	}
	sources_changed(was_on);
	camera_state(result);
}
