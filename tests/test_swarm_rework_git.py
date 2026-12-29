"""Exercise the rework lifecycle with real Git in a temporary HOME and project."""
import os
import shutil
import subprocess
import unittest
from pathlib import Path

from test_reserve_parent import project
from test_intake import IntakeMixin
import native

REAL_GIT = native.git


class SwarmReworkGitCase(IntakeMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(self.tmp.cleanup)
        home = self.root / "home"
        home.mkdir()
        self.stack.enter_context(unittest.mock.patch.dict(os.environ, {
            "HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
        }))
        shutil.rmtree(self.repo / ".git")
        self.git("init", "-q", "-b", "main")
        (self.repo / "scripts").mkdir()
        (self.repo / "scripts" / "change.txt").write_text("base\n")
        self.git("add", "scripts/change.txt")
        self.git("commit", "-qm", "base")
        data = self.read()
        data["repos"]["skill"]["integratedHead"] = self.git("rev-parse", "HEAD")
        project.save(self.root, data)
        self.mock("project.git", REAL_GIT)
        self.mock("native.git", REAL_GIT)
        self.mock("native.observe", lambda run, card, spaces: ("idle", dict(
            agentSessionId="s_" + (run.get("paneId") or "p1"), paneId=run.get("paneId") or "p1", agent=run["agent"])))
        self.mock("native.team_report", lambda *args, **kwargs: None)
        self.mock("native.receipt", lambda run, card, live, session, head:
                  dict(verdict="FAIL" if run.get("reviewOf") else "PASS", digest="d", gateError=None))
        seen = set()
        inner = self.board.alma
        def alma(*args):
            out = inner(*args)
            if args[:2] == ("board", "send"):
                next(c for c in self.board.cards if c["id"] == args[2])["history"].append({"after": "sent"})
            if args[:2] == ("board", "run"):
                card = next(c for c in self.board.cards if c["id"] == args[2])
                if card["id"] not in seen:
                    card["chat"]["paneId"] = "p_%d" % (len(seen) + 1)
                    seen.add(card["id"])
            return out
        self.mock("project.alma", alma)
        self.mock("native.alma", alma)

    def git(self, *args, cwd=None):
        return subprocess.check_output(["git", *args], cwd=cwd or self.repo, text=True).strip()

    def test_real_git_swarm_reject_rework_review(self):
        self.run_main(["card", "--task", "F001.T01", "--repo", "skill", "--title", "标题 Title",
                       "--brief", "原始需求旧文本", "--scope", "scripts"])
        parent = self.run_main(["start", "--task", "F001.T01", "--repo", "skill", "--title", "标题 Title",
                                "--brief", "开发", "--scope", "scripts", "--executor", "swarm",
                                "--members", "alpha,beta"])["run"]
        self.assertIn("## 原始需求\n原始需求旧文本", project.worker_message(self.read(), parent))
        data = self.read()
        data["runs"][0]["team"] = {"id": "sw_original"}
        project.save(self.root, data)
        tree = Path(parent["worktree"])
        (tree / "scripts/change.txt").write_text("candidate\n")
        self.git("add", "scripts/change.txt", cwd=tree)
        self.git("commit", "-qm", "candidate", cwd=tree)
        candidate = self.git("rev-parse", "HEAD", cwd=tree)
        next(c for c in self.board.cards if c["id"] == parent["cardId"])["column"] = "review"
        review = self.run_main(["review", "--run", parent["id"], "--brief", "旧评审"])["run"]
        self.run_main(["reject", "--run", review["id"], "--head", candidate, "--evidence", "验收 FAIL"])
        fix = self.run_main(["rework", "--run", parent["id"], "--brief", "返工：修 X"])["run"]
        message = project.worker_message(self.read(), fix)
        self.assertIn("## 原始需求\n返工：修 X", message)
        self.assertNotIn("原始需求旧文本", message)
        self.assertIn("sw_original", message)
        with self.assertRaisesRegex(ValueError, "返工必须有新提交"):
            self.run_main(["review", "--run", fix["id"], "--brief", "新评审"])
        self.assertEqual((fix["treeId"], fix["branch"], fix["paneId"], fix["team"]),
                         (parent["treeId"], parent["branch"], parent["paneId"], {"id": "sw_original"}))
        (tree / "scripts/change.txt").write_text("fixed\n")
        self.git("add", "scripts/change.txt", cwd=tree)
        self.git("commit", "-qm", "fix", cwd=tree)
        new_review = self.run_main(["review", "--run", fix["id"], "--brief", "新评审"])["run"]
        self.assertEqual(new_review["reviewOf"], fix["id"])
        self.assertEqual(self.read()["runs"][1]["state"], "rejected")
