"""Dependency-light parity test and benchmark; run after building native library."""
import hashlib
import io
import os
import random
import statistics
import time
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw
from app.modules.etsy_spy import color_match, color_match_readability as ref, native_color


class NativeParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert native_color._library() is not None, "Native library required"

    def test_random_masks(self):
        rng = random.Random(20261204)
        cases = 0
        for w, h in [(1, 1), (1, 80), (80, 1), (8, 7), (33, 65),
                     (128, 128), (256, 192), (768, 768)]:
            for density in (0, .01, .15, .4, .9, 1):
                mask = bytearray(int(rng.random() < density) for _ in range(w*h))
                self.assertEqual(native_color.native_shapes(mask,w,h), ref._shapes_python(mask,w,h))
                cases += 1
        print(f"Mask parity: {cases} cases")

    def test_component_limit(self):
        w = h = 192
        mask = bytearray(w*h)
        for y in range(0,h,3):
            for x in range(0,w,3):
                mask[y*w+x] = 1
        self.assertEqual(native_color.native_shapes(mask,w,h),ref._shapes_python(mask,w,h))

    def test_invalid_and_fallback(self):
        self.assertIsNone(native_color.native_shapes(bytearray(2),2,2))
        self.assertIsNone(native_color.native_shapes(bytearray(1),0,1))
        mask = bytearray([1,0,0,1])
        expected = ref._shapes_python(mask,2,2)
        with patch.dict(os.environ,{"CAM_NATIVE_COLOR_MODE":"on"}), patch.object(native_color,"_library",return_value=None):
            self.assertEqual(ref._shapes(mask,2,2),expected)
        with patch.dict(os.environ,{"CAM_NATIVE_COLOR_MODE":"shadow"}), patch.object(native_color,"native_shapes",return_value=[]):
            with self.assertLogs(native_color.__name__, level="ERROR"):
                self.assertEqual(ref._shapes(mask,2,2),expected)

    def test_complete_color_output(self):
        for style in ("dark","light","mixed","faded","colorful","sparse"):
            im = Image.new("RGBA",(192,192))
            d = ImageDraw.Draw(im)
            colors = {"dark":(5,5,5,255),"light":(255,255,255,255),"faded":(8,8,8,115),
                      "mixed":(10,10,10,255),"colorful":(240,80,160,255),"sparse":(0,0,0,255)}
            if style == "sparse":
                d.rectangle((89,89,93,93), fill=colors[style])
            else:
                d.text((5,7),"CAM DESIGN",fill=colors[style])
                d.ellipse((20,60,165,172),fill=(248,248,248,255) if style=="mixed" else (29,170,100,255))
                if style=="colorful":
                    d.rectangle((2,25,50,95),fill=(245,170,20,160))
            b=io.BytesIO(); im.save(b,format="PNG"); png=b.getvalue()
            sha=hashlib.sha256(png).hexdigest()
            outputs=[]
            for mode in ("off","shadow","on"):
                with patch.dict(os.environ,{"CAM_NATIVE_COLOR_MODE":mode}):
                    outputs.append(color_match.recommend_garment_colors(png,sha))
            self.assertEqual(outputs[0],outputs[1],style)
            self.assertEqual(outputs[0],outputs[2],style)
        print("Full ColorMatch parity: 6 designs x 3 modes")


def benchmark():
    w=h=768
    rng=random.Random(9)
    mask=bytearray(int(rng.random()<.35) for _ in range(w*h))
    expected=ref._shapes_python(mask,w,h)
    assert native_color.native_shapes(mask,w,h)==expected
    timings={}
    for name,fn in (("python",ref._shapes_python),("rust",native_color.native_shapes)):
        samples=[]
        for _ in range(5):
            t=time.perf_counter(); fn(mask,w,h); samples.append(time.perf_counter()-t)
        timings[name]=statistics.median(samples)*1000
    print("Kernel median ms:",timings, "speedup:",round(timings["python"]/timings["rust"],2))


if __name__=="__main__":
    suite=unittest.defaultTestLoader.loadTestsFromTestCase(NativeParity)
    result=unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful():
        raise SystemExit(1)
    benchmark()
