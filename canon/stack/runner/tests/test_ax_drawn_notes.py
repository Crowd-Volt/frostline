"""A picture is not called after a text of the page before (runtime/app-runner/ax_drawn_notes.h).

UIKit's accessibility notes each drawn text under the address of its drawing context. A new picture whose context lay at an old address took
the old texts as its name, and a check for such a text passed (MEASURED on a phone; the phone's rows are in the pull request). Objective-C
does not run here, so this holds each step of the mend by its text. Run:
python3 canon/ci/pr_check.py --local --suite canon/stack/runner --only test_ax_drawn_notes"""
import unittest
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[4] / 'runtime/app-runner'


def text(name: str) -> str:
    return ' '.join((RUNTIME / name).read_text().split())


@unittest.skipUnless((RUNTIME / 'ax_drawn_notes.h').is_file(), 'needs the runtime sources')
class DrawnNotes(unittest.TestCase):
    def test_each_note_keeps_the_number_of_its_context(self) -> None:
        add = text('ax_drawn_notes.h').split('static void ax_note_add_numbered(')[1].split('static NSArray *ax_notes_take_own(')[0]
        steps = ['@synchronized (notes) {', 'ax_note_add(self, _cmd, text, box, context);',
                 'id note = context ? [notes[[NSValue valueWithPointer:context]] lastObject] : nil;',
                 'if (note) objc_setAssociatedObject(note, &ax_note_number, @(ax_context_number(context)), OBJC_ASSOCIATION_RETAIN_NONATOMIC); }']
        places = [add.index(s) for s in steps]
        self.assertEqual(places, sorted(places))

    def test_a_picture_gets_only_the_notes_of_its_own_context(self) -> None:
        take = text('ax_drawn_notes.h').split('static NSArray *ax_notes_take_own(')[1].split('static void ax_drawn_notes_install(')[0]
        self.assertIn('NSArray *notes = ax_notes_take(self, _cmd, context);', take)
        self.assertIn('NSNumber *number = @(ax_context_number(context));', take)
        self.assertIn('return [notes filteredArrayUsingPredicate:', take)
        self.assertIn('return [number isEqual:objc_getAssociatedObject(note, &ax_note_number)];', take)

    def test_nothing_is_replaced_when_a_part_is_missing(self) -> None:
        install = text('ax_drawn_notes.h').split('static void ax_drawn_notes_install(void) {')[1]
        self.assertIn('ax_context_number = (unsigned (*)(CGContextRef))dlsym(RTLD_DEFAULT, "CGContextGetIdentifier");', install)
        gate = install.index('if (!add || !take || !ax_context_number || !class_getClassMethod(notes, @selector(contextAnnotationMap))) {')
        self.assertLess(gate, install.index('return; }', gate))
        self.assertLess(install.index('return; }', gate), install.index('method_setImplementation('))
        self.assertIn('method_setImplementation(add, (IMP)ax_note_add_numbered); method_setImplementation(take, (IMP)ax_notes_take_own);', install)

    def test_it_is_put_in_as_soon_as_the_bundle_is_there(self) -> None:
        observer = text('text_input.m')
        lazy = observer.split('static BOOL ax_runtime_lazy_tree(NSString *argument) {')[1]
        self.assertLess(lazy.index('initialize();'), lazy.index('ax_drawn_notes_install();'))
        self.assertLess(lazy.index('ax_drawn_notes_install();'), lazy.index('return YES;'))
        self.assertRegex(observer, r'ax_runtime_lazy_tree\(argument\); (/\*[^*]*\*/ )?ax_drawn_notes_install\(\);')


if __name__ == '__main__':
    unittest.main()
