"""sync_pmo_setup.py --check：用临时 HOME + 假 alma CLI 跑通，不碰真实 ~/.config/alma。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"

# 假 alma：只实现 sync 用到的 bot show；SOUL 来自 ~/.config/alma/fake-soul.md，路由块写在 ~/.config/alma/SOUL.md
FAKE_ALMA = r"""#!/bin/sh
case "$1 $2" in
  "bot show")
    if [ -f "$HOME/.config/alma/bot.json" ]; then
      cat "$HOME/.config/alma/bot.json"
    else
      echo "Error: bot not found" >&2; exit 1
    fi ;;
  *) echo "unexpected: $*" >&2; exit 1 ;;
esac
"""


class SyncCheckCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve()
        bin_dir = self.home / ".local/bin"
        bin_dir.mkdir(parents=True)
        alma = bin_dir / "alma"
        alma.write_text(FAKE_ALMA)
        alma.chmod(0o755)
        self.config = self.home / ".config/alma"
        self.config.mkdir(parents=True)
        manifest = json.loads((SCRIPTS.parent / "manifest.json").read_text(encoding="utf-8"))
        self.soul = (SCRIPTS.parent / manifest["soul_template"]).read_text(encoding="utf-8").strip()
        self.routing = (SCRIPTS.parent / manifest["routing_template"]).read_text(encoding="utf-8").strip()
        self.manifest = manifest

    def write_bot(self, soul):
        (self.config / "fake-soul.md").write_text(soul)
        (self.config / "bot.json").write_text(json.dumps(dict(
            id="bot_pmo", slug="pmo", enabled=True, soulPath=str(self.config / "fake-soul.md"))))

    def check(self, *extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ALMA_")}
        env.update(HOME=str(self.home), PATH=str(self.home / ".local/bin") + ":" + os.environ["PATH"])
        return subprocess.run([sys.executable, "-B", str(SCRIPTS / "sync_pmo_setup.py"), "--check", "--json", *extra],
                              capture_output=True, text=True, env=env, cwd=self.tmp.name, timeout=60)

    def test_check_ok_with_synced_temp_home(self):
        self.write_bot(self.soul)
        (self.config / "SOUL.md").write_text("# 全局\n\n" + self.routing + "\n")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual((report["ok"], report["mode"]), (True, "check"))
        self.assertEqual(report["routing"]["path"], str(self.config / "SOUL.md"))
        self.assertEqual((report["routing"]["status"], report["pmo"]["soul_synced"]), ("ok", True))
        self.assertEqual(report["actions"], [], "--check 不得有任何写动作")

    def test_check_reports_drift_without_writing(self):
        self.write_bot("outdated soul")
        (self.config / "SOUL.md").write_text("prefix\n\n" + self.routing + "\n")
        before = (self.config / "SOUL.md").read_text()
        result = self.check()
        self.assertEqual(result.returncode, 1)
        report = json.loads(result.stdout)
        self.assertFalse(report["ok"])
        self.assertFalse(report["pmo"]["soul_synced"])
        self.assertEqual((self.config / "SOUL.md").read_text(), before, "--check 只读")

    def test_check_reports_missing_bot_and_missing_routing(self):
        result = self.check()
        self.assertEqual(result.returncode, 1)
        report = json.loads(result.stdout)
        self.assertFalse(report["ok"])
        self.assertIn("未安装 @pmo Bot", report["error"])
        self.assertFalse((self.config / "SOUL.md").exists())

    def test_routing_template_contains_followup_routing(self):
        self.write_bot(self.soul)
        for needle in ("alma thread search", "controlThread.threadId", "alma thread notify <id>", "bot ask"):
            self.assertIn(needle, self.routing)
        self.assertIn("控制线程链接", self.soul)


if __name__ == "__main__":
    unittest.main()
