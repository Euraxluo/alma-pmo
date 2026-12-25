"""card/intake 子命令：先建卡不依赖 worktree。全部 mock，不调用真实 alma board。"""
import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import native  # noqa: E402
import project  # noqa: E402

BOARD = "b_test"
REPO_HEAD = "a" * 40
BASE = "b" * 40


def card_item(ident, title, column="todo", cwd="/repo", board=BOARD, chat=None):
    return dict(id=ident, boardId=board, title=title, column=column, cwd=cwd, workspace=None, chat=chat,
                body="card body", history=[])


class FakeBoard:
    """记录 alma board add/edit 的调用，并维护看板卡片列表。"""

    def __init__(self, cards):
        self.cards = list(cards)
        self.calls = []
        self.thread_project = {}
        self.control_calls = []

    def alma(self, *args):
        """模拟 `alma board add/edit/run/send/move`，维护看板卡片状态。"""
        if args[:2] in (("thread", "info"), ("project", "assign")):
            return self.alma_control(*args)  # 控制线程归属调用不计入业务 calls
        self.calls.append(args)
        if args[:2] == ("board", "add"):
            ident = "c_%d" % (len(self.cards) + 1)
            item = card_item(ident, args[3], cwd=args[args.index("--cwd") + 1] if "--cwd" in args else "/repo")
            self.set_flags(item, args[4:])
            self.cards.append(item)
            return ident
        if args[0] == "herdr":
            return ""
        if args[0] == "board" and args[1] in ("edit", "send", "run", "move"):
            target = next(c for c in self.cards if c["id"] == args[2])
            self.set_flags(target, args[3:])
            if args[1] == "run" and not target.get("chat"):
                target.update(column="doing", workspace=target.get("workspace") or "hc:1",
                              chat=dict(paneId="p1", workspaceId=target.get("workspace") or "hc:1"),
                              history=[{"after": "started"}])
            if args[1] == "move":
                target["column"] = args[3]
            return ""
        raise AssertionError("unexpected alma " + " ".join(args[:3]))

    def alma_control(self, *args):
        """ensure_writer 的控制线程归属：thread info 查归属、project assign 归入项目。"""
        self.control_calls.append(args)
        if args[:2] == ("thread", "info"):
            return json.dumps(dict(id=args[2], workspaceId=self.thread_project.get(args[2])))
        self.thread_project[args[2]] = args[3]
        return ""

    @staticmethod
    def set_flags(item, rest):
        for flag, key in (("--cwd", "cwd"), ("--workspace", "workspace"), ("--body", "body"), ("--agent", "agent")):
            if flag in rest:
                item[key] = rest[rest.index(flag) + 1]


class IntakeMixin:
    """card/intake 测试基座（全部 mock）；test_bind 复用。"""

    def mock(self, name, value):
        p = mock.patch(name, value)
        self.stack.enter_context(p)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve() / "proj"
        (self.root / ".alma").mkdir(parents=True)
        self.branches = {}
        self.repo = self.root / "proj-skill"
        self.repo.mkdir()
        (self.repo / ".git").mkdir()
        self.data = dict(schema=project.SCHEMA, name="proj", root=str(self.root), projectId="ws_1", boardId=BOARD,
                         repos={"skill": {"dir": "proj-skill", "path": str(self.repo), "workspaceId": None,
                                   "machine": "local", "integratedHead": REPO_HEAD}},
                         runs=[], tasks={})
        project.save(self.root, self.data)
        self.board = FakeBoard([])
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.mock("project.get", self.fake_get)
        self.mock("native.alma", self.board.alma)
        self.mock("project.alma", self.board.alma)
        self.mock("native.git", self.fake_git)
        self.mock("project.git", self.fake_git)
        self.mock("native.workspaces", lambda: [dict(workspace_id="hc:1", folder=str(self.repo), label="ws")])
        self.mock("native.observe", lambda run, card, spaces: ("idle", dict(agentSessionId="s1", paneId=run.get("paneId") or "p1", agent=run["agent"])))
        self.mock("time.sleep", lambda s: None)
        self.stack.enter_context(mock.patch.dict(os.environ, {"ALMA_THREAD_ID": "t1"}))

    def run_main(self, argv):
        out = io.StringIO()
        with (mock.patch.object(sys, "argv", ["project.py", "--path", str(self.root)] + argv),
              mock.patch.object(project.native, "require_pmo", lambda: None),
              contextlib.redirect_stdout(out)):
            print(json.dumps(project.main(), ensure_ascii=False))
        return json.loads(out.getvalue())

    def read(self):
        return json.loads((self.root / ".alma/project-runtime.json").read_text())


    def fake_get(self, endpoint):
        if endpoint == "boards/" + BOARD:
            return dict(board=dict(id=BOARD, cwd=str(self.root), parallel=0, follow=None, counts={}),
                        cards=list(self.board.cards))
        if endpoint.startswith("boards/cards/"):
            return {"card": next((c for c in self.board.cards if c["id"] == endpoint.split("/")[-1]), None)}
        if endpoint == "workspaces":
            return [dict(id="ws_1", path=str(self.root))]
        raise AssertionError("unexpected GET " + endpoint)

    def fake_git(self, path, *args, raw=False):
        if args[:2] == ("rev-parse", "HEAD"):
            return REPO_HEAD
        if args[:1] == ("status",):
            return ""
        if args[:2] == ("worktree", "add"):
            tree = Path(args[args.index("-b") + 2])
            tree.mkdir(parents=True)
            self.branches[str(tree)] = args[args.index("-b") + 1]
            return ""
        if args[:1] == ("ls-files",):
            return ""
        if args[:1] == ("branch",):
            return self.branches.get(str(Path(path).resolve()), "main")
        if args[:2] == ("worktree", "list"):
            return "worktree " + str(self.repo) + "\nHEAD " + REPO_HEAD + "\n"
        if args[:2] == ("rev-parse", "--show-toplevel"):
            return str(path)
        if "--git-common-dir" in args:
            return str(self.repo / ".git")
        if args[:1] == ("diff",):
            return ""
        if args[:1] == ("merge-base",):
            return ""
        raise AssertionError("unexpected git " + " ".join(args))



class IntakeCase(IntakeMixin, unittest.TestCase):
    # (a) card 建卡并写索引
    def test_card_creates_card_and_index(self):
        report = self.run_main(["card", "--task", "F001.T01", "--repo", "skill", "--title", "先建卡 Card",
                                "--brief", "原始需求\n验收\n- 建卡\n- 写索引", "--scope", "scripts"])
        data = self.read()
        task = data["tasks"]["F001.T01"]
        self.assertEqual(report["card"], "c_1")
        self.assertEqual(task["cardId"], "c_1")
        self.assertIsNone(task["first"])
        self.assertEqual(task["intake"]["brief"], "原始需求\n验收\n- 建卡\n- 写索引")
        self.assertEqual(task["intake"]["accept"], "- 建卡\n- 写索引")
        self.assertEqual(task["failures"], 0)
        self.assertEqual(data["runs"], [])
        add = [c for c in self.board.calls if c[:2] == ("board", "add")]
        self.assertEqual(len(add), 1)
        self.assertNotIn("--workspace", add[0])
        self.assertEqual(add[0][3], "[F001.T01] 先建卡 Card")
        body = add[0][add[0].index("--body") + 1]
        for section in ("## 原始需求", "## 验收", "## 仓库", "## 范围", "## 验收证据"):
            self.assertIn(section, body)
        self.assertNotIn("R0001", body)
        self.assertNotIn("--workspace", add[0])
        self.assertFalse((self.root / ".worktrees").exists())

    def test_card_alias_intake_and_accept_override(self):
        report = self.run_main(["intake", "--task", "F001.T02", "--repo", "skill", "--title", "别名 Alias",
                                "--brief", "无验收段", "--accept", "显式验收", "--gate", "http"])
        self.assertEqual(report["card"], "c_1")
        intake = self.read()["tasks"]["F001.T02"]["intake"]
        self.assertEqual((intake["accept"], intake["gate"]), ("显式验收", "http"))

    def test_status_lists_intake_without_run(self):
        self.run_main(["card", "--task", "F001.T01", "--repo", "skill", "--title", "先建卡 Card", "--brief", "需求"])
        self.mock("project.native.require_pmo", lambda: (_ for _ in ()).throw(AssertionError("status must not require pmo")))
        report = self.run_main(["status"])
        self.assertEqual(report["tasks"], 1)
        self.assertEqual(report["active"], [])
        # 仅 intake 的卡不算「未登记卡片」
        self.assertEqual([e for e in report["errors"] if "未登记" in e[1]], [])

    # (b) 同 task 重复 card 幂等拒绝
    def test_duplicate_card_rejected_without_new_card(self):
        self.run_main(["card", "--task", "F001.T01", "--repo", "skill", "--title", "先建卡 Card", "--brief", "需求"])
        with self.assertRaises(ValueError):
            self.run_main(["card", "--task", "F001.T01", "--repo", "skill", "--title", "先建卡 Card", "--brief", "需求"])
        self.assertEqual(len([c for c in self.board.calls if c[:2] == ("board", "add")]), 1)
        self.assertEqual(len(self.board.cards), 1)
        self.assertIn("F001.T01", self.read()["tasks"])

    def test_card_rejects_board_card_with_same_prefix_even_if_index_lost(self):
        self.board.cards.append(card_item("c_x", "[F001.T01] 手工卡 Manual"))
        with self.assertRaises(ValueError):
            self.run_main(["card", "--task", "F001.T01", "--repo", "skill", "--title", "先建卡 Card", "--brief", "需求"])
        self.assertEqual(self.board.calls, [])

    def test_card_rejects_bad_task_and_repo(self):
        for argv in (["card", "--task", "bad", "--repo", "skill", "--title", "t 中", "--brief", "b"],
                     ["card", "--task", "F001.T01", "--repo", "nope", "--title", "t 中", "--brief", "b"]):
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                self.run_main(argv)
        self.assertEqual(self.board.calls, [])

    # (d) --card 登记已有卡
    def test_register_existing_card(self):
        self.board.cards.append(card_item("c_hand", "[F001.T01] 先建卡 Card"))
        report = self.run_main(["card", "--task", "F001.T01", "--repo", "skill", "--title", "先建卡 Card",
                                "--brief", "需求", "--card", "c_hand"])
        self.assertEqual(report["card"], "c_hand")
        self.assertTrue(report["registered"])
        self.assertEqual(self.read()["tasks"]["F001.T01"]["cardId"], "c_hand")
        self.assertEqual(self.board.calls, [])

    def test_register_existing_card_must_be_todo_on_this_board(self):
        self.board.cards.append(card_item("c_doing", "[F001.T01] 先建卡 Card", column="doing"))
        with self.assertRaises(ValueError):
            self.run_main(["card", "--task", "F001.T01", "--repo", "skill", "--title", "先建卡 Card", "--brief", "b", "--card", "c_doing"])
        self.board.cards.append(card_item("c_other", "[F001.T02] 他板", board="b_other"))
        with self.assertRaises(ValueError):
            self.run_main(["card", "--task", "F001.T02", "--repo", "skill", "--title", "他板 Other", "--brief", "b", "--card", "c_other"])
        self.assertNotIn("F001.T01", self.read()["tasks"])

    # (c) card 后 start 复用 cardId，不建第二张卡
    def test_start_after_card_reuses_card(self):
        self.run_main(["card", "--task", "F001.T01", "--repo", "skill", "--title", "先建卡 Card", "--brief", "需求"])
        report = self.run_main(["start", "--task", "F001.T01", "--repo", "skill", "--title", "先建卡 Card",
                                "--brief", "派工说明A", "--scope", "scripts"])
        self.assertEqual((report["run"]["id"], report["run"]["cardId"]), ("R0001", "c_1"))
        data = self.read()
        run = data["runs"][0]
        task = data["tasks"]["F001.T01"]
        self.assertEqual(run["cardId"], "c_1")
        self.assertEqual(task["cardId"], "c_1")
        self.assertEqual(task["first"], "R0001")
        self.assertEqual(task["current"], "R0001")
        self.assertEqual(run["state"], "running")
        self.assertEqual(len([c for c in self.board.calls if c[:2] == ("board", "add")]), 1)
        edits = [c for c in self.board.calls if c[:2] == ("board", "edit")]
        self.assertEqual(len(edits), 1)
        edit = edits[0]
        self.assertEqual(edit[2], "c_1")
        self.assertEqual(edit[edit.index("--workspace") + 1], "hc:1")
        self.assertEqual(edit[edit.index("--cwd") + 1], run["worktree"])
        self.assertIn("## 派工说明\n派工说明A", edit[edit.index("--body") + 1])
        # 派工后 Run 登记进卡体「## Run」节（board edit --body），且 intake 原始需求保留
        body = next(c for c in self.board.cards if c["id"] == "c_1")["body"]
        self.assertIn("## Run\n- R0001 start · 分支 task/F001.T01/R0001", body)
        self.assertIn("## 原始需求\n需求\n", body)
        self.assertIn("## 派工说明\n派工说明A", body)
        self.assertIn("硬边界（优先于本卡任务说明）", body)
        self.assertIn("PMO R0001 PASS <git rev-parse HEAD 的完整值>", body)
        self.assertEqual(task["intake"]["dispatchBrief"], "派工说明A")
        self.assertEqual([c for c in self.board.calls if c[:2] == ("board", "run")][0][2], "c_1")

    def test_start_after_card_conflicting_title_rejected(self):
        self.run_main(["card", "--task", "F001.T01", "--repo", "skill", "--title", "先建卡 Card", "--brief", "需求"])
        with self.assertRaises(ValueError):
            self.run_main(["start", "--task", "F001.T01", "--repo", "skill", "--title", "别的标题 Other", "--brief", "x", "--scope", "scripts"])
        self.assertEqual(self.read()["runs"], [])

    def test_start_twice_after_card_is_idempotent(self):
        self.run_main(["card", "--task", "F001.T01", "--repo", "skill", "--title", "先建卡 Card", "--brief", "需求"])
        self.run_main(["start", "--task", "F001.T01", "--repo", "skill", "--title", "先建卡 Card", "--brief", "B", "--scope", "scripts"])
        report = self.run_main(["start", "--task", "F001.T01", "--repo", "skill", "--title", "先建卡 Card", "--brief", "B", "--scope", "scripts"])
        self.assertEqual(report, dict(existingRun="R0001", state="running", card="c_1"))
        self.assertEqual(len(self.read()["runs"]), 1)
        self.assertEqual(len([c for c in self.board.calls if c[:2] == ("board", "add")]), 1)

    def test_plain_start_still_creates_its_own_card(self):
        report = self.run_main(["start", "--task", "F001.T01", "--repo", "skill", "--title", "直接派工 Direct", "--brief", "x", "--scope", "scripts"])
        adds = [c for c in self.board.calls if c[:2] == ("board", "add")]
        self.assertEqual(len(adds), 1)
        self.assertIn("--workspace", adds[0])
        self.assertEqual(report["run"]["id"], "R0001")
        self.assertNotIn("intakeCard", self.read()["runs"][0])

class TitleRuleCase(IntakeCase):
    """命名模板：--title / --name 必须同时含中文与英文字母。"""

    MIX = "中文 · English"

    def test_card_rejects_pure_cjk_and_pure_ascii(self):
        for bad in ("纯中文标题", "Pure English Title", "中文 123", "-"):
            with self.subTest(title=bad), self.assertRaisesRegex(ValueError, "中文 · English"):
                self.run_main(["card", "--task", "F001.T01", "--repo", "skill", "--title", bad, "--brief", "需求"])
        self.assertEqual(self.board.calls, [])
        self.assertEqual(self.read()["tasks"], {})

    def test_start_rejects_pure_cjk_and_pure_ascii(self):
        for bad in ("纯中文标题", "Pure English"):
            with self.subTest(title=bad), self.assertRaisesRegex(ValueError, "--title 无效"):
                self.run_main(["start", "--task", "F001.T01", "--repo", "skill", "--title", bad, "--brief", "x", "--scope", "scripts"])
        self.assertEqual(self.read()["runs"], [])

    def test_mixed_title_accepted_and_trimmed(self):
        self.assertEqual(project.valid_title("  " + self.MIX + " "), self.MIX)
        for good in ("先建卡 Card", "Card 先建卡", "API 接口", "日本語タイトル Title"):
            with self.subTest(title=good):
                self.assertEqual(project.valid_title(good), good)

    def test_intake_reuse_title_must_match(self):
        self.run_main(["card", "--task", "F001.T01", "--repo", "skill", "--title", "先建卡 Card", "--brief", "需求"])
        with self.assertRaisesRegex(ValueError, "须与建卡时一致"):
            self.run_main(["start", "--task", "F001.T01", "--repo", "skill", "--title", "别的标题 Other", "--brief", "x", "--scope", "scripts"])
        self.assertEqual(self.read()["runs"], [])

    def test_init_name_requires_mixed(self):
        for bad in ("纯中文项目", "pure-english"):
            with self.subTest(name=bad), self.assertRaisesRegex(ValueError, "--name 无效.*中文 · English"):
                project.initialize(self.root, mock.Mock(name=bad, repos="skill"))
        self.assertEqual(project.valid_title("项目x Project", "--name"), "项目x Project")


class CardBodyCase(unittest.TestCase):
    def run_of(self, ident="R0001", pane=None):
        return dict(id=ident, cardId="c_1", action="start", branch="task/F001.T01/" + ident, worktree="/w/" + ident, paneId=pane)

    def test_sections_in_contract_order(self):
        body = project.card_body("F001.T01", "先建卡 Card", "需求", "验收", "/repo", ["a.py", "b/"], "http")
        self.assertEqual(re.findall(r"(?m)^## .+$", body), project.CARD_SECTIONS)
        self.assertTrue(body.startswith("[F001.T01] 先建卡 Card\n"))
        self.assertTrue(project.card_body("F001.T01", "[F001.T01] 先建卡 Card", "需求", "", "/repo", [], "git")
                        .startswith("[F001.T01] 先建卡 Card\n"))  # 已带前缀的 run["title"] 不重复加
        for text in ("需求", "验收", "/repo", "- a.py\n- b/", "gate=http", "派工后登记"):
            self.assertIn(text, body)
        self.assertNotIn("验收证据类型", body)

    def test_worker_message_reuses_card_body(self):
        data = dict(name="proj", tasks={"F001.T01": dict(intake=dict(brief="原始需求", accept="- 建卡"))})
        run = dict(id="R0001", task="F001.T01", title="[F001.T01] 先建卡 Card", brief="派工说明A", repo="/repo",
                   scope=["scripts"], gate="http", writer=True, executor="direct", members=[], worktree="/w/R0001",
                   branch="task/F001.T01/R0001", base="b" * 40, copiedPaths=None)
        run["executor"] = "direct"
        message = project.worker_message(data, run)
        self.assertTrue(message.startswith("硬边界（优先于本卡任务说明）：不得修改、删除、移动"))
        self.assertIn("仅改指定树中的 scripts，本地提交到任务分支，禁止推送。", message)
        self.assertIn("## 原始需求\n原始需求", message)   # intake 原文，不是派工 brief
        self.assertIn("## 验收\n- 建卡", message)
        self.assertIn("## 范围\n- scripts", message)
        self.assertIn("## 验收证据\ngate=http", message)
        self.assertIn("## Run\n- R0001 start", message)
        self.assertEqual(re.findall(r"(?m)^## .+$", message), project.CARD_SECTIONS)
        self.assertIn("PMO R0001 PASS <git rev-parse HEAD 的完整值>", message)
        self.assertIn("EVIDENCE: 开头并用 | 分隔：gate=http", message)
        self.assertIn("工作树 /w/R0001 分支 task/F001.T01/R0001 基线 " + "b" * 40, message)
        run["executor"] = "direct"
        self.assertNotIn("你是本次 Swarm 唯一协调者", message)
        run.update(executor="swarm", members=["author", "scout"])
        self.assertIn("你是本次 Swarm 唯一协调者", project.worker_message(data, run))
        data["tasks"] = {}
        self.assertIn("## 原始需求\n派工说明A", project.worker_message(data, run))  # 非 intake：brief 即原始需求

    def test_append_run_idempotent_and_ordered(self):
        body = project.card_body("F001.T01", "先建卡 Card", "需求", "", "/repo", [], "git")
        once = project.append_run(body, self.run_of())
        self.assertEqual(once.count("- R0001 start"), 1)
        self.assertNotIn("派工后登记", once)
        self.assertEqual(once, body.replace("## Run\n派工后登记（start 后追加 Run ID）", "## Run\n- R0001 start · 分支 task/F001.T01/R0001 · 工作树 /w/R0001"))
        self.assertEqual(project.append_run(once, self.run_of()), once)          # 幂等
        twice = project.append_run(once, self.run_of("R0002"))
        self.assertEqual([line for line in twice.splitlines() if line.startswith("- R")],
                         ["- R0001 start · 分支 task/F001.T01/R0001 · 工作树 /w/R0001",
                          "- R0002 start · 分支 task/F001.T01/R0002 · 工作树 /w/R0002"])
        self.assertEqual(twice.count("## Run"), 1)
        self.assertTrue(twice.rstrip().endswith("/w/R0002"))
        self.assertEqual(project.append_run(twice, self.run_of("R0001", pane="hc:9")), twice)  # 只看 Run ID，不看 Pane

    def test_append_run_adds_section_when_missing(self):
        for body in ("", "手工卡体\n无分节"):
            out = project.append_run(body, self.run_of())
            self.assertTrue(out.endswith("## Run\n- R0001 start · 分支 task/F001.T01/R0001 · 工作树 /w/R0001"), out)
            self.assertEqual(project.append_run(out, self.run_of()), out)

    def test_record_run_edits_once(self):
        body = project.card_body("F001.T01", "先建卡 Card", "需求", "", "/repo", [], "git")
        run = self.run_of(pane="hc:t1")
        run["cardId"] = "c_1"
        with mock.patch.object(project, "get_card", return_value=dict(id="c_1", body=body)), \
                mock.patch.object(project, "alma") as alma:
            out = project.record_run({}, run)
        alma.assert_called_once_with("board", "edit", "c_1", "--body", out)
        self.assertIn("- R0001 start · 分支 task/F001.T01/R0001 · 工作树 /w/R0001 · 会话 hc:t1", out)
        with mock.patch.object(project, "get_card", return_value=dict(id="c_1", body=out)), \
                mock.patch.object(project, "alma") as alma:
            self.assertEqual(project.record_run({}, run), out)
        self.assertEqual(alma.call_args_list, [])  # 已含 Run ID：不重复 edit


if __name__ == "__main__":
    unittest.main()
