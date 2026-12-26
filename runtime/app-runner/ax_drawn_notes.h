// A picture is called after a text only when the text was drawn into that picture.
//
// With accessibility on, UIKit notes each text that is drawn under the ADDRESS of its drawing context, for 5 s
// (AXUIContextDrawingAnnotation), and a picture that is made in a context takes the notes under the context's address as its name: so
// initials drawn into a round picture can be read out. But a context that lies where a label's context lay before took the label's
// texts too. MEASURED: a picture with the initials "SB" was called "Behind, Ready 410956, Go, SB" after texts of the page before in 24 of
// 24, and a check for a text of the page before passed on the spinner of a new page.
//
// Every context has a number of its own (CGContextGetIdentifier: a count of the process). Each note keeps the number of the context
// that it was written for, and a picture is given only the notes with the number of its own context.
#ifndef FL_AX_DRAWN_NOTES_H
#define FL_AX_DRAWN_NOTES_H
#import <CoreGraphics/CoreGraphics.h>
#import <Foundation/Foundation.h>
#include <dlfcn.h>
#include <objc/message.h>
#include <objc/runtime.h>

static char ax_note_number;   // the association's key
static unsigned (*ax_context_number)(CGContextRef);
static void (*ax_note_add)(id, SEL, NSString *, CGRect, CGContextRef);
static NSArray *(*ax_notes_take)(id, SEL, CGContextRef);

static void ax_note_add_numbered(id self, SEL _cmd, NSString *text, CGRect box, CGContextRef context) {
    NSDictionary *notes = ((NSDictionary *(*)(id, SEL))objc_msgSend)(self, @selector(contextAnnotationMap));
    @synchronized (notes) {   // UIKit's own lock, which can be taken twice
        ax_note_add(self, _cmd, text, box, context);
        id note = context ? [notes[[NSValue valueWithPointer:context]] lastObject] : nil;
        if (note) objc_setAssociatedObject(note, &ax_note_number, @(ax_context_number(context)), OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    }
}

static NSArray *ax_notes_take_own(id self, SEL _cmd, CGContextRef context) {
    NSArray *notes = ax_notes_take(self, _cmd, context);   // they are gone from UIKit's list now, those of an older context too
    if (!notes.count) return notes;
    NSNumber *number = @(ax_context_number(context));
    return [notes filteredArrayUsingPredicate:[NSPredicate predicateWithBlock:^BOOL(id note, NSDictionary *unused) {
        (void)unused;
        return [number isEqual:objc_getAssociatedObject(note, &ax_note_number)];
    }]];
}

// On the main queue, once UIKit's accessibility bundle is loaded. Until then it does nothing, and the next call tries again.
static void ax_drawn_notes_install(void) {
    static BOOL done;
    Class notes = done ? Nil : NSClassFromString(@"AXUIContextDrawingAnnotation");
    if (!notes) return;
    done = YES;
    Method add = class_getClassMethod(notes, @selector(addLabel:boundingRect:withContext:)), take = class_getClassMethod(notes, @selector(annotationsForContext:));
    ax_context_number = (unsigned (*)(CGContextRef))dlsym(RTLD_DEFAULT, "CGContextGetIdentifier");
    if (!add || !take || !ax_context_number || !class_getClassMethod(notes, @selector(contextAnnotationMap))) {
        fprintf(stderr, "frostline-ax drawn notes: UIKit's list looks different here, left as it is\n");
        return;
    }
    ax_note_add = (void (*)(id, SEL, NSString *, CGRect, CGContextRef))method_getImplementation(add);
    ax_notes_take = (NSArray *(*)(id, SEL, CGContextRef))method_getImplementation(take);
    method_setImplementation(add, (IMP)ax_note_add_numbered);
    method_setImplementation(take, (IMP)ax_notes_take_own);
}
#endif
