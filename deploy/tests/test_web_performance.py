from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest
from deploy.tools import cam_web_performance as edge


class SiteTest(unittest.TestCase):
    def setUp(self):
        self.source = edge.ROOT.joinpath("infrastructure/nginx/creative-asset-manager.conf").read_text()

    def test_only_read_routes_move(self):
        out = edge.transform(self.source)
        self.assertIn("~^GET:",out)
        self.assertNotIn("non_idempotent",out)
        self.assertIn("proxy_next_upstream error;",out)
        self.assertEqual(out.count("gzip_types"),1)
        self.assertEqual(out.count("proxy_request_buffering off"),self.source.count("proxy_request_buffering off"))
        for h in ("Content-Security-Policy", "X-Forwarded-For", "X-Real-IP", "Strict-Transport-Security"):
            self.assertEqual([l for l in self.source.splitlines() if h in l],[l for l in out.splitlines() if h in l])

    def test_fail_closed_on_drift_or_duplicate(self):
        for text in ("",self.source + edge.OLD,edge.transform(self.source)):
            with self.assertRaises(ValueError):
                edge.transform(text)

    def test_rollback_if_validation_fails(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp).joinpath("site.conf")
            p.write_text(self.source)
            with patch.object(edge, "run",side_effect=[RuntimeError(),None,None]):
                with self.assertRaises(RuntimeError):
                    edge.activate(p,self.source,edge.transform(self.source))
            self.assertEqual(p.read_text(),self.source)
