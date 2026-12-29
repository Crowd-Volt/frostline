"""runtime/indium-metal/fl_core_image.h: a Core Image context of the icon service on iOS 27 is made with Core Image's own processor renderer, as an app's is.
Compiled and run on the host against an Objective-C runtime of a few lines: what the genuine initialiser is handed, and when nothing is changed."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
HEADERS = ROOT / 'runtime/indium-metal'
LAYER = (HEADERS / 'FLIndiumMetal.mm').read_text()

RUNTIME = r'''
#pragma once
typedef const char *SEL; typedef struct cls *Class; typedef struct method *Method; typedef void *(*IMP)(void);
Class objc_getClass(const char *); Class objc_lookUpClass(const char *); SEL sel_registerName(const char *); Method class_getInstanceMethod(Class, SEL);
const char *method_getTypeEncoding(Method); IMP method_getImplementation(Method); IMP method_setImplementation(Method, IMP);
'''
PROGRAM = r'''
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include "fl_core_image.h"
struct cls { const char *name; }; struct method { const char *form; IMP does; };
struct dict { const char *key[4], *value[4]; int n; };
static struct cls dictionary = {"NSMutableDictionary"}, string = {"NSString"}, number = {"NSNumber"}, context = {"CIContext"};
static struct method init_with_options = {"@24@0:8@16", 0};
static int core_image_is_there; static struct dict *handed; static void *handed_context; static int bad;
static void want(const char *what, int ok) { if (!ok) { printf("%s\n", what); bad++; } }
Class objc_getClass(const char *n) {
    struct cls *all[] = {&dictionary, &string, &number, &context};
    for (int i = 0; i < 4; i++) if (!strcmp(all[i]->name, n)) return i == 3 && !core_image_is_there ? 0 : all[i];
    return 0;
}
Class objc_lookUpClass(const char *n) { return objc_getClass(n); }
SEL sel_registerName(const char *n) { return n; }
Method class_getInstanceMethod(Class c, SEL s) { return c == &context && !strcmp(s, "initWithOptions:") ? &init_with_options : 0; }
const char *method_getTypeEncoding(Method m) { return m->form; }
IMP method_getImplementation(Method m) { return m->does; }
IMP method_setImplementation(Method m, IMP to) { IMP was = m->does; m->does = to; return was; }
static void *put(struct dict *d, const char *v, const char *k) {
    for (int i = 0; i < d->n; i++) if (!strcmp(d->key[i], k)) { d->value[i] = v; return 0; }
    d->key[d->n] = k; d->value[d->n++] = v; return 0;
}
/* the messages of the header, by their selector; arguments arrive in registers, whatever they are */
static void *send(void *to, SEL s, void *a, void *b) {
    if (!strcmp(s, "dictionaryWithDictionary:")) { struct dict *d = calloc(1, sizeof *d); if (a) *d = *(struct dict *)a; return d; }
    if (!strcmp(s, "stringWithUTF8String:")) return a;
    if (!strcmp(s, "numberWithInt:")) { char *t = malloc(12); snprintf(t, 12, "%d", (int)(long)a); return t; }
    if (!strcmp(s, "setObject:forKey:")) return put(to, a, b);
    printf("unknown message %s\n", s); exit(3);
}
void *(*objc_msgSend)(void) = (void *(*)(void))send;
static void *genuine(void *self, SEL s, void *options) { (void)s; handed_context = self; handed = options; return self; }
static const char *value(const char *k) { for (int i = 0; handed && i < handed->n; i++) if (!strcmp(handed->key[i], k)) return handed->value[i]; return "none"; }
static void *make(void *self, struct dict *options) { return ((fl_ci_init)init_with_options.does)(self, "initWithOptions:", options); }
int main(void) {
    int one, two;
    init_with_options.does = (IMP)genuine;
    want("no Core Image yet: asked again later", fl_ci_use_cpu() == 0 && init_with_options.does == (IMP)genuine);
    core_image_is_there = 1; init_with_options.form = "@32@0:8@16@24";
    want("another form of the method stays as it is", fl_ci_use_cpu() == -1 && init_with_options.does == (IMP)genuine);
    init_with_options.form = "@24@0:8@16";
    want("installed", fl_ci_use_cpu() == 1); want("once", fl_ci_use_cpu() == 1);
    want("the caller gets the genuine context", make(&one, 0) == &one && handed_context == &one);
    want("no options: the processor", !strcmp(value("software_renderer"), "2"));
    struct dict own = {{"working_color_space", "software_renderer"}, {"p3", "0"}, 2};
    make(&two, &own);
    want("the caller's own options arrive", !strcmp(value("working_color_space"), "p3"));
    want("what he said of the renderer gives way", !strcmp(value("software_renderer"), "2"));
    want("his dictionary is not written to", !strcmp(own.value[1], "0"));
    return bad;
}
'''


class CoreImageCpu(unittest.TestCase):
    def test_a_context_is_made_with_the_processor_renderer(self):
        cc = shutil.which('clang') or shutil.which('cc') or shutil.which('gcc')
        if not cc:
            self.skipTest('no C compiler')
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'objc').mkdir()
            (Path(d) / 'objc/runtime.h').write_text(RUNTIME)
            (Path(d) / 'objc/message.h').write_text('#include <objc/runtime.h>\nextern void *(*objc_msgSend)(void);\n')
            (Path(d) / 't.c').write_text(PROGRAM)
            subprocess.run([cc, '-std=gnu11', '-Wall', '-Werror', '-O1', '-I', d, '-I', str(HEADERS), '-o', d + '/t', d + '/t.c'], check=True, timeout=120)
            r = subprocess.run([d + '/t'], capture_output=True, text=True, timeout=30)
        self.assertEqual((r.returncode, r.stdout), (0, ''))

    def test_the_layer_does_it_in_a_service_of_ios_27_alone(self):
        """after Metal's entry was replaced, which happens on no runtime whose Metal is a file, and with the scope that only services have"""
        body = LAYER.split('static void fl_metal_entry_install(void) {')[1].split('\n}\n')[0]
        self.assertLess(body.index('if (!fl_me_needed('), body.index('fl_ci_wanted = fl_scope_all; fl_core_image_cpu();'))
        self.assertEqual(LAYER.count('fl_ci_wanted = '), 2)   # there, and off again once it is done
        self.assertIn('static bool fl_ci_wanted;', LAYER)
        self.assertIn('if (!fl_ci_wanted) return;', LAYER)

    def test_a_core_image_that_is_loaded_later_is_changed_too(self):
        """the icon service loads it with its first icon, long after Metal's entry was replaced"""
        added = LAYER.split('static void fl_image_added(')[1].split('\n}\n')[0]
        self.assertIn('\n    if (fl_ci_wanted && strstr(path, "/CoreImage.framework/CoreImage")) fl_core_image_cpu();\n', added)


if __name__ == '__main__':
    unittest.main()
