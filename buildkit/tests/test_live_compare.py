"""Does the finished app show what the live one did? Neither a page that is scrolled nor a thing that moves by itself is a wrong picture, and nothing else may differ."""
import tempfile
import unittest

from support import load

flb = load('flb')
edits, compare = flb.ours('live.edits'), flb.ours('live.compare')


class Compared(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.said = []
        self.live = edits.Live(object(), folder.name, self.said.append)
        self.addCleanup(self.live.close)

    def test_the_finished_app_takes_its_place(self):
        one, two = [['Log', 1, 2, 3, 4]], [['Log', 1, 9, 3, 4], ['New', 0, 0, 1, 1]]
        self.live.compare([one], [one])
        self.assertEqual((self.said[-1]['state'], self.said[-1]['counted']), ('confirmed', dict(confirmed=1, differs=0, replaced=0)))
        self.live.compare([one], [two])
        self.assertEqual(
            (self.said[-1]['state'], self.said[-1]['what'], self.said[-1]['counted']['differs']),
            ('differs', ["only the finished app shows: 'New'", "at another place or size: 'Log'"], 1),
        )
        self.live.compare(None, None, 'a person used the app')
        self.assertEqual((self.said[-1]['state'], self.said[-1]['why']), ('replaced', 'a person used the app'))

    def test_what_moves_by_itself_is_no_difference(self):
        def look(size, *more):
            return [['Add', 100, 800, size, size], ['Log', 1, 2, 3, 4], *more]

        self.live.compare([look(60), look(64), look(62)], [look(66), look(61), look(63)])
        self.assertEqual(self.said[-1]['state'], 'confirmed')
        self.live.compare([look(60), look(64)], [look(66)[1:], look(61)[1:]])
        self.assertEqual(self.said[-1]['what'], ["only the live app shows: 'Add'"], 'it is gone, and that is no movement')
        self.live.compare([look(60), look(64)], [look(66, ['New', 0, 0, 1, 1])] * 2)
        self.assertEqual(self.said[-1]['what'], ["only the finished app shows: 'New'"])
        self.live.compare([look(60)] * 3, [look(66)] * 3)
        self.assertEqual(self.said[-1]['what'], ["at another place or size: 'Add'"])

    def test_a_page_that_is_scrolled_to_another_place_is_no_wrong_picture(self):
        """A new row went live below the keyboard. The finished app scrolls to its text field, the live one stayed where it was, and flb
        called a right picture wrong, 4 times in 4."""

        def page(up, rows, bar=(['Word20', 160, 90, 80, 20],), keyboard=560, **more):
            shown = [[label, 40, y - up, 60, 20] for label, y in rows if 60 <= y - up and y - up + 20 <= keyboard]
            return dict(
                dict(
                    looks=[[*bar, *shown]] * 4,
                    places=dict(
                        scrolled=[dict(all=[0, 0, 402, 874], open=[0, 116, 402, keyboard - 116], zero=[0, 116 - up])], keyboard=[0, keyboard, 402, 874 - keyboard]
                    ),
                ),
                **more,
            )

        rows = [('Fix04', 130), ('Word18', 200), ('Same', 280), ('Same', 328), ('Same', 376), ('Field', 500), ('New01', 548)]
        scrolled = lambda *more: self.live.compare(page(0, rows), page(48, *more or (rows,)))
        scrolled()
        said = self.said[-1]
        self.assertEqual(
            (said['state'], said['but'], said.get('what')), ('confirmed', ['its page is scrolled 48 points further down, and compared is what both show'], None)
        )
        self.live.compare(page(48, rows), page(0, rows))
        self.assertEqual((self.said[-1]['state'], self.said[-1]['but'][0][:42]), ('confirmed', 'its page is scrolled 48 points further up,'))
        for wrong, want in (
            (rows[:4] + rows[5:], ["only the live app shows: 'Same'"]),
            ([*rows[:5], ('Text', 500), rows[6]], ["only the live app shows: 'Field'", "only the finished app shows: 'Text'"]),
            ([*rows[:5], ('Field', 510), rows[6]], ["at another place or size: 'Field'"]),
            ([*rows, ('More', 440)], ["only the finished app shows: 'More'"]),
        ):
            scrolled(wrong)
            self.assertEqual((self.said[-1]['state'], self.said[-1]['what']), ('differs', want))
            self.assertTrue(self.said[-1]['but'])
        self.live.compare(page(0, rows), page(0, [(label, y + 48) for label, y in rows]))
        self.assertEqual(self.said[-1]['state'], 'differs', 'all of it stands lower, and nobody scrolled: a space that the live app lacks')
        self.live.compare(page(0, rows), dict(page(48, rows), places=None))
        self.assertEqual(self.said[-1]['state'], 'differs', 'nobody said that it was scrolled')
        half = page(0, rows)
        half['places']['scrolled'][0]['zero'] = [0, 116.5]
        self.live.compare(page(0, rows), half)
        self.assertEqual((self.said[-1]['state'], self.said[-1]['but']), ('confirmed', []), 'half a point is no scroll')
        # what does not scroll is compared too, also a button above the page
        self.live.compare(
            page(0, rows, bar=(['Word20', 160, 90, 80, 20], ['Add', 330, 500, 40, 40])), page(48, rows, bar=(['Word20', 160, 90, 80, 20], ['Add', 330, 500, 40, 40]))
        )
        self.assertEqual(self.said[-1]['state'], 'confirmed')
        self.live.compare(page(0, rows), page(48, rows, bar=(['Word19', 160, 90, 80, 20],)))
        self.assertEqual(
            (self.said[-1]['state'], self.said[-1]['what']), ('differs', ["only the finished app shows: 'Word19'"]), 'it would stand in the open part of the live page'
        )
        self.live.compare(page(0, rows), page(20, rows, bar=(['Word19', 160, 62, 80, 20],)))
        self.assertEqual(self.said[-1]['state'], 'replaced')
        self.assertIn("whether 'Word20', 'Word19' belongs to the page or to a bar", self.said[-1]['why'])

    def test_what_the_other_ones_keyboard_covers_is_not_missing(self):
        rows, keys = [['Name', 40, 200, 60, 20], ['Foot', 40, 700, 60, 20]], [0, 560, 402, 314]

        def app(rows, keyboard):
            return dict(looks=[rows] * 2, places=dict(scrolled=[], keyboard=keyboard))

        for one, two in ((app(rows, [0, 0, 0, 0]), app(rows[:1], keys)), (app(rows[:1], keys), app(rows, [0, 0, 0, 0]))):
            self.live.compare(one, two)
            self.assertEqual((self.said[-1]['state'], self.said[-1]['but']), ('confirmed', []))
        self.live.compare(app(rows, [0, 0, 0, 0]), app(rows[1:], keys))
        self.assertEqual(self.said[-1]['what'], ["only the live app shows: 'Name'"])

    def test_rows_below_the_screen_and_behind_the_keyboard(self):
        """The last row goes on below the screen, and the finished app lists one more, behind its keyboard."""
        page = lambda keyboard, zero: dict(
            scrolled=[dict(all=[0, 62, 402, 812], open=[0, 132, 402, 708 if not keyboard else 434], zero=[0, zero])],
            keyboard=[0, 566, 402, 308] if keyboard else [0, 0, 0, 0],
        )
        rows = [['Row', 16, 479, 370, 52], ['Last', 16, 847, 370, 237]]
        self.live.compare(dict(looks=[rows], places=page(0, 132)), dict(looks=[[['Row', 16, 477, 370, 52], ['Last', 16, 845, 370, 237]]], places=page(1, 130)))
        self.assertEqual(self.said[-1]['state'], 'confirmed')
        more = [['Row', 16, 425, 370, 52], ['Last', 16, 793, 370, 237], ['Name', 26, 860, 70, 20]]
        self.live.compare(dict(looks=[rows], places=page(0, 132)), dict(looks=[more], places=page(1, 78)))
        self.assertEqual(self.said[-1]['state'], 'confirmed')
        self.live.compare(dict(looks=[rows], places=page(0, 132)), dict(looks=[more[1:]], places=page(1, 78)))
        self.assertEqual(self.said[-1]['what'], ["only the live app shows: 'Row'"])
        self.live.compare(dict(looks=[rows], places=page(0, 132)), dict(looks=[[rows[0], ['Last', 16, 900, 370, 237]]], places=page(0, 132)))
        self.assertEqual(self.said[-1]['what'], ["only the live app shows: 'Last'"], 'it could be seen there, and nobody scrolled')

    def test_a_page_inside_of_another_one(self):
        """A sheet above a page that was scrolled: what stands in the sheet did not move. And a row of pictures that goes to the side."""
        view = lambda box, *zero: dict(all=box, open=box, zero=list(zero))
        full, sheet = [0, 0, 402, 874], [0, 400, 402, 474]
        rows = [['Up', 40, 100, 60, 20], ['In', 40, 500, 60, 20]]

        def app(rows, *views):
            return dict(looks=[rows], places=dict(scrolled=list(views)))

        self.live.compare(app(rows, view(full, 0, 0), view(sheet, 0, 400)), app([['Up', 40, 60, 60, 20], rows[1]], view(full, 0, -40), view(sheet, 0, 400)))
        self.assertEqual(self.said[-1]['state'], 'confirmed')
        self.live.compare(
            app(rows, view(full, 0, 0), view(sheet, 0, 400)), app([['Up', 40, 60, 60, 20], ['In', 40, 460, 60, 20]], view(full, 0, -40), view(sheet, 0, 400))
        )
        self.assertEqual(self.said[-1]['what'], ["at another place or size: 'In'"])
        self.live.compare(app(rows, view(full, 0, 0), view(sheet, 0, 400)), app([rows[0], ['In', 10, 500, 60, 20]], view(full, 0, 0), view(sheet, -30, 400)))
        self.assertEqual((self.said[-1]['state'], self.said[-1]['but'][0][:38]), ('confirmed', 'its page is scrolled to another place,'))
        for others in ([view(full, 0, -40), view(sheet, 0, 400)], [view(sheet, 0, 400), view(full, 0, -40)]):
            self.live.compare(app(rows, view(full, 0, 0)), app([['Up', 40, 60, 60, 20], rows[1]], *others))
            self.assertEqual(self.said[-1]['state'], 'confirmed', 'only one of them has the other page')
        self.live.compare(app(rows, view(full, 0, 0)), app([['Up', 40, 60, 60, 20], rows[1]], view([0, 100, 402, 700], 0, -40)))
        self.assertEqual(self.said[-1]['state'], 'differs', 'not the same page')

    def test_the_same_words_and_another_picture(self):
        """No row tells of a colour, a font, or an icon that has the same label. Tried on a phone with an engine that forgets one of two files: a button of a
        tool bar, red in the live app and green in the finished one."""
        rows = [['Cancel', 16, 62, 44, 44], ['Bar', 0, 54, 402, 60], ['Name', 40, 300, 60, 20]]
        app = lambda **more: dict(dict(looks=[rows] * 4, places=dict(scrolled=[])), **more)
        self.live.compare(app(), app(other=[[16, 64, 32, 32]]))
        self.assertEqual((self.said[-1]['state'], self.said[-1]['what']), ('differs', ["another picture of 'Cancel', at 16, 64 (32 by 32 points)"]))
        self.live.compare(app(), app(other=[[32, 352, 16, 16], [208, 64, 16, 16]]))
        self.assertEqual(self.said[-1]['what'], ["another picture near 'Name', at 32, 352 (16 by 16 points) and of 'Bar', at 208, 64 (16 by 16 points)"])
        self.live.compare(app(), app(other=[]))
        self.assertEqual((self.said[-1]['state'], self.said[-1]['but']), ('confirmed', []))
        self.live.compare(app(), app(other=None))
        self.assertEqual((self.said[-1]['state'], self.said[-1]['but']), ('confirmed', ['their pictures could not be compared, only what stands in them']))
        self.live.compare(app(), dict(app(other=[[16, 64, 32, 32]]), looks=[rows[:2]] * 4))
        self.assertEqual(self.said[-1]['what'], ["only the live app shows: 'Name'"], 'one reason is enough')
        self.assertEqual(compare.named([1, 2, 3, 4], []), 'at 1, 2 (3 by 4 points)')

    def test_what_two_pictures_may_differ_in(self):
        view = lambda y, zero: dict(all=[0, y, 402, 300], open=[0, y, 402, 300], zero=[0, zero])
        keys = [0, 560, 402, 314]
        self.assertEqual(compare.left_out(dict(moves=[[16, 32, 16, 16]]), None), [[16, 32, 16, 16]])
        self.assertEqual(compare.left_out({}, dict(keyboard=[0, 0, 0, 0], caret=[-3, 9.5, 8.2, 20])), [[0, 9, 6, 21]])
        both = dict(field=[40, 300, 200, 30], caret=[50, 300, 8, 30], keyboard=keys)
        caret = [50, 300, 8, 30]
        glass = [0, 544, 402, 330]
        self.assertEqual(compare.left_out(dict(places=both), both), [caret, caret, glass, glass])
        self.assertEqual(compare.left_out(dict(places={}), both), [caret, glass, [40, 300, 200, 30]], 'the field looks another way with the keyboard')
        self.assertEqual(compare.left_out(dict(places=dict(scrolled=[view(0, 0), view(400, 0)])), dict(scrolled=[view(0, 0), view(400, -48)])), [[0, 400, 402, 300]])

    def test_only_what_is_always_another_one_counts(self):
        a, b, near = [0, 0, 16, 16], [100, 100, 16, 32], [96, 112, 32, 16]
        self.assertEqual(compare.always([[a, b], [near], [b, a], [near, a]]), [b], 'the caret comes and goes')
        self.assertEqual(compare.always([[a], []]), [])
        self.assertEqual(compare.always([[a], [[16, 0, 16, 16]]]), [], 'beside it is not the same')
        self.assertIsNone(compare.always([[a], None]))
        self.assertIsNone(compare.always([]))


if __name__ == '__main__':
    unittest.main()
