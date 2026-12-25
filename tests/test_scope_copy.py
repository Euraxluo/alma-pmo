"""P1-1 scope-dirty 降级：start --copy 把根检出未提交内容复制进任务树；finish --integrate 对 copiedPaths
校验 sha256、ff 前只 stash 这些路径、ff 后 pop；pop 冲突保留 stash 并报错。
git 全部真实（系统临时目录里的真仓库），只 mock Alma 看板/会话/HTTP。"""
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import project  # noqa: E402
import test_intake as base  # noqa: E402

CANDIDATE = None  # 由真实提交填入


def real_git(path, *args, raw=False):
    return project.native.command("git", "--no-optional-locks", "-C", str(path), *args, raw=raw)


class ScopeCopyCase(unittest.TestCase):
    def setUp(self):
        self.stash_log = []
        # 不走 IntakeCase.setUp 的假仓库：先建真仓库再复用其 mock 装配
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve() / "proj"
        (self.root / ".alma").mkdir(parents=True)
        self.repo = self.root / "proj-skill"
        self.repo.mkdir()
        self.git(self.repo, "init", "-q", "-b", "main")
        self.git(self.repo, "config", "user.email", "t@t")
        self.git(self.repo, "config", "user.name", "t")
        (self.repo / ".gitignore").write_text("*.log\n")
        (self.repo / "keep.txt").write_text("keep\n")
        (self.repo / "SKILL.md").write_text("# head\n")
        (self.repo / "scripts").mkdir()
        (self.repo / "scripts/x.py").write_text("x = 1\n")
        self.commit("init")
        self.base_head = self.git(self.repo, "rev-parse", "HEAD")
        self.data = dict(schema=project.SCHEMA, name="proj", root=str(self.root), projectId="ws_1", boardId=base.BOARD,
                         repos={"skill": {"dir": "proj-skill", "path": str(self.repo), "workspaceId": None,
                                          "machine": "local", "integratedHead": self.base_head}},
                         runs=[], tasks={})
        self.data["repos"]["skill"].update(external=True, branch="main")  # 现场 alma-pmo 即外部仓
        project.save(self.root, self.data)
        self.board = base.FakeBoard([])
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.mock("project.get", self.fake_get)
        self.mock("native.alma", self.board.alma)
        self.mock("project.alma", self.board.alma)
        def logged(path, *args, raw=False):
            if args[:1] == ("stash",):
                self.stash_log.append((str(path), args))
            return real_git(path, *args, raw=raw)
        self.mock("native.git", logged)
        self.mock("project.git", logged)
        self.mock("native.workspaces", lambda: [dict(workspace_id="hc:1", folder=str(self.repo), label="ws")])
        self.mock("native.observe", lambda run, card, spaces: ("idle", dict(
            agentSessionId="s_" + (run.get("paneId") or "p1"), paneId=run.get("paneId") or "p1", agent=run["agent"])))
        self.mock("native.receipt", lambda run, card, live, session, head: dict(
            verdict="PASS", digest="d", gateError=None, agentSessionId=session["agentSessionId"]))
        self.mock("time.sleep", lambda s: None)
        self.stack.enter_context(mock.patch.dict(os.environ, {"ALMA_THREAD_ID": "t1"}))
        self.seen = set()
        inner_alma = self.board.alma

        def alma(*args):
            out = inner_alma(*args)
            if args[:2] == ("board", "send"):
                next(c for c in self.board.cards if c["id"] == args[2])["history"].append({"after": "sent"})
            if args[:2] == ("board", "run"):
                target = next(c for c in self.board.cards if c["id"] == args[2])
                if target["id"] not in self.seen:
                    target["chat"]["paneId"] = "p_%d" % (len(self.seen) + 1)
                    self.seen.add(target["id"])
            return out
        self.mock("project.alma", alma)
        self.mock("native.alma", alma)

    def git(self, path, *args, raw=False):
        return real_git(path, *args, raw=raw)

    def commit(self, message):
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-q", "-m", message)

    def start(self, *extra, scope=("SKILL.md", "scripts")):
        argv = ["start", "--task", "F001.T01", "--repo", "skill", "--title", "标题 Title", "--brief", "开发"]
        for item in scope:
            argv += ["--scope", item]
        return self.run_main(argv + list(extra))

    def dirty_root(self):
        (self.repo / "SKILL.md").write_text("# user wip\n")
        (self.repo / "scripts/new.py").write_text("n = 1\n")          # untracked
        (self.repo / "scripts/debug.log").write_text("log\n")          # ignored
        (self.repo / "keep.txt").write_text("dirty outside scope\n")   # scope 外脏，不该被复制/干扰

    def attached(self):
        """脏根检出上以 --copy 启动，执行者在复制内容之上提交候选并通过独立评审。"""
        self.dirty_root()
        report = self.start("--copy")
        run = self.read()["runs"][0]
        self.assertEqual(run["state"], "running")
        tree = Path(run["worktree"])
        self.git(tree, "config", "user.email", "t@t")
        self.git(tree, "config", "user.name", "t")
        (tree / "scripts/x.py").write_text("x = 2\n")
        # 复制进来的 SKILL.md 原样随任务提交（典型 --copy：把用户的未提交内容一起带进集成）；执行者不动它
        self.assertEqual((tree / "SKILL.md").read_text(), "# user wip\n")
        self.git(tree, "add", "SKILL.md", "scripts/x.py", ".gitignore")
        self.git(tree, "commit", "-q", "-m", "feat")
        # 任务树里的 untracked/ignored 副本不提交（提交它们会让 ff 把根检出同名文件变成 tracked，pop 必冲突）
        for rel in ("scripts/new.py", "scripts/debug.log"):
            (tree / rel).unlink()
        self.assertFalse(self.git(tree, "status", "--porcelain", "-uall"))
        candidate = self.git(tree, "rev-parse", "HEAD")
        next(c for c in self.board.cards if c["id"] == run["cardId"])["column"] = "review"
        review = self.run_main(["review", "--run", "R0001", "--brief", "评审"])["run"]
        self.assertEqual((lambda r: (r["state"], r["head"]))(self.read()["runs"][0]), ("waiting_review", candidate))
        self.run_main(["finish", "--run", "R0002", "--head", candidate, "--evidence", "评审通过"])
        data = self.read()
        self.assertEqual(next(r for r in data["runs"] if r["id"] == "R0002")["state"], "accepted")
        return run, candidate, tree

    # ---- start ----
    def test_without_copy_still_rejects(self):
        self.dirty_root()
        with self.assertRaisesRegex(ValueError, "未提交改动重叠"):
            self.start()
        self.assertEqual(self.read()["runs"], [])

    def test_copy_copies_dirty_content_into_tree(self):
        self.dirty_root()
        report = self.start("--copy", "--scope", "SKILL.md")
        run = self.read()["runs"][0]
        self.assertEqual(run["state"], "running")
        tree = Path(run["worktree"])
        self.assertEqual((tree / "SKILL.md").read_text(), "# user wip\n")           # 工作区内容，不是 HEAD
        self.assertEqual((tree / "scripts/new.py").read_text(), "n = 1\n")         # untracked 也复制
        self.assertEqual((tree / "scripts/debug.log").read_text(), "log\n")        # ignored 也复制
        self.assertFalse((tree / "keep.txt").read_text().startswith("dirty"))      # scope 外不碰
        recorded = {item["path"]: item["sha256"] for item in run["copiedPaths"]["paths"]}
        self.assertEqual(set(recorded), {"SKILL.md", "scripts/new.py", "scripts/debug.log"})
        self.assertEqual(recorded["SKILL.md"], hashlib.sha256(b"# user wip\n").hexdigest())
        self.assertEqual(run["copiedPaths"]["source"], "root-workspace")
        self.assertIn("已按根检出工作区当前内容复制进任务树", run["brief"])
        self.assertIn("--copy", json.dumps(self.board.calls, ensure_ascii=False))  # 卡体也说明
        # 根检出未动
        # keep.txt(改) + SKILL.md(改) + scripts/new.py(未跟踪)；debug.log 被 ignore 不显示
        self.assertEqual(len(self.git(self.repo, "status", "--porcelain", "-uall").splitlines()), 3)

    def test_copy_rejected_on_parent_actions(self):
        run = self.attached()[0]
        for action in ("continue", "rework", "review"):
            with self.assertRaisesRegex(ValueError, "--copy 仅首次派工可用"):
                self.run_main([action, "--run", "R0001", "--brief", "下一轮", "--copy"])
        self.assertEqual(len(self.read()["runs"]), 2)  # 只有 R0001 + 已 accepted 的 R0002，没有新 Run

    def test_copy_clean_root_is_noop(self):
        report = self.start("--copy")
        self.assertNotIn("copiedPaths", self.read()["runs"][0])
        self.assertNotIn("--copy", report["run"]["brief"])

    # ---- finish --integrate ----
    def test_integrate_rejects_when_root_copy_changed(self):
        run, candidate, _ = self.attached()
        (self.repo / "SKILL.md").write_text("# user changed again\n")
        with self.assertRaisesRegex(ValueError, "start --copy 之后又被修改.*SKILL.md"):
            self.run_main(["finish", "--run", "R0001", "--head", candidate, "--evidence", "验收通过", "--integrate"])
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), self.base_head)  # 未 ff
        self.assertEqual(self.git(self.repo, "stash", "list"), "")                 # 未 stash
        self.assertNotIn("pending", self.read()["runs"][0])

    def test_integrate_ff_with_stash_pop(self):
        run, candidate, tree = self.attached()
        before = self.git(self.repo, "status", "--porcelain", "-uall")
        report = self.run_main(["finish", "--run", "R0001", "--head", candidate, "--evidence", "验收通过", "--integrate"])
        self.assertEqual(report["accepted"], "R0001")
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), candidate)      # ff 成功
        self.assertEqual(self.git(self.repo, "stash", "list"), "")                 # pop 后无残留
        self.assertEqual(self.git(self.repo, "status", "--porcelain", "-uall").strip(),
                         "\n".join(l for l in before.splitlines() if "SKILL.md" not in l).strip())  # 仅 SKILL.md 变干净
        self.assertEqual((self.repo / "SKILL.md").read_text(), "# user wip\n")            # 已跟踪且干净：用户的改动随任务提交
        self.assertNotIn("SKILL.md", self.git(self.repo, "status", "--porcelain", "-uall"))
        self.assertEqual((self.repo / "scripts/debug.log").read_text(), "log\n")   # 仍 ignored、未提交
        self.assertEqual((self.repo / "scripts/new.py").read_text(), "n = 1\n")     # 仍 untracked
        self.assertEqual(self.read()["repos"]["skill"]["integratedHead"], candidate)
        pushes = [c for c in self.stash_log if c[1][:3] == ("stash", "push", "--all")]
        self.assertEqual(len(pushes), 1)
        self.assertEqual(sorted(pushes[0][1][pushes[0][1].index("--") + 1:]),
                         ["SKILL.md", "scripts/debug.log", "scripts/new.py"])

    def mock(self, name, value):
        self.stack.enter_context(mock.patch(name, value))

    def fake_get(self, endpoint):
        if endpoint == "boards/" + base.BOARD:
            return dict(board=dict(id=base.BOARD, cwd=str(self.root), parallel=0, follow=None, counts={}),
                        cards=list(self.board.cards))
        if endpoint.startswith("boards/cards/"):
            return {"card": next((c for c in self.board.cards if c["id"] == endpoint.split("/")[-1]), None)}
        if endpoint == "workspaces":
            return [dict(id="ws_1", path=str(self.root))]
        raise AssertionError("unexpected GET " + endpoint)

    def run_main(self, argv):
        out = io.StringIO()
        with (mock.patch.object(sys, "argv", ["project.py", "--path", str(self.root)] + argv),
              mock.patch.object(project.native, "require_pmo", lambda: None),
              contextlib.redirect_stdout(out)):
            print(json.dumps(project.main(), ensure_ascii=False))
        return json.loads(out.getvalue())

    def read(self):
        return json.loads((self.root / ".alma/project-runtime.json").read_text())

    def test_integrate_pop_conflict_keeps_stash(self):
        run, candidate, tree = self.pop_conflict()
        self.seen = set()
        with self.assertRaisesRegex(ValueError, "暂存恢复冲突.*stash@\\{0\\}.*git stash show -p.*git stash drop"):
            self.run_main(["finish", "--run", "R0001", "--head", candidate, "--evidence", "验收通过", "--integrate"])
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), candidate)   # 已 ff
        self.assertIn("pmo-copied R0001", self.git(self.repo, "stash", "list"))  # stash 保留
        kept = self.read()["runs"][0]["stashKept"]
        self.assertEqual(kept["paths"], ["SKILL.md", "scripts/debug.log", "scripts/new.py"])
        self.assertNotIn("pending", self.read()["runs"][0])
        status = self.run_main(["status", "--run", "R0001"])
        self.assertEqual(status["active"][0]["stashKept"]["ref"], "stash@{0}")
        rec = self.run_main(["recover", "--run", "R0001"])
        self.assertEqual(rec["runs"][0]["stashKept"]["paths"], ["SKILL.md", "scripts/debug.log", "scripts/new.py"])
        # 用户按指引手工解决（接受任务版本）：清掉未合并索引、还原冲突文件、drop 保留的 stash，finish 续接完成结算
        self.git(self.repo, "reset", "-q", "--", "SKILL.md")
        self.git(self.repo, "checkout", "-q", "--", "SKILL.md")
        self.git(self.repo, "stash", "drop")
        report = self.run_main(["finish", "--run", "R0001", "--head", candidate, "--evidence", "验收通过", "--integrate"])
        self.assertEqual(report["accepted"], "R0001")

    def pop_conflict(self):
        """复现现场：任务提交改了复制进来的 SKILL.md → finish --integrate pop 冲突，ff 已完成、stash 保留。"""
        run, candidate, tree = self.attached()
        # 任务期间用户把 keep.txt 也改脏（scope 外，不在 copiedPaths，不参与 stash）；与 ff 无关
        # 让 pop 必然冲突：执行者在复制进来的 SKILL.md 上继续改并提交（与用户的未提交改动同一 hunk）；
        # ff 后根检出 SKILL.md 是执行者版本，pop 要把用户的旧修改叠回去 → 同一 hunk 冲突
        (tree / "SKILL.md").write_text("# user wip + executor\n")
        self.git(tree, "add", "-A")
        self.git(tree, "commit", "-q", "-m", "edit copied file")
        candidate = self.git(tree, "rev-parse", "HEAD")
        data = self.read()
        impl = data["runs"][0]
        self.git(tree, "config", "user.email", "t@t")
        # 把评审换成针对新候选（直接造独立评审，简化流程）
        review = dict(data["runs"][1], head=candidate, base=candidate, cardId=None,
                      receipt=dict(verdict="PASS", agentSessionId="s_review"), session=dict(agentSessionId="s_review"))
        review["id"] = "R0003"
        review["title"] = "[F001.T01][review R0003] 标题"
        item = base.card_item("c_r3", review["title"], column="done", cwd=review["worktree"],
                              chat=dict(paneId="p_review", workspaceId="hc:1"))
        item["workspace"] = "hc:1"
        self.board.cards.append(item)
        review["cardId"] = "c_r3"
        data["runs"].append(review)
        impl.update(reviewId="R0003", receipt=dict(verdict="PASS", digest="d", agentSessionId="s_p1"),
                    session=dict(agentSessionId="s_p1"), head=candidate)
        project.save(self.root, data)
        return run, candidate, tree

    def test_retry_finish_after_pop_conflict_resolves_stash_then_settles(self):
        run, candidate, tree = self.pop_conflict()
        with self.assertRaisesRegex(ValueError, "暂存恢复冲突"):
            self.run_main(["finish", "--run", "R0001", "--head", candidate, "--evidence", "验收通过", "--integrate"])
        self.assertEqual(self.git(self.repo, "status", "--porcelain").count("UU"), 1)
        # 用户按指引处理 UU（接受任务版本）但还没 drop stash → 直接重试 finish 应结算成功，不再被 sha256 校验挡住
        self.git(self.repo, "reset", "-q", "--", "SKILL.md")
        self.git(self.repo, "checkout", "-q", "--", "SKILL.md")
        report = self.run_main(["finish", "--run", "R0001", "--head", candidate, "--evidence", "验收通过", "--integrate"])
        self.assertEqual(report["accepted"], "R0001")
        data = self.read()
        done = data["runs"][0]
        self.assertEqual((done["state"], done["integrated"]), ("accepted", True))
        self.assertNotIn("pending", done)
        self.assertEqual(done["stashKept"]["ref"], "stash@{0}")          # 仍提示用户处理残留 stash
        self.assertEqual(data["repos"]["skill"]["integratedHead"], candidate)
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), candidate)
        self.assertEqual(len([c for c in self.stash_log if c[1][:2] == ("stash", "push")]), 1)  # 重试未再 stash
        self.assertIn("pmo-copied R0001", self.git(self.repo, "stash", "list"))       # stash 未被工具动
        self.assertEqual((self.repo / "SKILL.md").read_text(), "# user wip + executor\n")
        self.assertNotIn("SKILL.md", self.git(self.repo, "status", "--porcelain"))

    def test_retry_finish_after_pop_conflict_with_unresolved_uu_still_settles(self):
        run, candidate, tree = self.pop_conflict()
        with self.assertRaisesRegex(ValueError, "暂存恢复冲突"):
            self.run_main(["finish", "--run", "R0001", "--head", candidate, "--evidence", "验收通过", "--integrate"])
        before = self.git(self.repo, "status", "--porcelain")
        self.assertIn("UU", before)
        # 不处理 UU 直接重试：HEAD==head，跳过 copiedPaths 校验和 stash/ff/pop，直接结算
        report = self.run_main(["finish", "--run", "R0001", "--head", candidate, "--evidence", "验收通过", "--integrate"])
        self.assertEqual(report["accepted"], "R0001")
        done = self.read()["runs"][0]
        self.assertEqual((done["state"], done["integrated"]), ("accepted", True))
        self.assertEqual(done["stashKept"]["paths"], ["SKILL.md", "scripts/debug.log", "scripts/new.py"])
        self.assertEqual(self.git(self.repo, "status", "--porcelain"), before)      # 冲突现场原样留给用户
        self.assertEqual(len([c for c in self.stash_log if c[1][:2] == ("stash", "push")]), 1)
        status = self.run_main(["status", "--run", "R0001"])
        self.assertEqual(status["history"][0]["stashKept"]["ref"], "stash@{0}")
        self.assertEqual([e for e in status["errors"] if e[0] == "R0001"], [])

    def test_integrate_skips_stash_when_user_committed_copy(self):
        run, candidate, _ = self.attached()
        # 用户在任务期间自己提交了 SKILL.md（内容与复制时一致）→ 不再脏，不需要 stash，但 ff 需要它是祖先
        (self.repo / "SKILL.md").write_text("# user wip\n")
        (self.repo / "keep.txt").write_text("keep\n")
        self.git(self.repo, "add", "SKILL.md", "keep.txt")
        self.git(self.repo, "commit", "-q", "-m", "user commit")
        user_head = self.git(self.repo, "rev-parse", "HEAD")
        data = self.read()
        data["repos"]["skill"]["integratedHead"] = user_head
        data["runs"][0]["integrationBase"] = user_head
        project.save(self.root, data)
        with self.assertRaisesRegex(ValueError, "集成基线|快进|ancestor"):
            self.run_main(["finish", "--run", "R0001", "--head", candidate, "--evidence", "验收通过", "--integrate"])

    def test_integrate_rejected_by_advanced_base_leaves_no_stash(self):
        """集成分支已被用户 commit 推进：finish 在 stash 之前就拒绝，根检出原状、无 stash 残留。"""
        run, candidate, tree = self.attached()
        (self.repo / "keep.txt").write_text("user moved on\n")  # scope 外，不被 copiedPaths 覆盖
        self.git(self.repo, "add", "keep.txt")
        self.git(self.repo, "commit", "-qm", "user commit")
        user_head = self.git(self.repo, "rev-parse", "HEAD")
        data = self.read()
        data["repos"]["skill"]["integratedHead"] = user_head
        project.save(self.root, data)
        before = self.git(self.repo, "status", "--porcelain", "-uall")
        with self.assertRaisesRegex(ValueError, "集成基线已经变化"):
            self.run_main(["finish", "--run", "R0001", "--head", candidate, "--evidence", "验收通过", "--integrate"])
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), user_head)   # 未 ff
        self.assertEqual(self.git(self.repo, "stash", "list"), "")              # 无 stash
        self.assertEqual(self.git(self.repo, "status", "--porcelain", "-uall"), before)  # 脏副本原样
        self.assertNotIn("stashKept", self.read()["runs"][0])
        self.assertEqual([c for c in self.stash_log if c[1][:2] == ("stash", "push")], [])

    # ---- visibility ----
    def test_status_and_recover_show_copied_paths(self):
        self.dirty_root()
        self.start("--copy")
        status = self.run_main(["status", "--run", "R0001"])
        self.assertEqual([i["path"] for i in status["active"][0]["copiedPaths"]["paths"]],
                         ["SKILL.md", "scripts/debug.log", "scripts/new.py"])
        rec = self.run_main(["recover", "--run", "R0001"])
        self.assertEqual(rec["runs"][0]["copiedPaths"]["source"], "root-workspace")


if __name__ == "__main__":
    unittest.main()
