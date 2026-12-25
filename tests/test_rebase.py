"""rebase --run 对「同仓其他任务集成后推进集成分支」的重锚（FEEDBACK 2026-12-25 anchor-drift-by-integration）。
全部 mock，不调用真实 alma board。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_intake as base  # noqa: E402
import test_reserve_parent as parent_tests  # noqa: E402
import project  # noqa: E402

NEW_ANCHOR = "e" * 40
NEW_TASK = "d" * 40


class RebaseCase(parent_tests.ParentHarness):
    def setUp(self):
        super().setUp()
        self.data["repos"]["skill"].update(external=True, branch="main")
        project.save(self.root, self.data)
        inner = self.fake_git
        self.conflict = False
        self.git_calls = []

        def fake_git(path, *args, raw=False):
            self.git_calls.append((str(Path(path).resolve()), args))
            if args[:2] == ("rev-parse", "HEAD"):
                return self.heads.get(str(Path(path).resolve()), base.REPO_HEAD)
            if args[:2] == ("worktree", "add"):
                self.heads[str(Path(args[args.index("-b") + 2]).resolve())] = args[args.index("-b") + 3]
            if args[:1] == ("rebase",) and "--onto" in args:
                if self.conflict:
                    self.in_conflict = True
                    raise ValueError("CONFLICT (content): Merge conflict in scripts/x.py")
                self.heads[str(Path(path))] = NEW_TASK
                return ""
            if args[:1] == ("rebase",) and "--abort" in args:
                self.aborted = True
                self.in_conflict = False
                return ""
            if args[:1] == ("status",) and self.in_conflict:
                return "UU scripts/x.py\n" if raw else "UU scripts/x.py"
            if args[:1] == ("diff",):
                return ""
            if args[:2] == ("rev-parse", "--git-dir"):
                return str(self.repo / ".git")
            if args[:1] == ("merge-base",) and self.ancestor_fails and args[-2] == self.stale_pair[0]:
                raise ValueError("not ancestor")
            return inner(path, *args, raw=raw)

        self.ancestor_fails = False
        self.stale_pair = (base.REPO_HEAD, NEW_ANCHOR)  # rebase 前置：旧锚点必须是集成分支祖先
        self.aborted = False
        self.in_conflict = False
        self.mock("project.git", fake_git)
        self.mock("native.git", fake_git)

    def buried(self):
        """R0001 基于 REPO_HEAD 完成候选；之后同仓另一任务集成，根检出与 integratedHead 推进到 NEW_ANCHOR。"""
        run = self.started()
        self.bury()
        return run

    def bury(self):
        self.advance(NEW_ANCHOR)
        data = self.read()
        data["runs"][0].update(head=parent_tests.CANDIDATE, receipt=dict(verdict="PASS", digest="old"))
        project.save(self.root, data)

    def repo_calls(self, *prefix):
        return [c for c in self.git_calls if c[0] == str(self.repo.resolve()) and c[1][:len(prefix)] == prefix]

    # 1) 集成推进后：review 被拒且指引 rebase；rebase 成功、换基线、作废回执；随后 review 走新基线
    def test_integration_advance_can_rebase_then_review(self):
        run = self.buried()
        with self.assertRaisesRegex(ValueError, "rebase --run R0001"):
            self.run_main(["review", "--run", "R0001", "--brief", "评审"])
        report = self.run_main(["rebase", "--run", "R0001"])
        self.assertEqual((report["rebased"], report["anchor"], report["taskHead"], report["requiresReview"]),
                         (True, NEW_ANCHOR, NEW_TASK, True))
        stored = self.read()["runs"][0]
        self.assertEqual((stored["base"], stored["integrationBase"]), (NEW_ANCHOR, NEW_ANCHOR))
        self.assertEqual((stored["state"], stored["stage"]), ("running", "attached"))
        self.assertNotIn("receipt", stored)
        self.assertNotIn("head", stored)
        self.assertEqual(stored["rebased"][0]["fromAnchor"], base.REPO_HEAD)
        onto = [c for c in self.git_calls if c[1] == ("rebase", "--onto", NEW_ANCHOR, base.REPO_HEAD)]
        self.assertEqual([c[0] for c in onto], [str(Path(stored["worktree"]).resolve())])
        review = self.run_main(["review", "--run", "R0001", "--brief", "评审"])["run"]
        self.assertEqual((review["id"], review["reviewOf"], review["base"]), ("R0002", "R0001", NEW_TASK))
        self.assertEqual(self.read()["runs"][0]["state"], "waiting_review")

    # 2) 用户自行 commit（integratedHead 仍是旧锚点）照旧可 rebase
    def test_user_commit_drift_still_rebases(self):
        self.buried()
        data = self.read()
        data["repos"]["skill"]["integratedHead"] = base.REPO_HEAD  # 只有根检出 HEAD 前进
        project.save(self.root, data)
        report = self.run_main(["rebase", "--run", "R0001"])
        self.assertTrue(report["rebased"])
        self.assertEqual(self.read()["repos"]["skill"]["integratedHead"], NEW_ANCHOR)

    # 3) 未漂移拒绝；集成分支倒退/分叉拒绝
    def test_no_drift_and_non_ff_anchor_rejected(self):
        self.started()
        with self.assertRaisesRegex(ValueError, "锚点未漂移"):
            self.run_main(["rebase", "--run", "R0001"])
        self.bury()
        self.ancestor_fails = True
        with self.assertRaises(ValueError):
            self.run_main(["rebase", "--run", "R0001"])
        self.assertEqual(self.read()["runs"][0]["integrationBase"], base.REPO_HEAD)

    # 2b) 评审 Run 不是重锚对象
    def test_review_run_cannot_rebase(self):
        self.started()
        self.run_main(["review", "--run", "R0001", "--brief", "评审"])
        self.heads.update({str(self.repo): NEW_ANCHOR, str(self.repo.resolve()): NEW_ANCHOR})
        with self.assertRaisesRegex(ValueError, "评审 Run"):
            self.run_main(["rebase", "--run", "R0002"])
        self.assertEqual(self.repo_calls("rebase"), [])

    def test_active_review_blocks_rebase(self):
        self.started()
        self.run_main(["review", "--run", "R0001", "--brief", "评审"])
        self.bury()
        self.assertEqual(self.read()["runs"][0]["state"], "waiting_review")
        with self.assertRaisesRegex(ValueError, "先 cancel 活动评审"):
            self.run_main(["rebase", "--run", "R0001"])
        self.assertEqual(self.repo_calls("rebase"), [])

    # 冲突照旧 abort 并校验回原状
    def test_conflict_aborts_and_restores(self):
        self.buried()
        before = self.read()["runs"][0]
        self.conflict = True
        with self.assertRaisesRegex(ValueError, "rebase 冲突已撤回.*scripts/x.py"):
            self.run_main(["rebase", "--run", "R0001"])
        self.assertTrue(self.aborted)
        aborts = [c for c in self.git_calls if c[1] == ("rebase", "--abort")]
        self.assertEqual([c[0] for c in aborts], [str(Path(before["worktree"]).resolve())])
        self.assertEqual(self.read()["runs"][0], before)

    # 被退回（changes_requested）的候选被掩埋后也能重锚并 rework
    def test_changes_requested_candidate_rebases_and_reworks(self):
        self.buried()
        data = self.read()
        data["runs"][0]["state"] = "changes_requested"
        project.save(self.root, data)
        self.run_main(["rebase", "--run", "R0001"])
        self.assertEqual(self.read()["runs"][0]["head"], NEW_TASK)
        rework = self.run_main(["rework", "--run", "R0001", "--brief", "返工"])["run"]
        self.assertEqual((rework["id"], rework["reworkOf"]), ("R0002", "R0001"))

    # finish 的 merge-base 失败给出指引
    def test_finish_without_integrate_guides_rebase(self):
        run = self.buried()
        # 直接造出已通过的独立评审（评审已 accepted），实现 Run 再次 finish 时 merge-base 失败
        data = self.read()
        run = data["runs"][0]
        self.heads[str(Path(run["worktree"]).resolve())] = parent_tests.CANDIDATE
        review = dict(id="R0002", task="F001.T01", action="review", brief="评审", kind="review", agent="pi",
                      state="accepted", stage="attached", mode="single", executor="direct", members=[], scope=[],
                      gate="git", writer=False, workspaceId="hc:1", workspaceFolder=str(self.repo), repo=str(self.repo),
                      treeId="R0002", worktree=str(self.root / ".worktrees/skill/R0002"), branch="task/F001.T01/R0002",
                      base=parent_tests.CANDIDATE, integrationBase=base.REPO_HEAD, reviewOf="R0001",
                      paneId="p_review", head=parent_tests.CANDIDATE, receipt=dict(verdict="PASS", agentSessionId="s_review"),
                      session=dict(agentSessionId="s_review"), cardId=None, started="2026-01-01T00:00:00+00:00")
        run.update(reviewId="R0002", session=dict(agentSessionId="s_p1"), head=parent_tests.CANDIDATE,
                   receipt=dict(verdict="PASS", digest="d", agentSessionId="s_p1"))  # 与 native.receipt mock 一致

        review["title"] = "[F001.T01][review R0002] 标题"
        item = base.card_item("c_review", review["title"], column="done", cwd=review["worktree"],
                              chat=dict(paneId="p_review", workspaceId="hc:1"))
        item["workspace"] = "hc:1"
        self.board.cards.append(item)
        review["cardId"] = "c_review"
        data["runs"].append(review)
        project.save(self.root, data)
        self.stale_pair = (NEW_ANCHOR, parent_tests.CANDIDATE)  # finish：集成分支须是候选祖先
        self.ancestor_fails = True  # merge-base(集成分支 HEAD, 候选) 失败：候选基于旧锚点
        self.mock("native.receipt", lambda run, card, live, session, head: dict(
            verdict="PASS", digest="d", gateError=None, agentSessionId=session["agentSessionId"]))
        with self.assertRaisesRegex(ValueError, "rebase --run R0001"):
            self.run_main(["finish", "--run", "R0001", "--head", parent_tests.CANDIDATE, "--evidence", "验收通过"])

    # P0-2d：根检出 HEAD 已等于候选（--copy pop 冲突后 ff 已完成）时不算 stale
    def test_root_head_at_candidate_is_not_stale(self):
        self.buried()
        self.advance(parent_tests.CANDIDATE)               # ff 已把根检出推进到候选
        data = self.read()
        data["repos"]["skill"]["integratedHead"] = parent_tests.CANDIDATE
        project.save(self.root, data)
        self.assertFalse(project.stale_base(self.read()["runs"][0], self.read()))
        report = self.run_main(["status", "--run", "R0001"])
        self.assertFalse(any("候选基于旧锚点" in e[1] for e in report["errors"]), report["errors"])

    def test_root_head_behind_candidate_is_still_stale(self):
        self.buried()                                      # HEAD=NEW_ANCHOR != 候选，锚点落后
        run = self.read()["runs"][0]
        self.assertNotEqual(run["integrationBase"], NEW_ANCHOR)
        self.assertTrue(project.stale_base(run, self.read()))

    def test_status_reports_stale_base(self):
        self.buried()
        report = self.run_main(["status", "--run", "R0001"])
        self.assertTrue(any("rebase --run R0001" in e[1] for e in report["errors"]), report["errors"])


if __name__ == "__main__":
    unittest.main()
