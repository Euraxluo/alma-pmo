"""card/start --dry-run 只读预览 与 launch 的 herdr worktree 守卫说明。全部 mock，不调用真实 alma / herdr。"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import project  # noqa: E402
from test_intake import IntakeMixin, REPO_HEAD  # noqa: E402

ARGS = ["--task", "F001.T01", "--repo", "skill", "--title", "预览 Preview", "--brief", "需求", "--scope", "scripts"]
GUARD = ("fatal: herdr guard refused the operation: this workspace is protected "
         "(worktree add is not allowed here)")


class DryRunCase(IntakeMixin, unittest.TestCase):
    dirty = frozenset()

    def fake_git(self, path, *args, raw=False):
        if args[:1] == ("status",) and self.dirty:
            return " M scripts/x.py\0"
        return super().fake_git(path, *args, raw=raw)

    def snapshot(self):
        index = self.root / ".alma/project-runtime.json"
        return (index.read_bytes(), sorted(str(p) for p in (self.root / ".worktrees").rglob("*"))
                if (self.root / ".worktrees").exists() else [], len(self.board.cards))

    def test_start_dry_run_writes_nothing(self):
        before = self.snapshot()
        report = self.run_main(["start", "--dry-run"] + ARGS)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.board.calls, [])
        self.assertEqual(self.board.control_calls, [])  # dry-run 不 ensure_writer：不查/不改控制线程归属
        self.assertEqual(self.read()["runs"], [])

    def test_start_dry_run_report_fields(self):
        report = self.run_main(["start", "--dry-run"] + ARGS)
        for key in ("dryRun", "readOnly", "task", "title", "cardId", "cardMode", "runId", "estimatedRunId", "worktree",
                    "branch", "base", "integrationBase", "scopeCheck", "workspace", "target", "gate", "agent", "lease"):
            self.assertIn(key, report)
        self.assertEqual(report["cardMode"], "create")
        self.assertEqual(report["runId"], "R0001")
        self.assertTrue(report["estimatedRunId"])
        self.assertEqual(report["worktree"], str(self.root / ".worktrees/skill/R0001"))
        self.assertEqual(report["branch"], "task/F001.T01/R0001")
        self.assertEqual((report["base"], report["integrationBase"]), ("a" * 40, "a" * 40))
        self.assertEqual(report["scopeCheck"], dict(ok=True, rootHits=[], siblingHits=[], copy=False,
                                                    suggestCopy=False, blocked=False))
        self.assertEqual(report["workspace"], dict(workspaceId="hc:1", folder=str(self.repo), wouldCreate=False))
        self.assertEqual(report["target"]["cwd"], report["worktree"])
        self.assertEqual((report["gate"], report["agent"]), ("git", "pi"))
        self.assertEqual(report["lease"]["free"], True)
        self.assertEqual(report["copyPreview"], [])

    def test_start_dry_run_after_card_reuses_card(self):
        card = self.run_main(["card", "--task", "F001.T01", "--repo", "skill", "--title", "预览 Preview",
                              "--brief", "需求", "--scope", "scripts"])
        report = self.run_main(["start", "--dry-run"] + ARGS)
        self.assertEqual((report["cardMode"], report["cardId"]), ("reuse", card["card"]))
        self.assertEqual(len(self.board.cards), 1)

    def test_start_dry_run_lists_dirty_scope_and_suggests_copy(self):
        self.dirty = {"scripts/x.py"}
        (self.repo / "scripts").mkdir(exist_ok=True)
        (self.repo / "scripts/x.py").write_text("x\n")
        data = self.read()  # 外部仓：根检出允许带未提交改动（与现场 alma-pmo 一致）
        data["repos"]["skill"].update(external=True, branch="main")
        project.save(self.root, data)
        report = self.run_main(["start", "--dry-run"] + ARGS)
        self.assertFalse(report["scopeCheck"]["ok"])
        self.assertEqual(report["scopeCheck"]["rootHits"], ["scripts/x.py"])
        self.assertTrue(report["scopeCheck"]["suggestCopy"])
        self.assertTrue(report["scopeCheck"]["blocked"])
        self.assertEqual(self.read()["runs"], [])  # 命中脏路径也不写；由真实 start 决定拒绝
        copied = self.run_main(["start", "--dry-run", "--copy"] + ARGS)
        self.assertTrue(copied["scopeCheck"]["copy"])
        self.assertEqual([i["path"] for i in copied["copyPreview"]], ["scripts/x.py"])
        self.assertEqual(len(copied["copyPreview"][0]["sha256"]), 64)
        self.assertEqual(self.snapshot()[0], self.snapshot()[0])

    def test_start_dry_run_estimates_run_id_after_existing_runs(self):
        data = self.read()
        data["runs"].append(dict(id="R0001", task="F002.T01", state="cancelled", stage="attached", writer=False,
                                 kind="test", scope=[], agent="pi", executor="direct", action="start"))
        project.save(self.root, data)
        report = self.run_main(["start", "--dry-run"] + ARGS)
        self.assertEqual(report["runId"], "R0002")

    def test_start_dry_run_rejects_bad_scope_and_foreign_lease_without_writing(self):
        before = self.snapshot()
        with self.assertRaises(ValueError):
            self.run_main(["start", "--dry-run", "--task", "F001.T01", "--repo", "skill", "--title", "预览 Preview",
                           "--brief", "x", "--scope", "/abs/path"])
        data = self.read()
        data["controlThread"] = project.lease_record("t_other", project.current_time())
        project.save(self.root, data)
        with self.assertRaisesRegex(ValueError, "另一 PMO 会话"):
            self.run_main(["start", "--dry-run"] + ARGS)
        data = self.read()
        self.assertEqual(data["controlThread"]["threadId"], "t_other")
        self.assertEqual(data["runs"], [])

    def test_card_dry_run_previews_body_and_writes_nothing(self):
        before = self.snapshot()
        report = self.run_main(["card", "--dry-run", "--task", "F001.T01", "--repo", "skill", "--title", "预览 Preview",
                                "--brief", "需求\n验收\n- 建卡", "--scope", "scripts", "--gate", "http"])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.board.calls, [])
        self.assertEqual(report["title"], "[F001.T01] 预览 Preview")
        self.assertTrue(report["wouldCreate"])
        self.assertEqual(report["conflict"], [])
        self.assertEqual((report["gate"], report["accept"]), ("http", "- 建卡"))
        preview = report["preview"]
        for section in project.CARD_SECTIONS[:5]:
            self.assertIn(section, preview)
        self.assertNotIn(project.RUN_SECTION, preview)

    def test_card_dry_run_reports_same_task_card_conflict(self):
        self.run_main(["card", "--task", "F001.T01", "--repo", "skill", "--title", "预览 Preview", "--brief", "需求"])
        self.board.cards[0]["title"] = "[F001.T01] 别的名 Other"
        data = self.read()
        data["tasks"].clear()
        project.save(self.root, data)
        report = self.run_main(["card", "--dry-run", "--task", "F001.T01", "--repo", "skill", "--title", "预览 Preview",
                                "--brief", "需求"])
        self.assertFalse(report["wouldCreate"])
        self.assertEqual([c["id"] for c in report["conflict"]], ["c_1"])

    def test_dry_run_skips_require_pmo_in_plain_terminal(self):
        """普通线程（无 ALMA_TOOL_CALL_ID）：真实 require_pmo 会拒绝；dry-run 不调用它，照常出报告。"""
        import contextlib
        import io
        import json
        self.stack.enter_context(mock.patch.object(project.native, "require_pmo", side_effect=ValueError("仅允许 @pmo")))
        self.stack.enter_context(mock.patch.dict(os.environ, {"ALMA_TOOL_CALL_ID": "", "ALMA_THREAD_ID": ""}))
        for argv in (["start", "--dry-run"] + ARGS,
                     ["card", "--dry-run", "--task", "F001.T01", "--repo", "skill", "--title", "预览 Preview", "--brief", "需求"]):
            out = io.StringIO()
            with mock.patch.object(sys, "argv", ["project.py", "--path", str(self.root)] + argv), \
                    contextlib.redirect_stdout(out):
                report = project.main()
            self.assertTrue(report["dryRun"])
        # 对照：真实 start 在普通线程下被 require_pmo 拒绝
        with mock.patch.object(sys, "argv", ["project.py", "--path", str(self.root), "start"] + ARGS):
            with self.assertRaisesRegex(ValueError, "仅允许 @pmo"):
                project.main()


class GuardCase(IntakeMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.added = []
        base_git = self.fake_git

        def git(path, *args, raw=False):
            if args[:2] == ("worktree", "add"):
                self.added.append(args)
                raise ValueError(self.failure)
            return base_git(path, *args, raw=raw)
        self.mock("native.git", git)
        self.mock("project.git", git)
        self.failure = GUARD

    def start(self):
        return self.run_main(["start", "--task", "F001.T01", "--repo", "skill", "--title", "守卫 Guard",
                              "--brief", "需求", "--scope", "scripts"])

    def reserved(self):
        return [r for r in self.read()["runs"] if r["state"] == "reserved"]

    def test_herdr_guard_error_becomes_fixed_explanation(self):
        with self.assertRaises(ValueError) as ctx:
            self.start()
        message = str(ctx.exception)
        for text in ("herdr 对 worktree 的守卫拦截，不是 git 错误", "stage=reserved", "允许 worktree add",
                     "git -C " + str(self.repo) + " worktree add -b task/F001.T01/R0001",
                     str(self.root / ".worktrees/skill/R0001"),
                     "bind --task F001.T01 --pane", "不要绕过守卫直接在根检出操作"):
            self.assertIn(text, message)
        self.assertEqual(len(self.added), 1)
        self.assertEqual(len(self.reserved()), 1)
        self.assertFalse((self.root / ".worktrees").exists())
        # 重试同一命令：预留保留，不重复登记 Run
        self.failure = "fatal: not a git repository"
        with self.assertRaises(ValueError):
            self.start()
        self.assertEqual(len(self.read()["runs"]), 1)
        self.assertEqual(len(self.reserved()), 1)

    def test_dry_run_after_guard_block_is_read_only(self):
        """R0027 退回项：守卫拦下后（stage=reserved）同参数 start --dry-run 只能描述现场，不得再进 launch 建树。"""
        with self.assertRaisesRegex(ValueError, "守卫拦截"):
            self.start()
        index = self.root / ".alma/project-runtime.json"
        before = index.read_bytes()
        self.added.clear()
        calls = len(self.board.calls)
        report = self.run_main(["start", "--dry-run", "--task", "F001.T01", "--repo", "skill", "--title", "守卫 Guard",
                                "--brief", "需求", "--scope", "scripts"])
        self.assertEqual(self.added, [])  # git worktree add 零调用
        self.assertEqual(index.read_bytes(), before)  # runtime.json 字节不变
        self.assertEqual(len(self.board.calls), calls)
        self.assertEqual(len(self.read()["runs"]), 1)
        self.assertFalse((self.root / ".worktrees").exists())
        self.assertTrue(report["dryRun"])
        self.assertTrue(report["readOnly"])
        self.assertEqual((report["existingRun"], report["stage"], report["state"]), ("R0001", "reserved", "reserved"))
        self.assertFalse(report["estimatedRunId"])
        self.assertEqual((report["worktree"], report["branch"]), (str(self.root / ".worktrees/skill/R0001"),
                                                                   "task/F001.T01/R0001"))
        self.assertEqual(report["treeState"], "absent")
        self.assertTrue(report["worktreeWouldBeCreated"])
        self.assertIn("scopeCheck", report)
        self.assertIn("lease", report)
        # 请求冲突（brief 不同）仍被拒且不写
        with self.assertRaisesRegex(ValueError, "请求冲突"):
            self.run_main(["start", "--dry-run", "--task", "F001.T01", "--repo", "skill", "--title", "守卫 Guard",
                           "--brief", "另一个说明", "--scope", "scripts"])
        self.assertEqual(self.added, [])

    def test_main_refuses_to_launch_on_dry_run(self):
        """兜底：reserve 若未返回 "dry"，main() 也不得进入 launch。"""
        run = dict(id="R0001", state="reserved", stage="reserved", cardId=None)
        self.mock("project.reserve", lambda root, data, args, info: (run, True))
        self.mock("project.launch", lambda root, data, run: self.fail("launch must not run in dry-run"))
        with mock.patch.object(sys, "argv", ["project.py", "--path", str(self.root), "start", "--dry-run"] + ARGS):
            with self.assertRaisesRegex(ValueError, "dry-run 内部状态异常"):
                project.main()

    def test_non_guard_worktree_error_passes_through(self):
        self.failure = "fatal: invalid reference: deadbeef"
        with self.assertRaisesRegex(ValueError, "^fatal: invalid reference: deadbeef$"):
            self.start()
        self.assertEqual(len(self.reserved()), 1)

    def test_reserved_stage_survives_launch_failure(self):
        run = dict(id="R0001", task="F001.T01", title="[F001.T01] 守卫 Guard", action="start", brief="b", kind="implement",
                   agent="pi", state="reserved", stage="reserved", mode="single", executor="direct", members=[], squad=None,
                   scope=["scripts"], gate="git", writer=True, workspaceId="hc:1", repo=str(self.repo), treeId="R0001",
                   worktree=str(self.root / ".worktrees/skill/R0001"), branch="task/F001.T01/R0001", base=REPO_HEAD,
                   integrationBase=REPO_HEAD, groupName="proj · F001", target={}, executionContext={})
        self.failure = "error: protected ref: operation refused by herdr-guard"
        with self.assertRaisesRegex(ValueError, "守卫拦截"):
            project.launch(self.root, self.read(), run)
        self.assertEqual(run["stage"], "reserved")

if __name__ == "__main__":
    unittest.main()
