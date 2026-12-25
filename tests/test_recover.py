"""recover 子命令：只读恢复入口。全部 mock，不调用真实 alma board。"""
import contextlib
import copy
import datetime
import io
import json
import os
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


def card_item(ident, title, column="todo", cwd="/repo", chat=None, workspace=None):
    return dict(id=ident, boardId=BOARD, title=title, column=column, cwd=cwd, workspace=workspace, chat=chat,
                body="card body", history=[])


class RecoverCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve() / "proj"
        (self.root / ".alma").mkdir(parents=True)
        self.repo = self.root / "proj-skill"
        self.repo.mkdir()
        (self.repo / ".git").mkdir()
        self.data = dict(schema=project.SCHEMA, name="proj", root=str(self.root), projectId="ws_1", boardId=BOARD,
                         repos={"skill": {"dir": "proj-skill", "path": str(self.repo), "workspaceId": None,
                                          "machine": "local", "integratedHead": REPO_HEAD}},
                         runs=[], tasks={})
        self.cards = []
        self.persist = True
        project.save(self.root, self.data)
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.git_calls = []
        inner_git = self.fake_git
        def logged_git(path, *args, raw=False):
            self.git_calls.append((str(path), args))
            return inner_git(path, *args, raw=raw)
        self.mock("project.get", self.fake_get)
        self.mock("native.alma", lambda *a: (_ for _ in ()).throw(AssertionError("recover 不得调用 alma")))
        self.mock("project.alma", lambda *a: (_ for _ in ()).throw(AssertionError("recover 不得调用 alma")))
        self.mock("native.git", logged_git)
        self.mock("project.git", logged_git)
        self.mock("native.workspaces", lambda: [dict(workspace_id="hc:1", folder=str(self.repo), label="ws")])
        self.thread_project = {}
        self.assign_calls = []

        def fake_alma(*args):
            self.assign_calls.append(args)
            if args[:2] == ("thread", "info"):
                return json.dumps(dict(id=args[2], workspaceId=self.thread_project.get(args[2]),
                                       archivedAt="2026-01-01T00:00:00.000Z" if args[2] in self.archived else None))
            if args[:2] == ("project", "assign"):
                self.thread_project[args[2]] = args[3]
                return ""
            raise AssertionError("unexpected alma " + " ".join(args[:3]))
        self.archived = set()
        self.mock("native.alma", fake_alma)
        self.mock("project.alma", lambda *a: (_ for _ in ()).throw(AssertionError("recover 不得调用 alma")))
        self.mock("native.observe", lambda run, card, spaces: (run.get("live", "running"),
                                                                dict(agentSessionId="s_" + run["id"], paneId=run["paneId"], agent=run["agent"])))
        self.mock("project.ensure_writer", lambda data: (_ for _ in ()).throw(AssertionError("recover 不得取写锁")))
        self.stack.enter_context(mock.patch.dict(os.environ, {"ALMA_THREAD_ID": "t_me"}))

    def mock(self, name, value):
        self.stack.enter_context(mock.patch(name, value))

    def fake_get(self, endpoint):
        if endpoint == "boards/" + BOARD:
            return dict(board=dict(id=BOARD, cwd=str(self.root), parallel=0, follow=None,
                                   counts={"todo": sum(c["column"] == "todo" for c in self.cards)}),
                        cards=copy.deepcopy(self.cards))
        if endpoint == "workspaces":
            return [dict(id="ws_1", path=str(self.root))]
        if endpoint.startswith("boards/cards/"):
            return {"card": next((c for c in self.cards if c["id"] == endpoint.split("/")[-1]), None)}
        raise AssertionError("unexpected GET " + endpoint)

    def fake_git(self, path, *args, raw=False):
        if args[:2] == ("rev-parse", "HEAD"):
            return REPO_HEAD
        if args[:1] in (("status",), ("diff",), ("ls-files",)):
            return ""
        if args[:2] == ("branch", "--show-current"):
            return "task/" + Path(path).name[1:] if Path(path).name.startswith("tR") else "main"
        if args[:2] == ("rev-parse", "--show-toplevel"):
            return str(path)
        if "--git-common-dir" in args:
            return str(self.repo / ".git")
        if args[:1] == ("merge-base",) or "--path-format=absolute" in args:
            return ""
        raise AssertionError("unexpected git " + " ".join(args))

    def recover(self, *extra):
        if self.persist:
            project.save(self.root, self.data)  # 场景先落盘，recover 自己只读索引
        out = io.StringIO()
        with (mock.patch.object(sys, "argv", ["project.py", "--path", str(self.root), "recover"] + list(extra)),
              mock.patch.object(project.native, "require_pmo",
                                lambda: (_ for _ in ()).throw(AssertionError("recover 只读，不应 require_pmo"))),
              contextlib.redirect_stdout(out)):
            print(json.dumps(project.main(), ensure_ascii=False))
        return json.loads(out.getvalue())

    def read(self):
        return (self.root / ".alma/project-runtime.json").read_text()

    def intake(self, name="F001.T01", ident="c_1", column="todo"):
        self.data["tasks"][name] = dict(feature=name.split(".")[0], title="恢复入口", repo="skill", first=None,
                                        cardId=ident, failures=0,
                                        intake=dict(brief="需求", scope=["scripts"], gate="git", kind="implement",
                                                    mode="single", accept="- x", at="2026-01-01T00:00:00Z"))
        self.cards.append(card_item(ident, "[%s] 恢复入口" % name, column=column))

    def attached(self, ident="R0001", state="running", column="doing", task="F001.T01", card="c_1", current=None, **extra):
        tree = self.root / ".worktrees" / "skill" / ("t" + ident)
        self.data["tasks"][task].update(first=ident, current=current or ident, cardId=card)
        run = dict(id=ident, task=task, title="[%s] 恢复入口" % task, action="start", brief="派工说明", kind="implement", agent=None,
                   state=state, stage="attached", mode="single", executor="direct", scope=["scripts"], gate="git",
                   writer=True, workspaceId=None, workspaceFolder=str(self.repo), repo=str(self.repo), treeId="t" + ident,
                   worktree=str(tree), branch="task/" + ident, base=BASE, integrationBase=BASE, started="2026-01-01T00:00:00Z",
                   cardId=card, paneId="p1", session=dict(agentSessionId="s_" + ident, paneId="p1"))
        run.update(head=REPO_HEAD, paneId="p1")
        run.update(extra)
        run.setdefault("head", REPO_HEAD)
        tree.mkdir(parents=True, exist_ok=True)
        self.data["runs"].append(run)
        if card not in [c["id"] for c in self.cards]:
            self.cards.append(card_item(card, "[%s] 恢复入口" % task, column=column, cwd=str(tree), workspace=None,
                                        chat=dict(paneId="p1", workspaceId=None)))
        else:
            self.cards[0].update(column=column, cwd=str(tree), chat=dict(paneId="p1"))
        return run

    # 基线：0 卡 → 建卡建议
    def test_empty_board_suggests_card(self):
        report = self.recover()
        self.assertEqual(report["cards"], [])
        self.assertEqual(report["runs"], [])
        self.assertTrue(report["readOnly"])
        self.assertEqual(report["root"], str(self.root))
        self.assertEqual(report["board"], BOARD)
        self.assertEqual(len(report["nextSteps"]), 1)
        step = report["nextSteps"][0]["command"]
        self.assertIn(" card --task Fxxx.Txx --repo <alias> --title", step)
        self.assertIn("--brief", step)

    # `recover --project` 兼容
    def test_project_flag_is_noop(self):
        self.assertEqual(self.recover("--project")["nextSteps"], self.recover()["nextSteps"])

    # 中断 run：输出恢复命令，不重复派工
    def test_pending_run_gives_resume_command_without_redispatch(self):
        self.intake()
        self.attached(pending=dict(outcome="accepted", note="PASS", integrate=True))
        project.save(self.root, self.data)
        before = self.read()
        self.persist = False
        report = self.recover()
        run = report["runs"][0]
        self.assertEqual((run["id"], run["pending"]["outcome"], run["stage"]), ("R0001", "accepted", "attached"))
        commands = [step["command"] for step in report["nextSteps"]]
        self.assertTrue(any(c.endswith(" status --run R0001") for c in commands))
        self.assertTrue(any(" finish --run R0001 --head " + REPO_HEAD + ' --evidence "PASS" --integrate' in c.replace("'", "") for c in commands), commands)
        self.assertTrue(all(" start " not in c for c in commands), commands)
        self.assertTrue(any("操作中断" in step["reason"] and "原命令" in step["reason"] for step in report["nextSteps"]))
        self.assertTrue(any("操作中断" in e[1] for e in report["errors"]))
        self.assertEqual(report["countsDetail"]["interrupted"], 1)
        self.assertEqual(self.read(), before)

    def test_cancel_pending_resume(self):
        self.intake()
        self.attached(state="cancel_pending", pending=dict(outcome="cancelled", note="不需要了", integrate=False))
        report = self.recover()
        self.assertTrue(any(c.endswith('cancel --run R0001 --reason "不需要了"') for c in (s["command"] for s in report["nextSteps"])))

    def test_stage_not_attached_resumes_original_start(self):
        self.intake()
        self.attached(state="reserved", stage="tree_ready", card=None)
        self.cards[0].update(chat=None, cwd=str(self.repo))
        self.data["runs"][0].pop("cardId")
        report = self.recover()
        commands = [step["command"] for step in report["nextSteps"]]
        self.assertTrue(any(" start --task F001.T01 --repo skill --title 恢复入口 --brief 派工说明 --scope scripts" in c.replace("'", "") for c in commands), commands)
        self.assertFalse(any("start" in c for c in commands if c.endswith("status --run R0001")))
        self.assertEqual(report["runs"][0]["stage"], "tree_ready")

    # 正常运行中 run
    def test_running_run_suggests_status_and_sync(self):
        self.intake()
        self.attached()
        report = self.recover()
        self.assertEqual(report["runs"][0]["live"], "running")
        commands = [step["command"] for step in report["nextSteps"]]
        self.assertTrue(any(c.endswith("status --run R0001") for c in commands))
        self.assertTrue(any(c.endswith("sync --run R0001") for c in commands))
        self.assertFalse(any(" start " in c for c in commands))
        self.assertEqual(report["cards"][0]["run"], ["R0001"])
        self.assertEqual(report["cards"][0]["task"], "F001.T01")

    def test_review_run_suggests_status_sync(self):
        self.intake()
        self.attached("R0001", column="review", state="waiting_review")
        self.attached("R0002", action="review", kind="review", state="running", column="doing", writer=False,
                      reviewOf="R0001", base=REPO_HEAD, current="R0001")
        report = self.recover()
        self.assertEqual({r["id"] for r in report["runs"]}, {"R0001", "R0002"})
        commands = [step["command"] for step in report["nextSteps"]]
        self.assertTrue(any(c.endswith("sync --run R0002") for c in commands))
        self.assertFalse(any("start" in c for c in commands))

    # todo 的 intake 卡未派工 → start
    def test_todo_intake_suggests_start(self):
        self.intake()
        report = self.recover()
        self.assertEqual(len(report["nextSteps"]), 1)
        step = report["nextSteps"][0]["command"]
        for part in (" start --task F001.T01 --repo skill --title 恢复入口 --brief <派工说明> --scope scripts",):
            self.assertIn(part, step.replace("'", ""))
        self.assertTrue(step.startswith("project.py --path "), step)
        self.assertEqual(report["cards"][0]["run"], [])

    # 只读：不 save、不写索引、不取锁
    def test_recover_never_saves_or_touches_lease(self):
        self.intake()
        self.attached()
        project.save(self.root, self.data)
        self.persist = False
        before = self.read()
        self.mock("project.save", mock.Mock(side_effect=AssertionError("recover 不得 save")))
        self.recover()
        self.assertEqual(self.read(), before)
        self.assertNotIn("controlThread", json.loads(before))

    # ---- P0-2d：已结算 Run 的树被清理后 status 不再报错 ----
    def closed_run(self, ident="R0009", state="accepted"):
        run = self.attached(ident=ident, state=state, column="done")
        self.cards[0]["column"] = "done"
        return run

    def test_status_skips_removed_tree_for_closed_run(self):
        self.intake()
        run = self.closed_run()
        import shutil
        shutil.rmtree(run["worktree"])                      # 用户 worktree remove 后的现场
        project.save(self.root, self.data)
        report = self.status()
        self.assertEqual([e for e in report["errors"] if e[0] == "R0009"], [], report["errors"])
        self.assertEqual([h["run"] for h in report["history"]], ["R0009"])
        self.assertEqual(report["history"][0]["live"], "frozen")
        # closed run 不再触碰树目录：任何 git -C <tree> 调用都不该发生
        self.assertFalse(any(Path(c[0]) == Path(run["worktree"]) for c in self.git_calls), self.git_calls)

    def test_status_skips_removed_tree_for_cancelled_and_superseded(self):
        self.intake()
        for ident, state in (("R0009", "cancelled"), ("R0010", "superseded")):
            self.closed_run(ident=ident, state=state)
            import shutil
            shutil.rmtree(self.data["runs"][-1]["worktree"])
        project.save(self.root, self.data)
        report = self.status()
        self.assertEqual([e for e in report["errors"] if e[0] in ("R0009", "R0010")], [], report["errors"])

    def test_status_still_reports_removed_tree_for_active_run(self):
        self.intake()
        run = self.attached()
        import shutil
        shutil.rmtree(run["worktree"])
        project.save(self.root, self.data)
        report = self.status()
        self.assertTrue(any(e[0] == "R0001" and "工作树" in e[1] for e in report["errors"]), report["errors"])

    def status(self):
        out = io.StringIO()
        with (mock.patch.object(sys, "argv", ["project.py", "--path", str(self.root), "status"]),
              mock.patch.object(project.native, "require_pmo", lambda: None),
              contextlib.redirect_stdout(out)):
            print(json.dumps(project.main(), ensure_ascii=False))
        return json.loads(out.getvalue())

    def test_unregistered_card_reported_in_errors(self):
        self.cards.append(card_item("c_stray", "手工卡"))
        report = self.recover()
        self.assertTrue(any("未登记卡片" in e[1] for e in report["errors"]))

    # controlThread：mine / expired
    def test_control_thread_mine(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        self.data["controlThread"] = project.lease_record("t_me", now.isoformat(timespec="seconds"), now)
        project.save(self.root, self.data)
        control = self.recover()["controlThread"]
        self.assertEqual((control["threadId"], control["mine"], control["active"]), ("t_me", True, True))
        self.assertFalse(control["expired"])
        self.assertTrue(control["leaseUntil"])

    def test_control_thread_other_expired(self):
        self.data["controlThread"] = dict(threadId="t_other", leaseUntil="2020-01-01T00:00:00+00:00")
        project.save(self.root, self.data)
        control = self.recover()["controlThread"]
        self.assertEqual((control["threadId"], control["mine"], control["active"]), ("t_other", False, False))
        self.assertTrue(control["expired"])

    # resumeCommand / boardId / activeRuns / 追问路由
    def test_outputs_resume_command_board_active_runs(self):
        self.intake()
        self.attached()
        self.data["controlThread"] = project.lease_record("t_me", "2026-01-01T00:00:00+00:00")
        project.save(self.root, self.data)
        report = self.recover()
        self.assertEqual(report["resumeCommand"], "alma://thread/t_me")
        self.assertEqual(report["boardId"], BOARD)
        self.assertEqual(report["activeRuns"], ["R0001"])
        self.assertEqual(report["controlThread"]["threadId"], "t_me")
        self.assertEqual(report["controlThreadState"], "exists")
        self.assertFalse(any(c[:2] == ("project", "assign") for c in self.assign_calls), "recover 只读，不得 assign")
        self.assertFalse(any("bot ask" in s["command"] or "thread notify" in s.get("notify", "") for s in report["nextSteps"]))

    def test_expired_lease_but_thread_alive_routes_followup_to_original_thread(self):
        self.intake()
        self.attached()
        self.data["controlThread"] = dict(threadId="t_old", leaseUntil="2020-01-01T00:00:00+00:00")
        project.save(self.root, self.data)
        report = self.recover()
        step = report["nextSteps"][0]
        self.assertEqual(step["thread"], "t_old")
        self.assertIn("alma thread notify t_old", step["notify"])
        self.assertIn("不要新开", step["reason"])
        self.assertEqual(step["resume"], "alma://thread/t_old")
        self.assertFalse(any("bot ask" in s["command"] for s in report["nextSteps"]), "线程仍在不得建议新开 PMO 会话")

    def test_expired_lease_and_archived_thread_falls_back_to_bot_ask(self):
        self.data["controlThread"] = dict(threadId="t_old", leaseUntil="2020-01-01T00:00:00+00:00")
        project.save(self.root, self.data)
        self.archived.add("t_old")
        step = self.recover()["nextSteps"][0]
        self.assertIn("已归档", step["reason"])
        self.assertIn("alma bot ask pmo", step["command"])

    def test_no_control_thread_gives_no_routing_step(self):
        steps = self.recover()["nextSteps"]
        self.assertFalse(any("thread notify" in s.get("notify", "") or "bot ask" in s["command"] for s in steps))

    def test_control_thread_absent(self):
        control = self.recover()["controlThread"]
        self.assertIsNone(control["threadId"])
        self.assertTrue(control["expired"])


if __name__ == "__main__":
    unittest.main()
