"""Codex 目录信任前置（codex_trust）与 workspace/正式 Run 接线回归。"""
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import codex_trust  # noqa: E402
import project  # noqa: E402
from test_intake import IntakeMixin  # noqa: E402


def git(cwd, *args):
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="T", GIT_COMMITTER_EMAIL="t@example.invalid")
    return subprocess.check_output(["git", *args], cwd=cwd, text=True, env=env).strip()


class TrustFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.home = self.base / "codex-home"
        self.home.mkdir()
        self.config = self.home / "config.toml"
        self.original = 'model = "gpt"\n\n[projects."/already/trusted"]\ntrust_level = "trusted"\n'
        self.config.write_text(self.original)
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(mock.patch.dict(os.environ, {"CODEX_HOME": str(self.home)}))
        self.root = (self.base / "proj").resolve()
        self.root.mkdir()
        self.repo = self.root / "proj-app"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "a.txt").write_text("base\n")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-qm", "base")
        self.trees = []
        for i in range(1, 5):
            tree = self.root / ".worktrees" / "app" / ("R%04d" % i)
            tree.parent.mkdir(parents=True, exist_ok=True)
            git(self.repo, "worktree", "add", "-q", "-b", "task/R%04d" % i, str(tree), "HEAD")
            self.trees.append(tree)
        self.trust_repo()

    def trust_repo(self):
        text = self.config.read_text()
        text += '\n[projects.%s]\ntrust_level = "trusted"\n' % json.dumps(str(self.repo))
        self.config.write_text(text)

    def entries(self):
        return codex_trust._projects(self.config.read_text())

    def key(self, path):
        return str(codex_trust.normalize(path))


class EnsureTrustCase(TrustFixture):
    def ensure(self, target, **kwargs):
        kwargs.setdefault("repo", self.repo)
        kwargs.setdefault("project_root", self.root)
        return codex_trust.ensure_trust(target, **kwargs)

    def test_adds_managed_worktree_preserves_original_config_and_dedupes(self):
        tree = self.trees[0]
        before = self.config.read_text()
        self.assertEqual(self.ensure(tree)["action"], "added")
        after = self.config.read_text()
        self.assertTrue(after.startswith(before))  # 原配置逐字保留，只追加
        self.assertEqual(self.entries()[self.key(tree)]["trust_level"], "trusted")
        again = self.ensure(tree)
        self.assertEqual(again["action"], "trusted")
        self.assertEqual(self.config.read_text(), after)  # 去重不重复写

    def test_preserves_explicit_untrusted_and_stops(self):
        tree = self.trees[0]
        original = self.config.read_text() + '\n[projects.%s]\ntrust_level = "untrusted"\n' % json.dumps(str(tree))
        self.config.write_text(original)
        with self.assertRaisesRegex(ValueError, "显式标记为非 trusted"):
            self.ensure(tree)
        self.assertEqual(self.config.read_text(), original)

    def test_skips_when_main_repo_not_trusted(self):
        # 用未受信任的另一主仓，工作树路径仍在该项目 .worktrees 下
        other = self.root / "other-app"
        other.mkdir()
        git(other, "init", "-q", "-b", "main")
        (other / "b.txt").write_text("x\n")
        git(other, "add", "b.txt")
        git(other, "commit", "-qm", "base")
        tree = self.root / ".worktrees" / "other" / "R0001"
        tree.parent.mkdir(parents=True)
        git(other, "worktree", "add", "-q", "-b", "task/other", str(tree), "HEAD")
        before = self.config.read_text()
        self.assertEqual(self.ensure(tree, repo=other)["action"], "skipped")
        self.assertEqual(self.config.read_text(), before)

    def test_skips_unmanaged_or_foreign_directories(self):
        before = self.config.read_text()
        foreign = self.root / "not-a-worktree"
        foreign.mkdir()
        self.assertEqual(self.ensure(foreign)["action"], "skipped")
        # 非两级的其他目录（仓库本身不是 .worktrees 下的 worktree）
        self.assertEqual(self.ensure(self.repo)["action"], "trusted")
        # 别项目的 worktree 目录不能借本主仓的信任
        other_root = self.base / "other-proj"
        tree = other_root / ".worktrees" / "app" / "R0001"
        tree.parent.mkdir(parents=True)
        shutil.copytree(self.trees[0], tree)
        self.assertEqual(self.ensure(tree, project_root=self.root)["action"], "skipped")
        # 同项目 .worktrees 结构但属于其他主仓的 worktree 不能借本主仓的信任
        other_repo = self.root / "other-repo"
        other_repo.mkdir()
        git(other_repo, "init", "-q", "-b", "main")
        (other_repo / "c.txt").write_text("c\n")
        git(other_repo, "add", "c.txt")
        git(other_repo, "commit", "-qm", "base")
        foreign_tree = self.root / ".worktrees" / "other" / "R0001"
        foreign_tree.parent.mkdir(parents=True)
        git(other_repo, "worktree", "add", "-q", "-b", "task/other", str(foreign_tree), "HEAD")
        self.assertEqual(self.ensure(foreign_tree)["action"], "skipped")
        self.assertEqual(self.config.read_text(), before)

    def test_skips_non_codex_and_missing_config(self):
        self.assertEqual(self.ensure(self.trees[0], agent="claude")["action"], "skipped")
        self.config.unlink()
        self.assertEqual(self.ensure(self.trees[0])["action"], "skipped")
        self.assertFalse(self.config.exists())

    def test_normalized_path_existing_entry_dedupes(self):
        tree = self.trees[0]
        alias = str(tree.parent / ".." / "app" / tree.name)
        text = self.config.read_text() + '\n[projects.%s]\ntrust_level = "trusted"\n' % json.dumps(alias)
        self.config.write_text(text)
        self.assertEqual(self.ensure(tree)["action"], "trusted")
        self.assertEqual(self.config.read_text(), text)

    def test_preserves_file_mode_and_leaves_no_temp(self):
        os.chmod(self.config, 0o640)
        self.assertEqual(self.ensure(self.trees[0])["action"], "added")
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o640)
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), ["config.toml", "pmo-trust.lock"])
        self.assertEqual(list(self.home.glob(".config.toml.pmo-*")), [])

    def test_preserves_crlf_and_unrelated_settings_verbatim(self):
        tree = self.trees[0]
        text = ('model = "gpt"\r\napproval_policy = "never"\r\n\r\n[hooks]\r\npre_tool_use = []\r\n\r\n'
                '[projects.%s]\r\ntrust_level = "trusted"\r\n' % json.dumps(str(self.repo)))
        self.config.write_bytes(text.encode("utf-8"))
        before = self.config.read_bytes()
        self.assertEqual(self.ensure(tree)["action"], "added")
        after = self.config.read_bytes()
        self.assertTrue(after.startswith(before))
        self.assertEqual(after.count(b"\r\n"), before.count(b"\r\n"))
        loaded = tomllib.loads(after.decode("utf-8"))
        self.assertEqual(loaded["approval_policy"], "never")
        self.assertEqual(loaded["hooks"], {"pre_tool_use": []})
        self.assertEqual(loaded["projects"][self.key(self.repo)]["trust_level"], "trusted")
        self.assertEqual(loaded["projects"][self.key(tree)]["trust_level"], "trusted")

    def test_concurrent_ensure_writes_all_entries(self):
        errors, results = [], []
        lock = threading.Lock()

        def work(tree):
            try:
                result = self.ensure(tree)
                with lock:
                    results.append(result["action"])
            except Exception as error:  # pragma: no cover
                with lock:
                    errors.append(error)
        threads = [threading.Thread(target=work, args=(tree,)) for tree in self.trees]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(sorted(results), ["added"] * len(self.trees))
        projects = self.entries()
        for tree in self.trees:
            self.assertEqual(projects[self.key(tree)]["trust_level"], "trusted")
        self.assertIn("/already/trusted", projects)
        tomllib.loads(self.config.read_text())


class WiringCase(IntakeMixin, unittest.TestCase):
    def test_prepare_workspace_ensures_trust_before_herdr_new(self):
        events = []
        data = {"name": "p", "repos": {"skill": {"workspaceId": None, "dir": "proj-skill", "path": str(self.repo)}}}
        spaces = [None, {"workspace_id": "hc:new", "folder": str(self.repo)}]
        self.mock("project.matching_workspace", lambda repo: spaces.pop(0))
        self.mock("project.save", lambda *a: None)
        self.mock("project.ensure_codex_trust", lambda *a, **k: events.append(("trust", a[3])))
        self.mock("project.alma", lambda *a: events.append(("alma", a[:3])))
        wid = project.prepare_workspace(self.root, data, "skill", "codex")
        self.assertEqual(wid, "hc:new")
        self.assertEqual([e[0] for e in events], ["trust", "alma"])
        self.assertEqual(events[0][1], "codex")
        self.assertEqual(events[1][1], ("herdr", "new", "--new-workspace"))

    def test_start_ensures_trust_before_board_run_for_codex_worker(self):
        events = []

        def trust(target, **kwargs):
            events.append(("trust", str(codex_trust.normalize(target)), kwargs.get("agent")))
            return dict(action="added")
        self.mock("project.codex_trust.ensure_trust", trust)
        outer = self.board.alma

        def alma(*args):
            events.append(("alma", args))
            return outer(*args)
        self.mock("project.alma", alma)
        self.mock("native.alma", alma)
        self.run_main(["start", "--task", "F001.T01", "--repo", "skill", "--title", "前置 Trust Preflight",
                       "--brief", "最小回归", "--scope", "scripts", "--agent", "codex"])
        run = self.read()["runs"][0]
        tree = str(codex_trust.normalize(run["worktree"]))
        trust_calls = [e for e in events if e[0] == "trust" and e[1] == tree]
        self.assertEqual(trust_calls, [("trust", tree, "codex")])
        trust_index = next(i for i, e in enumerate(events) if e[0] == "trust" and e[1] == tree)
        run_index = next(i for i, e in enumerate(events) if e[0] == "alma" and e[1][:2] == ("board", "run"))
        self.assertLess(trust_index, run_index)  # 信任前置先于正式 worker 启动

    def test_trust_failure_stops_dispatch_and_leaves_retryable_state(self):
        def fail(*args, **kwargs):
            raise ValueError("显式标记为非 trusted")
        self.mock("project.codex_trust.ensure_trust", fail)
        with self.assertRaisesRegex(ValueError, "Codex 目录信任前置失败"):
            self.run_main(["start", "--task", "F001.T01", "--repo", "skill", "--title", "前置 Trust Preflight",
                           "--brief", "最小回归", "--scope", "scripts", "--agent", "codex"])
        self.assertEqual([c for c in self.board.calls if c[:2] == ("board", "run")], [])
        run = self.read()["runs"][0]
        self.assertNotEqual(run["stage"], "dispatching")
        self.assertEqual(run["state"], "reserved")


if __name__ == "__main__":
    unittest.main()
