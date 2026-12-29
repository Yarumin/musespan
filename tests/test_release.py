# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Yarumin
import tempfile
import unittest
from pathlib import Path
from bridge import Bridge, VERSION
class ReleaseTests(unittest.TestCase):
    def test_version(self):
        self.assertEqual(VERSION,"1.1.0")
        root=Path(__file__).resolve().parents[1]
        for name in ("pyproject.toml","README.md","README-fa.md","GUIDE-fa.md","HOOK_AND_CRON-fa.md","AGENT_PROTOCOL.md","BROKER_PROTOCOL.md","CHANGELOG.md"):
            path=root/name
            if path.exists():
                self.assertIn(VERSION,path.read_text(encoding="utf-8"),name)
    def test_brand_is_nodbird(self):
        root=Path(__file__).resolve().parents[1]
        for name in ("bridge.py","ui_text.py","pyproject.toml","README.md",
                     "README-fa.md","AGENT_PROTOCOL.md","GUIDE.md",
                     "GUIDE-fa.md","INSTALL.md","hooks/telegram-bridge-wake.sh"):
            text=(root/name).read_text(encoding="utf-8")
            self.assertNotIn("MuseSpan",text,name)
            self.assertNotIn("musespan",text,name)
        self.assertIn("github.com/Yarumin/nodbird",
                      (root/"ui_text.py").read_text(encoding="utf-8"))
    def test_lanes(self):
        self.assertEqual(Bridge.lane_for_record({"tier":"owner_private","sender_role":"owner"}),"fast")
        self.assertEqual(Bridge.lane_for_record({"tier":"group_public","sender_role":"ordinary"}),"social")
        self.assertEqual(Bridge.lane_for_record({"tier":"owner_private","mode":"deep_work"}),"heavy")
    def test_indirect_hostility(self):
        self.assertEqual(Bridge.classify_mode("بهت میخندم، ضایع شدی"),"hostile")
    def test_doctor_reports_without_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge=Bridge(Path(tmp))
            result=bridge.doctor()
            self.assertEqual(result["version"],"1.1.0")
            self.assertIn(result["overall"],("ok","warn","fail"))
            names={c["check"] for c in result["checks"]}
            self.assertTrue({"python","protocol","state_integrity","listener","queue"} <= names)
            self.assertNotIn("owner_user_id",str(result))
    def test_claim_fencing_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge=Bridge(Path(tmp))
            claimed=bridge._claim_records(["rec-1","rec-2"])
            self.assertEqual(set(claimed),{"rec-1","rec-2"})
            token=claimed["rec-1"]
            self.assertEqual(token,claimed["rec-2"])
            bridge._verify_claim(["rec-1"],token)
            bridge._verify_claim(["rec-1"],None)  # legacy agents still work
            with self.assertRaises(ValueError):
                bridge._verify_claim(["rec-1"],"wrong-token")
            with self.assertRaises(ValueError):
                bridge.renew_claims(["rec-1"],claim_token="wrong-token")
            renewed=bridge.renew_claims(["rec-1"],claim_token=token)
            self.assertTrue(renewed["ok"])
            bridge._verify_claim(["rec-1"],token)
            # A second worker cannot claim the same record.
            self.assertEqual(bridge._claim_records(["rec-1"]),{})
if __name__=="__main__": unittest.main()
