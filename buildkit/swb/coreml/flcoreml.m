// flcoreml: Core ML's own model compiler, on one of Frostline's phones. Xcode's coremlc links the same compiler that iOS has in CoreML.framework; its entry point there,
// +[MLCompiler compileModelAtURL:toURL:options:error:], writes OUTPUT-DIR/<model name>.mlmodelc for a .mlmodel file or an .mlpackage folder. The classes are private, so they are looked
// up by name and each selector is asked for first: an iOS without them says so. Entry point and options after x86sim, host/coremlc/coremlc.m (NOTICE).
// One line for each item on standard output:
//   file PATH       a file that the compiler wrote, from OUTPUT-DIR on
//   warning TEXT    what the compiler warns of
//   error TEXT      why it failed (exit status 1)
// Usage: flcoreml MODEL OUTPUT-DIR PLATFORM|- DEPLOYMENT-TARGET|-
@import Foundation;
@import CoreML;
@import ObjectiveC.message;

static void line(const char *kind, NSString *text) {
    text = [[text componentsSeparatedByCharactersInSet:NSCharacterSet.newlineCharacterSet] componentsJoinedByString:@" "];
    printf("%s %s\n", kind, text.UTF8String);
}

static BOOL responds(id target, SEL selector, NSString *what) {
    if ([target respondsToSelector:selector]) return YES;
    line("error", [NSString stringWithFormat:@"this runtime's CoreML has no %@", what]);
    return NO;
}

static id message(id target, SEL selector) { return ((id (*)(id, SEL))objc_msgSend)(target, selector); }
static void assign(id target, SEL selector, id value) { ((void (*)(id, SEL, id))objc_msgSend)(target, selector, value); }

int main(int argc, char **argv) { @autoreleasepool {
    if (argc != 5) {
        fprintf(stderr, "usage: flcoreml MODEL OUTPUT-DIR PLATFORM|- DEPLOYMENT-TARGET|-\n");
        return 64;
    }
    (void)[MLModel class];  // now CoreML is loaded, and with it its private classes
    Class compiler = NSClassFromString(@"MLCompiler"), optionsClass = NSClassFromString(@"MLCompilerOptions");
    if (!compiler || !optionsClass) {
        line("error", @"this runtime's CoreML has no MLCompiler/MLCompilerOptions class");
        return 1;
    }
    SEL compile = @selector(compileModelAtURL:toURL:options:error:);
    if (!responds(compiler, compile, @"+[MLCompiler compileModelAtURL:toURL:options:error:]")) return 1;
    if (!responds(optionsClass, @selector(defaultOptions), @"+[MLCompilerOptions defaultOptions]")) return 1;
    id options = message(optionsClass, @selector(defaultOptions));
    if (!options) { line("error", @"+[MLCompilerOptions defaultOptions] returned nil"); return 1; }
    if (!responds(options, @selector(setWarnings:), @"-[MLCompilerOptions setWarnings:]")) return 1;
    if (!responds(options, @selector(warnings), @"-[MLCompilerOptions warnings]")) return 1;
    assign(options, @selector(setWarnings:), [NSMutableArray array]);
    if (strcmp(argv[3], "-")) {
        if (!responds(options, @selector(setPlatform:), @"-[MLCompilerOptions setPlatform:]")) return 1;
        assign(options, @selector(setPlatform:), @(argv[3]));
    }
    if (strcmp(argv[4], "-")) {
        if (!responds(options, @selector(setPlatformVersion:), @"-[MLCompilerOptions setPlatformVersion:]")) return 1;
        assign(options, @selector(setPlatformVersion:), @(argv[4]));
    }
    NSError *error = nil;
    id result = ((id (*)(id, SEL, NSURL *, NSURL *, id, NSError * __autoreleasing *))objc_msgSend)(
        compiler, compile, [NSURL fileURLWithPath:@(argv[1])], [NSURL fileURLWithPath:@(argv[2]) isDirectory:YES],
        options, &error);
    for (id warning in message(options, @selector(warnings))) line("warning", [warning description]);
    if (!result) {
        line("error", error.localizedDescription ?: @"Core ML's compiler failed without an error");
        return 1;
    }
    if (!responds(result, @selector(outputFiles), @"-[MLCompilerResult outputFiles]")) return 1;
    NSString *root = [@(argv[2]).stringByStandardizingPath stringByAppendingString:@"/"];
    for (id file in message(result, @selector(outputFiles))) {
        NSString *path = ([file isKindOfClass:NSURL.class] ? [file path] : [file description]).stringByStandardizingPath;
        line("file", [path hasPrefix:root] ? [path substringFromIndex:root.length] : path);
    }
    return 0;
} }
