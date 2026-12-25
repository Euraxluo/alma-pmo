"""bind 子命令：把已在运行的 herdr chat 登记为任务的实现 Run。全部 mock，不调用真实 alma board / herdr。"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import native  # noqa: E402
import project  # noqa: E402
from test_intake import REPO_HEAD, IntakeMixin  # noqa: E402

PANE = "hc:t777"
TASK_HEAD = "c" * 40


class BindCase(IntakeMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.tree = self.root / ".worktrees" / "skill" / "R0024"
        self.tree.mkdir(parents=True)
        self.chat = dict(pane_id=PANE, tab_id="hc:tb1", agent="pi", status="working", cwd=str(self.tree))
        self.spaces = [dict(workspace_id="hc:1", folder=str(self.repo), label="ws", chats=[self.chat])]
        self.data["repos"]["skill"]["workspaceId"] = "hc:1"
        project.save(self.root, self.data)
        self.mock("native.workspaces", lambda: self.spaces)
        self.mock("native.chat_for", lambda spaces, pane: native.unique(
            [(s, c) for s in spaces for c in s["chats"] if c["pane_id"] == pane], pane))
        self.turns = dict(session_id="sess-1", turns=[])
        self.mock("native.get", lambda endpoint: self.turns if endpoint.startswith("herdr/chat/turns") else self.fake_get(endpoint))
        self.mock("native.pi_log", lambda run, session: None)
        self.branches[str(self.tree)] = "task/F001.T01/R0024"

    def fake_git(self, path, *args, raw=False):
        if args[:1] == ("merge-base",):
            return REPO_HEAD
        if args[:1] == ("rev-parse",) and args[1] == "HEAD" and Path(path) == self.tree:
            return TASK_HEAD
        return super().fake_git(path, *args, raw=raw)

    def intake(self):
        return self.run_main(["card", "--task", "F001.T01", "--repo", "skill", "--title", "绑定 Bind",
                              "--brief", "需求\n验收\n- 测试", "--scope", "scripts"])

    def bind(self, *extra):
        return self.run_main(["bind", "--task", "F001.T01", "--pane", PANE] + list(extra))

    def stopped_in_review(self, reply):
        """执行者停工、卡在 Review、Pi 原始记录里有回执。"""
        self.chat["status"] = "idle"
        self.board.cards[0]["column"] = "review"
        self.board.cards[0]["lastReply"] = reply

    def test_bind_registers_full_run_without_resending(self):
        self.intake()
        report = self.bind("--run-id", "R0007")
        run = self.read()["runs"][-1]
        for key, value in dict(id="R0007", task="F001.T01", kind="implement", writer=True, state="running", stage="attached",
                               boundBy="bind", action="bind", paneId=PANE, treeId="R0024", branch="task/F001.T01/R0024",
                               base=REPO_HEAD, integrationBase=REPO_HEAD, workspaceId="hc:1", cardId="c_1",
                               worktree=str(self.tree), repo=str(self.repo), scope=["scripts"], gate="git").items():
            self.assertEqual(run[key], value, key)
        self.assertEqual(run["session"], dict(machine="local", workspaceId="hc:1", tabId="hc:tb1", paneId=PANE,
                                             agent="pi", cwd=str(self.tree), agentSessionId="sess-1"))
        task = self.read()["tasks"]["F001.T01"]
        self.assertEqual((task["first"], task["current"]), ("R0007", "R0007"))
        self.assertEqual((report["run"], report["resent"], report["head"]), ("R0007", False, TASK_HEAD))
        self.assertFalse(any(c[:2] == ("board", "run") or c[:2] == ("board", "send") for c in self.board.calls))
        self.assertFalse(any(c[:1] == ("worktree",) and c[1] == "add" for c in self.board.calls))
        edit = [c for c in self.board.calls if c[:2] == ("board", "edit")]
        self.assertEqual(len(edit), 1)
        self.assertEqual(edit[0][edit[0].index("--cwd") + 1], str(self.tree))
        self.assertIn("R0007 bind", self.board.cards[0]["body"])
        self.assertEqual(self.board.cards[0]["column"], "todo")  # 不 move，不重发

    def test_bind_then_sync_reads_receipt(self):
        self.intake()
        self.bind()
        self.run_main(["status", "--run", "R0001"])
        self.stopped_in_review("PMO R0001 PASS " + TASK_HEAD + "\n命令：python3 -m unittest\n结果：全绿")
        report = self.run_main(["sync", "--run", "R0001"])
        self.assertEqual(report["errors"], [])
        active = report["active"][0]
        self.assertEqual((active["live"], active["column"], active["verdict"], active["head"]), ("idle", "review", "PASS", TASK_HEAD))
        self.assertEqual(report["activeRuns"], ["R0001"])
        # 与 start 来的 Run 一视同仁：--reopen 进 Review 后可继续 review
        reopen = self.run_main(["sync", "--run", "R0001", "--reopen"])
        self.assertEqual(reopen["reconciled"], "review")

    def test_rejects_when_card_has_active_run(self):
        self.intake()
        self.bind()
        with self.assertRaisesRegex(ValueError, "已有活动 Run"):
            self.bind("--run-id", "R0002")
        self.assertEqual(len(self.read()["runs"]), 1)

    def test_rejects_when_pane_is_occupied(self):
        self.intake()
        # 看板上一张无关卡的原生会话占着该 pane（例如 gather 误建的卡）
        self.board.cards.append(dict(id="c_other", boardId="b_test", title="[F009.T01] 无关 Other", column="doing",
                                     cwd=str(self.repo), workspace="hc:1", body="", history=[],
                                     chat=dict(paneId=PANE, workspaceId="hc:1")))
        with self.assertRaisesRegex(ValueError, r"pane 已被占用.*c_other"):
            self.bind()
        self.board.cards.pop()
        # 另一活动 Run 登记了该 pane
        tree9 = self.root / ".worktrees/skill/R0009"
        (tree9 / "scripts").mkdir(parents=True)
        self.data = self.read()  # intake 已重新落盘，从磁盘读最新索引
        self.data["tasks"]["F009.T01"] = dict(feature="F009", title="占 pane", repo="skill", first="R0009",
                                             cardId="c_other2", current="R0009", failures=0)
        self.data["runs"].append(dict(id="R0009", task="F009.T01", state="running", stage="attached", paneId=PANE,
                                      cardId="c_other2", title="[F009.T01] 占 pane", worktree=str(tree9), treeId="R0009",
                                      repo=str(self.repo), workspaceId="hc:1", writer=False, kind="test"))
        project.save(self.root, self.data)
        with self.assertRaisesRegex(ValueError, "pane 已被占用.*R0009"):
            self.bind()
        self.data["runs"].pop()
        self.data["tasks"].pop("F009.T01")
        project.save(self.root, self.data)
        with self.assertRaisesRegex(ValueError, "不是 Herdr"):
            self.run_main(["bind", "--task", "F001.T01", "--pane", "hc:t999"])
        self.assertEqual(self.read()["runs"], [])

    def test_rejects_when_cwd_outside_task_trees(self):
        self.intake()
        self.chat["cwd"] = str(self.repo)  # 根检出，不在 .worktrees/skill/ 下
        self.branches[str(self.repo)] = "main"
        with self.assertRaisesRegex(ValueError, "不在本项目任务树目录内"):
            self.bind()
        self.assertEqual(self.read()["runs"], [])
        self.assertEqual([c for c in self.board.calls if c[:2] == ("board", "edit")], [])

    def test_worktree_flag_must_match_actual_root(self):
        self.intake()
        with self.assertRaisesRegex(ValueError, "与该 chat 的实际 Git 根不一致"):
            self.bind("--worktree", str(self.root))
        self.assertEqual(self.read()["runs"], [])


if __name__ == "__main__":
    unittest.main()
