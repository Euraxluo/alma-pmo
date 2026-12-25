"""workspace 祖先匹配、init 目录放宽、migrate-board。全部 mock，不调用真实 alma/herdr。"""
import contextlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import native  # noqa: E402
import project  # noqa: E402

HOME = Path("/mockhome")
REPO = HOME / "src" / "app" / "repo"


def space(folder, ident):
    return {"workspace_id": ident, "folder": folder}


class MatchingWorkspaceCase(unittest.TestCase):
    def match(self, spaces, repo=REPO):
        with mock.patch.object(native, "workspaces", return_value=spaces), \
                mock.patch.object(Path, "home", return_value=HOME):
            return native.matching_workspace(repo)

    def test_exact_match_wins_over_ancestor(self):
        self.assertEqual(self.match([space(str(HOME / "src"), "a"), space(str(REPO), "repo")])["workspace_id"], "repo")

    def test_subdirectory_hits_deepest_ancestor(self):
        spaces = [space(str(HOME / "src"), "a"), space(str(HOME / "src" / "app"), "b")]
        self.assertEqual(self.match(spaces)["workspace_id"], "b")

    def test_home_workspace_never_selected(self):
        self.assertIsNone(self.match([space(str(HOME), "tilde"), space("/", "root"), space("~", "tilde2")]))

    def test_same_depth_ancestors_are_ambiguous(self):
        # 不同目录但同深：repo 只可能在其中一个之下，因此真正同深的歧义需 folder 不同路径——用符号链接等价目录模拟
        spaces = [space(str(HOME / "src"), "a"), space(str(HOME / "src"), "b")]
        with self.assertRaisesRegex(ValueError, "多个匹配项"):
            self.match(spaces)

    def test_no_match_returns_none(self):
        self.assertIsNone(self.match([space("/elsewhere/x", "x"), space(str(REPO / "child"), "child")]))


class InitCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name).resolve()
        self.root = base / "proj"
        self.repo = base / "proj-skill"
        self.args = mock.Mock(repos="skill")
        self.args.name = "x 项目"
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(mock.patch.object(project, "locked", lambda root: contextlib.nullcontext()))
        self.stack.enter_context(mock.patch.object(project, "parse_repos", lambda spec: {"skill": None}))
        self.stack.enter_context(mock.patch.object(project, "repo_path", return_value=self.repo))

    def test_allows_worktrees_and_index_backups(self):
        (self.root / ".worktrees" / "skill").mkdir(parents=True)
        (self.root / ".alma").mkdir()
        (self.root / ".alma/project-runtime.json.bak").write_text("{}")
        self.stack.enter_context(mock.patch.object(project, "get", side_effect=lambda endpoint: [] if endpoint == "workspaces" else {"boards": []}))
        self.stack.enter_context(mock.patch.object(project, "alma", side_effect=RuntimeError("stop before create")))
        with self.assertRaisesRegex(RuntimeError, "stop before create"):  # 已越过「目标目录已有内容」检查
            project.initialize(self.root, self.args)

    def test_rejects_unknown_entries(self):
        self.root.mkdir()
        (self.root / "README.md").write_text("x")
        with self.assertRaisesRegex(ValueError, "目标目录已有内容"):
            project.initialize(self.root, self.args)

    def test_existing_index_keeps_board_and_project(self):
        (self.root / ".alma").mkdir(parents=True)
        (self.repo / ".git").mkdir(parents=True)
        index = self.root / ".alma/project-runtime.json"
        index.write_text(json.dumps(dict(
            schema=project.SCHEMA, name="x 项目", root=str(self.root), projectId="ws_old", boardId="b_old",
            repos={"skill": {"dir": "proj-skill", "path": str(self.repo), "external": True}}, runs=[], tasks={})))
        proj = {"id": "ws_old", "name": "x 项目", "path": str(self.root)}
        brd = {"id": "b_old", "name": "x 项目", "cwd": str(self.root), "parallel": 0}

        def get(endpoint):
            if endpoint == "workspaces":
                return [proj]
            if endpoint == "boards":
                return {"boards": [brd]}
            return {"board": brd, "cards": []}
        self.stack.enter_context(mock.patch.object(project, "get", side_effect=get))
        self.stack.enter_context(mock.patch.object(project, "git", return_value=str(self.repo)))
        alma = self.stack.enter_context(mock.patch.object(project, "alma"))
        out = project.initialize(self.root, self.args)
        self.assertEqual((out["project"], out["board"]), ("ws_old", "b_old"))
        self.assertEqual(alma.call_args_list, [])  # 不 create、不 new board
        self.assertEqual(json.loads(index.read_text())["boardId"], "b_old")


class PrepareWorkspaceCase(unittest.TestCase):
    def prepare(self, registered):
        data = {"name": "p", "repos": {"skill": {"workspaceId": registered, "dir": "repo", "path": str(REPO), "external": True}}}
        with mock.patch.object(project, "matching_workspace", return_value=space(str(HOME / "src"), "ws_parent")), \
                mock.patch.object(project, "save") as save, mock.patch.object(project, "alma") as alma:
            wid = project.prepare_workspace(HOME / "proj", data, "skill", "pi")
        alma.assert_not_called()  # 不新建 workspace
        save.assert_called_once()
        return wid, data["repos"]["skill"]["workspaceFolder"]

    def test_reuses_registered_ancestor(self):
        self.assertEqual(self.prepare("ws_parent")[0], "ws_parent")

    def test_first_time_registers_ancestor(self):
        wid, folder = self.prepare(None)
        self.assertEqual((wid, folder), ("ws_parent", str(HOME / "src")))

    def test_different_workspace_id_rejected(self):
        with mock.patch.object(project, "matching_workspace", return_value=space(str(HOME / "src"), "ws_parent")), \
                mock.patch.object(project, "save"), mock.patch.object(project, "alma") as alma:
            data = {"name": "p", "repos": {"skill": {"workspaceId": "ws_other", "dir": "repo", "path": str(REPO), "external": True}}}
            with self.assertRaisesRegex(ValueError, "Workspace 身份变化"):
                project.prepare_workspace(HOME / "proj", data, "skill", "pi")
        alma.assert_not_called()


class MigrateBoardCase(unittest.TestCase):
    def test_copies_and_skips_same_title(self):
        current = {"board": {"id": "b_new", "cwd": str(HOME / "p"), "parallel": 0, "follow": None},
                   "cards": [{"id": "c_keep", "title": "[F001.T01] 已有", "body": "x", "cwd": "/a", "column": "todo"}]}
        old = {"board": {"id": "b_old"}, "cards": [
            {"id": "o1", "title": "[F001.T01] 已有", "body": "dup", "cwd": "/a"},
            {"id": "o2", "title": "[F002.T01] 新卡", "body": "body2", "cwd": "/w/f002"},
            {"id": "o3", "title": "无 cwd 卡", "body": "b3"}]}

        def get(endpoint):
            return old if endpoint == "boards/b_old" else current

        def add(*args):
            cwd = args[args.index("--cwd") + 1] if "--cwd" in args else None
            current["cards"].append(dict(id="c_%d" % len(current["cards"]), title=args[3],
                                         body=args[args.index("--body") + 1], cwd=cwd, column="todo"))
            return "{}"
        with mock.patch.object(project, "get", side_effect=get), mock.patch.object(project, "alma", side_effect=add):
            out = project.migrate_board(HOME / "p", {"boardId": "b_new", "root": str(HOME / "p")}, mock.Mock(source="b_old"), current)
        self.assertEqual([c["title"] for c in out["migrated"]], ["[F002.T01] 新卡", "无 cwd 卡"])
        self.assertEqual(out["migrated"][0]["cwd"], "/w/f002")
        self.assertEqual([c["id"] for c in out["skipped"]], ["o1"])
        self.assertEqual(len(old["cards"]), 3)  # 旧板不变
        new_cards = [c for c in current["cards"] if c["id"] != "c_keep"]
        self.assertEqual([(c["title"], c["body"], c["cwd"], c["column"]) for c in new_cards],
                         [("[F002.T01] 新卡", "body2", "/w/f002", "todo"), ("无 cwd 卡", "b3", None, "todo")])

    def test_rejects_same_or_invalid_board(self):
        for source in ("b_new", "bad id"):
            with self.assertRaises(ValueError):
                project.migrate_board(HOME / "p", {"boardId": "b_new"}, mock.Mock(source=source), {"cards": []})


if __name__ == "__main__":
    unittest.main()
