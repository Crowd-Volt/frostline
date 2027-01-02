// FrostlineBluetooth: a Bluetooth LE radio with virtual peripherals for third-party apps, fed by `frostline device bluetooth`.
//
// Apple's simulators have no Bluetooth. The device type's capabilities answer `bluetooth` and `bluetooth-le` true
// (canon/stack/capabilities), so an app's CBCentralManager connects to bluetoothd's com.apple.server.bluetooth.le.att.xpc
// (-[CBXpcConnection initWithDelegate:queue:options:sessionType:]). With nobody serving that name, the connection is invalid at
// once and -[CBManager xpcConnectionIsInvalid] sets the state to .unsupported. This program is a demand job under that name
// (run.py --bluetooth-service: DisplayHost reserves the name and starts the job on the first lookup), and it answers with the
// messages bluetoothd sends. Nothing in the app or its frameworks is changed.
//
// Until the core sets peripherals, every manager reads .unsupported, as before. Apple's own apps always do.
//
// Ported from x86Sim's host/bluetoothsim/bluetoothsim.m (GPL-3.0-or-later; see NOTICE), central role only (scan, connect,
// discover, read, write, notify; not the app-as-peripheral half). The differences are:
//   - the message ids are per runtime: iOS 26.5's CoreBluetooth numbers most of them differently from the 27.2 one x86Sim was
//     built against (26.5 has no message-name table; the ids were read from its senders and its handleMsg:args: tables);
//   - the core talks to the job through files in the device's /frames, as `device location` talks to the display host: the
//     radio (/frames/bluetooth-radio: "<seq>\n<set|on|off|clear>\n<body>", kept, so a job that starts later reads it), one
//     notification (/frames/bluetooth-notify: "<seq>\n<peripheral hex> <characteristic> <value hex>\n") and the answer
//     (/frames/bluetooth-status, one line written here: "seq=<seq> outcome=<word> state=<word>" then counts, rewritten when they
//     change). Both requests are written by the core and read here; there is no log file and no status JSON.
//
// Wire format (CBXpcConnection): every message is {kCBMsgId: int64, kCBMsgArgs: dictionary}. A client checks in (CheckIn); the
// answer ReadyForTCC {kCBMsgArgRequiresTCC: false} makes it send TCCDone, after which StateUpdated {kCBMsgArgState} sets
// CBManager.state. Peripheral identifiers travel as XPC UUIDs, attribute UUIDs as CBUUID.data, numbers as int64. Attributes are
// addressed by GATT handles numbered here per peripheral (a service's start and end, a characteristic's declaration and value,
// each descriptor). Errors are kCBMsgArgResult codes: 0 none, 313 CBError.peripheralDisconnected, 1000 + an ATT error.
#import <Foundation/Foundation.h>
#include <xpc/xpc.h>
#include <dispatch/dispatch.h>
#include <ctype.h>
#include <fcntl.h>
#include <stdatomic.h>
#include <sys/stat.h>
#include <unistd.h>

// marked unavailable in the simulator SDK's headers; libxpc has them (as runtime/linux-xpc-service)
extern xpc_connection_t flbt_create_mach_service(const char *, dispatch_queue_t, uint64_t) __asm__("_xpc_connection_create_mach_service");
extern pid_t flbt_get_pid(xpc_connection_t) __asm__("_xpc_connection_get_pid");
#define FLBT_LISTENER (1 << 0)

#define SERVICE "com.apple.server.bluetooth.le.att.xpc"
#define RADIO_PATH "/frames/bluetooth-radio"
#define NOTIFY_PATH "/frames/bluetooth-notify"
#define STATUS_PATH "/frames/bluetooth-status"
#define REQUEST_MAX (64 * 1024)        // the core sends at most this (bluetooth_linux.go)
#define COMMAND_MAX 2048               // one command line: a notification is at most 512 + 1 + 36 + 1 + 1024 bytes
#define PERIPHERALS_MAX 16
#define ATTRIBUTES_MAX 512             // handles per peripheral
#define LOG(...) do { fprintf(stderr, "frostline-bluetooth: " __VA_ARGS__); fputc('\n', stderr); } while (0)

// MARK: message ids

typedef struct {
	int checkIn, checkOut, readyForTCC, tccDone, stateUpdated, readyForUpdates;
	int retrieveWithIdentifiers, retrieveConnected, scan, stopScan, connect, cancelConnection;
	int discovered, connected, disconnected;
	int readRSSI, discoverServices, discoverIncluded, discoverCharacteristics, readValue, writeValue, notifyValue,
		discoverDescriptors, readDescriptor, writeDescriptor;
	int rssiUpdated, servicesDiscovered, includedDiscovered, characteristicsDiscovered, valueUpdated, valueWritten,
		valueNotifying, descriptorsDiscovered, descriptorUpdated, descriptorWritten;
} MsgIds;

// iOS 26.5 (23F77): CoreBluetooth's own constants (MEASURED on a lab from its sendMsg: callers and the jump tables of
// -[CBCentralManager handleMsg:args:], -[CBPeripheral handleMsg:args:] and -[CBManager xpcConnectionDidReceiveMsg:args:])
static const MsgIds ids26 = {
	.checkIn = 1, .checkOut = 2, .readyForTCC = 3, .tccDone = 4, .stateUpdated = 6, .readyForUpdates = 62,
	.retrieveWithIdentifiers = 69, .retrieveConnected = 73, .scan = 77, .stopScan = 78, .connect = 79, .cancelConnection = 80,
	.discovered = 91, .connected = 92, .disconnected = 94,
	.readRSSI = 186, .discoverServices = 187, .discoverIncluded = 199, .discoverCharacteristics = 200, .readValue = 203,
	.writeValue = 204, .notifyValue = 206, .discoverDescriptors = 207, .readDescriptor = 213, .writeDescriptor = 214,
	.rssiUpdated = 191, .servicesDiscovered = 192, .includedDiscovered = 201, .characteristicsDiscovered = 202,
	.valueUpdated = 208, .valueWritten = 209, .valueNotifying = 211, .descriptorsDiscovered = 212, .descriptorUpdated = 215,
	.descriptorWritten = 216,
};
// iOS 27.2: x86Sim's (kXpcMsgNames indexes of CoreBluetooth 2701.7.1)
static const MsgIds ids27 = {
	.checkIn = 1, .checkOut = 2, .readyForTCC = 3, .tccDone = 4, .stateUpdated = 6, .readyForUpdates = 62,
	.retrieveWithIdentifiers = 69, .retrieveConnected = 73, .scan = 77, .stopScan = 79, .connect = 80, .cancelConnection = 81,
	.discovered = 92, .connected = 93, .disconnected = 95,
	.readRSSI = 192, .discoverServices = 193, .discoverIncluded = 207, .discoverCharacteristics = 208, .readValue = 211,
	.writeValue = 212, .notifyValue = 214, .discoverDescriptors = 215, .readDescriptor = 221, .writeDescriptor = 222,
	.rssiUpdated = 197, .servicesDiscovered = 198, .includedDiscovered = 209, .characteristicsDiscovered = 210,
	.valueUpdated = 216, .valueWritten = 217, .valueNotifying = 219, .descriptorsDiscovered = 220, .descriptorUpdated = 223,
	.descriptorWritten = 224,
};
static const MsgIds *M;

enum { StateUnsupported = 2, StatePoweredOff = 4, StatePoweredOn = 5 };
enum { ResultOK = 0, ResultDisconnected = 313, ResultInvalidHandle = 1001, ResultReadNotPermitted = 1002,
	ResultWriteNotPermitted = 1003, ResultRequestNotSupported = 1006 };

static dispatch_queue_t q;

// MARK: values

static NSString *hexOf(NSData *d)
{
	NSMutableString *s = [NSMutableString stringWithCapacity:d.length * 2];
	const uint8_t *b = d.bytes;
	for (NSUInteger i = 0; i < d.length; i++)
		[s appendFormat:@"%02x", b[i]];
	return s;
}
static NSData *dataFromHex(NSString *h)
{
	if (![h isKindOfClass:NSString.class] || h.length % 2 || h.length > 1024)
		return nil;
	NSMutableData *d = [NSMutableData dataWithCapacity:h.length / 2];
	const char *c = h.UTF8String;
	for (NSUInteger i = 0; i < h.length; i += 2) {
		unsigned v;
		char pair[3] = { c[i], c[i + 1], 0 };
		if (!isxdigit((unsigned char)pair[0]) || !isxdigit((unsigned char)pair[1]) || sscanf(pair, "%2x", &v) != 1)
			return nil;
		uint8_t b = (uint8_t)v;
		[d appendBytes:&b length:1];
	}
	return d;
}
// a JSON value: "0a1b" (hex), {"hex": "..."}, {"text": "..."} (UTF-8), {"base64": "..."}; at most 512 bytes (an ATT value)
static NSData *valueData(id v)
{
	NSData *d = nil;
	if ([v isKindOfClass:NSString.class])
		d = dataFromHex(v);
	else if ([v isKindOfClass:NSDictionary.class]) {
		if ([v[@"text"] isKindOfClass:NSString.class])
			d = [v[@"text"] dataUsingEncoding:NSUTF8StringEncoding];
		else if ([v[@"base64"] isKindOfClass:NSString.class])
			d = [[NSData alloc] initWithBase64EncodedString:v[@"base64"] options:0];
		else if ([v[@"hex"] isKindOfClass:NSString.class])
			d = dataFromHex(v[@"hex"]);
	}
	return d.length <= 512 ? d : nil;
}
// a UUID string as CBUUID.data: 16-bit and 32-bit forms (and 128-bit ones on the Bluetooth base UUID) shortened, as
// +[CBUUID UUIDWithString:] does, so the data compares equal to what an app's CBUUID sends
static NSData *uuidData(id v)
{
	if (![v isKindOfClass:NSString.class])
		return nil;
	NSString *s = [v uppercaseString];
	if (s.length == 36 && [s hasSuffix:@"-0000-1000-8000-00805F9B34FB"])
		s = [[s substringToIndex:8] hasPrefix:@"0000"] ? [s substringWithRange:NSMakeRange(4, 4)] : [s substringToIndex:8];
	if (s.length == 4 || s.length == 8)
		return dataFromHex(s);
	NSUUID *u = [[NSUUID alloc] initWithUUIDString:s];
	if (!u)
		return nil;
	uuid_t b;
	[u getUUIDBytes:b];
	return [NSData dataWithBytes:b length:16];
}
// a stable identifier for a peripheral without one: a name-based (v5-style) UUID, so the same description gives the same
// CBPeripheral.identifier across launches (retrievePeripherals(withIdentifiers:) works as with a bonded device)
static NSUUID *nameUUID(NSString *name)
{
	uint8_t h[16];
	const char *s = name.UTF8String;
	uint64_t a = 0xcbf29ce484222325ull, b = 0x84222325cbf29ce4ull;
	for (; *s; s++) {
		a = (a ^ (uint8_t)*s) * 0x100000001b3ull;
		b = (b ^ (uint8_t)*s) * 0x100000001b3ull + 0x9e3779b97f4a7c15ull;
	}
	memcpy(h, &a, 8);
	memcpy(h + 8, &b, 8);
	h[6] = (h[6] & 0x0f) | 0x50;
	h[8] = (h[8] & 0x3f) | 0x80;
	return [[NSUUID alloc] initWithUUIDBytes:h];
}

// Foundation <-> XPC, as CBXpcCreateXPCObjectWithNSObject / CBXpcCreateNSObjectWithXpcObject do on the app's side
static xpc_object_t toXPC(id o)
{
	if ([o isKindOfClass:NSNumber.class]) {
		if (CFGetTypeID((__bridge CFTypeRef)o) == CFBooleanGetTypeID())
			return xpc_bool_create([o boolValue]);
		if (CFNumberIsFloatType((__bridge CFNumberRef)o))
			return xpc_double_create([o doubleValue]);
		return xpc_int64_create([o longLongValue]);
	}
	if ([o isKindOfClass:NSString.class])
		return xpc_string_create([o UTF8String]);
	if ([o isKindOfClass:NSData.class])
		return xpc_data_create([o bytes], [o length]);
	if ([o isKindOfClass:NSUUID.class]) {
		uuid_t b;
		[o getUUIDBytes:b];
		return xpc_uuid_create(b);
	}
	if ([o isKindOfClass:NSArray.class]) {
		xpc_object_t a = xpc_array_create(NULL, 0);
		for (id e in o) {
			xpc_object_t x = toXPC(e);
			if (x)
				xpc_array_append_value(a, x);
		}
		return a;
	}
	if ([o isKindOfClass:NSDictionary.class]) {
		xpc_object_t d = xpc_dictionary_create(NULL, NULL, 0);
		for (NSString *k in o) {
			xpc_object_t x = toXPC(o[k]);
			if (x)
				xpc_dictionary_set_value(d, k.UTF8String, x);
		}
		return d;
	}
	return nil;
}
// an app's message; depth-bounded (an app can send nothing deeper than CoreBluetooth's own arguments, three levels)
static id fromXPC(xpc_object_t x, int depth)
{
	if (!x || depth > 6)
		return nil;
	xpc_type_t t = xpc_get_type(x);
	if (t == XPC_TYPE_INT64)
		return @(xpc_int64_get_value(x));
	if (t == XPC_TYPE_UINT64)
		return @(xpc_uint64_get_value(x));
	if (t == XPC_TYPE_BOOL)
		return @(xpc_bool_get_value(x));
	if (t == XPC_TYPE_DOUBLE)
		return @(xpc_double_get_value(x));
	if (t == XPC_TYPE_STRING)
		return @(xpc_string_get_string_ptr(x));
	if (t == XPC_TYPE_DATA)
		return [NSData dataWithBytes:xpc_data_get_bytes_ptr(x) length:xpc_data_get_length(x)];
	if (t == XPC_TYPE_UUID)
		return [[NSUUID alloc] initWithUUIDBytes:xpc_uuid_get_bytes(x)];
	if (t == XPC_TYPE_ARRAY) {
		NSMutableArray *a = [NSMutableArray array];
		xpc_array_apply(x, ^bool(size_t i, xpc_object_t e) {
			id o = fromXPC(e, depth + 1);
			if (o)
				[a addObject:o];
			return true;
		});
		return a;
	}
	if (t == XPC_TYPE_DICTIONARY) {
		NSMutableDictionary *d = [NSMutableDictionary dictionary];
		xpc_dictionary_apply(x, ^bool(const char *k, xpc_object_t e) {
			id o = fromXPC(e, depth + 1);
			if (o)
				d[@(k)] = o;
			return true;
		});
		return d;
	}
	return nil;
}

// MARK: the model

@interface VDescriptor : NSObject
@property NSData *uuid;
@property uint16_t handle;
@property NSData *value;
@end
@implementation VDescriptor
@end

@interface VCharacteristic : NSObject
@property NSData *uuid;
@property NSString *name;   // as the core wrote it (what `device bluetooth notify` takes)
@property NSUInteger properties;
@property uint16_t handle, valueHandle;
@property NSData *value;
@property NSArray<VDescriptor *> *descriptors;
@property NSArray<NSData *> *stream;   // "notify": {"values": [...], "interval": s}
@property double interval;
@property NSUInteger next;
@property dispatch_source_t timer;     // the stream, while an app subscribes
@end
@implementation VCharacteristic
@end

@interface VService : NSObject
@property NSData *uuid;
@property BOOL primary;
@property uint16_t start, end;
@property NSArray<VCharacteristic *> *characteristics;
@end
@implementation VService
@end

@interface VPeripheral : NSObject
@property NSString *name;
@property NSUUID *identifier;
@property NSInteger rssi;
@property BOOL connectable;
@property NSDictionary *advertisement;   // kCBAdvData* keys, values as CoreBluetooth receives them
@property NSArray<NSData *> *advertised; // service UUIDs a scan filter matches
@property NSArray<VService *> *services;
@end
@implementation VPeripheral
- (VCharacteristic *)characteristicForHandle:(uint16_t)h
{
	for (VService *s in self.services)
		for (VCharacteristic *c in s.characteristics)
			if (c.handle == h || c.valueHandle == h)
				return c;
	return nil;
}
- (VDescriptor *)descriptorForHandle:(uint16_t)h
{
	for (VService *s in self.services)
		for (VCharacteristic *c in s.characteristics)
			for (VDescriptor *d in c.descriptors)
				if (d.handle == h)
					return d;
	return nil;
}
- (VCharacteristic *)characteristicNamed:(NSString *)n
{
	NSData *u = uuidData(n);
	for (VService *s in self.services)
		for (VCharacteristic *c in s.characteristics)
			if ([c.name caseInsensitiveCompare:n] == NSOrderedSame || (u && [c.uuid isEqual:u]))
				return c;
	return nil;
}
@end

static NSUInteger propertyBits(id names)
{
	static NSDictionary *bits;
	if (!bits)
		bits = @{ @"broadcast": @0x01, @"read": @0x02, @"writeWithoutResponse": @0x04, @"write": @0x08, @"notify": @0x10,
			@"indicate": @0x20, @"authenticatedSignedWrites": @0x40, @"extendedProperties": @0x80 };
	NSUInteger p = 0;
	for (id n in [names isKindOfClass:NSArray.class] ? names : @[])
		if ([n isKindOfClass:NSString.class])
			p |= [bits[n] unsignedIntegerValue];
	return p;
}

static NSArray *listAt(NSDictionary *j, NSString *key)
{
	id v = j[key];
	return [v isKindOfClass:NSArray.class] ? v : @[];
}

// One peripheral description (docs/features.md "Bluetooth"); nil with *why when it is not a usable one
static VPeripheral *parsePeripheral(id j, NSString **why)
{
	if (![j isKindOfClass:NSDictionary.class] || ![j[@"name"] isKindOfClass:NSString.class] || ![j[@"name"] length] ||
		[j[@"name"] length] > 64) {
		*why = @"a peripheral is an object with a \"name\" of 1-64 characters";
		return nil;
	}
	VPeripheral *p = [VPeripheral new];
	p.name = j[@"name"];
	p.identifier = [j[@"identifier"] isKindOfClass:NSString.class] ? [[NSUUID alloc] initWithUUIDString:j[@"identifier"]] : nil;
	if (!p.identifier)
		p.identifier = nameUUID(p.name);
	p.rssi = [j[@"rssi"] isKindOfClass:NSNumber.class] ? MAX(-127, MIN(20, [j[@"rssi"] integerValue])) : -50;
	p.connectable = [j[@"connectable"] isKindOfClass:NSNumber.class] ? [j[@"connectable"] boolValue] : YES;
	NSUInteger h = 1;
	NSMutableArray *services = [NSMutableArray array];
	for (id sj in listAt(j, @"services")) {
		VService *s = [VService new];
		s.uuid = [sj isKindOfClass:NSDictionary.class] ? uuidData(sj[@"uuid"]) : nil;
		if (!s.uuid) {
			*why = [NSString stringWithFormat:@"%@: a service needs a \"uuid\"", p.name];
			return nil;
		}
		s.primary = [sj[@"primary"] isKindOfClass:NSNumber.class] ? [sj[@"primary"] boolValue] : YES;
		s.start = (uint16_t)h++;
		NSMutableArray *chars = [NSMutableArray array];
		for (id cj in listAt(sj, @"characteristics")) {
			VCharacteristic *c = [VCharacteristic new];
			c.uuid = [cj isKindOfClass:NSDictionary.class] ? uuidData(cj[@"uuid"]) : nil;
			if (!c.uuid) {
				*why = [NSString stringWithFormat:@"%@: a characteristic needs a \"uuid\"", p.name];
				return nil;
			}
			c.name = cj[@"uuid"];
			c.properties = cj[@"properties"] ? propertyBits(cj[@"properties"]) : 0x02;
			c.handle = (uint16_t)h++;
			c.valueHandle = (uint16_t)h++;
			c.value = cj[@"value"] ? valueData(cj[@"value"]) : [NSData data];
			if (!c.value) {
				*why = [NSString stringWithFormat:@"%@: the value of %@ (hex, or {\"text\": ...}, at most 512 bytes)", p.name, c.name];
				return nil;
			}
			NSMutableArray *descs = [NSMutableArray array];
			BOOL cccd = NO;
			for (id dj in listAt(cj, @"descriptors")) {
				VDescriptor *d = [VDescriptor new];
				d.uuid = [dj isKindOfClass:NSDictionary.class] ? uuidData(dj[@"uuid"]) : nil;
				if (!d.uuid) {
					*why = [NSString stringWithFormat:@"%@: a descriptor of %@ needs a \"uuid\"", p.name, c.name];
					return nil;
				}
				d.handle = (uint16_t)h++;
				d.value = dj[@"value"] ? (valueData(dj[@"value"]) ?: [NSData data]) : [NSData data];
				cccd |= [d.uuid isEqual:uuidData(@"2902")];
				[descs addObject:d];
			}
			// a characteristic that notifies has its Client Characteristic Configuration descriptor, as on any device
			if ((c.properties & 0x30) && !cccd) {
				VDescriptor *d = [VDescriptor new];
				d.uuid = uuidData(@"2902");
				d.handle = (uint16_t)h++;
				d.value = [NSData dataWithBytes:"\0\0" length:2];
				[descs addObject:d];
			}
			c.descriptors = descs;
			NSDictionary *nj = [cj[@"notify"] isKindOfClass:NSDictionary.class] ? cj[@"notify"] : nil;
			if (nj) {
				NSMutableArray *vs = [NSMutableArray array];
				for (id v in listAt(nj, @"values")) {
					NSData *d = valueData(v);
					if (d && vs.count < 64)
						[vs addObject:d];
				}
				c.stream = vs;
				double every = [nj[@"interval"] isKindOfClass:NSNumber.class] ? [nj[@"interval"] doubleValue] : 1.0;
				c.interval = MAX(0.05, MIN(60.0, every));
			}
			[chars addObject:c];
			if (h > ATTRIBUTES_MAX) {
				*why = [NSString stringWithFormat:@"%@: more than %d attributes", p.name, ATTRIBUTES_MAX];
				return nil;
			}
		}
		s.characteristics = chars;
		s.end = (uint16_t)(h - 1);
		[services addObject:s];
	}
	p.services = services;
	NSDictionary *aj = [j[@"advertisement"] isKindOfClass:NSDictionary.class] ? j[@"advertisement"] : @{};
	NSMutableDictionary *ad = [NSMutableDictionary dictionary];
	ad[@"kCBAdvDataLocalName"] = [aj[@"localName"] isKindOfClass:NSString.class] ? aj[@"localName"] : p.name;
	NSMutableArray *adv = [NSMutableArray array];
	if ([aj[@"serviceUUIDs"] isKindOfClass:NSArray.class]) {
		for (id u in aj[@"serviceUUIDs"]) {
			NSData *d = uuidData(u);
			if (d)
				[adv addObject:d];
		}
	} else {
		for (VService *s in p.services)
			if (s.primary)
				[adv addObject:s.uuid];
	}
	p.advertised = adv;
	if (adv.count)
		ad[@"kCBAdvDataServiceUUIDs"] = adv;
	if (aj[@"manufacturerData"])
		ad[@"kCBAdvDataManufacturerData"] = valueData(aj[@"manufacturerData"]) ?: [NSData data];
	if ([aj[@"txPowerLevel"] isKindOfClass:NSNumber.class])
		ad[@"kCBAdvDataTxPowerLevel"] = @([aj[@"txPowerLevel"] integerValue]);
	if ([aj[@"serviceData"] isKindOfClass:NSDictionary.class]) {
		NSMutableArray *sd = [NSMutableArray array];
		for (NSString *k in aj[@"serviceData"]) {
			NSData *u = uuidData(k), *v = valueData(aj[@"serviceData"][k]);
			if (u && v)
				[sd addObjectsFromArray:@[ u, v ]];
		}
		ad[@"kCBAdvDataServiceData"] = sd;   // a flat [uuid, value, ...] array: XPC keys are strings
	}
	ad[@"kCBAdvDataIsConnectable"] = @(p.connectable);
	p.advertisement = ad;
	return p;
}

// MARK: clients

@interface Client : NSObject
@property xpc_connection_t conn;
@property pid_t pid;
@property NSString *name;
@property BOOL ready, scanning, duplicates, apple;
@property NSArray<NSData *> *filter;
@property NSMutableSet<NSUUID *> *connected, *pending, *announced;
@property NSMutableSet<NSString *> *subscriptions;   // "<identifier> <value handle>"
@end
@implementation Client
@end

static NSMutableArray<Client *> *clients;
static NSArray<VPeripheral *> *peripherals;
static int state = StateUnsupported;   // until the core sets peripherals
// what apps did since the job started (the status line's counts)
static unsigned long nDiscovered, nReads, nWrites, nNotifies;

static int stateFor(Client *c)
{
	return c.apple ? StateUnsupported : state;
}

static void send(Client *c, int64_t msg, NSDictionary *args)
{
	xpc_object_t m = xpc_dictionary_create(NULL, NULL, 0);
	xpc_dictionary_set_int64(m, "kCBMsgId", msg);
	xpc_dictionary_set_value(m, "kCBMsgArgs", toXPC(args ?: @{}));
	xpc_connection_send_message(c.conn, m);
}

static VPeripheral *peripheralWithIdentifier(NSUUID *u)
{
	for (VPeripheral *p in peripherals)
		if ([p.identifier isEqual:u])
			return p;
	return nil;
}
static NSDictionary *info(VPeripheral *p)
{
	return @{ @"kCBMsgArgDeviceUUID": p.identifier, @"kCBMsgArgName": p.name };
}

static void announce(Client *c, VPeripheral *p)
{
	if (!c.scanning || stateFor(c) != StatePoweredOn)
		return;
	if (c.filter.count) {
		BOOL match = NO;
		for (NSData *u in c.filter)
			match |= [p.advertised containsObject:u];
		if (!match)
			return;
	}
	if (!c.duplicates && [c.announced containsObject:p.identifier])
		return;
	[c.announced addObject:p.identifier];
	NSMutableDictionary *a = [info(p) mutableCopy];
	a[@"kCBMsgArgRssi"] = @(p.rssi);
	a[@"kCBMsgArgAdvertisementData"] = p.advertisement;
	send(c, M->discovered, a);
	nDiscovered++;
}

static void completeConnection(Client *c, VPeripheral *p)
{
	[c.pending removeObject:p.identifier];
	[c.connected addObject:p.identifier];
	send(c, M->connected, @{ @"kCBMsgArgDeviceUUID": p.identifier, @"kCBMsgArgResult": @(ResultOK), @"kCBMsgArgATTMTU": @185,
		@"kCBMsgArgIsLinkEncrypted": @NO, @"kCBMsgArgConnectionTransport": @1, @"kCBMsgArgConnectionRole": @0 });
	LOG("%s (pid %d): connected to %s", c.name.UTF8String, c.pid, p.name.UTF8String);
}

static void disconnect(Client *c, VPeripheral *p, NSUUID *u, int result)
{
	[c.connected removeObject:u];
	[c.pending removeObject:u];
	NSString *prefix = [u.UUIDString stringByAppendingString:@" "];
	for (NSString *s in c.subscriptions.allObjects)
		if ([s hasPrefix:prefix])
			[c.subscriptions removeObject:s];
	send(c, M->disconnected, @{ @"kCBMsgArgDeviceUUID": u, @"kCBMsgArgResult": @(result) });
	LOG("%s (pid %d): disconnected from %s (%s)", c.name.UTF8String, c.pid, (p.name ?: u.UUIDString).UTF8String,
		result == ResultOK ? "by the app" : "by the peripheral");
}

static void notifySubscribers(VPeripheral *p, VCharacteristic *ch)
{
	NSString *key = [NSString stringWithFormat:@"%@ %u", p.identifier.UUIDString, ch.valueHandle];
	for (Client *c in clients)
		if ([c.subscriptions containsObject:key]) {
			send(c, M->valueUpdated, @{ @"kCBMsgArgDeviceUUID": p.identifier, @"kCBMsgArgCharacteristicHandle": @(ch.handle),
				@"kCBMsgArgCharacteristicValueHandle": @(ch.valueHandle), @"kCBMsgArgData": ch.value, @"kCBMsgArgResult": @(ResultOK) });
			nNotifies++;
		}
}

// a characteristic's notify stream runs while some app subscribes to it
static void updateStreams(VPeripheral *p)
{
	for (VService *s in p.services)
		for (VCharacteristic *ch in s.characteristics) {
			if (!ch.stream.count)
				continue;
			NSString *key = [NSString stringWithFormat:@"%@ %u", p.identifier.UUIDString, ch.valueHandle];
			BOOL any = NO;
			for (Client *c in clients)
				any |= [c.subscriptions containsObject:key];
			if (any && !ch.timer) {
				uint64_t every = (uint64_t)(ch.interval * NSEC_PER_SEC);
				dispatch_source_t t = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, q);
				dispatch_source_set_timer(t, dispatch_time(DISPATCH_TIME_NOW, (int64_t)every), every, every / 10);
				__weak VPeripheral *wp = p;
				__weak VCharacteristic *wc = ch;
				dispatch_source_set_event_handler(t, ^{
					VPeripheral *sp = wp;
					VCharacteristic *sc = wc;
					if (!sp || !sc)
						return;
					sc.value = sc.stream[sc.next++ % sc.stream.count];
					notifySubscribers(sp, sc);
				});
				dispatch_resume(t);
				ch.timer = t;
			} else if (!any && ch.timer) {
				dispatch_source_cancel(ch.timer);
				ch.timer = nil;
			}
		}
}
static void stopStreams(VPeripheral *p)
{
	for (VService *s in p.services)
		for (VCharacteristic *ch in s.characteristics)
			if (ch.timer) {
				dispatch_source_cancel(ch.timer);
				ch.timer = nil;
			}
}

// MARK: messages

static void reply(xpc_object_t m, Client *c, NSDictionary *r)
{
	xpc_object_t x = xpc_dictionary_create_reply(m);
	if (!x)
		return;
	xpc_dictionary_apply(toXPC(r), ^bool(const char *k, xpc_object_t v) {
		xpc_dictionary_set_value(x, k, v);
		return true;
	});
	xpc_connection_send_message(c.conn, x);
}

static NSArray<NSData *> *uuidList(id v)
{
	NSMutableArray *out = [NSMutableArray array];
	for (id x in [v isKindOfClass:NSArray.class] ? v : @[])
		if ([x isKindOfClass:NSData.class] && [x length] <= 16)
			[out addObject:x];
	return out;
}

static uint16_t handleArg(NSDictionary *a, NSString *key)
{
	id v = a[key];
	return [v isKindOfClass:NSNumber.class] ? [v unsignedShortValue] : 0;
}

static void message(Client *c, xpc_object_t m)
{
	int64_t msg = xpc_dictionary_get_int64(m, "kCBMsgId");
	id args = fromXPC(xpc_dictionary_get_value(m, "kCBMsgArgs"), 0);
	NSDictionary *a = [args isKindOfClass:NSDictionary.class] ? args : @{};
	NSUUID *u = [a[@"kCBMsgArgDeviceUUID"] isKindOfClass:NSUUID.class] ? a[@"kCBMsgArgDeviceUUID"] : nil;
	VPeripheral *p = u ? peripheralWithIdentifier(u) : nil;
	BOOL linked = u && [c.connected containsObject:u] && p;
	uint16_t ch = handleArg(a, @"kCBMsgArgCharacteristicHandle");
	if (msg == M->checkIn) {
		c.name = [a[@"kCBMsgArgName"] isKindOfClass:NSString.class] ? a[@"kCBMsgArgName"] : @"?";
		// Apple's own apps keep the simulator's behaviour (their managers read .unsupported)
		c.apple = [c.name hasPrefix:@"com.apple."] || [c.name isEqualToString:@"?"];
		send(c, M->readyForTCC, @{ @"kCBMsgArgRequiresTCC": @NO });
		LOG("%s (pid %d) checked in (type %lld)%s", c.name.UTF8String, c.pid, [a[@"kCBMsgArgType"] longLongValue],
			c.apple ? ": Apple's own app, unsupported" : "");
		return;
	}
	if (msg == M->tccDone) {
		c.ready = YES;
		send(c, M->stateUpdated, @{ @"kCBMsgArgState": @(stateFor(c)), @"kCBMsgArgName": @"iPhone",
			@"kCBMsgArgAddressString": @"00:1C:42:46:4C:42" });
		return;
	}
	if (msg == M->checkOut)
		return;
	if (msg == M->scan) {
		c.filter = uuidList(a[@"kCBMsgArgUUIDs"]);
		NSDictionary *o = [a[@"kCBMsgArgOptions"] isKindOfClass:NSDictionary.class] ? a[@"kCBMsgArgOptions"] : @{};
		c.duplicates = [o[@"kCBScanOptionAllowDuplicates"] isKindOfClass:NSNumber.class] && [o[@"kCBScanOptionAllowDuplicates"] boolValue];
		[c.announced removeAllObjects];
		c.scanning = YES;
		LOG("%s (pid %d): scan (%lu service filter(s))", c.name.UTF8String, c.pid, (unsigned long)c.filter.count);
		for (VPeripheral *vp in peripherals)
			announce(c, vp);
		return;
	}
	if (msg == M->stopScan) {
		c.scanning = NO;
		return;
	}
	if (msg == M->connect) {
		if (!u)
			return;
		if (p && p.connectable && stateFor(c) == StatePoweredOn)
			completeConnection(c, p);
		else
			[c.pending addObject:u];   // as on a phone: the connection waits until the peripheral is there
		return;
	}
	if (msg == M->cancelConnection) {
		if (u && ([c.connected containsObject:u] || [c.pending containsObject:u])) {
			disconnect(c, p, u, ResultOK);
			if (p)
				updateStreams(p);
		}
		return;
	}
	if (msg == M->retrieveWithIdentifiers) {
		NSMutableArray *devs = [NSMutableArray array];
		for (id x in [a[@"kCBMsgArgUUIDs"] isKindOfClass:NSArray.class] ? a[@"kCBMsgArgUUIDs"] : @[]) {
			VPeripheral *vp = [x isKindOfClass:NSUUID.class] && stateFor(c) == StatePoweredOn ? peripheralWithIdentifier(x) : nil;
			if (vp)
				[devs addObject:info(vp)];
		}
		reply(m, c, @{ @"kCBMsgArgDevices": devs });
		return;
	}
	if (msg == M->retrieveConnected) {
		NSMutableArray *devs = [NSMutableArray array];
		NSArray *want = uuidList(a[@"kCBMsgArgUUIDs"]);
		for (VPeripheral *vp in peripherals) {
			BOOL linkedAny = NO;
			for (Client *o in clients)
				linkedAny |= [o.connected containsObject:vp.identifier];
			BOOL has = !want.count;
			for (VService *s in vp.services)
				has |= [want containsObject:s.uuid];
			if (linkedAny && has && stateFor(c) == StatePoweredOn)
				[devs addObject:info(vp)];
		}
		reply(m, c, @{ @"kCBMsgArgDevices": devs });
		return;
	}
	if (!linked) {
		LOG("%s (pid %d): message %lld %s", c.name.UTF8String, c.pid, msg, u ? "for a peripheral that is not connected" : "not handled");
		return;
	}
	NSMutableDictionary *r = [NSMutableDictionary dictionaryWithDictionary:@{ @"kCBMsgArgDeviceUUID": u, @"kCBMsgArgResult": @(ResultOK) }];
	if (msg == M->readRSSI) {
		r[@"kCBMsgArgData"] = @(p.rssi);
		send(c, M->rssiUpdated, r);
	} else if (msg == M->discoverServices) {
		NSArray *want = uuidList(a[@"kCBMsgArgUUIDs"]);
		NSMutableArray *ss = [NSMutableArray array];
		for (VService *s in p.services)
			if (!want.count || [want containsObject:s.uuid])
				[ss addObject:@{ @"kCBMsgArgUUID": s.uuid, @"kCBMsgArgType": @(s.primary), @"kCBMsgArgServiceStartHandle": @(s.start),
					@"kCBMsgArgServiceEndHandle": @(s.end) }];
		r[@"kCBMsgArgServices"] = ss;
		send(c, M->servicesDiscovered, r);
	} else if (msg == M->discoverIncluded) {
		r[@"kCBMsgArgServiceStartHandle"] = @(handleArg(a, @"kCBMsgArgServiceStartHandle"));
		r[@"kCBMsgArgServices"] = @[];
		send(c, M->includedDiscovered, r);
	} else if (msg == M->discoverCharacteristics) {
		uint16_t start = handleArg(a, @"kCBMsgArgServiceStartHandle");
		NSArray *want = uuidList(a[@"kCBMsgArgUUIDs"]);
		NSMutableArray *cs = [NSMutableArray array];
		for (VService *s in p.services)
			if (s.start == start)
				for (VCharacteristic *vc in s.characteristics)
					if (!want.count || [want containsObject:vc.uuid])
						[cs addObject:@{ @"kCBMsgArgUUID": vc.uuid, @"kCBMsgArgCharacteristicProperties": @(vc.properties),
							@"kCBMsgArgCharacteristicHandle": @(vc.handle), @"kCBMsgArgCharacteristicValueHandle": @(vc.valueHandle) }];
		r[@"kCBMsgArgServiceStartHandle"] = @(start);
		r[@"kCBMsgArgCharacteristics"] = cs;
		send(c, M->characteristicsDiscovered, r);
	} else if (msg == M->discoverDescriptors) {
		VCharacteristic *vc = [p characteristicForHandle:ch];
		NSMutableArray *ds = [NSMutableArray array];
		for (VDescriptor *d in vc.descriptors)
			[ds addObject:@{ @"kCBMsgArgUUID": d.uuid, @"kCBMsgArgDescriptorHandle": @(d.handle) }];
		r[@"kCBMsgArgCharacteristicHandle"] = @(ch);
		r[@"kCBMsgArgDescriptors"] = ds;
		if (!vc)
			r[@"kCBMsgArgResult"] = @(ResultInvalidHandle);
		send(c, M->descriptorsDiscovered, r);
	} else if (msg == M->readValue) {
		VCharacteristic *vc = [p characteristicForHandle:ch];
		r[@"kCBMsgArgCharacteristicHandle"] = @(ch);
		if (!vc)
			r[@"kCBMsgArgResult"] = @(ResultInvalidHandle);
		else if (!(vc.properties & 0x02))
			r[@"kCBMsgArgResult"] = @(ResultReadNotPermitted);
		else
			r[@"kCBMsgArgData"] = vc.value;
		send(c, M->valueUpdated, r);
		nReads++;
	} else if (msg == M->writeValue) {
		VCharacteristic *vc = [p characteristicForHandle:ch];
		NSData *d = [a[@"kCBMsgArgData"] isKindOfClass:NSData.class] && [a[@"kCBMsgArgData"] length] <= 512 ? a[@"kCBMsgArgData"] : nil;
		BOOL noResponse = [a[@"kCBMsgArgType"] isKindOfClass:NSNumber.class] && [a[@"kCBMsgArgType"] integerValue] == 1;
		int res = !vc ? ResultInvalidHandle : !(vc.properties & (noResponse ? 0x04 : 0x08)) ? ResultWriteNotPermitted : ResultOK;
		if (res == ResultOK)
			vc.value = d ?: [NSData data];   // what was written is the value a read or notification gives next
		nWrites++;
		if (noResponse) {
			send(c, M->readyForUpdates, @{});
			return;
		}
		r[@"kCBMsgArgCharacteristicHandle"] = @(ch);
		r[@"kCBMsgArgResult"] = @(res);
		send(c, M->valueWritten, r);
	} else if (msg == M->notifyValue) {
		VCharacteristic *vc = [p characteristicForHandle:ch];
		BOOL on = [a[@"kCBMsgArgState"] isKindOfClass:NSNumber.class] && [a[@"kCBMsgArgState"] boolValue];
		r[@"kCBMsgArgCharacteristicHandle"] = @(ch);
		if (!vc || !(vc.properties & 0x30)) {
			r[@"kCBMsgArgResult"] = @(vc ? ResultRequestNotSupported : ResultInvalidHandle);
			r[@"kCBMsgArgState"] = @NO;
		} else {
			NSString *key = [NSString stringWithFormat:@"%@ %u", u.UUIDString, vc.valueHandle];
			if (on)
				[c.subscriptions addObject:key];
			else
				[c.subscriptions removeObject:key];
			r[@"kCBMsgArgState"] = @(on);
		}
		send(c, M->valueNotifying, r);
		updateStreams(p);
	} else if (msg == M->readDescriptor || msg == M->writeDescriptor) {
		uint16_t dh = handleArg(a, @"kCBMsgArgDescriptorHandle");
		VDescriptor *d = [p descriptorForHandle:dh];
		r[@"kCBMsgArgDescriptorHandle"] = @(dh);
		if (!d)
			r[@"kCBMsgArgResult"] = @(ResultInvalidHandle);
		if (msg == M->readDescriptor) {
			if (d)
				r[@"kCBMsgArgData"] = d.value;
			send(c, M->descriptorUpdated, r);
		} else {
			if (d && [a[@"kCBMsgArgData"] isKindOfClass:NSData.class] && [a[@"kCBMsgArgData"] length] <= 512)
				d.value = a[@"kCBMsgArgData"];
			send(c, M->descriptorWritten, r);
		}
	} else
		LOG("%s (pid %d): message %lld not handled", c.name.UTF8String, c.pid, msg);
}

// MARK: the core's requests

static void setState(int ns)
{
	if (ns == state)
		return;
	state = ns;
	for (Client *c in clients) {
		if (ns != StatePoweredOn)
			for (NSUUID *u in c.connected.allObjects)
				disconnect(c, peripheralWithIdentifier(u), u, ResultDisconnected);
		if (c.ready && !c.apple)
			send(c, M->stateUpdated, @{ @"kCBMsgArgState": @(ns) });
	}
}

// The new peripheral list: a peripheral that keeps its identifier keeps its connections; one that went away disconnects (313);
// one that came is announced to apps scanning and completes connections waiting for it.
static void setPeripherals(NSArray<VPeripheral *> *list)
{
	NSArray<VPeripheral *> *old = peripherals;
	peripherals = list;
	for (VPeripheral *o in old) {
		stopStreams(o);
		if (peripheralWithIdentifier(o.identifier))
			continue;
		for (Client *c in clients) {
			[c.announced removeObject:o.identifier];
			if ([c.connected containsObject:o.identifier])
				disconnect(c, o, o.identifier, ResultDisconnected);
		}
	}
	for (VPeripheral *p in list) {
		for (Client *c in clients) {
			if (stateFor(c) == StatePoweredOn && p.connectable && [c.pending containsObject:p.identifier])
				completeConnection(c, p);
			announce(c, p);
		}
		updateStreams(p);
	}
}

static unsigned long countClients(BOOL (^what)(Client *))
{
	unsigned long n = 0;
	for (Client *c in clients)
		n += what(c) ? 1 : 0;
	return n;
}

static void writeStatus(unsigned long long seq, const char *outcome)
{
	unsigned long connected = 0, subscribed = 0;
	for (Client *c in clients) {
		connected += c.connected.count;
		subscribed += c.subscriptions.count;
	}
	const char *word = state == StatePoweredOn ? "on" : state == StatePoweredOff ? "off" : "none";
	char line[384];
	int n = snprintf(line, sizeof line,
		"seq=%llu outcome=%s state=%s peripherals=%lu clients=%lu scanning=%lu connected=%lu subscribed=%lu discovered=%lu reads=%lu "
		"writes=%lu notifies=%lu\n",
		seq, outcome, word, (unsigned long)peripherals.count, countClients(^BOOL(Client *c) { return c.ready && !c.apple; }),
		countClients(^BOOL(Client *c) { return c.scanning && !c.apple; }), connected, subscribed, nDiscovered, nReads, nWrites, nNotifies);
	static char last[384];
	if (n <= 0 || n >= (int)sizeof line || !strcmp(line, last))
		return;
	int fd = open(STATUS_PATH ".new", O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0644);
	if (fd < 0) {
		LOG("status: %s", strerror(errno));
		return;
	}
	BOOL ok = write(fd, line, (size_t)n) == n;
	close(fd);
	if (!ok || rename(STATUS_PATH ".new", STATUS_PATH) != 0)
		LOG("status: write failed");
	else
		memcpy(last, line, (size_t)n + 1);
}

// The radio: set (body: a JSON array of peripherals; the radio on), on, off (the radio off: managers read .poweredOff,
// connections drop), clear (no radio: .unsupported again, no peripherals). The outcome word answers it: done, malformed,
// bad-peripheral.
static const char *applyRadio(NSString *command, NSData *body)
{
	if ([command isEqualToString:@"on"]) {
		setState(StatePoweredOn);
		return "done";
	}
	if ([command isEqualToString:@"off"]) {
		setState(StatePoweredOff);
		return "done";
	}
	if ([command isEqualToString:@"clear"]) {
		setState(StateUnsupported);
		setPeripherals(@[]);
		return "done";
	}
	if (![command isEqualToString:@"set"])
		return "malformed";
	id j = body.length ? [NSJSONSerialization JSONObjectWithData:body options:0 error:nil] : nil;
	if (![j isKindOfClass:NSArray.class] || [j count] > PERIPHERALS_MAX)
		return "malformed";
	NSMutableArray<VPeripheral *> *list = [NSMutableArray array];
	NSMutableSet<NSUUID *> *seen = [NSMutableSet set];
	for (id pj in j) {
		NSString *why = nil;
		VPeripheral *p = parsePeripheral(pj, &why);
		if (!p || [seen containsObject:p.identifier]) {
			LOG("set: %s", (why ?: @"two peripherals with one identifier").UTF8String);
			return "bad-peripheral";
		}
		[seen addObject:p.identifier];
		[list addObject:p];
	}
	setState(StatePoweredOn);
	setPeripherals(list);
	LOG("set: %lu peripheral(s)", (unsigned long)list.count);
	return "done";
}

// One notification: "<peripheral name, UTF-8 in hex> <characteristic> <value hex>": the value, sent to the apps subscribed to
// it. done, malformed, no-peripheral, no-characteristic.
static const char *applyNotify(NSString *command)
{
	NSArray<NSString *> *w = [command componentsSeparatedByString:@" "];
	if (w.count != 3)
		return "malformed";
	NSData *nameData = dataFromHex(w[0]), *v = dataFromHex(w[2]);
	NSString *name = nameData ? [[NSString alloc] initWithData:nameData encoding:NSUTF8StringEncoding] : nil;
	if (!name || !v)
		return "malformed";
	VPeripheral *p = nil;
	for (VPeripheral *vp in peripherals)
		if ([vp.name isEqualToString:name] || [vp.identifier.UUIDString isEqualToString:name.uppercaseString])
			p = vp;
	if (!p)
		return "no-peripheral";
	VCharacteristic *vc = [p characteristicNamed:w[1]];
	if (!vc)
		return "no-characteristic";
	vc.value = v;
	notifySubscribers(p, vc);
	return "done";
}

typedef struct {
	const char *path;
	ino_t ino;
	struct timespec stamp;
	unsigned long long seq;
} Follow;
static Follow radio = { .path = RADIO_PATH }, notifyFile = { .path = NOTIFY_PATH };
static unsigned long long answeredSeq;
static const char *answered = "none";

// A request file, when it changed and has a new seq: read once (no link followed, a regular file, at most REQUEST_MAX) into its
// command line and body. NO when there is nothing new.
static BOOL readRequest(Follow *f, unsigned long long *seq, NSString **command, NSData **body)
{
	struct stat st;
	if (lstat(f->path, &st) != 0 || !S_ISREG(st.st_mode))
		return NO;
	if (st.st_ino == f->ino && st.st_mtimespec.tv_sec == f->stamp.tv_sec && st.st_mtimespec.tv_nsec == f->stamp.tv_nsec)
		return NO;
	f->ino = st.st_ino;
	f->stamp = st.st_mtimespec;
	int fd = open(f->path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
	if (fd < 0)
		return NO;
	struct stat ost;
	if (fstat(fd, &ost) != 0 || !S_ISREG(ost.st_mode)) {
		close(fd);
		return NO;
	}
	NSMutableData *raw = [NSMutableData dataWithLength:REQUEST_MAX + 1];
	ssize_t got = 0, n;
	while (got < REQUEST_MAX + 1 && (n = read(fd, (char *)raw.mutableBytes + got, (size_t)(REQUEST_MAX + 1 - got))) > 0)
		got += n;
	close(fd);
	if (got <= 0 || got > REQUEST_MAX)
		return NO;
	raw.length = (NSUInteger)got;
	const char *b = raw.bytes;
	const char *nl1 = memchr(b, '\n', (size_t)got);
	const char *nl2 = nl1 ? memchr(nl1 + 1, '\n', (size_t)(b + got - nl1 - 1)) : NULL;
	if (!nl1 || !nl2 || nl1 - b > 20 || nl2 - nl1 - 1 > COMMAND_MAX)
		return NO;
	char seqText[24] = { 0 };
	memcpy(seqText, b, (size_t)(nl1 - b));
	char *end = NULL;
	unsigned long long s = strtoull(seqText, &end, 10);
	if (!s || !end || *end || s == f->seq)
		return NO;
	f->seq = s;
	*seq = s;
	*command = [[NSString alloc] initWithBytes:nl1 + 1 length:(NSUInteger)(nl2 - nl1 - 1) encoding:NSUTF8StringEncoding];
	*body = [raw subdataWithRange:NSMakeRange((NSUInteger)(nl2 + 1 - b), (NSUInteger)(b + got - nl2 - 1))];
	return *command != nil;
}

// At a change in /frames, and by the timer (pace): a new radio or notification request is applied and answered; the status line follows
// what apps do.
static void tick(void)
{
	unsigned long long seq = 0;
	NSString *command = nil;
	NSData *body = nil;
	if (readRequest(&radio, &seq, &command, &body)) {
		const char *outcome = "malformed";
		@try {   // a description of an unexpected shape costs that request, not the job
			outcome = applyRadio(command, body);
		} @catch (id x) {
			LOG("radio: %s", [x description].UTF8String);
		}
		answeredSeq = seq;
		answered = outcome;
	}
	if (readRequest(&notifyFile, &seq, &command, &body)) {
		answeredSeq = seq;
		answered = applyNotify(command);
	}
	writeStatus(answeredSeq, answered);
}

// The timer: every 250 ms while an app has a manager, whose counts change by what it does. Otherwise only requests change anything, and
// those wake the job through the folder; a look every 2 s is for one that the folder did not tell of. The job runs in every device whose
// app asked for its location once (locationd looks for beacons), and four looks a second were a tenth of what such a device does at rest.
#define BURST ((int64_t)(100 * NSEC_PER_MSEC))   // the core waits 3 s for an answer
static dispatch_source_t timer, folder;   // kept: a released source stops
static void pace(void)
{
	static int pacing = -1;
	int often = !folder || countClients(^BOOL(Client *c) { return c.ready && !c.apple; }) > 0;
	if (often == pacing)
		return;
	pacing = often;
	uint64_t every = often ? 250 * NSEC_PER_MSEC : 2 * NSEC_PER_SEC;
	dispatch_source_set_timer(timer, often ? DISPATCH_TIME_NOW : dispatch_time(DISPATCH_TIME_NOW, (int64_t)every), every, every / 5);
}

// MARK: the service

static void newClient(xpc_connection_t conn)
{
	if (clients.count >= 64) {   // a runaway app: no more managers than any real one makes
		xpc_connection_cancel(conn);
		return;
	}
	Client *c = [Client new];
	c.name = @"?";
	c.conn = conn;
	c.pid = flbt_get_pid(conn);
	c.connected = [NSMutableSet set];
	c.pending = [NSMutableSet set];
	c.announced = [NSMutableSet set];
	c.subscriptions = [NSMutableSet set];
	[clients addObject:c];
	xpc_connection_set_target_queue(conn, q);
	xpc_connection_set_event_handler(conn, ^(xpc_object_t e) {
		if (xpc_get_type(e) == XPC_TYPE_DICTIONARY) {
			@autoreleasepool {
				@try {   // an argument of an unexpected type (an app's message) costs that message, not the job
					message(c, e);
				} @catch (id x) {
					LOG("%s (pid %d): bad message: %s", c.name.UTF8String, c.pid, [x description].UTF8String);
				}
				pace();
			}
			return;
		}
		if (e == XPC_ERROR_CONNECTION_INVALID) {   // the app (or its CBManager) went away
			[clients removeObject:c];
			for (NSUUID *u in c.connected) {
				VPeripheral *p = peripheralWithIdentifier(u);
				if (p)
					updateStreams(p);
			}
		}
	});
	xpc_connection_resume(conn);
}

int main(void)
{
	@autoreleasepool {
		setvbuf(stderr, NULL, _IOLBF, 0);
		NSOperatingSystemVersion v = NSProcessInfo.processInfo.operatingSystemVersion;
		if (v.majorVersion == 26)
			M = &ids26;
		else if (v.majorVersion == 27)
			M = &ids27;
		else {   // a runtime whose ids nobody read: serve nothing (managers read .unsupported, as with no job)
			LOG("iOS %ld.%ld: no message table, not serving", (long)v.majorVersion, (long)v.minorVersion);
			return 0;
		}
		q = dispatch_queue_create("dev.frostline.bluetooth", DISPATCH_QUEUE_SERIAL);
		clients = [NSMutableArray array];
		peripherals = @[];
		dispatch_sync(q, ^{ tick(); });
		int frames = open("/frames", O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
		folder = frames < 0 ? nil : dispatch_source_create(DISPATCH_SOURCE_TYPE_VNODE, (uintptr_t)frames, DISPATCH_VNODE_WRITE, q);
		timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, q);
		dispatch_block_t look = ^{
			@autoreleasepool {
				tick();
				pace();
			}
		};
		dispatch_source_set_event_handler(timer, look);
		pace();
		dispatch_resume(timer);
		if (folder) {
			// Every question to an app is a dozen changes in this folder, and none of them are for this job. So a change opens
			// BURST, in which the folder rests; then one look, which sees all of them. MEASURED: 487 and 554 changes in 12 s on two
			// devices in use, 26 and 27 looks. Waking for them was 2 % of a machine with 12 devices tapped without a pause.
			dispatch_source_set_event_handler(folder, ^{
				dispatch_suspend(folder);
				dispatch_after(dispatch_time(DISPATCH_TIME_NOW, BURST), q, ^{
					look();
					dispatch_resume(folder);
				});
			});
			dispatch_resume(folder);
		}
		xpc_connection_t l = flbt_create_mach_service(SERVICE, q, FLBT_LISTENER);
		xpc_connection_set_event_handler(l, ^(xpc_object_t e) {
			if (xpc_get_type(e) == XPC_TYPE_CONNECTION)
				newClient((xpc_connection_t)e);
		});
		xpc_connection_resume(l);
		LOG("ready (iOS %ld.%ld ids, serving %s, state %d)", (long)v.majorVersion, (long)v.minorVersion, SERVICE, state);
	}
	dispatch_main();
}
