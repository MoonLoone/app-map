import copy
import json
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import screenshots as s


def png(pixel=b"\x00\x80\xff"):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    return (s.PNG + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00" + pixel)) + chunk(b"IEND", b""))


class ScreenshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data = {"meta": {"platform":"android","commit":"abc","factsHash":"123"},
                     "nodes":[{"id":"A","kind":"screen","title":"First"},
                              {"id":"B","kind":"dialog","title":"Dialog","startupContext":True},
                              {"id":"other","kind":"unknown","title":"Not a screen"}],
                     "edges":[{"from":"A","to":"B","type":"dialog"}]}
        s.init(self.root, self.data)

    def tearDown(self):
        self.tmp.cleanup()

    def capture(self, screen="A", pixel=b"\x00\x80\xff"):
        return s.capture(self.root, self.data, screen, "serial",
                         runner=lambda platform, device: png(pixel))

    def confirm(self, screen="A", row=None):
        if row is None:
            _, row = self.capture(screen)
        s.confirm(self.root,self.data,screen,row["sha256"],"Observed expected UI")

    def test_pending_not_embedded(self):
        self.capture()
        images, meta, missing = s.apply(self.root,self.data)
        self.assertEqual(images,{})
        self.assertEqual(set(missing),{"A","B"})

    def test_verified_only_and_all_public_screen_targets(self):
        self.confirm()
        images, meta, missing = s.apply(self.root,self.data)
        self.assertTrue(images["A"].startswith("data:image/png;base64,"))
        self.assertEqual(meta["A"]["status"],"verified")
        self.assertEqual(set(missing),{"B"})

    def test_skip_removes_file(self):
        path,_ = self.capture()
        s.skip(self.root,self.data,"A","protected")
        self.assertFalse(path.exists())
        self.assertEqual(s.apply(self.root,self.data)[2]["A"],"protected")

    def test_stale_graph(self):
        data = copy.deepcopy(self.data)
        data["meta"]["commit"] = "changed"
        with self.assertRaises(ValueError):
            s.apply(self.root,data)

    def test_reset_prevents_reuse(self):
        self.confirm()
        s.init(self.root,self.data,reset=True)
        self.assertEqual(s.apply(self.root,self.data)[0],{})

    def test_corrupted_or_replaced(self):
        path,row = self.capture()
        self.confirm(row=row)
        path.write_bytes(png(b"\xff\xff\x00"))
        self.assertFalse(s.apply(self.root,self.data)[0])

    def test_duplicate_rejected(self):
        self.confirm()
        _,row = self.capture("B")
        with self.assertRaises(ValueError):
            self.confirm("B",row)

    def test_unknown_screen_rejected(self):
        with self.assertRaises(ValueError):
            self.capture("other")

    def test_confirmation_requires_current_hash(self):
        self.capture()
        with self.assertRaises(ValueError):
            s.confirm(self.root,self.data,"A","wrong","Visible title")

    def test_png_validation(self):
        self.assertEqual(s.png_size(png()),(1,1))
        for value in (b"not png",png()[:-1],png()[:33]+b"junk"):
            with self.assertRaises(ValueError):
                s.png_size(value)

    def test_android_capture_command(self):
        with patch("screenshots.subprocess.run") as run:
            run.return_value.stdout=png()
            self.assertEqual(s.capture_device("android","serial"),png())
            self.assertEqual(run.call_args.args[0],["adb","-s","serial","exec-out","screencap","-p"])

    def test_html_parsing(self):
        (self.root/"app-map.html").write_text("const DATA = "+json.dumps(self.data)+"; const SHOTS = {};",encoding="utf-8")
        self.assertEqual(s.read_html(self.root),self.data)


if __name__ == "__main__":
    unittest.main()
