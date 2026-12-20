"""No use of the user's real desktop, screen or application launcher."""
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from openfish import computer as c


class FileTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.roots = {"桌面": self.folder}

    def op(self, action, path, **kwargs):
        a = c.Files(action=action,path=path,**kwargs)
        return c.handle_files(self.roots,a,c.handle_files(self.roots,a))

    def test_new_copy_rename_recover_and_unicode(self):
        self.op("mkdir","桌面/计划")
        self.op("write","桌面/行李.txt",text="带上蓝色杯子 🐟")
        self.op("copy","桌面/行李.txt",destination="桌面/计划/行李.txt")
        self.op("move","桌面/计划/行李.txt",destination="桌面/计划/清单.txt")
        self.assertEqual(self.op("read","桌面/计划/清单.txt")["text"],"带上蓝色杯子 🐟")
        self.op("recycle","桌面/计划/清单.txt")
        self.assertTrue((self.folder/"行李.txt").exists())
        self.assertTrue((self.folder/c.BINS/"清单.txt").exists())
        self.op("move",f"桌面/{c.BINS}/清单.txt",destination="桌面/计划/恢复.txt")
        self.assertTrue((self.folder/"计划/恢复.txt").is_file())

    def test_paths_and_sensitive_names(self):
        for raw in ("桌面/../x.txt","桌面/CON.txt","桌面/foo:x.txt","桌面/密钥.txt","桌面/.env",
                    "桌面/file.txt ","C:/Windows/test.txt",r"\\host\share\test.txt",
                    "桌面/x.cmd","桌面/x.exe","桌面/NUL.md","桌面/路径\u202e.txt","桌面/A~1.txt"):
            with self.subTest(raw=raw),self.assertRaises((c.Denied,OSError)):
                self.op("write",raw,text="x")
        (self.folder/"apikey.txt").write_text("test")
        (self.folder/"普通.txt").write_text("test")
        self.assertEqual(self.op("list","桌面")["entries"],["普通.txt"])
        with self.assertRaises(c.Denied):
            self.op("write","桌面/普通.txt",text="覆写")
        self.assertEqual((self.folder/"普通.txt").read_text(),"test")

    def test_stale_file_or_new_destination_refused(self):
        src = self.folder/"one.txt"
        src.write_text("123")
        a = c.Files(action="move",path="桌面/one.txt",destination="桌面/two.txt")
        plan = c.handle_files(self.roots,a)
        src.write_text("modified!")
        with self.assertRaises(c.Denied):
            c.handle_files(self.roots,a,plan)
        plan = c.handle_files(self.roots,a)
        (self.folder/"two.txt").write_text("existing")
        with self.assertRaises(c.Denied):
            c.handle_files(self.roots,a,plan)
        self.assertTrue(src.exists())

    def test_hard_link_denied(self):
        src = self.folder/"x.txt"
        src.write_text("abc")
        (self.folder/"y.txt").hardlink_to(src)
        with self.assertRaises(c.Denied):
            self.op("read","桌面/y.txt")

