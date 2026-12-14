/* SpringBoard's display identifiers for this device (com.apple.springboard.backgroundappservices), hosted by DisplayHost.
 * Included once, by notification_settings.m (DisplayHost's SpringBoard-side services share its build step).
 *
 * Settings > Apps (InstalledApps.settings) lists the apps SpringBoardServices' SBSCopyDisplayIdentifiers returns. That call
 * is a MIG request to SpringBoard's background server port; SpringBoard does not run under Frostline, the lookup answered
 * 124 and the list was empty, system apps and the app under test alike. Wire shape and refusals: springboard_services_wire.h.
 *
 * Answer: the bundle ids this device's lsd lists as installed applications that SpringBoard would show: user and system
 * applications, without the SBAppTags "hidden" tag and not launch-prohibited. Only this device's lsd is asked (the
 * LaunchServices client of this process); nothing from the host or another device. Built on the first request and after a
 * LaunchServices registration change, which also posts com.apple.springboard.display-identifiers.changed so a running
 * SpringBoardServices cache re-reads.
 *
 * Every other request id on the service is answered MIG_BAD_ID and logged once ("unserved id=").
 * stderr: "frostline-springboard-services ...". */
#ifndef FROSTLINE_SPRINGBOARD_SERVICES_SERVER_H
#define FROSTLINE_SPRINGBOARD_SERVICES_SERVER_H
#import <Foundation/Foundation.h>
#import <objc/message.h>
#include <mach/mach.h>
#include <notify.h>
#include <pthread.h>
#include <stdio.h>
#include <unistd.h>
#include "springboard_services_wire.h"

#define SBS_LOG(...) fprintf(stderr, "frostline-springboard-services " __VA_ARGS__)
/* Every repeating line is capped per kind: the first `cap` are written, then one "log-cap" line, then none. */
#define SBS_LOG_CAPPED(counter, cap, ...) do { unsigned sbs_n_ = __atomic_add_fetch(&(counter), 1u, __ATOMIC_RELAXED); \
    if (sbs_n_ <= (cap)) SBS_LOG(__VA_ARGS__); \
    if (sbs_n_ == (cap)) SBS_LOG("log-cap kind=%s cap=%u: later lines of this kind are not written\n", #counter, (unsigned)(cap)); } while (0)
static unsigned sbs_n_answered, sbs_n_large, sbs_n_failed, sbs_n_changed, sbs_n_list, sbs_n_user, sbs_n_timeout, sbs_n_full, sbs_n_rcv;

static mach_port_t sbs_port;
static pthread_mutex_t sbs_lock = PTHREAD_MUTEX_INITIALIZER;
static NSData *sbs_cached;          /* binary plist of the current list, or nil */
static NSUInteger sbs_cached_count;
static struct sbs_seen sbs_unserved, sbs_dropped;

static id sbs_send0(id o, const char *s) {
    SEL sel = sel_registerName(s);
    return o && [o respondsToSelector:sel] ? ((id (*)(id, SEL))objc_msgSend)(o, sel) : nil;
}
static BOOL sbs_bool0(id o, const char *s) {
    SEL sel = sel_registerName(s);
    return o && [o respondsToSelector:sel] ? ((BOOL (*)(id, SEL))objc_msgSend)(o, sel) : NO;
}

/* The ids SpringBoard shows for this device's installed applications, sorted; nil when lsd gives nothing. */
static NSArray<NSString *> *sbs_visible_ids(NSUInteger *total, NSUInteger *hidden) {
    id ws = sbs_send0((id)objc_getClass("LSApplicationWorkspace"), "defaultWorkspace");
    NSArray *apps = sbs_send0(ws, "allInstalledApplications");
    if (![apps isKindOfClass:NSArray.class]) return nil;
    NSMutableSet<NSString *> *ids = [NSMutableSet set];
    *total = apps.count; *hidden = 0;
    for (id app in apps) {
        NSString *type = sbs_send0(app, "applicationType");
        NSString *bid = sbs_send0(app, "bundleIdentifier");
        if (![bid isKindOfClass:NSString.class] || !bid.length) continue;
        if (![type isEqual:@"User"] && ![type isEqual:@"System"]) { (*hidden)++; continue; }
        NSArray *tags = sbs_send0(app, "appTags");
        /* SpringBoard's own visibility keys: SBAppTags "hidden", launch prohibited, SBIconVisibilityDefaultVisible false */
        SEL info = sel_registerName("objectForInfoDictionaryKey:ofClass:");
        id visible = [app respondsToSelector:info] ? ((id (*)(id, SEL, id, Class))objc_msgSend)(app, info, @"SBIconVisibilityDefaultVisible", NSNumber.class) : nil;
        if (([tags isKindOfClass:NSArray.class] && [tags containsObject:@"hidden"]) || sbs_bool0(app, "isLaunchProhibited") ||
            ([visible isKindOfClass:NSNumber.class] && ![visible boolValue])) {
            (*hidden)++; continue;
        }
        if ([type isEqual:@"User"]) SBS_LOG_CAPPED(sbs_n_user, 64u, "user-app %s\n", bid.UTF8String);
        [ids addObject:bid];
    }
    return [ids.allObjects sortedArrayUsingSelector:@selector(compare:)];
}

/* Builds the list when there is none. Returns the error code to answer, or 0 with *out the plist bytes. */
static int sbs_current(NSData **out) {
    pthread_mutex_lock(&sbs_lock);
    if (!sbs_cached) {
        NSUInteger total = 0, hidden = 0;
        NSArray *ids = sbs_visible_ids(&total, &hidden);
        NSData *d = ids ? [NSPropertyListSerialization dataWithPropertyList:ids format:NSPropertyListBinaryFormat_v1_0
                                                                    options:0 error:nil] : nil;
        int e = sbs_payload_error(ids.count, d.length);
        SBS_LOG_CAPPED(sbs_n_list, 16u, "list ids=%lu installed=%lu not-shown=%lu bytes=%lu error=%d ids=%s\n", (unsigned long)ids.count,
                (unsigned long)total, (unsigned long)hidden, (unsigned long)d.length, e, [[ids componentsJoinedByString:@","] UTF8String]);
        if (!e) { sbs_cached = d; sbs_cached_count = ids.count; }
        else { pthread_mutex_unlock(&sbs_lock); return e; }
    }
    *out = sbs_cached;
    pthread_mutex_unlock(&sbs_lock);
    return 0;
}

/* Sends a reply without waiting: a client that never reads its reply port (its queue at the kernel limit) must not stop
 * this thread. On MACH_SEND_TIMED_OUT the kernel hands the whole reply back (the client's send-once right and any OOL
 * region, re-mapped at the address now in the message): destroy it there. Returns 0 when the client's right has left the
 * request (sent, or destroyed with the returned reply), else the error, with the right still in the request. */
static kern_return_t sbs_send_reply(mach_msg_header_t *reply, mach_msg_size_t size, int32_t id) {
    kern_return_t kr = mach_msg(reply, MACH_SEND_MSG | MACH_SEND_TIMEOUT, size, 0, MACH_PORT_NULL, 0, MACH_PORT_NULL);
    if (kr == MACH_SEND_TIMED_OUT) {
        mach_msg_destroy(reply);
        SBS_LOG_CAPPED(sbs_n_timeout, 1u, "reply-timed-out id=%d: the client's reply queue is full; reply destroyed\n", id);
        return KERN_SUCCESS;
    }
    if (kr) SBS_LOG_CAPPED(sbs_n_failed, 8u, "reply-failed id=%d kr=%d\n", id, kr);
    return kr;
}

static kern_return_t sbs_send_error(const struct sbs_header *req, int32_t rc) {
    struct sbs_error_reply r;
    sbs_error_reply_build(&r, req, rc);
    return sbs_send_reply((mach_msg_header_t *)&r, sizeof r, req->id);
}

/* Returns the send result: 0 when the reply (and with it the client's send-once right) went out. */
static kern_return_t sbs_answer_ids(const struct sbs_header *req, pid_t pid) {
    NSData *d = nil;
    int e = sbs_current(&d);
    if (e) return sbs_send_error(req, e);
    vm_address_t a = 0;
    if (vm_allocate(mach_task_self(), &a, d.length, VM_FLAGS_ANYWHERE)) return sbs_send_error(req, SBS_KERN_RESOURCE_SHORTAGE);
    memcpy((void *)a, d.bytes, d.length);
    struct sbs_ids_reply r;
    sbs_ids_reply_build(&r, req, (uint64_t)a, (uint32_t)d.length);
    kern_return_t kr = sbs_send_reply((mach_msg_header_t *)&r, sizeof r, req->id);
    if (kr) { vm_deallocate(mach_task_self(), a, d.length); return kr; }   /* failed before copyin: the region is still ours */
    SBS_LOG_CAPPED(sbs_n_answered, 16u, "answered pid=%d ids=%lu bytes=%lu\n", pid, (unsigned long)sbs_cached_count, (unsigned long)d.length);
    return 0;
}

static void *sbs_loop(void *unused) {
    (void)unused;
    const mach_msg_size_t cap = 4096;   /* requests are header only; anything larger is refused by the kernel (too large) */
    mach_msg_header_t *h = malloc(cap + sizeof(mach_msg_audit_trailer_t));
    if (!h) return NULL;
    const uint32_t self_euid = (uint32_t)geteuid();
    for (;;) {
        @autoreleasepool {
            memset(h, 0, sizeof *h);
            kern_return_t kr = mach_msg(h, MACH_RCV_MSG | MACH_RCV_LARGE | MACH_RCV_TRAILER_TYPE(MACH_MSG_TRAILER_FORMAT_0) |
                                        MACH_RCV_TRAILER_ELEMENTS(MACH_RCV_TRAILER_AUDIT), 0,
                                        cap + (mach_msg_size_t)sizeof(mach_msg_audit_trailer_t), sbs_port,
                                        MACH_MSG_TIMEOUT_NONE, MACH_PORT_NULL);
            if (kr == MACH_RCV_TOO_LARGE) {   /* drop it: receive and destroy without reading */
                mach_msg(h, MACH_RCV_MSG, 0, 0, sbs_port, MACH_MSG_TIMEOUT_NONE, MACH_PORT_NULL);
                SBS_LOG_CAPPED(sbs_n_large, 8u, "dropped reason=too-large\n");
                continue;
            }
            if (kr) {   /* header/body errors still deliver the header (and any copied rights): release them */
                if (kr == MACH_RCV_HEADER_ERROR || kr == MACH_RCV_BODY_ERROR) mach_msg_destroy(h);
                SBS_LOG_CAPPED(sbs_n_rcv, 8u, "receive-failed kr=%d\n", kr); usleep(100000); continue;
            }
            const mach_msg_audit_trailer_t *tr = (const mach_msg_audit_trailer_t *)((const char *)h + round_msg(h->msgh_size));
            int caller = sbs_caller_ok(tr->msgh_audit.val, tr->msgh_trailer_size, sizeof *tr, self_euid);
            const struct sbs_header *req = (const struct sbs_header *)h;
            pid_t pid = caller ? (pid_t)tr->msgh_audit.val[5] : -1;
            kern_return_t sent = KERN_FAILURE;
            switch (sbs_classify(req, h->msgh_size, caller)) {
            case SBS_ANSWER_IDS: sent = sbs_answer_ids(req, pid); break;
            case SBS_ANSWER_BAD_ID: {
                pthread_mutex_lock(&sbs_lock);
                int first = sbs_first_seen(&sbs_unserved, req->id);
                pthread_mutex_unlock(&sbs_lock);
                if (first) SBS_LOG("unserved id=%d size=%u pid=%d\n", req->id, h->msgh_size, pid);
                else if (sbs_unserved.n >= SBS_SEEN_MAX) SBS_LOG_CAPPED(sbs_n_full, 1u, "unserved-table-full: later new ids are not logged\n");
                sent = sbs_send_error(req, SBS_MIG_BAD_ID);
                break;
            }
            default: {   /* includes one-way messages (no reply right): a MIG server sends nothing back for those either */
                pthread_mutex_lock(&sbs_lock);
                int first = sbs_first_seen(&sbs_dropped, h->msgh_id);
                pthread_mutex_unlock(&sbs_lock);
                if (first) SBS_LOG("dropped id=%d size=%u bits=0x%x caller=%d pid=%d\n", h->msgh_id, h->msgh_size, h->msgh_bits, caller, pid);
                else if (sbs_dropped.n >= SBS_SEEN_MAX) SBS_LOG_CAPPED(sbs_n_full, 1u, "dropped-table-full: later new ids are not logged\n");
                break;
            }
            }
            if (!sent) h->msgh_remote_port = MACH_PORT_NULL;   /* the reply moved the client's send-once right */
            mach_msg_destroy(h);   /* every right the request still holds: a dropped request's reply right fails the client */
        }
    }
    return NULL;
}

/* A LaunchServices registration changed: forget the list and tell SpringBoardServices clients. */
static void sbs_apps_changed(const char *why) {
    pthread_mutex_lock(&sbs_lock);
    BOOL had = sbs_cached != nil;
    sbs_cached = nil;
    pthread_mutex_unlock(&sbs_lock);
    notify_post(SBS_CHANGED_NOTIFICATION);
    SBS_LOG_CAPPED(sbs_n_changed, 16u, "changed reason=%s had-list=%d\n", why, had);
}

/* Allocates the service port, starts its receiver and returns a send right for the bootstrap registry. */
int cv_springboard_services_start(mach_port_t *send) {
    if (mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &sbs_port)) return EIO;
    if (mach_port_insert_right(mach_task_self(), sbs_port, sbs_port, MACH_MSG_TYPE_MAKE_SEND)) return EIO;
    dispatch_queue_t q = dispatch_queue_create("com.frostline.springboard-services.changes", DISPATCH_QUEUE_SERIAL);
    int token = 0;
    uint32_t reg = notify_register_dispatch("com.apple.LaunchServices.applicationRegistered", &token, q, ^(int t) { (void)t; sbs_apps_changed("registered"); });
    uint32_t unreg = notify_register_dispatch("com.apple.LaunchServices.applicationUnregistered", &token, q, ^(int t) { (void)t; sbs_apps_changed("unregistered"); });
    pthread_t th;
    if (pthread_create(&th, NULL, sbs_loop, NULL)) return EAGAIN;
    pthread_detach(th);
    *send = sbs_port;
    SBS_LOG("listening port=%u service=%s notify-registered=%u,%u\n", sbs_port, SBS_SERVICE, reg, unreg);
    return 0;
}
#endif
