import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deploy.tools import cam_jenca_profile as profile


class JencaServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.units = Path(tmp.name)
        source = self.units / "creative-asset-manager-api.service.d"
        source.mkdir()
        self.config = source / profile.PROFILE
        self.target = self.units / (profile.SERVICE + ".d") / profile.PROFILE

    def test_only_one_reviewed_link_no_config_copy(self):
        self.config.write_text('[Service]\nEnvironment="CAM_JENCA_MODE=first"\n')
        with patch.object(profile, "trusted"):
            profile.configure(self.units)
            profile.configure(self.units)
        self.assertTrue(self.target.is_symlink())
        self.assertEqual(self.target.readlink(), self.config)

    def test_no_profile_does_not_enable_generation(self):
        profile.configure(self.units)
        self.assertFalse(self.target.exists())

    def test_no_arbitrary_settings(self):
        for setting in ["ExecStart=another", "Environment=UNRELATED=yes",
                        "Environment=CAM_JENCA_MODE=first OTHER=yes"]:
            self.config.write_text("[Service]\n" + setting)
            with patch.object(profile, "trusted"), self.assertRaises(ValueError):
                profile.configure(self.units)
            self.assertFalse(self.target.exists())

    def test_reject_writable_settings_and_symlinks(self):
        self.config.touch(mode=0o666)
        self.config.chmod(0o666)
        with self.assertRaises(ValueError):
            profile.configure(self.units)
        self.config.unlink()
        self.config.symlink_to(self.units)
        with self.assertRaises(ValueError):
            profile.configure(self.units)

    def test_reject_conflict(self):
        self.config.write_text("[Service]\nEnvironment=CAM_JENCA_MODE=first")
        self.target.parent.mkdir()
        self.target.symlink_to(self.units)
        with patch.object(profile, "trusted"), self.assertRaises(ValueError):
            profile.configure(self.units)
        self.assertEqual(self.target.readlink(), self.units)

    def test_batch_has_separate_process_and_limits(self):
        directory = Path(__file__).resolve().parents[1] / "systemd"
        api = (directory / "creative-asset-manager-api.service").read_text()
        service = (directory / profile.SERVICE).read_text()
        for line in api.splitlines():
            if line.startswith(("Protect", "Private", "Restrict", "NoNewPrivileges", "User=", "Group=")):
                self.assertIn(line, service)
        for expected in ("-m app.operations.jenca_supervisor", "MemoryMax=2G", "KillMode=mixed",
                         "MemoryHigh=1792M", "TasksMax=256"):
            self.assertIn(expected, service)
        self.assertNotIn("uvicorn", service)
        self.assertNotIn("CAM_JENCA_PAID_ENABLED", service)
