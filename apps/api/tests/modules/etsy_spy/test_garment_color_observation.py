"""V2 photographic evidence, not a dye/SMS variant certificate."""
import hashlib
import io
import unittest
from types import SimpleNamespace
from PIL import Image,ImageDraw
from app.modules.etsy_spy import garment_color_observation as g
from app.modules.etsy_spy import sms_mockup_sync as sms


def fixture(name="Flo Blue", uniform=False):
    color=sms.resolve_color("C1717",name)["hex"]
    im=Image.new("RGB",(300,300),color if uniform else "#c9bdae")
    if not uniform:
        draw=ImageDraw.Draw(im)
        draw.rectangle((55,38,245,249),fill=color)
        draw.rectangle((125,95,175,180),fill="#ff3838")
    b=io.BytesIO();im.save(b,"PNG")
    return b.getvalue()


class TestGarmentColorObservation(unittest.TestCase):
    def measure(self,b,slot=1,source="original",sha=None):
        h=hashlib.sha256(b).hexdigest()
        return g.observe(b,sku="C1717",slot=slot,image_sha=sha or h,input_sha=h,source=source)

    def test_exact_synthetic_color_and_print_exclusion(self):
        for name in ("White","Black","Flo Blue","Berry","Butter","Navy","Blue Jean","Pepper","Bay"):
            v=self.measure(fixture(name))
            self.assertEqual((v["status"],v["candidate_name"]),("candidate",name))
            self.assertIs(v["sms_verified"],False)
            self.assertEqual(v["input_source"],"original")

    def test_abstain_background_macro_infographic(self):
        self.assertEqual(self.measure(fixture(uniform=True))["status"],"review")
        self.assertEqual(self.measure(fixture(),slot=2)["status"],"review")
        self.assertEqual(self.measure(fixture(),slot=13)["status"],"not_applicable")

    def test_sha_and_observation_binding(self):
        b=fixture();h=hashlib.sha256(b).hexdigest()
        with self.assertRaises(ValueError):
            g.observe(b,sku="C1717",slot=1,image_sha="a"*64,input_sha="a"*64)
        obs=self.measure(b,source="thumbnail",sha="b"*64)
        row=SimpleNamespace(garment_code="C1717",slot=1,output_sha256="b"*64,
            thumbnail_sha256=h,garment_color_observation=obs)
        self.assertEqual(g.row_observation(row),obs)
        row.output_sha256="c"*64
        self.assertIsNone(g.row_observation(row))

    def test_sms_fail_closed_on_mismatch(self):
        obs=self.measure(fixture())
        planned={"color_source":"generation_plan","color_name":"Navy"}
        self.assertEqual(g.sms_color_advisory(obs,planned),"plan_color_mismatch")
        self.assertFalse(g.sms_allowed({"metadata":planned,"color_observation":obs}))
        self.assertFalse(g.sms_allowed({"metadata":None,"color_observation":obs}))
        planned["color_name"]="Flo Blue"
        self.assertTrue(g.sms_allowed({"metadata":planned,"color_observation":obs}))
        self.assertFalse(g.sms_allowed({"metadata":planned,"color_observation":self.measure(fixture(),slot=2)}))
        planned["color_source"]="operator_verified"
        self.assertTrue(g.sms_allowed({"metadata":planned,"color_observation":obs}))

if __name__=="__main__":
    unittest.main()
