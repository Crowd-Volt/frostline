#ifndef CV_HID_RULE_REGISTRATION_INC
#define CV_HID_RULE_REGISTRATION_INC
/* Typed, complete extraction of the ONE grounded rule-change shape: a
 * contentsMask==2 (deferringRules) category snapshot. Requires
 * hid_rule_inspector.inc: every object passes its exact class/image/offset gate
 * and every value comes from an exact pinned getter (signature, IMP offset and
 * 16 code bytes). No KVC, ivars, description, coders, setters or replies.
 * Payload values are claims; the caller supplies the kernel-audited PID and
 * compares against the provider's actual owned binding. Anything outside the
 * supported shape fails with a named stage; nothing is defaulted or truncated. */

enum { CV_REG_MAX_RULES=4, CV_REG_MAX_TOKEN_UTF16=512, CV_REG_MAX_HARDWARE_UTF16=96,
       CV_REG_MAX_REASON_UTF16=512 };
enum { CV_REG_DEFERRING_RULES_BIT=2 };

/* BKSHIDEventDeferringEnvironment classifiers (BackBoardServices 3e8daebe,
 * metadata entries 0x80b04/0x80b10). Each compares the environment's single
 * identifier ivar with @"system" / @"keyboardFocus" via isEqualToString:. */
static const struct CVHIDGetter cvEnvironmentClassifiers[] = {
    {"_isSystemEnvironment","B16@0:8",0x4ed4,{0x00,0x04,0x40,0xf9,0x82,0x05,0x00,0x90,0x42,0xc0,0x10,0x91,0xf0,0x94,0x02,0x14},"",""},
    {"_isKeyboardFocusEnvironment","B16@0:8",0x4ee4,{0x00,0x04,0x40,0xf9,0x82,0x05,0x00,0x90,0x42,0x40,0x11,0x91,0xec,0x94,0x02,0x14},"",""},
};

static const struct CVHIDClass *cvRegExact(id obj,const char *name,struct CVHIDInspect *s) {
    const struct CVHIDClass *c=cvClass(obj,s);
    return c && !strcmp(c->name,name)?c:NULL;
}
static IMP cvRegClassifier(id obj,const struct CVHIDClass *c,const struct CVHIDGetter *g,struct CVHIDInspect *s) {
    SEL sel=sel_registerName(g->selector);Method method=class_getInstanceMethod(object_getClass(obj),sel);
    const char *types=method?method_getTypeEncoding(method):NULL;IMP imp=method?method_getImplementation(method):NULL;
    if(!types || strcmp(types,g->types) || !imp)return NULL;
    Dl_info d={0};
    if(!dladdr((const void *)imp,&d) || !cvPinnedImage(s,c->image,&d) ||
       (uintptr_t)imp-(uintptr_t)d.dli_fbase!=g->offset || memcmp((const void *)imp,g->code,16))return NULL;
    return imp;
}
static int cvRegObjectField(id obj,const struct CVHIDClass *c,const char *name,struct CVHIDInspect *s,id *out) {
    IMP imp=cvGetter(obj,c,name,s);if(!imp)return EPROTO;
    *out=((id(*)(id,SEL))imp)(obj,sel_registerName(name));return 0;
}
static int cvRegBool(id obj,const struct CVHIDClass *c,const char *name,struct CVHIDInspect *s,BOOL *out) {
    IMP imp=cvGetter(obj,c,name,s);if(!imp)return EPROTO;
    *out=((BOOL(*)(id,SEL))imp)(obj,sel_registerName(name));return 0;
}
static int cvRegU32(id obj,const struct CVHIDClass *c,const char *name,struct CVHIDInspect *s,uint32_t *out) {
    IMP imp=cvGetter(obj,c,name,s);if(!imp)return EPROTO;
    *out=((uint32_t(*)(id,SEL))imp)(obj,sel_registerName(name));return 0;
}
static int cvRegI32(id obj,const struct CVHIDClass *c,const char *name,struct CVHIDInspect *s,int32_t *out) {
    IMP imp=cvGetter(obj,c,name,s);if(!imp)return EPROTO;
    *out=((int32_t(*)(id,SEL))imp)(obj,sel_registerName(name));return 0;
}
/* Complete owned copy of an exact pinned string class, or a named refusal. */
static int cvRegString(id obj,NSUInteger cap,BOOL allowEmpty,struct CVHIDInspect *s,NSString **out) {
    *out=nil;const struct CVHIDClass *c=cvClass(obj,s);if(!c || c->kind!=CV_string)return EPROTO;
    IMP lp=cvGetter(obj,c,"length",s),gp=cvGetter(obj,c,"getCharacters:range:",s);if(!lp || !gp)return EPROTO;
    NSUInteger n=((NSUInteger(*)(id,SEL))lp)(obj,sel_registerName("length"));
    if(!n){if(!allowEmpty)return ENOTSUP;*out=@"";return 0;}if(n>cap)return E2BIG;
    unichar *units=calloc(n,sizeof(unichar));if(!units)return ENOMEM;
    ((void(*)(id,SEL,unichar *,NSRange))gp)(obj,sel_registerName("getCharacters:range:"),units,NSMakeRange(0,n));
    *out=[[NSString alloc] initWithCharacters:units length:n];free(units);return *out?0:ENOMEM;
}
static int cvRegCount(id obj,enum CVHIDKind kind,struct CVHIDInspect *s,NSUInteger *count) {
    const struct CVHIDClass *c=cvClass(obj,s);if(!c || c->kind!=kind)return EPROTO;
    IMP cp=cvGetter(obj,c,"count",s);if(!cp)return EPROTO;
    *count=((NSUInteger(*)(id,SEL))cp)(obj,sel_registerName("count"));return 0;
}

#define CV_REG_FAIL(code,name) do{*stage=@name;return (code);}while(0)
static int cvRegRule(id rule,pid_t auditedPID,struct CVHIDInspect *s,NSDictionary **out,NSString **stage) {
    const struct CVHIDClass *rc=cvRegExact(rule,"BKSHIDEventDeferringRule",s);
    if(!rc)CV_REG_FAIL(EPROTO,"rule-class");
    id identity=nil,target=nil,predicate=nil,restricted=nil,reasonObject=nil;
    if(cvRegObjectField(rule,rc,"identity",s,&identity) || cvRegObjectField(rule,rc,"target",s,&target) ||
       cvRegObjectField(rule,rc,"predicate",s,&predicate) ||
       cvRegObjectField(rule,rc,"restrictedToEventDescriptors",s,&restricted) ||
       cvRegObjectField(rule,rc,"reason",s,&reasonObject))CV_REG_FAIL(EPROTO,"rule-getter");
    /* Identity: producer PID + manager-local seed (pid XOR seed hash is not a key). */
    const struct CVHIDClass *ic=cvRegExact(identity,"_BKSHIDEventDeferringRuleIdentity",s);
    uint32_t seed=0;int32_t identityPID=0;
    if(!ic || cvRegU32(identity,ic,"seed",s,&seed) || cvRegI32(identity,ic,"pid",s,&identityPID))
        CV_REG_FAIL(EPROTO,"identity-shape");
    if(!seed)CV_REG_FAIL(ENOTSUP,"identity-seed-zero");
    if(identityPID!=(int32_t)auditedPID)CV_REG_FAIL(EACCES,"identity-pid-not-audited-client");
    /* Target: destination PID + CAContext deferring token (only grounded token). */
    const struct CVHIDClass *tc=cvRegExact(target,"BKSHIDEventDeferringTarget",s);
    int32_t targetPID=0;id targetToken=nil;
    if(!tc || cvRegI32(target,tc,"pid",s,&targetPID) || cvRegObjectField(target,tc,"token",s,&targetToken))
        CV_REG_FAIL(EPROTO,"target-shape");
    if(targetPID!=(int32_t)auditedPID)CV_REG_FAIL(EACCES,"target-pid-not-audited-client");
    const struct CVHIDClass *cc=cvRegExact(targetToken,"_BKSHIDCAContextEventDeferringToken",s);
    if(!cc)CV_REG_FAIL(ENOTSUP,"target-token-class-unsupported");
    BOOL isContext=NO;uint32_t contextID=0;
    if(cvRegBool(targetToken,cc,"_isIdentifierOfCAContext",s,&isContext) ||
       cvRegU32(targetToken,cc,"_identifierOfCAContext",s,&contextID))CV_REG_FAIL(EPROTO,"target-token-getter");
    if(!isContext || !contextID)CV_REG_FAIL(ENOTSUP,"target-token-not-context");
    /* Predicate: environment (classified, never ignored), display, scene token. */
    const struct CVHIDClass *pc=cvRegExact(predicate,"BKSHIDEventDeferringPredicate",s);
    id environment=nil,display=nil,predicateToken=nil;
    if(!pc || cvRegObjectField(predicate,pc,"environment",s,&environment) ||
       cvRegObjectField(predicate,pc,"display",s,&display) || cvRegObjectField(predicate,pc,"token",s,&predicateToken))
        CV_REG_FAIL(EPROTO,"predicate-shape");
    const struct CVHIDClass *ec=cvRegExact(environment,"BKSHIDEventDeferringEnvironment",s);
    if(!ec)CV_REG_FAIL(ENOTSUP,"environment-absent-or-class");
    IMP systemIMP=cvRegClassifier(environment,ec,&cvEnvironmentClassifiers[0],s);
    IMP focusIMP=cvRegClassifier(environment,ec,&cvEnvironmentClassifiers[1],s);
    if(!systemIMP || !focusIMP)CV_REG_FAIL(EPROTO,"environment-classifier-origin");
    BOOL isSystem=((BOOL(*)(id,SEL))systemIMP)(environment,sel_registerName("_isSystemEnvironment"));
    BOOL isFocus=((BOOL(*)(id,SEL))focusIMP)(environment,sel_registerName("_isKeyboardFocusEnvironment"));
    if(isSystem && isFocus)CV_REG_FAIL(EPROTO,"environment-classifiers-both-true");
    if(!isSystem && !isFocus)CV_REG_FAIL(ENOTSUP,"environment-custom-or-unknown");
    const struct CVHIDClass *dc=cvRegExact(display,"BKSHIDEventDisplay",s);
    BOOL nullDisplay=YES,builtinDisplay=YES;id hardwareObject=nil;NSString *hardware=nil;
    if(!dc || cvRegBool(display,dc,"_isNullDisplay",s,&nullDisplay) ||
       cvRegBool(display,dc,"_isBuiltinDisplay",s,&builtinDisplay) ||
       cvRegObjectField(display,dc,"_hardwareIdentifier",s,&hardwareObject))CV_REG_FAIL(EPROTO,"display-shape");
    if(nullDisplay || builtinDisplay)CV_REG_FAIL(ENOTSUP,"display-null-or-builtin");
    int e=cvRegString(hardwareObject,CV_REG_MAX_HARDWARE_UTF16,NO,s,&hardware);if(e)CV_REG_FAIL(e,"display-hardware-identifier");
    const struct CVHIDClass *sc=cvRegExact(predicateToken,"_BKSHIDStringIdentifierEventDeferringToken",s);
    if(!sc)CV_REG_FAIL(ENOTSUP,"predicate-token-class-unsupported");
    BOOL isString=NO;id stringObject=nil;NSString *sceneToken=nil;
    if(cvRegBool(predicateToken,sc,"_isString",s,&isString) || cvRegObjectField(predicateToken,sc,"_string",s,&stringObject))
        CV_REG_FAIL(EPROTO,"predicate-token-getter");
    if(!isString)CV_REG_FAIL(ENOTSUP,"predicate-token-not-string");
    e=cvRegString(stringObject,CV_REG_MAX_TOKEN_UTF16,NO,s,&sceneToken);if(e)CV_REG_FAIL(e,"predicate-token-string");
    /* Empty restriction set means eventDescriptorIsRestricted: NO for all
     * descriptors; non-empty restriction semantics are not implemented. */
    NSUInteger restrictedCount=0;
    if(!restricted || cvRegCount(restricted,CV_set,s,&restrictedCount))CV_REG_FAIL(EPROTO,"restricted-descriptors-shape");
    if(restrictedCount)CV_REG_FAIL(ENOTSUP,"restricted-descriptors-nonempty");
    NSString *reason=nil;
    if(reasonObject){e=cvRegString(reasonObject,CV_REG_MAX_REASON_UTF16,YES,s,&reason);if(e)CV_REG_FAIL(e,"reason-string");}
    *out=@{@"identity_pid":@(identityPID),@"identity_seed":@(seed),
        @"target_pid":@(targetPID),@"target_token":@"CAContext",@"claimed_context_id":@(contextID),
        @"environment":isFocus?@"keyboardFocus":@"system",
        @"display_hardware_identifier":hardware,@"display_null":@NO,@"display_builtin":@NO,
        @"predicate_scene_token":sceneToken,
        @"restricted_event_descriptors":@0,@"event_descriptor_restricted":@NO,
        @"reason":reason?:(id)[NSNull null]};
    return 0;
}

/* On success, outRules holds the ACTUAL immutable rule objects in received
 * order and outRecords their complete validated typed records. The whole
 * category is validated before the caller may replace anything. */
static int CVHIDDeferringCategoryExtract(id transaction,const char *pinnedBackBoardPath,pid_t auditedPID,
                                         NSArray **outRules,NSArray<NSDictionary *> **outRecords,NSString **stage) {
    *outRules=nil;*outRecords=nil;*stage=nil;
    struct CVHIDInspect s={.backboardPath=pinnedBackBoardPath};
    @try {
        const struct CVHIDClass *tc=cvRegExact(transaction,"BKSHIDEventDeliveryRuleChangeTransaction",&s);
        if(!tc)CV_REG_FAIL(EPROTO,"transaction-class");
        IMP mp=cvGetter(transaction,tc,"contentsMask",&s);if(!mp)CV_REG_FAIL(EPROTO,"contents-mask-getter");
        uint64_t mask=((uint64_t(*)(id,SEL))mp)(transaction,sel_registerName("contentsMask"));
        /* Only the deferring category is supported; any other changed category
         * (or unknown bit) refuses rather than being dropped or cleared. */
        if(mask!=CV_REG_DEFERRING_RULES_BIT)CV_REG_FAIL(ENOTSUP,"contents-mask-not-deferring-only");
        id rules=nil;
        if(cvRegObjectField(transaction,tc,"deferringRules",&s,&rules))CV_REG_FAIL(EPROTO,"deferring-rules-getter");
        const struct CVHIDClass *ac=cvClass(rules,&s);
        if(!ac || ac->kind!=CV_array)CV_REG_FAIL(EPROTO,"deferring-rules-class");
        NSUInteger count=0;if(cvRegCount(rules,CV_array,&s,&count))CV_REG_FAIL(EPROTO,"deferring-rules-count");
        if(count>CV_REG_MAX_RULES)CV_REG_FAIL(E2BIG,"deferring-rules-capacity");
        IMP at=count?cvGetter(rules,ac,"objectAtIndex:",&s):NULL;
        if(count && !at)CV_REG_FAIL(EPROTO,"deferring-rules-element-getter");
        NSMutableArray *actual=[NSMutableArray array];NSMutableArray *records=[NSMutableArray array];
        NSMutableSet *identities=[NSMutableSet set];
        for(NSUInteger i=0;i<count;i++){
            id rule=((id(*)(id,SEL,NSUInteger))at)(rules,sel_registerName("objectAtIndex:"),i);
            NSDictionary *record=nil;int e=cvRegRule(rule,auditedPID,&s,&record,stage);if(e)return e;
            NSArray *key=@[record[@"identity_pid"],record[@"identity_seed"]];
            if([identities containsObject:key])CV_REG_FAIL(EEXIST,"duplicate-rule-identity");
            [identities addObject:key];[actual addObject:rule];[records addObject:record];
        }
        *outRules=[actual copy];*outRecords=[records copy];return 0;
    } @catch(id ignored) {(void)ignored;*outRules=nil;*outRecords=nil;CV_REG_FAIL(EPROTO,"getter-exception");}
}
#undef CV_REG_FAIL
#endif
