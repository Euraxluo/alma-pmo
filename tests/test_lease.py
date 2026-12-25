"""项目级 PMO 写锁（controlThread / writer lease）。全部 mock，不调用真实 alma。"""
import contextlib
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
import project  # noqa: E402

BOARD = "b_lease"
REPO_HEAD = "a" * 40
ENV = {"ALMA_THREAD_ID": "t_owner", "ALMA_PMO_LEASE_SECONDS": "100"}


def utc():
    return datetime.datetime.now(datetime.timezone.utc)


class LeaseCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve() / "proj"
        (self.root / ".alma").mkdir(parents=True)
        self.repo = self.root / "proj-skill"
        (self.repo / ".git").mkdir(parents=True)
        self.calls = []
        self.cards = []
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(mock.patch.dict(os.environ, ENV))
        self.data = dict(schema=project.SCHEMA, name="proj", root=str(self.root), projectId="ws_1", boardId=BOARD,
                         repos={"skill": {"dir": "proj-skill", "path": str(self.repo), "workspaceId": None,
                                          "machine": "local", "integratedHead": REPO_HEAD}},
                         runs=[], tasks={})
        project.save(self.root, self.data)
        self.patch("native.require_pmo", lambda: None)
        self.patch("project.get", self.fake_get)
        self.patch("native.alma", self.fake_alma)
        self.patch("project.alma", self.fake_alma)
        self.patch("native.git", self.fake_git)
        self.patch("project.git", self.fake_git)

    def patch(self, name, value):
        self.stack.enter_context(mock.patch(name, value))

    # ---- fakes：任何写操作只记录，不触碰真实 alma ----
    def fake_get(self, endpoint):
        if endpoint == "boards/" + BOARD:
            return dict(board=dict(id=BOARD, cwd=str(self.root), parallel=0, follow=None, counts={}), cards=list(self.cards))
        if endpoint == "workspaces":
            return [dict(id="ws_1", path=str(self.root))]
        raise AssertionError("unexpected GET " + endpoint)

    def fake_alma(self, *args):
        self.calls.append(args)
        if args[:2] == ("board", "add"):
            self.cards.append(dict(id="c_%d" % (len(self.cards) + 1), boardId=BOARD, title=args[3], column="todo",
                                   cwd=str(self.repo), workspace=None, chat=None, body="b", history=[]))
            return self.cards[-1]["id"]
        raise AssertionError("unexpected alma " + " ".join(args[:3]))

    def fake_git(self, path, *args, raw=False):
        if args[:2] == ("rev-parse", "HEAD"):
            return REPO_HEAD
        if args[:1] in (("status",), ("ls-files",)):
            return ""
        raise AssertionError("unexpected git " + " ".join(args))

    def read(self):
        return json.loads((self.root / ".alma/project-runtime.json").read_text())

    def run_main(self, argv):
        out = io.StringIO()
        with (mock.patch.object(sys, "argv", ["project.py", "--path", str(self.root)] + argv),
              contextlib.redirect_stdout(out)):
            report = project.main()
        self.assertEqual(out.getvalue(), "", "报告须经 main() 返回")
        return json.loads(json.dumps(report))  # 走一遍 JSON 往返，确认输出可序列化

    def acquire(self, ident="t_owner"):
        """以 ident 取得写锁并落盘（先读盘，避免用到过期内存副本）。"""
        self.data = self.read()
        with mock.patch.dict(os.environ, {"ALMA_THREAD_ID": ident}):
            project.ensure_writer(self.data)
        project.save(self.root, self.data)
        return dict(self.data["controlThread"])

    def age(self, seconds):
        """把索引里的 leaseUntil 拨到过去。"""
        data = self.read()
        until = utc() - datetime.timedelta(seconds=seconds)
        data["controlThread"]["leaseUntil"] = until.isoformat(timespec="seconds")
        project.save(self.root, data)

    def clock(self, moment):
        """固定 project.datetime.now()。"""
        self.patch("project.datetime.datetime", mock.Mock(wraps=datetime.datetime, now=lambda tz=None: moment))

    # ---- ensure_writer 单元 ----
    def test_lease_seconds_env_override(self):
        self.assertEqual(project.lease_seconds(), 100)
        with mock.patch.dict(os.environ, {"ALMA_PMO_LEASE_SECONDS": "7"}):
            self.assertEqual(project.lease_seconds(), 7)
        with mock.patch.dict(os.environ, {"ALMA_PMO_LEASE_SECONDS": "abc"}):
            self.assertEqual(project.lease_seconds(), project.LEASE_SECONDS)

    def test_same_thread_renews_and_keeps_acquired_at(self):
        first = self.acquire()
        self.assertEqual(first["threadId"], "t_owner")
        self.assertEqual(first["acquiredAt"], first["updatedAt"])
        base = utc().replace(microsecond=0)
        self.clock(base)
        first = self.acquire()
        later = base + datetime.timedelta(seconds=60)
        self.clock(later)
        second = self.acquire()
        self.assertEqual(second["threadId"], "t_owner")
        self.assertEqual(second["acquiredAt"], first["acquiredAt"], "同线程续租保留 acquiredAt")
        self.assertEqual(second["leaseUntil"], (later + datetime.timedelta(seconds=100)).isoformat(timespec="seconds"))
        self.assertEqual(second["updatedAt"], later.isoformat(timespec="seconds"))

    def test_other_thread_rejected_within_lease(self):
        holder = self.acquire()
        self.data = self.read()
        with mock.patch.dict(os.environ, {"ALMA_THREAD_ID": "t_other"}):
            with self.assertRaises(ValueError) as caught:
                project.ensure_writer(self.data)
        message = str(caught.exception)
        self.assertIn("t_owner", message)
        self.assertIn(holder["leaseUntil"], message)
        self.assertRegex(message, r"剩余约 100 秒")
        self.assertEqual(self.data["controlThread"], holder, "被拒时不得改写租约")

    def test_takeover_after_expiry(self):
        base = utc().replace(microsecond=0)
        self.clock(base)
        old = self.acquire()
        self.clock(base + datetime.timedelta(seconds=101))  # 租约 100 秒已过
        new = self.acquire("t_other")
        self.assertEqual(new["threadId"], "t_other")
        self.assertEqual(new["acquiredAt"], new["updatedAt"], "接管记新的 acquiredAt")
        self.assertEqual(new["acquiredAt"], new["updatedAt"])
        self.assertGreater(new["leaseUntil"], old["leaseUntil"])

    def test_legacy_index_without_control_thread_treated_as_free(self):
        self.assertNotIn("controlThread", self.data)
        control = self.acquire()
        self.assertEqual(control["threadId"], "t_owner")

    def test_damaged_record_treated_as_free_and_missing_thread_rejected(self):
        self.data["controlThread"] = dict(threadId=None)
        project.ensure_writer(self.data)
        self.assertEqual(self.data["controlThread"]["threadId"], "t_owner")
        self.data["controlThread"]["leaseUntil"] = "not-a-date"
        self.data["controlThread"]["threadId"] = "t_ghost"
        project.ensure_writer(self.data)
        self.assertEqual(self.data["controlThread"]["threadId"], "t_owner")
        with mock.patch.dict(os.environ, {"ALMA_THREAD_ID": ""}):
            with self.assertRaises(ValueError):
                project.ensure_writer(self.data)

    # ---- main() 调用点 ----
    WRITE_ARGV = [
        ["card", "--task", "F001.T01", "--repo", "skill", "--title", "t", "--brief", "b"],
        ["intake", "--task", "F001.T01", "--repo", "skill", "--title", "t", "--brief", "b"],
        ["start", "--task", "F001.T01", "--repo", "skill", "--title", "t", "--brief", "b", "--scope", "scripts"],
        ["sync"],
        ["sync", "--run", "R0001"],
        ["sync", "--run", "R0001", "--team", "sw_1"],
        ["sync", "--run", "R0001", "--reopen"],
        ["sync", "--run", "R0001", "--remind"],
        ["rebase", "--run", "R0001"],
        ["review", "--run", "R0001", "--brief", "b"],
        ["continue", "--run", "R0001", "--brief", "b"],
        ["rework", "--run", "R0001", "--brief", "b"],
        ["finish", "--run", "R0001", "--head", REPO_HEAD, "--evidence", "e"],
        ["reject", "--run", "R0001", "--head", REPO_HEAD, "--evidence", "e"],
        ["cancel", "--run", "R0001", "--reason", "r"],
    ]

    def test_all_write_commands_guarded_by_lease(self):
        holder = self.acquire()
        before = (self.root / ".alma/project-runtime.json").read_text()
        for argv in self.WRITE_ARGV:
            with self.subTest(argv=argv), mock.patch.dict(os.environ, {"ALMA_THREAD_ID": "t_other"}):
                with self.assertRaises(ValueError) as caught:
                    self.run_main(argv)
            self.assertIn("t_owner", str(caught.exception))
        self.assertEqual((self.root / ".alma/project-runtime.json").read_text(), before, "被拒的写命令不得改写索引")
        self.assertEqual(holder["threadId"], "t_owner")
        self.assertEqual(self.calls, [], "被拒的写命令不得触达业务逻辑")

    def test_sync_without_repair_is_a_write_and_renews_lease(self):
        first = self.acquire()
        report = self.run_main(["sync"])
        control = self.read()["controlThread"]
        self.assertEqual(control["threadId"], "t_owner")
        self.assertEqual(control["acquiredAt"], first["acquiredAt"])
        self.assertEqual(report["controlThread"]["mine"], True)

    def test_write_command_takes_over_expired_lease(self):
        self.acquire()
        self.age(5)
        with mock.patch.dict(os.environ, {"ALMA_THREAD_ID": "t_other"}):
            report = self.run_main(["card", "--task", "F001.T01", "--repo", "skill", "--title", "t", "--brief", "b"])
        control = self.read()["controlThread"]
        self.assertEqual(control["threadId"], "t_other")
        self.assertEqual(report["card"], "c_1")
        self.assertEqual(len(self.calls), 1, "接管后业务逻辑正常执行")

    def test_status_reports_control_thread_without_touching_index(self):
        holder = self.acquire()
        before = (self.root / ".alma/project-runtime.json").read_text()
        for ident, mine in (("t_owner", True), ("t_other", False), ("", False)):
            with self.subTest(ident=ident), mock.patch.dict(os.environ, {"ALMA_THREAD_ID": ident}):
                view = self.run_main(["status"])["controlThread"]
                self.assertEqual(view, dict(threadId="t_owner", leaseUntil=holder["leaseUntil"], active=True, mine=mine))
        self.assertEqual((self.root / ".alma/project-runtime.json").read_text(), before, "status 不得写索引")

    def test_status_marks_expired_and_legacy_empty(self):
        self.assertEqual(self.run_main(["status"])["controlThread"],
                         dict(threadId=None, leaseUntil=None, active=False, mine=False))
        holder = self.acquire()
        self.age(5)
        view = self.run_main(["status"])["controlThread"]
        self.assertEqual((view["threadId"], view["leaseUntil"], view["active"], view["expired"]),
                         ("t_owner", json.loads((self.root / ".alma/project-runtime.json").read_text())["controlThread"]["leaseUntil"],
                          False, True))
        self.assertEqual(holder["threadId"], "t_owner")

    def test_owner_can_write_and_lease_is_persisted(self):
        self.run_main(["card", "--task", "F001.T01", "--repo", "skill", "--title", "t", "--brief", "b"])
        control = self.read()["controlThread"]
        self.assertEqual(control["threadId"], "t_owner")
        self.assertEqual(set(control), {"threadId", "acquiredAt", "leaseUntil", "updatedAt"})
        self.assertIn("F001.T01", self.read()["tasks"])


if __name__ == "__main__":
    unittest.main()
