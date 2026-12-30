"""Swarm 同步与收尾门禁测试，不调用真实 Alma。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import native


class SwarmReportTests(unittest.TestCase):
    def setUp(self):
        worktree = str(Path(__file__).resolve().parents[1])
        self.team_id = "sw_fixture"
        self.run = dict(id="run", task="task", executor="swarm", workspaceId="ws", paneId="lead",
                        started="2026-01-01T00:00:00+00:00", members=["worker", "reviewer"],
                        worktree=worktree)
        self.spaces = [dict(workspace_id="ws", chats=[
            dict(pane_id=name, cwd=worktree) for name in self.run["members"]
        ])]
        self.brief = dict(agent="coordinator", kind="brief", seq=3, to=["worker", "reviewer"])
        self.worker = dict(agent="worker", kind="done", seq=5, to=["coordinator"],
                           text="@coordinator [done]")
        self.reviewer = dict(self.worker, agent="reviewer", seq=6)
        self.settlement = dict(agent="coordinator", kind="done", seq=7, text="[done]")
        self.briefs = dict(
            worker="实现修复，完成后 post @coordinator [done]. Only when tests pass, mark done. "
                   "send results to @coordinator.",
            reviewer="检查修复，send results to @coordinator. Keep findings factual.")
        self.info = dict(
            swarm=dict(id=self.team_id, workspaceId="ws", createdAt="2026-01-01T00:01:00Z",
                       done=dict(seq=7)),
            members=[dict(name="coordinator", pane="lead"),
                     dict(name="worker", pane="worker", state="waiting", brief=self.briefs["worker"]),
                     dict(name="reviewer", pane="reviewer", state="idle", brief=self.briefs["reviewer"])],
            posts=[dict(agent="worker", seq=1), dict(agent="reviewer", seq=2), self.brief,
                   dict(agent="coordinator", seq=4, to=["worker", "reviewer"], text="普通帖"),
                   self.worker, self.reviewer, self.settlement],
        )
        for post in self.info["posts"]:
            post["time"] = "2026-01-01T00:02:00Z"
        self.runs = [self.run]
        self.responses = {
            "herdr/swarm?id=" + self.team_id: self.info,
            "herdr/chat/turns?pane=worker": dict(session_id="worker-session"),
            "herdr/chat/turns?pane=reviewer": dict(session_id="reviewer-session"),
        }
        getter = mock.patch.object(native, "get", side_effect=self.responses.__getitem__)
        getter.start()
        self.addCleanup(getter.stop)

    def report(self, closing=True):
        return native.team_report(dict(runs=self.runs), self.run, self.team_id, self.spaces, closing=closing)

    def rework(self):
        self.runs.insert(0, dict(self.run, id="parent", team=dict(id=self.team_id)))
        self.run.update(reworkOf="parent", started="2026-01-01T00:03:00+00:00")

    def rework_with_instruction(self):
        self.rework()
        self.run.update(id="R0009", members=["author", "protocol", "privacy"])
        self.spaces[0]["chats"] = [
            dict(pane_id=name, cwd=self.run["worktree"]) for name in self.run["members"]
        ]
        self.info["members"][1:] = [
            dict(name=name, pane=name, state="waiting") for name in self.run["members"]
        ]
        for name in self.run["members"]:
            self.responses["herdr/chat/turns?pane=" + name] = dict(session_id=name + "-session")
        self.brief["to"] = self.run["members"]
        instruction = dict(agent="coordinator", kind=None, seq=34, time=self.run["started"],
                           to=self.run["members"], text="@author @protocol @privacy R0009 返工，沿用原团队。")
        self.info["swarm"]["done"]["seq"] = 38
        self.info["posts"] += [
            instruction,
            *(dict(self.worker, agent=name, seq=seq, time=self.run["started"])
              for seq, name in enumerate(self.run["members"], 35)),
            dict(self.settlement, seq=38, time=self.run["started"]),
        ]
        return instruction

    def test_rework_accepts_named_instruction_without_new_brief(self):
        self.rework_with_instruction()
        report = self.report()
        self.assertEqual(report["done"], 38)
        self.assertEqual({name: member["seq"] for name, member in report["members"].items()},
                         dict(author=35, protocol=36, privacy=37))

    def test_rework_malformed_brief_after_done_blocks_earlier_instruction(self):
        instruction = self.rework_with_instruction()
        self.info["posts"][-1]["seq"] = self.info["swarm"]["done"]["seq"] = 39
        brief = dict(instruction, kind="brief", seq=38, text="@author & @coordinator R0009 返工")
        self.info["posts"].insert(-1, brief)
        for recipients in (["author", "outsider"], ["author", None], None, []):
            with self.subTest(to=recipients):
                brief["to"] = recipients
                with self.assertRaisesRegex(ValueError, "本轮协调者 brief 无效"):
                    self.report()
        brief["time"] = self.runs[0]["started"]
        brief["to"] = ["author", None]
        self.assertEqual(self.report()["done"], 39)

    def test_rework_rejects_invalid_instructions(self):
        instruction = self.rework_with_instruction()
        for changes in (
            dict(text="@author @protocol @privacy 返工"),
            dict(text="@author @protocol @privacy R00090 返工"),
            dict(text="@protocol @privacy R0009 返工"),
            dict(text="@author-x @protocol @privacy R0009 返工"),
            dict(text="@author @protocol @privacy R0009 进度同步"),
            dict(text=None), dict(to=[]), dict(to=None), dict(to=["protocol", "privacy"]),
            dict(to=["author", "protocol", "privacy", "outsider"]),
            dict(time="2026-01-01T00:02:59Z"), dict(time="invalid"),
            dict(agent="author"), dict(agent="outsider"), dict(seq=36), dict(seq=None),
        ):
            with self.subTest(changes=changes), mock.patch.dict(instruction, changes):
                with self.assertRaisesRegex(ValueError, "缺有效成员回执 author"):
                    self.report()
        for field in ("time", "to", "seq"):
            with self.subTest(missing=field), mock.patch.dict(instruction):
                del instruction[field]
                with self.assertRaisesRegex(ValueError, "缺有效成员回执 author"):
                    self.report()

    def test_rework_rejects_old_brief_without_new_instruction(self):
        instruction = self.rework_with_instruction()
        self.info["posts"].remove(instruction)
        with self.assertRaisesRegex(ValueError, "缺有效成员回执 author"):
            self.report()

    def test_rework_rejects_brief_with_invalid_time(self):
        instruction = self.rework_with_instruction()
        self.info["posts"][-1]["seq"] = self.info["swarm"]["done"]["seq"] = 39
        for stamp in (None, "invalid", "2026-01-01T00:03:00", 1767225720):
            with self.subTest(stamp=stamp):
                brief = dict(instruction, kind="brief", seq=38, to=self.run["members"], time=stamp)
                if stamp is None:
                    del brief["time"]
                self.info["posts"].insert(-1, brief)
                with self.assertRaisesRegex(ValueError, "本轮协调者 brief 无效，seq=38"):
                    self.report()
                self.info["posts"].remove(brief)

    def test_rework_recovers_empty_brief_from_exact_native_member_brief(self):
        instruction = self.rework_with_instruction()
        self.info["posts"].remove(instruction)
        self.info["members"][1:] = [dict(name=name, pane=name, state="waiting", brief=name + " 返工 " +
                                        "@coordinator. 完成后回报")
                                    for name in self.run["members"]]
        receipts = self.info["posts"][-4:-1]
        settlement = self.info["posts"][-1]
        for post, seq in zip(receipts, (38, 39, 40)):
            post["seq"] = seq
        settlement["seq"] = self.info["swarm"]["done"]["seq"] = 41
        self.info["posts"][-1:-1] = [
            dict(self.brief, seq=seq, time=self.run["started"], to=[],
                 text="@" + name + " " + name + " 返工 @coordinator. 完成后回报")
            for seq, name in enumerate(self.run["members"], 35)
        ]
        report = self.report()
        self.assertEqual(report["done"], 41)
        self.assertEqual({name: member["seq"] for name, member in report["members"].items()},
                         dict(author=38, protocol=39, privacy=40))

    def test_rework_rejects_settlement_before_member_receipt(self):
        self.rework_with_instruction()
        privacy, settlement = self.info["posts"][-2:]
        privacy["seq"] = 39
        self.info["posts"][-2:] = [settlement, privacy]
        with self.assertRaisesRegex(ValueError, "缺有效成员回执 privacy"):
            self.report()

    def test_rework_requires_new_round(self):
        self.rework()
        self.assertEqual(self.report(False)["done"], 7)
        with self.assertRaisesRegex(ValueError, "缺少协调者结算"):
            self.report()
        self.info["swarm"]["done"]["seq"] = 11
        settlement = dict(self.settlement, seq=11, time=self.run["started"])
        self.info["posts"].append(settlement)
        with self.assertRaisesRegex(ValueError, "缺有效成员回执"):
            self.report()
        self.info["posts"][-1:] = [
            dict(self.brief, seq=8, time=self.run["started"]),
            dict(self.worker, seq=9, time=self.run["started"]),
            dict(self.reviewer, seq=10, time=self.run["started"]), settlement]
        self.assertEqual(self.report()["done"], 11)

    def test_required_posts_need_valid_current_time(self):
        for post in (self.brief, self.worker, self.reviewer, self.settlement):
            for stamp in (None, "invalid", "2025-12-31T23:59:59Z"):
                with self.subTest(seq=post["seq"], stamp=stamp), mock.patch.dict(post):
                    if stamp is None:
                        del post["time"]
                    else:
                        post["time"] = stamp
                    with self.assertRaisesRegex(ValueError, "缺少协调者结算|缺有效成员回执|"
                                                           "本轮协调者 brief 无效"):
                        self.report()

    def test_cross_task_reuse_rejected(self):
        self.rework()
        self.runs[0]["task"] = "other"
        with self.assertRaisesRegex(ValueError, "必须绑定本轮唯一"):
            self.report(False)

    def test_creation_cutoff(self):
        self.rework()
        self.info["swarm"]["createdAt"] = "2025-12-31T23:59:59Z"
        with self.assertRaisesRegex(ValueError, "不能复用旧 Swarm"):
            self.report(False)
        self.info["swarm"]["createdAt"] = self.runs[0]["started"]
        self.report(False)
        del self.run["reworkOf"]
        with self.assertRaisesRegex(ValueError, "不能复用旧 Swarm"):
            self.report(False)

    def test_sync_accepts_plain_posts(self):
        report = self.report(closing=False)
        self.assertEqual({name: member["seq"] for name, member in report["members"].items()},
                         dict(worker=5, reviewer=6))

    def test_closing_accepts_plain_posts_with_valid_receipts(self):
        self.assertEqual(self.report(), dict(id=self.team_id, done=7, members=dict(
            worker=dict(pane="worker", session="worker-session", seq=5),
            reviewer=dict(pane="reviewer", session="reviewer-session", seq=6),
        )))

    def test_closing_cannot_reuse_done_after_invalid_formal_brief(self):
        later = dict(self.brief, seq=6, to=["reviewer"], text="@worker 追加任务")
        self.info["posts"].insert(-2, later)
        self.reviewer["seq"] = 7
        self.settlement["seq"] = self.info["swarm"]["done"]["seq"] = 8
        # 显式列表优先，worker 的回执仍有效，reviewer 已在追加派工后回报。
        self.assertEqual(self.report()["done"], 8)
        for changes in (dict(to=["worker", "outsider"]), dict(to=["worker", None]),
                        dict(to=["outsider"]), dict(to=None), dict(to="worker"),
                        dict(to=["worker", "worker"]),
                        dict(to=[], text="@worker and @coordinator 追加任务"),
                        dict(seq=None), dict(seq=True), dict(to=[], seq=None), dict(to=[], seq=True)):
            with self.subTest(changes=changes), mock.patch.dict(later, changes):
                with self.assertRaisesRegex(ValueError, "本轮协调者 brief 无效"):
                    self.report()
        # 后续合法 brief（显式列表或原生 brief 精确恢复）仍作废 worker 的旧回执。
        for change in (dict(to=["worker"], text="@worker 追加任务"),
                       dict(to=[], text="@worker " + self.briefs["worker"])):
            with self.subTest(change=change), mock.patch.dict(later, change):
                with self.assertRaisesRegex(ValueError, "缺有效成员回执 worker"):
                    self.report()
        del later["to"]
        with self.assertRaisesRegex(ValueError, "本轮协调者 brief 无效"):
            self.report()
        self.assertEqual(self.report(closing=False)["done"], 8)
        later["agent"] = "outsider"
        self.assertEqual(self.report()["done"], 8)

    def split_briefs(self):
        self.brief.update(to=[], text="@worker " + self.briefs["worker"])
        self.info["posts"][3] = dict(self.brief, seq=4, to=[], text="@reviewer " + self.briefs["reviewer"])

    def test_closing_recovers_empty_brief_from_exact_native_member_brief(self):
        expected = self.report()
        self.split_briefs()
        self.assertEqual(self.report(), expected)
        self.assertIn("@coordinator [done]. Only when", self.brief["text"])
        self.assertIn("send results to @coordinator.", self.brief["text"])
        self.assertIn("to @coordinator. Keep", self.info["posts"][3]["text"])
        self.assertEqual(self.brief["to"], [])
        self.assertEqual(self.report()["members"]["worker"]["seq"], 5)
        self.info["posts"].pop(3)
        with self.assertRaisesRegex(ValueError, "缺有效成员回执 reviewer"):
            self.report()

    def test_closing_explicit_recipient_list_ignores_text(self):
        self.split_briefs()
        self.brief.update(to=["worker"], text="@reviewer " + self.briefs["reviewer"])
        self.assertEqual(self.report()["members"]["worker"]["seq"], 5)
        self.brief.update(to=["reviewer"], text="@worker " + self.briefs["worker"])
        with self.assertRaisesRegex(ValueError, "缺有效成员回执 worker"):
            self.report()

    def test_closing_rejects_inexact_native_member_brief_match(self):
        self.split_briefs()
        brief = self.briefs["worker"]
        for text in (None, 123, [], {}, "", brief, "@worker", "@worker \t\n" + brief,
                     "@worker " + brief + " ", "@worker " + brief.rstrip("."),
                     "@worker  " + brief, "@worker\t" + brief, "@worker" + brief,
                     "@worker " + brief.upper(), "@worker " + self.briefs["reviewer"],
                     "@reviewer " + brief, "@coordinator " + brief, "@outsider " + brief,
                     "@worker-x " + brief, "@worker.2 " + brief, "@worker\n" + brief):
            with self.subTest(text=text), mock.patch.dict(self.brief, text=text):
                with self.assertRaisesRegex(ValueError, "本轮协调者 brief 无效，seq=3"):
                    self.report()
        del self.brief["text"]
        with self.assertRaisesRegex(ValueError, "本轮协调者 brief 无效，seq=3"):
            self.report()

    def test_closing_rejects_missing_empty_or_nonstring_member_brief(self):
        self.split_briefs()
        worker = self.info["members"][1]
        for value in (None, "", 0, False, ["实现修复"], dict(text=self.briefs["worker"]),
                      " " + self.briefs["worker"], self.briefs["worker"].replace(".", "")):
            with self.subTest(brief=value):
                worker["brief"] = value
                with self.assertRaisesRegex(ValueError, "本轮协调者 brief 无效，seq=3"):
                    self.report()
        del worker["brief"]
        with self.assertRaisesRegex(ValueError, "本轮协调者 brief 无效，seq=3"):
            self.report()
        worker["brief"] = self.briefs["worker"]
        self.assertEqual(self.report()["members"]["worker"]["seq"], 5)

    def test_closing_rejects_brief_with_invalid_time_instead_of_skipping(self):
        for stamp in (None, "", "invalid", "2026-01-01T00:02:00", 1767225720, True, []):
            with self.subTest(stamp=stamp):
                if stamp is None:
                    del self.brief["time"]
                else:
                    self.brief["time"] = stamp
                with self.assertRaisesRegex(ValueError, "本轮协调者 brief 无效，seq=3"):
                    self.report()
        self.brief["time"] = "2026-01-01T00:02:00Z"

    def test_closing_invalid_current_brief_blocks_stale_acknowledgments(self):
        later = dict(self.brief, seq=6, to=["reviewer"], time="invalid")
        self.info["posts"].append(later)
        self.reviewer["seq"] = 7
        self.settlement["seq"] = self.info["swarm"]["done"]["seq"] = 8
        with self.assertRaisesRegex(ValueError, "本轮协调者 brief 无效，seq=6"):
            self.report()
        later["time"] = "2026-01-01T00:02:00"
        with self.assertRaisesRegex(ValueError, "本轮协调者 brief 无效，seq=6"):
            self.report()
        del later["time"]
        with self.assertRaisesRegex(ValueError, "本轮协调者 brief 无效，seq=6"):
            self.report()
        # 合法 time 早于本轮 started 的旧轮 brief 不参与本轮。
        later.update(time="2025-12-31T23:59:59Z", to=["outsider"])
        self.assertEqual(self.report()["done"], 8)

    def test_closing_prefers_explicit_brief_recipients_and_rejects_malformed_to(self):
        self.split_briefs()
        self.brief.update(to=["worker"], text="@reviewer 检查修复")
        self.assertEqual(self.report()["done"], 7)
        self.brief["text"] = "@worker 实现修复"
        self.brief["to"] = ["worker", "worker"]
        with self.assertRaisesRegex(ValueError, "本轮协调者 brief 无效"):
            self.report()
        self.brief["to"] = ["reviewer"]
        with self.assertRaisesRegex(ValueError, "缺有效成员回执 worker"):
            self.report()
        for recipients in (None, False, 0, "", "worker", {"worker": True},
                           ["worker", None], ["worker", "outsider"], ["worker", "worker"],
                           ["worker", 1], [None], ["coordinator"]):
            with self.subTest(to=recipients), mock.patch.dict(self.brief, to=recipients):
                with self.assertRaisesRegex(ValueError, "本轮协调者 brief 无效"):
                    self.report()
        del self.brief["to"]
        with self.assertRaisesRegex(ValueError, "本轮协调者 brief 无效"):
            self.report()

    def test_closing_empty_brief_still_requires_current_coordinator_and_order(self):
        self.split_briefs()
        for changes in (dict(agent="worker"), dict(agent="outsider"), dict(kind=None), dict(kind="done"),
                        dict(time="2025-12-31T23:59:59Z"), dict(seq=5), dict(seq=6),
                        dict(to=None), dict(to="worker"), dict(seq=None), dict(seq=True)):
            with self.subTest(changes=changes), mock.patch.dict(self.brief, changes):
                with self.assertRaisesRegex(ValueError, "缺少协调者结算|缺有效成员回执 worker|"
                                                       "本轮协调者 brief 无效"):
                    self.report()
        self.responses["herdr/chat/turns?pane=reviewer"]["session_id"] = "worker-session"
        with self.assertRaisesRegex(ValueError, "Swarm 成员会话重复"):
            self.report()

    def test_closing_rejects_member_text_without_done_kind(self):
        del self.worker["kind"]
        with self.assertRaisesRegex(ValueError, "缺有效成员回执 worker"):
            self.report()

    def test_closing_rejects_settlement_text_without_done_kind(self):
        del self.settlement["kind"]
        with self.assertRaisesRegex(ValueError, "缺少协调者结算"):
            self.report()

    def test_closing_rejects_settlement_at_wrong_sequence(self):
        self.settlement["seq"] = 8
        with self.assertRaisesRegex(ValueError, "缺少协调者结算"):
            self.report()

    def test_closing_rejects_plain_posts_instead_of_brief(self):
        del self.brief["kind"]
        self.brief["text"] = "@worker @reviewer run 返工"
        with self.assertRaisesRegex(ValueError, "缺有效成员回执 worker"):
            self.report()

    def test_closing_rejects_forged_formal_brief(self):
        self.brief["agent"] = "worker"
        with self.assertRaisesRegex(ValueError, "缺有效成员回执 worker"):
            self.report()

    def test_closing_rejects_invalid_member_receipts(self):
        for changes in (dict(to=["reviewer"]), dict(text="@coordinator 完成"),
                        *(dict(text="@coordinator [done] " + marker)
                          for marker in ("FAIL", "failed", "未通过", "不通过")),
                        dict(seq=3), dict(seq=7)):
            with self.subTest(changes=changes), mock.patch.dict(self.worker, changes):
                with self.assertRaisesRegex(ValueError, "缺有效成员回执 worker"):
                    self.report()

    def test_closing_rejects_active_member(self):
        self.info["members"][1]["state"] = "running"
        with self.assertRaisesRegex(ValueError, "缺有效成员回执 worker"):
            self.report()

    def test_closing_rejects_missing_session(self):
        del self.responses["herdr/chat/turns?pane=worker"]["session_id"]
        with self.assertRaisesRegex(ValueError, "缺有效成员回执 worker"):
            self.report()

    def test_closing_rejects_duplicate_sessions(self):
        self.responses["herdr/chat/turns?pane=reviewer"]["session_id"] = "worker-session"
        with self.assertRaisesRegex(ValueError, "Swarm 成员会话重复"):
            self.report()

    def test_closing_rejects_member_set_mismatch(self):
        self.info["members"].pop()
        with self.assertRaisesRegex(ValueError, "Swarm 成员不齐或未结算"):
            self.report()

    def test_closing_rejects_unsettled_swarm(self):
        self.info["swarm"]["done"] = {}
        self.info["posts"].remove(self.settlement)
        with self.assertRaisesRegex(ValueError, "Swarm 成员不齐或未结算"):
            self.report()

    def test_sync_does_not_require_settlement(self):
        self.info["swarm"]["done"] = {}
        self.info["posts"].remove(self.settlement)
        self.assertIsNone(self.report(closing=False)["done"])
