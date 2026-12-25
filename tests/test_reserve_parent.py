"""reserve() parent 分支（review/continue/rework）回归：intake 在 parent 路径未绑定（R0003 现场 UnboundLocalError）。
全部 mock，不调用真实 alma board。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import project  # noqa: E402
import test_intake as base  # noqa: E402

CANDIDATE = "c" * 40


class ParentHarness(base.IntakeCase):
    """start 出一个 running 的实现 Run（含续卡/评审 Pane、回执 mock）；供 parent 分支与 rebase 测试共用，本身无用例。"""
    def setUp(self):
        super().setUp()
        self.heads = {}
        inner = self.fake_git
        self.pending = {}

        def fake_git(path, *args, raw=False):
            if args[:2] == ("rev-parse", "HEAD"):
                # worktree add <base> 之后新树 HEAD 即 base
                return self.heads.get(str(Path(path).resolve()),
                                      self.pending.get(str(Path(path).resolve()), base.REPO_HEAD))
                return self.heads.get(str(Path(path).resolve()), base.REPO_HEAD)
            if args[:2] == ("worktree", "add"):
                self.pending[str(Path(args[args.index("-b") + 2]).resolve())] = args[args.index("-b") + 3]
            return inner(path, *args, raw=raw)

        self.mock("project.git", fake_git)
        self.mock("native.git", fake_git)
        # review 是独立 Pane；其余沿用原会话（续卡复用）
        self.mock("native.observe", lambda run, card, spaces: ("idle", dict(
            agentSessionId="s_" + (run.get("paneId") or "p1"), paneId=run.get("paneId") or "p1", agent=run["agent"])))

    def started(self):
        report = self.run_main(["start", "--task", "F001.T01", "--repo", "skill", "--title", "标题 Title", "--brief", "开发",
                                "--scope", "scripts"])
        self.assertEqual(report["run"]["id"], "R0001")
        parent = self.read()["runs"][0]
        self.assertEqual(parent["state"], "running")
        self.heads[str(Path(parent["worktree"]).resolve())] = CANDIDATE
        next(c for c in self.board.cards if c["id"] == parent["cardId"])["column"] = "review"
        self.seen = set()
        inner_alma = self.board.alma

        def alma(*args):
            out = inner_alma(*args)
            if args[:2] == ("board", "send"):  # 续卡会话历史增长，视为派工回执
                next(c for c in self.board.cards if c["id"] == args[2])["history"].append({"after": "sent"})
            if args[:2] == ("board", "run"):  # 新开的 Pane 不能与开发 Pane 相同
                target = next(c for c in self.board.cards if c["id"] == args[2])
                if target["id"] not in self.seen:
                    target["chat"]["paneId"] = "p_%d" % (len(self.seen) + 1)
                    self.seen.add(target["id"])
            return out

        self.mock("project.alma", alma)
        self.mock("native.alma", alma)
        # 评审 Run 的回执为 FAIL（reject 门禁要求），实现 Run 的回执为 PASS
        self.mock("native.receipt", lambda run, card, live, session, head:
                  dict(verdict="FAIL" if run.get("reviewOf") else "PASS", digest="d", gateError=None))
        return parent

    def advance(self, anchor):
        """同仓其他任务 finish --integrate：根检出 HEAD 与 integratedHead 一起推进到 anchor。"""
        self.heads.update({str(self.repo): anchor, str(self.repo.resolve()): anchor})
        data = self.read()
        data["repos"]["skill"]["integratedHead"] = anchor
        project.save(self.root, data)


class ReserveParentCase(ParentHarness):
    def check_parent(self, action, expect_review):
        parent = self.started()
        report = self.run_main([action, "--run", "R0001", "--brief", "下一轮"])
        data = self.read()
        run = report["run"]
        self.assertEqual(run["id"], "R0002")
        self.assertEqual(run["previous"], "R0001")
        self.assertNotIn("intakeCard", run)
        task = data["tasks"]["F001.T01"]
        if expect_review:
            self.assertEqual(run["reviewOf"], "R0001")
            self.assertEqual((task["current"], task["first"]), ("R0001", "R0001"))
        else:
            self.assertEqual(task["current"], "R0002")
            self.assertEqual(task["cardId"], parent["cardId"])
        self.assertNotIn("dispatchBrief", task.get("intake", {}))
        stored = next(r for r in data["runs"] if r["id"] == "R0001")
        if expect_review:
            self.assertEqual((stored["state"], stored["head"]), ("waiting_review", CANDIDATE))  # 候选已冻结
        else:
            self.assertEqual(stored["state"], "superseded")

    def test_review_on_parent_run(self):
        self.check_parent("review", True)

    def test_continue_on_parent_run(self):
        self.check_parent("continue", False)

    def test_rework_on_parent_run(self):
        # start → review → reject(评审 FAIL) → rework，全程命中 reserve() parent 分支
        self.started()
        review = self.run_main(["review", "--run", "R0001", "--brief", "评审"])["run"]
        self.assertEqual((review["id"], review["reviewOf"]), ("R0002", "R0001"))
        result = self.run_main(["reject", "--run", "R0002", "--head", CANDIDATE, "--evidence", "验收 FAIL"])
        self.assertEqual(result["rejected"], "R0002")
        data = self.read()
        self.assertEqual(next(r for r in data["runs"] if r["id"] == "R0001")["state"], "changes_requested")
        rework = self.run_main(["rework", "--run", "R0001", "--brief", "返工修复"])["run"]
        data = self.read()
        self.assertEqual(rework["id"], "R0003")
        self.assertEqual((rework["previous"], rework["reworkOf"]), ("R0001", "R0001"))
        self.assertNotIn("intakeCard", rework)
        task = data["tasks"]["F001.T01"]
        self.assertEqual(task["current"], "R0003")
        self.assertEqual(task["cardId"], rework["cardId"])
        self.assertNotIn("dispatchBrief", task.get("intake", {}))
        self.assertEqual(task["failures"], 1)  # 仅 blocked（连续三次退回）时 rework 才重置计数


if __name__ == "__main__":
    unittest.main()
