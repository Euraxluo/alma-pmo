"""Swarm rework and review lifecycle using an isolated project and fake Alma."""
from pathlib import Path

import test_reserve_parent
from test_reserve_parent import CANDIDATE, project


class SwarmReworkCase(test_reserve_parent.ParentHarness):
    def setUp(self):
        super().setUp()
        self.addCleanup(self.tmp.cleanup)

    def swarm_parent(self, team=True):
        self.started()
        data = self.read()
        parent = data["runs"][0]
        parent.update(executor="swarm", members=["alpha", "beta"], squad=None)
        if team:
            parent["team"] = {"id": "sw_original"}
        project.save(self.root, data)
        self.mock("native.team_report", lambda *args, **kwargs: None)
        return parent

    def rejected_parent(self, team=True):
        parent = self.swarm_parent(team)
        self.run_main(["review", "--run", "R0001", "--brief", "旧评审"])
        self.run_main(["reject", "--run", "R0002", "--head", CANDIDATE, "--evidence", "验收 FAIL"])
        return parent

    def test_rejected_swarm_reuses_team_session_and_can_be_reviewed(self):
        parent = self.rejected_parent()
        fix = self.run_main(["rework", "--run", "R0001", "--brief", "返工"])["run"]
        for field in ("cardId", "members", "treeId", "branch", "paneId", "session", "team"):
            self.assertEqual(fix[field], parent[field], field)
        self.assertEqual((fix["executor"], fix["reworkOf"]), ("swarm", "R0001"))
        message = project.worker_message(self.read(), fix)
        self.assertIn("继续使用原 Swarm", message)
        self.assertIn("不要新建 Swarm", message)
        self.heads[str(Path(fix["worktree"]).resolve())] = "d" * 40
        review = self.run_main(["review", "--run", fix["id"], "--brief", "新评审"])["run"]
        self.assertEqual(review["reviewOf"], fix["id"])

    def test_missing_coordinator_cannot_start_replacement(self):
        self.rejected_parent()
        self.mock("native.observe", lambda *args: ("missing", {}))
        with self.assertRaisesRegex(ValueError, "必须复用原协调者会话"):
            self.run_main(["rework", "--run", "R0001", "--brief", "返工"])

    def test_unbound_team_is_optional(self):
        self.rejected_parent(team=False)
        fix = self.run_main(["rework", "--run", "R0001", "--brief", "返工"])["run"]
        self.assertFalse(fix.get("team"))

    def test_cancelled_old_review_does_not_conflict(self):
        self.swarm_parent()
        self.run_main(["review", "--run", "R0001", "--brief", "旧评审"])
        data = self.read()
        data["runs"][1]["state"] = "cancelled"
        data["runs"][0]["state"] = "running"
        project.save(self.root, data)
        review = self.run_main(["review", "--run", "R0001", "--brief", "不同的新评审"])["run"]
        self.assertEqual((review["reviewOf"], review["id"]), ("R0001", "R0003"))

    def test_rejected_old_review_does_not_conflict(self):
        self.rejected_parent()
        data = self.read()
        data["runs"][0]["state"] = "running"
        project.save(self.root, data)
        review = self.run_main(["review", "--run", "R0001", "--brief", "新评审"])["run"]
        self.assertEqual((review["reviewOf"], review["id"]), ("R0001", "R0003"))

    def test_active_review_blocks_rework(self):
        self.swarm_parent()
        self.run_main(["review", "--run", "R0001", "--brief", "评审"])
        data = self.read()
        data["runs"][0]["state"] = "changes_requested"
        project.save(self.root, data)
        with self.assertRaisesRegex(ValueError, "仍有活动评审"):
            self.run_main(["rework", "--run", "R0001", "--brief", "返工"])

    def test_running_swarm_cannot_rework(self):
        self.swarm_parent()
        with self.assertRaisesRegex(ValueError, "仅可从已退回的冻结候选返工"):
            self.run_main(["rework", "--run", "R0001", "--brief", "返工"])

    def test_legion_rework_and_swarm_continue_rejected(self):
        self.swarm_parent()
        with self.assertRaisesRegex(ValueError, "团队任务请先"):
            self.run_main(["continue", "--run", "R0001", "--brief", "继续"])
        data = self.read()
        data["runs"][0]["executor"] = "legion"
        project.save(self.root, data)
        with self.assertRaisesRegex(ValueError, "团队任务请先"):
            self.run_main(["rework", "--run", "R0001", "--brief", "返工"])

    def test_review_rejects_changes_requested_parent(self):
        self.rejected_parent()
        with self.assertRaisesRegex(ValueError, "需要已提交的开发候选"):
            self.run_main(["review", "--run", "R0001", "--brief", "新评审"])
