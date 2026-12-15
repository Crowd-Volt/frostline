#import <CFNetwork/CFNetwork.h>
#import <Network/Network.h>
#import <Security/Security.h>
#include <stdatomic.h>
#include "net_probe_policy.h"

static const NSUInteger probeBodyLimit = 64 * 1024;
static const NSUInteger probeHeaderLimit = 32 * 1024;
static atomic_bool netProbeActive;

static NSDictionary *probe_phase(NSString *state, uint64_t start) {
    return start ? @{@"state": state, @"ms": @(ms_since(start))} : @{@"state": state};
}

@interface FLNetProbe : NSObject
@property(nonatomic) int command;
@property(nonatomic) BOOL https;
@property(nonatomic) BOOL head;
@property(nonatomic) BOOL finished;
@property(nonatomic) BOOL resolving;
@property(nonatomic) BOOL truncated;
@property(nonatomic) BOOL hasLength;
@property(nonatomic) NSInteger statusCode;
@property(nonatomic) NSUInteger contentLength;
@property(nonatomic) uint64_t connectStart;
@property(nonatomic, strong) NSString *host;
@property(nonatomic, strong) NSData *request;
@property(nonatomic, strong) NSData *needle;
@property(nonatomic, strong) NSMutableData *header;
@property(nonatomic, strong) NSMutableData *body;
@property(nonatomic, strong) NSMutableDictionary *result;
@property(nonatomic, strong) dispatch_queue_t queue;
@property(nonatomic, strong) nw_connection_t connection;
- (void)startWithPort:(NSString *)port allowRestricted:(BOOL)allowRestricted deny:(struct fl_probe_deny)deny;
@end

@implementation FLNetProbe

- (void)finish:(NSString *)status {
    if (self.finished) return;
    self.finished = YES;
    if (self.connection) {
        nw_connection_set_state_changed_handler(self.connection, NULL);
        nw_connection_cancel(self.connection);
        self.connection = nil;
    }
    if (!self.resolving) atomic_store(&netProbeActive, false);
    self.result[@"status"] = status;
    if ([status isEqualToString:@"done"]) {
        self.result[@"body_bytes"] = @(self.body.length);
        self.result[@"truncated"] = @(self.truncated);
        if (self.statusCode) self.result[@"http_status"] = @(self.statusCode);
        if (self.needle.length)
            self.result[@"matched"] = @([self.body rangeOfData:self.needle options:0
                range:NSMakeRange(0, self.body.length)].location != NSNotFound);
    }
    NSDictionary *result = self.result;
    int command = self.command;
    dispatch_async(dispatch_get_main_queue(), ^{ write_result(command, result); });
}

- (void)failWithDomain:(NSString *)domain code:(NSInteger)code {
    if (self.finished) return;
    self.result[@"error_domain"] = domain;
    self.result[@"error_code"] = @(code);
    [self finish:@"done"];
}

- (void)failConnection:(nw_error_t)error {
    nw_error_domain_t domain = nw_error_get_error_domain(error);
    if (domain == nw_error_domain_tls) {
        self.result[@"tcp"] = probe_phase(@"ok", 0);
        self.result[@"tls"] = probe_phase(@"failed", 0);
    } else if ([self.result[@"tcp"][@"state"] isEqualToString:@"not-observed"]) {
        self.result[@"tcp"] = probe_phase(@"failed", self.connectStart);
    }
    [self failWithDomain:domain == nw_error_domain_tls ? @"TLS" : @"Network" code:nw_error_get_error_code(error)];
}

- (void)readResponse {
    nw_connection_receive(self.connection, 1, 8192,
        ^(dispatch_data_t content, nw_content_context_t context, bool complete, nw_error_t error) {
        (void)context;
        if (self.finished) return;
        if (error) { [self failConnection:error]; return; }
        const void *bytes = NULL;
        size_t length = 0;
        __attribute__((objc_precise_lifetime)) dispatch_data_t mapped =
            content ? dispatch_data_create_map(content, &bytes, &length) : nil;
        NSData *data = length ? [[NSData alloc] initWithBytes:bytes length:length] : nil;
        (void)mapped;
        if (!self.statusCode) {
            [self.header appendData:data ?: NSData.data];
            static const char separator[] = "\r\n\r\n";
            NSData *endMarker = [NSData dataWithBytes:separator length:sizeof separator - 1];
            NSRange separatorRange = [self.header rangeOfData:endMarker options:0
                range:NSMakeRange(0, self.header.length)];
            if (separatorRange.location == NSNotFound) {
                if (complete || self.header.length >= probeHeaderLimit) {
                    [self failWithDomain:@"HTTP" code:NSURLErrorCannotParseResponse];
                    return;
                }
                [self readResponse];
                return;
            }
            NSUInteger end = NSMaxRange(separatorRange);
            CFHTTPMessageRef message = CFHTTPMessageCreateEmpty(kCFAllocatorDefault, false);
            BOOL parsed = message && end <= probeHeaderLimit &&
                CFHTTPMessageAppendBytes(message, self.header.bytes, end) && CFHTTPMessageIsHeaderComplete(message);
            if (!parsed) {
                if (message) CFRelease(message);
                [self failWithDomain:@"HTTP" code:NSURLErrorCannotParseResponse];
                return;
            }
            self.statusCode = CFHTTPMessageGetResponseStatusCode(message);
            if (self.statusCode < 200 || self.statusCode > 599) {
                CFRelease(message);
                [self failWithDomain:@"HTTP" code:NSURLErrorCannotParseResponse];
                return;
            }
            if (!fl_probe_reads_body((int)self.statusCode, self.head)) {
                CFRelease(message);
                [self finish:@"done"];
                return;
            }
            NSString *transfer = CFBridgingRelease(CFHTTPMessageCopyHeaderFieldValue(message, CFSTR("Transfer-Encoding")));
            NSString *size = CFBridgingRelease(CFHTTPMessageCopyHeaderFieldValue(message, CFSTR("Content-Length")));
            CFRelease(message);
            if ((transfer.length && [transfer caseInsensitiveCompare:@"identity"] != NSOrderedSame) ||
                (size && (!size.length || [size rangeOfCharacterFromSet:
                    [NSCharacterSet characterSetWithCharactersInString:@"0123456789"].invertedSet].location != NSNotFound))) {
                [self failWithDomain:@"HTTP" code:NSURLErrorCannotParseResponse];
                return;
            }
            self.hasLength = size != nil;
            self.contentLength = (NSUInteger)size.longLongValue;
            data = [self.header subdataWithRange:NSMakeRange(end, self.header.length - end)];
            self.header = nil;
        }
        NSUInteger limit = self.hasLength ? MIN(probeBodyLimit, self.contentLength) : probeBodyLimit;
        NSUInteger take = MIN(limit - self.body.length, data.length);
        if (take) [self.body appendBytes:data.bytes length:take];
        if (self.body.length == limit) {
            self.truncated = self.hasLength ? self.contentLength > limit : (take < data.length || !complete);
            [self finish:@"done"];
        } else if (complete && !self.hasLength) {
            [self finish:@"done"];
        } else if (complete) {
            [self failWithDomain:@"HTTP" code:NSURLErrorNetworkConnectionLost];
        } else {
            [self readResponse];
        }
    });
}

- (void)connectToAddress:(const struct sockaddr_storage *)address {
    nw_endpoint_t endpoint = nw_endpoint_create_address((const struct sockaddr *)address);
    NSString *host = self.host;
    dispatch_queue_t queue = self.queue;
    nw_parameters_configure_protocol_block_t tls = NW_PARAMETERS_DISABLE_PROTOCOL;
    if (self.https) {
        tls = ^(nw_protocol_options_t options) {
            sec_protocol_options_t security = nw_tls_copy_sec_protocol_options(options);
            sec_protocol_options_set_min_tls_protocol_version(security, tls_protocol_version_TLSv12);
            sec_protocol_options_set_tls_server_name(security, host.UTF8String);
            sec_protocol_options_set_verify_block(security,
                ^(sec_protocol_metadata_t metadata, sec_trust_t peer, sec_protocol_verify_complete_t complete) {
                    (void)metadata;
                    SecTrustRef trust = sec_trust_copy_ref(peer);
                    SecPolicyRef policy = SecPolicyCreateSSL(true, (__bridge CFStringRef)host);
                    if (!trust || !policy || SecTrustSetPolicies(trust, policy) != errSecSuccess ||
                        SecTrustEvaluateAsyncWithError(trust, queue,
                            ^(SecTrustRef evaluated, bool trusted, CFErrorRef error) {
                                (void)evaluated; (void)error;
                                complete(trusted);
                            }) != errSecSuccess) {
                        complete(false);
                    }
                    if (policy) CFRelease(policy);
                    if (trust) CFRelease(trust);
                }, queue);
        };
    }
    nw_parameters_t parameters = nw_parameters_create_secure_tcp(tls, NW_PARAMETERS_DEFAULT_CONFIGURATION);
    self.connection = endpoint && parameters ? nw_connection_create(endpoint, parameters) : nil;
    if (!self.connection) { [self failWithDomain:@"Network" code:NSURLErrorCannotConnectToHost]; return; }
    self.connectStart = mach_absolute_time();
    nw_connection_set_queue(self.connection, queue);
    nw_connection_set_state_changed_handler(self.connection, ^(nw_connection_state_t state, nw_error_t error) {
        if (self.finished) return;
        if (state == nw_connection_state_failed && error) { [self failConnection:error]; return; }
        if (state != nw_connection_state_ready) return;
        self.result[@"tcp"] = probe_phase(@"ok", self.https ? 0 : self.connectStart);
        if (self.https) self.result[@"tls"] = probe_phase(@"ok", 0);
        dispatch_data_t request = dispatch_data_create(self.request.bytes, self.request.length, queue, DISPATCH_DATA_DESTRUCTOR_DEFAULT);
        nw_connection_send(self.connection, request, NW_CONNECTION_DEFAULT_MESSAGE_CONTEXT, true, ^(nw_error_t sendError) {
            if (self.finished) return;
            if (sendError) { [self failConnection:sendError]; return; }
            [self readResponse];
        });
    });
    nw_connection_start(self.connection);
}

- (void)startWithPort:(NSString *)port allowRestricted:(BOOL)allowRestricted deny:(struct fl_probe_deny)deny {
    self.resolving = YES;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
        uint64_t started = mach_absolute_time();
        struct sockaddr_storage address = {0};
        int code = 0;
        enum fl_probe_resolution resolved = fl_probe_resolve(self.host.UTF8String, port.UTF8String,
            allowRestricted, &deny, getaddrinfo, freeaddrinfo, &address, &code);
        NSDictionary *dns = probe_phase(resolved == FL_PROBE_DNS_FAILED ? @"failed" : @"ok", started);
        dispatch_async(self.queue, ^{
            self.resolving = NO;
            if (self.finished) { atomic_store(&netProbeActive, false); return; }
            self.result[@"dns"] = dns;
            switch (resolved) {
                case FL_PROBE_REFUSED: [self finish:@"refused"]; break;
                case FL_PROBE_DNS_FAILED:
                    [self failWithDomain:@"DNS" code:code ?: NSURLErrorDNSLookupFailed]; break;
                case FL_PROBE_RESOLVED: [self connectToAddress:&address]; break;
            }
        });
    });
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 8 * NSEC_PER_SEC), self.queue, ^{
        [self failWithDomain:@"Network" code:NSURLErrorTimedOut];
    });
}

@end

static void start_net_probe(int command, NSString *argument) {
    if (atomic_exchange(&netProbeActive, true)) { write_result(command, @{@"status": @"busy"}); return; }
    NSData *data = [argument dataUsingEncoding:NSUTF8StringEncoding];
    id payload = [NSJSONSerialization JSONObjectWithData:data options:0 error:NULL];
    NSDictionary *fields = [payload isKindOfClass:NSDictionary.class] ? payload : @{};
    id target = fields[@"url"], method = fields[@"method"], contains = fields[@"contains"];
    NSURLComponents *parts = [target isKindOfClass:NSString.class] && [target lengthOfBytesUsingEncoding:NSUTF8StringEncoding] <= 300
        ? [NSURLComponents componentsWithString:target] : nil;
    NSData *needle = [contains isKindOfClass:NSString.class] ? [contains dataUsingEncoding:NSUTF8StringEncoding] : nil;
    BOOL get = [method isKindOfClass:NSString.class] && [method isEqualToString:@"GET"];
    BOOL head = [method isKindOfClass:NSString.class] && [method isEqualToString:@"HEAD"];
    BOOL https = [parts.scheme.lowercaseString isEqualToString:@"https"];
    NSString *host = parts.host;
    if ([host hasPrefix:@"["] && [host hasSuffix:@"]"]) host = [host substringWithRange:NSMakeRange(1, host.length - 2)];
    NSCharacterSet *invalidHost = [NSCharacterSet characterSetWithCharactersInString:
        @"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-_:"].invertedSet;
    NSInteger port = parts.port ? parts.port.integerValue : (https ? 443 : 80);
    if (!host.length || [host rangeOfCharacterFromSet:invalidHost].location != NSNotFound || parts.user || parts.password ||
        port < 1 || port > 65535 || !(https || [parts.scheme.lowercaseString isEqualToString:@"http"]) ||
        (!get && !head) || (needle && (!get || !needle.length || needle.length > 256))) {
        atomic_store(&netProbeActive, false);
        write_result(command, @{@"status": @"invalid"});
        return;
    }
    NSString *authority = [host containsString:@":"] ? [NSString stringWithFormat:@"[%@]", host] : host;
    if (parts.port) authority = [NSString stringWithFormat:@"%@:%ld", authority, (long)port];
    NSString *path = parts.percentEncodedPath.length ? parts.percentEncodedPath : @"/";
    if (parts.percentEncodedQuery) path = [path stringByAppendingFormat:@"?%@", parts.percentEncodedQuery];
    NSData *pathBytes = [path dataUsingEncoding:NSASCIIStringEncoding];
    const unsigned char *bytes = pathBytes.bytes;
    BOOL validPath = [path hasPrefix:@"/"] && pathBytes.length > 0;
    for (NSUInteger i = 0; validPath && i < pathBytes.length; i++)
        validPath = bytes[i] > 0x20 && bytes[i] < 0x7f;
    // The controller's list of this box's own addresses; a list that is not one is refused, never skipped.
    struct fl_probe_deny deny = {0};
    id denyList = fields[@"deny"];
    BOOL validDeny = !denyList || ([denyList isKindOfClass:NSArray.class] && [denyList count] <= FL_PROBE_MAX_DENY);
    for (NSUInteger i = 0; validDeny && denyList && i < [denyList count]; i++) {
        id entry = denyList[i];
        validDeny = [entry isKindOfClass:NSString.class] && fl_probe_deny_add(&deny, [entry UTF8String]);
    }
    if (!validPath || !validDeny) {
        atomic_store(&netProbeActive, false);
        write_result(command, @{@"status": @"invalid"});
        return;
    }
    NSString *request = [NSString stringWithFormat:@"%@ %@ HTTP/1.0\r\nHost: %@\r\nConnection: close\r\n\r\n",
        method, path, authority];
    FLNetProbe *probe = [FLNetProbe new];
    probe.command = command;
    probe.https = https;
    probe.head = head;
    probe.host = host;
    probe.request = [request dataUsingEncoding:NSASCIIStringEncoding];
    probe.needle = needle;
    probe.header = [NSMutableData data];
    probe.body = [NSMutableData data];
    probe.result = [@{@"dns": probe_phase(@"not-observed", 0), @"tcp": probe_phase(@"not-observed", 0),
        @"tls": probe_phase(https ? @"not-observed" : @"not-applicable", 0)} mutableCopy];
    probe.queue = dispatch_queue_create("frostline.net-probe", DISPATCH_QUEUE_SERIAL);
    id restricted = fields[@"allow_restricted"];
    dispatch_async(probe.queue, ^{
        [probe startWithPort:[NSString stringWithFormat:@"%ld", (long)port] allowRestricted:
            [restricted isKindOfClass:NSNumber.class] && [restricted boolValue] deny:deny];
    });
}
