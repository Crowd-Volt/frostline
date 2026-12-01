"""Bookmarks of sandbox paths: app_groups.m (built into both routes) must ask getattrlist for the ids of every ancestor of a
bookmark's target before the genuine bookmarkData, because Darling's fsgetpath (D96) answers only ids this process was given
(Userscripts r14: an empty-path minimal bookmark of Documents never resolved, so its directory button was empty)."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SRC = (ROOT / 'runtime/linux-ui-observer/app_groups.m').read_text()
START = SRC.index('static IMP frostline_original_bookmark_data;')
BOOKMARK = SRC[START:SRC.index('__attribute__((constructor)) static void frostline_app_group_install')]


class BookmarkFileIds(unittest.TestCase):
    def test_ids_of_every_ancestor_are_asked_before_the_genuine_call(self):
        note = BOOKMARK.index('frostline_note_ancestors(self)')
        genuine = BOOKMARK.index('frostline_original_bookmark_data)(')
        self.assertLess(note, genuine)
        self.assertIn('ATTR_CMN_FSID | ATTR_CMN_OBJID | ATTR_CMN_PAROBJID', BOOKMARK)
        self.assertIn('for (char *q = dir + 1; (q = strchr(q, \'/\')); q++)', BOOKMARK)
        self.assertIn('realpath(path, real)', BOOKMARK)   # a path through a symlink also notes its resolved ancestors
        self.assertIn('relative ? frostline_note_ancestors(relative)', BOOKMARK)

    def test_the_objc_entry_both_languages_reach_is_replaced(self):
        self.assertIn('@selector(bookmarkDataWithOptions:includingResourceValuesForKeys:relativeToURL:error:)', BOOKMARK)
        self.assertIn('method_setImplementation(m, (IMP)frostline_bookmark_data)', BOOKMARK)

    def test_only_file_urls_and_an_off_switch(self):
        self.assertIn('!url.isFileURL || ![url getFileSystemRepresentation:path maxLength:sizeof path]', BOOKMARK)   # no raising conversion
        self.assertIn('FROSTLINE_BOOKMARK_FILE_IDS', BOOKMARK)

    def test_unbounded_or_relative_paths_are_refused(self):
        self.assertIn("path[0] != '/' || strlen(path) >= 1024", BOOKMARK)


if __name__ == '__main__':
    unittest.main()
