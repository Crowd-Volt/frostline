"""The AX hit server (DisplayHost, genuine_ca_output.m) asks again with an interface point turned onto the portrait panel when the
point as given finds no layer (a landscape element at x >= the panel width; Moonlight's alert OK, parityfix-B r14), with the same
quarter turn the scene layer carries."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
GCA = (ROOT / 'runtime/arm-genuine-ca/genuine_ca_output.m').read_text()
TURN = GCA[GCA.index('static int cv_axhit_interface_point'):GCA.index('static int cv_axhit_io')]
SERVER = GCA[GCA.index('static void *cv_axhit_main'):GCA.index('static void cv_axhit_start_once')]
SCENE = GCA[GCA.index('CGFloat angle=geometry.interface_orientation==3'):]


class AXHitInterfacePoint(unittest.TestCase):
    def test_the_turn_matches_the_scene_layer_rotation(self):
        # the scene layer: +90 deg for orientation 3, -90 for 4, 180 otherwise, about the panel centre
        self.assertIn('geometry.interface_orientation==3 ? M_PI_2 : geometry.interface_orientation==4 ? -M_PI_2 : M_PI', SCENE)
        self.assertIn('if(o==3){*px=W-y;*py=x;}else if(o==4){*px=y;*py=H-x;}else{*px=W-x;*py=H-y;}', TURN)

    def test_orientation_one_and_unknown_panels_are_untouched(self):
        self.assertIn('if(o<2||o>4||W<=0||H<=0)return 0;', TURN)

    def test_only_a_miss_is_asked_again_and_a_hit_keeps_its_answer(self):
        direct = SERVER.index('cv_gca_hit_test(q.x,q.y,&c,&pid)')
        retry = SERVER.index('cv_axhit_interface_point(q.x,q.y,&px,&py)')
        self.assertLess(direct, retry)
        self.assertIn('if(a.rc==ENOENT&&cv_axhit_interface_on())', SERVER)

    def test_orientation_and_panel_are_published_and_there_is_an_off_switch(self):
        self.assertRegex(GCA, r'cvAxOrient=\(int\)o;')
        self.assertRegex(GCA, r'cvAxPanelW=frame\.size\.width;cvAxPanelH=frame\.size\.height;')
        self.assertIn('LINUX_DISPLAY_AX_HIT_INTERFACE', GCA)


if __name__ == '__main__':
    unittest.main()
