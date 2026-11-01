#ifndef CV_HID_RULE_INSPECTOR_INC
#define CV_HID_RULE_INSPECTOR_INC
/* Source-only, inclusion in hid_delivery.m avoids any launcher/build change.
 * Call only after the owner's EXISTING full-audit + live-lease check succeeds.
 * No loading, setters, KVC, raw ivars, description, replies or rule application.
 * The caller owns serialization/recording and unconditional original refusal. */
#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#include <CommonCrypto/CommonDigest.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <math.h>

enum { CV_MAX_ITEMS=4, CV_MAX_NODES=96, CV_MAX_DEPTH=9,
       CV_MAX_UTF16=96, CV_MAX_BYTES=128, CV_MAX_JSON=6144 };
_Static_assert(sizeof(NSUInteger)==8 && sizeof(NSInteger)==8 && sizeof(BOOL)==1,"pinned arm64 getter ABI");
enum CVHIDKind {CV_object,CV_array,CV_set,CV_string,CV_bytes,CV_number,CV_boolean};
struct CVHIDGetter {
    const char *selector,*types; uintptr_t offset; unsigned char code[16];
    const char *expected,*item;
};
struct CVHIDClass {
    const char *name; unsigned image; uintptr_t offset; enum CVHIDKind kind;
    unsigned first,count; const char *unavailable;
};
#include "pinned-getters.inc"
struct CVHIDImage {void *base; int checked;};
struct CVHIDInspect {
    const char *backboardPath; struct CVHIDImage images[3];
    unsigned nodes; BOOL bounded;
};
static const char *const cvImageHashes[]={
    "3e8daebef2f1dc470543210f9c4f60d71849da81afc03bc89abf37a0a891b5ab",
    "efc653e51debbd3951ac9b15c7538aaaf9656e972f9cbb760eacaa1e39381be0",
    "35914bf7c3311ae3dea1924c45fbeb88e56e128c76796c55ed4b71798ee1b0ea"
};
static const size_t cvImageSizes[]={1660640,10494480,37300720};
static const char *const cvImageSuffixes[]={
    "/System/Library/PrivateFrameworks/BackBoardServices.framework/BackBoardServices",
    "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation",
    "/System/Library/Frameworks/Foundation.framework/Foundation"
};
static NSString *cvText(const char *p) {
    if(!p)return @"unavailable";
    size_t n=strnlen(p,129); if(n>128)return @"name-too-long";
    return [[NSString alloc] initWithBytes:p length:n encoding:NSASCIIStringEncoding]?:@"non-ascii-name";
}
static NSDictionary *cvUnavailable(const char *why) {
    return @{@"status":@"unavailable",@"reason":cvText(why)};
}
static NSString *cvUnsigned(uint64_t v) {
    char b[32];snprintf(b,sizeof(b),"%llu",(unsigned long long)v);return cvText(b);
}
static NSDictionary *cvInteger(uint64_t bits, const char *type) {
    char b[32];
    if(type[0]=='i')snprintf(b,sizeof(b),"%d",(int32_t)bits);
    else if(type[0]=='q')snprintf(b,sizeof(b),"%lld",(long long)(int64_t)bits);
    else snprintf(b,sizeof(b),"%llu",(unsigned long long)bits);
    return @{@"type":cvText(type),@"decimal":cvText(b)};
}
static NSString *cvHex(const unsigned char *p,size_t n) {
    char b[CV_MAX_BYTES*2+1]; if(n>CV_MAX_BYTES)return @"byte-cap";
    static const char h[]="0123456789abcdef";
    for(size_t i=0;i<n;i++){b[i*2]=h[p[i]>>4];b[i*2+1]=h[p[i]&15];}b[n*2]=0;
    /* cvText caps metadata names at128; payload has its own explicit256 cap. */
    return [[NSString alloc] initWithBytes:b length:n*2 encoding:NSASCIIStringEncoding];
}
static NSDictionary *cvDouble(double v) {
    uint64_t bits;memcpy(&bits,&v,sizeof(bits));char b[32],h[17];
    snprintf(h,sizeof(h),"%016llx",(unsigned long long)bits);
    const char *classification=isnan(v)?"nan":isinf(v)?(signbit(v)?"negative-infinity":"positive-infinity"):"finite";
    snprintf(b,sizeof(b),"%.17g",v);
    return @{@"type":@"d",@"classification":cvText(classification),@"ieee754_hex":cvText(h),
             @"text":cvText(b)}; /* nonfinite values NEVER become JSON numbers */
}
static BOOL cvHashFile(const char *path,unsigned image) {
    if(!path || strnlen(path,4097)>4096)return NO;
    int fd=open(path,O_RDONLY|O_CLOEXEC);if(fd<0)return NO;
    struct stat st;BOOL ok=fstat(fd,&st)==0 && S_ISREG(st.st_mode) && st.st_size==(off_t)cvImageSizes[image];
    CC_SHA256_CTX h;CC_SHA256_Init(&h);unsigned char b[65536],d[32];size_t remaining=ok?cvImageSizes[image]:0;
    while(remaining){size_t want=remaining<sizeof(b)?remaining:sizeof(b);ssize_t n=read(fd,b,want);
        if(n<=0){ok=NO;break;}CC_SHA256_Update(&h,b,(CC_LONG)n);remaining-=(size_t)n;}
    close(fd);if(!ok || remaining)return NO;CC_SHA256_Final(d,&h);char hex[65];
    for(unsigned i=0;i<32;i++)snprintf(hex+i*2,3,"%02x",d[i]);
    return strcmp(hex,cvImageHashes[image])==0;
}
static BOOL cvPinnedImage(struct CVHIDInspect *s,unsigned image,Dl_info *info) {
    struct CVHIDImage *p=&s->images[image];
    if(p->checked)return p->checked>0 && p->base==info->dli_fbase;
    p->checked=-1;const char *path=info->dli_fname,*suffix=cvImageSuffixes[image];
    if(!path)return NO;size_t n=strnlen(path,4097),m=strlen(suffix);
    if(n>4096 || n<m || strcmp(path+n-m,suffix))return NO;
    BOOL ok=cvHashFile(path,image);
    if(!ok && path[0]=='/' && strncmp(path,"/Volumes/SystemRoot/",20)){
        char mapped[4097];int len=snprintf(mapped,sizeof(mapped),"/Volumes/SystemRoot%s",path);
        if(len>0 && (size_t)len<sizeof(mapped))ok=cvHashFile(mapped,image);
    }
    if(image==0)ok=ok && cvHashFile(s->backboardPath,0);
    if(!ok)return NO;p->base=info->dli_fbase;p->checked=1;return YES;
}
static const struct CVHIDClass *cvClass(id obj,struct CVHIDInspect *s) {
    if(!obj)return NULL;Class actual=object_getClass(obj);
    for(unsigned i=0;i<sizeof(cvClasses)/sizeof(cvClasses[0]);i++){
        const struct CVHIDClass *c=&cvClasses[i];
        if(actual!=objc_lookUpClass(c->name))continue;
        Dl_info d={0};
        if(!dladdr((__bridge const void *)actual,&d) || !cvPinnedImage(s,c->image,&d) ||
           (uintptr_t)(__bridge void *)actual-(uintptr_t)d.dli_fbase!=c->offset)return NULL;
        return c;
    }return NULL;
}
static IMP cvGetter(id obj,const struct CVHIDClass *c,const char *name,struct CVHIDInspect *s) {
    for(unsigned i=0;i<c->count;i++){
        const struct CVHIDGetter *g=&cvGetters[c->first+i];if(strcmp(g->selector,name))continue;
        SEL sel=sel_registerName(g->selector);Method method=class_getInstanceMethod(object_getClass(obj),sel);
        const char *types=method?method_getTypeEncoding(method):NULL;IMP imp=method?method_getImplementation(method):NULL;
        if(!types || strcmp(types,g->types) || !imp)return NULL;
        Dl_info d={0};if(!dladdr((const void *)imp,&d) || !cvPinnedImage(s,c->image,&d) ||
            (uintptr_t)imp-(uintptr_t)d.dli_fbase!=g->offset || memcmp((const void *)imp,g->code,16))return NULL;
        return imp;
    }return NULL;
}
static BOOL cvFits(id obj,const struct CVHIDClass *c,const char *expected) {
    if(!strcmp(expected,"NSString"))return c->kind==CV_string;
    if(!strcmp(expected,"NSArray"))return c->kind==CV_array;
    if(!strcmp(expected,"NSSet"))return c->kind==CV_set;
    if(!strcmp(expected,"NSData"))return c->kind==CV_bytes;
    if(!strcmp(expected,"NSNumber"))return c->kind==CV_number || c->kind==CV_boolean;
    if(!strcmp(expected,"path-symbol"))return !strcmp(c->name,"BKSHIDEventDeferringSelectionPathIdentifier") ||
        !strcmp(c->name,"BKSHIDEventDeferringSelectionPathSymbol");
    Class wanted=objc_lookUpClass(expected);if(!wanted)return NO;
    /* Concrete class has already passed the exact finite table and origin gate. */
    Class cls=object_getClass(obj);
    for(unsigned n=0;cls && n<16;n++,cls=class_getSuperclass(cls))if(cls==wanted)return YES;
    return NO;
}
static NSDictionary *cvValue(id,const char *,const char *,struct CVHIDInspect *,unsigned);
static NSDictionary *cvObject(id obj,const struct CVHIDClass *c,struct CVHIDInspect *s,unsigned depth) {
    NSMutableDictionary *fields=[NSMutableDictionary dictionary];
    for(unsigned i=0;i<c->count;i++){
        const struct CVHIDGetter *g=&cvGetters[c->first+i];NSString *key=cvText(g->selector);
        if(s->nodes>=CV_MAX_NODES){s->bounded=YES;fields[key]=cvUnavailable("node-cap");continue;}
        if(g->types[0]=='@' && !strcmp(g->expected,"?")){fields[key]=cvUnavailable("unproven-value-class");continue;}
        IMP imp=cvGetter(obj,c,g->selector,s);SEL sel=sel_registerName(g->selector);
        if(!imp){fields[key]=cvUnavailable("getter-signature-or-origin");continue;}
        @try {
            switch(g->types[0]){
                case '@':{id v=((id(*)(id,SEL))imp)(obj,sel);fields[key]=cvValue(v,g->expected,g->item,s,depth+1);break;}
                case 'Q':{
                    uint64_t value=((uint64_t(*)(id,SEL))imp)(obj,sel);fields[key]=cvInteger(value,"Q");
                    if(!strcmp(c->name,"BKSHIDEventDeliveryRuleChangeTransaction") && !strcmp(g->selector,"contentsMask"))
                        fields[@"unsupported_mask_bits"]=cvInteger(value & ~UINT64_C(255),"Q");
                    break;}

                case 'I':fields[key]=cvInteger(((uint32_t(*)(id,SEL))imp)(obj,sel),"I");break;
                case 'i':fields[key]=cvInteger((uint64_t)((int32_t(*)(id,SEL))imp)(obj,sel),"i");break;
                case 'q':fields[key]=cvInteger((uint64_t)((int64_t(*)(id,SEL))imp)(obj,sel),"q");break;
                case 'B':fields[key]=@{@"type":@"B",@"value":@(((BOOL(*)(id,SEL))imp)(obj,sel))};break;
                case 'd':fields[key]=cvDouble(((double(*)(id,SEL))imp)(obj,sel));break;
                default:fields[key]=cvUnavailable("unsupported-ABI");break;
            }
        }@catch(id ignored){(void)ignored;fields[key]=cvUnavailable("getter-exception");}
    }
    return @{@"status":@"observed",@"class":cvText(c->name),@"fields":fields,
             @"unavailable_getters":c->unavailable[0]?@{@"status":@"unavailable",@"fields":cvText(c->unavailable),@"reason":@"no-exact-pinned-getter"}:@[],
             @"other_fields":cvUnavailable("outside-finite-getter-allowlist")};
}
static NSDictionary *cvLeaf(id obj,const struct CVHIDClass *c,const char *item,struct CVHIDInspect *s,unsigned depth) {
    SEL length=sel_registerName("length"),count=sel_registerName("count");
    if(c->kind==CV_array || c->kind==CV_set){
        IMP cp=cvGetter(obj,c,"count",s);if(!cp)return cvUnavailable("collection-count-ABI-or-origin");
        NSUInteger total=((NSUInteger(*)(id,SEL))cp)(obj,count);
        NSUInteger take=MIN(total,(NSUInteger)CV_MAX_ITEMS);NSMutableArray *out=[NSMutableArray array];
        if(take && !strcmp(item,"?"))return cvUnavailable("unproven-item-class");
        if(c->kind==CV_array){
            IMP at=cvGetter(obj,c,"objectAtIndex:",s);if(!at)return cvUnavailable("array-getter-ABI-or-origin");
            for(NSUInteger i=0;i<take;i++){
                id v=((id(*)(id,SEL,NSUInteger))at)(obj,sel_registerName("objectAtIndex:"),i);
                [out addObject:cvValue(v,item,"?",s,depth+1)];
            }
        }else if(take){
            const char *name="countByEnumeratingWithState:objects:count:";IMP it=cvGetter(obj,c,name,s);
            if(!it)return cvUnavailable("set-getter-ABI-or-origin");
            NSFastEnumerationState state={0};id __unsafe_unretained objects[CV_MAX_ITEMS]={nil};
            NSUInteger n=((NSUInteger(*)(id,SEL,NSFastEnumerationState *,id __unsafe_unretained *,NSUInteger))it)
                (obj,sel_registerName(name),&state,objects,take);
            if(n>take || !n || !state.itemsPtr)return cvUnavailable("set-enumeration-shape");
            for(NSUInteger i=0;i<n;i++)[out addObject:cvValue(state.itemsPtr[i],item,"?",s,depth+1)];
        }
        BOOL truncated=out.count<total;if(truncated)s->bounded=YES;
        return @{@"status":@"observed",@"class":cvText(c->name),@"count_decimal":cvUnsigned(total),
                 @"items":out,@"truncated":@(truncated),@"order":c->kind==CV_set?@"unspecified":@"index"};
    }
    if(c->kind==CV_string || c->kind==CV_bytes){
        IMP lp=cvGetter(obj,c,"length",s);if(!lp)return cvUnavailable("length-ABI-or-origin");
        NSUInteger total=((NSUInteger(*)(id,SEL))lp)(obj,length);
        NSUInteger cap=c->kind==CV_string?CV_MAX_UTF16:CV_MAX_BYTES,take=MIN(total,cap);
        if(c->kind==CV_string){
            IMP gp=cvGetter(obj,c,"getCharacters:range:",s);if(!gp)return cvUnavailable("string-getter-ABI-or-origin");
            unichar units[CV_MAX_UTF16];unsigned char bytes[CV_MAX_UTF16];
            ((void(*)(id,SEL,unichar *,NSRange))gp)(obj,sel_registerName("getCharacters:range:"),units,NSMakeRange(0,take));
            /* Split into two bounded hex strings; no surrogate repair/loss. */
            NSMutableArray *chunks=[NSMutableArray array];
            for(NSUInteger at=0;at<take;){NSUInteger n=MIN(take-at,(NSUInteger)CV_MAX_UTF16/2);
                for(NSUInteger j=0;j<n;j++){bytes[j*2]=(unsigned char)(units[at+j]>>8);bytes[j*2+1]=(unsigned char)units[at+j];}
                [chunks addObject:cvHex(bytes,n*2)];at+=n;}
            if(total>take)s->bounded=YES;
            return @{@"status":@"observed",@"type":@"utf16be-hex",@"units_decimal":cvUnsigned(total),@"chunks":chunks,@"truncated":@(total>take)};
        }
        IMP bp=cvGetter(obj,c,"bytes",s);if(!bp)return cvUnavailable("bytes-getter-ABI-or-origin");
        const void *bytes=((const void *(*)(id,SEL))bp)(obj,sel_registerName("bytes"));
        if(take && !bytes)return cvUnavailable("nil-bytes");if(total>take)s->bounded=YES;
        return @{@"status":@"observed",@"type":@"bytes-hex",@"bytes_decimal":cvUnsigned(total),@"hex":cvHex(bytes,take),@"truncated":@(total>take)};
    }
    if(c->kind==CV_boolean){
        IMP p=cvGetter(obj,c,"boolValue",s);if(!p)return cvUnavailable("boolean-ABI-or-origin");
        return @{@"type":@"B",@"value":@(((BOOL(*)(id,SEL))p)(obj,sel_registerName("boolValue")))};
    }
    if(c->kind==CV_number){
        IMP p=cvGetter(obj,c,"objCType",s);if(!p)return cvUnavailable("number-type-ABI-or-origin");
        const char *t=((const char *(*)(id,SEL))p)(obj,sel_registerName("objCType"));
        if(!t || !t[0] || t[1])return cvUnavailable("unsupported-number-type");
        char type[2]={t[0],0};const char *sel=NULL;
        if(strchr("csilq",type[0]))sel="longLongValue";
        else if(strchr("CSILQ",type[0]))sel="unsignedLongLongValue";
        else if(strchr("fd",type[0]))sel="doubleValue";
        if(!sel)return cvUnavailable("unsupported-number-type");
        p=cvGetter(obj,c,sel,s);if(!p)return cvUnavailable("number-value-ABI-or-origin");
        if(!strcmp(sel,"doubleValue"))return @{@"source_objc_type":cvText(type),@"getter":@"doubleValue",
            @"value":cvDouble(((double(*)(id,SEL))p)(obj,sel_registerName(sel)))};
        uint64_t value;NSDictionary *v;
        if(!strcmp(sel,"longLongValue")){value=(uint64_t)((int64_t(*)(id,SEL))p)(obj,sel_registerName(sel));v=cvInteger(value,"q");}
        else {value=((uint64_t(*)(id,SEL))p)(obj,sel_registerName(sel));v=cvInteger(value,"Q");}
        return @{@"type":cvText(type),@"value":v};
    }
    return cvUnavailable("unsupported-leaf-type");
}
static NSDictionary *cvValue(id obj,const char *expected,const char *item,struct CVHIDInspect *s,unsigned depth) {
    if(!obj)return @{@"status":@"nil"};
    if(depth>CV_MAX_DEPTH || s->nodes++>=CV_MAX_NODES){s->bounded=YES;return cvUnavailable("depth-or-node-cap");}
    const struct CVHIDClass *c=cvClass(obj,s);
    if(!c)return @{@"status":@"unsupported",@"reason":@"exact-class-or-origin",
                   @"class":cvText(class_getName(object_getClass(obj)))};
    if(!cvFits(obj,c,expected))return @{@"status":@"unsupported",@"reason":@"unexpected-value-class",@"class":cvText(c->name),@"expected":cvText(expected)};
    @try{return c->kind==CV_object?cvObject(obj,c,s,depth):cvLeaf(obj,c,item,s,depth);}
    @catch(id ignored){(void)ignored;return cvUnavailable("read-exception");}
}
static NSDictionary *CVHIDRuleTransactionSnapshot(id transaction,const char *pinnedBackBoardPath) {
    struct CVHIDInspect s={.backboardPath=pinnedBackBoardPath};
    @try {
        NSMutableDictionary *out=[cvValue(transaction,"BKSHIDEventDeliveryRuleChangeTransaction","?",&s,0) mutableCopy];
        out[@"schema"]=@"cv.hid-rule-snapshot.v1";out[@"read_only"]=@YES;
        out[@"scene_ownership"]=cvUnavailable("not-established-by-rule-objects");
        /* Only generated dictionaries are serialized. Prune whole categories,
         * with explicit records, until the existing8192-byte logger can hold it. */
        NSMutableDictionary *fields=[out[@"fields"] mutableCopy];if(fields)out[@"fields"]=fields;
        NSArray *prune=@[@"selectionRequests",@"modalityAssertions",@"constraintAssertions",@"bufferingPredicates",
                         @"keyCommandsRegistrations",@"keyCommandDispatchingRules",@"discreteDispatchingRules",@"deferringRules"];
        for(NSString *key in prune){
            NSData *json=[NSJSONSerialization dataWithJSONObject:out options:0 error:NULL];
            if(json && json.length<=CV_MAX_JSON-128)break;
            if(fields[key]){
                /* Retain the first observed item where possible rather than
                 * discarding an entire large category at the byte boundary. */
                NSMutableDictionary *category=[fields[key] mutableCopy];
                NSMutableArray *items=[category[@"items"] mutableCopy];
                while(items.count>1){
                    [items removeLastObject];category[@"items"]=items;category[@"truncated"]=@YES;
                    fields[key]=category;s.bounded=YES;
                    json=[NSJSONSerialization dataWithJSONObject:out options:0 error:NULL];
                    if(json && json.length<=CV_MAX_JSON-128)break;
                }
                json=[NSJSONSerialization dataWithJSONObject:out options:0 error:NULL];
                if(!json || json.length>CV_MAX_JSON-128){fields[key]=cvUnavailable("json-byte-cap");s.bounded=YES;}
            }
        }
        out[@"bounded"]=@(s.bounded);out[@"nodes_visited"]=@(MIN(s.nodes,(unsigned)CV_MAX_NODES));
        NSData *json=[NSJSONSerialization dataWithJSONObject:out options:0 error:NULL];
        if(!json || json.length>CV_MAX_JSON)return cvUnavailable("json-serialization-or-byte-cap");
        return out;
    }@catch(id ignored){(void)ignored;return cvUnavailable("snapshot-exception");}
}
#endif
