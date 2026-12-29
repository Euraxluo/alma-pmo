"""require_pmo：长线程最新页定位与原有身份/运行状态门禁。全部 mock。"""
import copy
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import native  # noqa: E402

THREAD = "t_dm"
TOOL = "call_bash_1"


def message_row(ident, role="assistant", parts=None, thread_id=THREAD, parent=None, depth=0):
    return {
        "id": ident,
        "threadId": thread_id,
        "parentToolCallId": parent,
        "depth": depth,
        "message": {"role": role, "parts": [] if parts is None else parts},
    }


def bash_part(tool_id=TOOL, state="running", part_type="tool-Bash", **extra):
    part = {"type": part_type, "toolCallId": tool_id, "state": state}
    part.update(extra)
    return part


def thread_messages(count, last_role="assistant", last_part=None):
    messages = []
    for index in range(count - 1):
        role = "user" if index % 2 == 0 else "assistant"
        messages.append(message_row(
            "m%d" % index,
            role,
            [{"type": "text", "text": "m%d" % index}],
            depth=index,
        ))
    messages.append(message_row(
        "m%d" % (count - 1),
        last_role,
        [bash_part() if last_part is None else last_part],
        depth=count - 1,
    ))
    return messages


class RequirePmoCase(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.messages = thread_messages(8)
        self.page_hook = None
        self.bot = {
            "id": "bot_pmo",
            "slug": "pmo",
            "enabled": True,
            "dmThreadId": THREAD,
        }
        self.thread = {
            "id": THREAD,
            "isGenerating": True,
            "parentThreadId": None,
            "metadata": {},
        }
        self.personal = None
        self.env = mock.patch.dict(os.environ, {
            "ALMA_THREAD_ID": THREAD,
            "ALMA_TOOL_CALL_ID": TOOL,
        }, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.alma_patch = mock.patch.object(native, "alma", self.fake_alma)
        self.alma_patch.start()
        self.addCleanup(self.alma_patch.stop)

    def reset_thread(self, count=8):
        self.calls.clear()
        self.messages = thread_messages(count)
        self.page_hook = None
        self.personal = None
        self.bot = {
            "id": "bot_pmo",
            "slug": "pmo",
            "enabled": True,
            "dmThreadId": THREAD,
        }
        self.thread = {
            "id": THREAD,
            "isGenerating": True,
            "parentThreadId": None,
            "metadata": {},
        }

    def delegate(self, status="running"):
        self.thread["metadata"] = {
            "personalRun": {
                "botId": self.bot["id"],
                "kind": "dispatch",
                "runId": "r_dispatch",
            }
        }
        self.personal = {
            "id": "r_dispatch",
            "threadId": THREAD,
            "botId": self.bot["id"],
            "kind": "dispatch",
            "status": status,
        }

    def default_page(self, offset):
        total = len(self.messages)
        limit = 8
        next_cursor = min(total, offset + limit)
        return {
            "messages": copy.deepcopy(self.messages[offset:offset + limit]),
            "total": total,
            "scope": "active-path",
            "missingMessageIds": [],
            "offset": offset,
            "limit": limit,
            "hasMore": next_cursor < total,
            "nextOffset": next_cursor if next_cursor < total else None,
            "contentMode": "original",
            "sourceTextTruncated": False,
            "coverageNote": (
                "Source pagination only; outer tool compaction may omit content. "
                "Inspect compaction markers before claiming full model-visible coverage."
            ),
        }

    def fake_alma(self, *args):
        self.calls.append(args)
        if args == ("bot", "show", "pmo"):
            return json.dumps(self.bot)
        if args[:2] == ("thread", "info") and args[2] == THREAD:
            return json.dumps(self.thread)
        if args[:2] == ("personal", "run"):
            if self.personal is None:
                raise AssertionError("unexpected personal run")
            return json.dumps(self.personal)
        if args[:3] == ("thread", "messages", THREAD):
            offset = int(args[args.index("--offset") + 1]) if "--offset" in args else 0
            page = self.default_page(offset)
            if self.page_hook:
                page = self.page_hook(offset, page)
            return json.dumps(page)
        raise AssertionError("unexpected alma " + " ".join(args[:4]))

    def message_offsets(self):
        offsets = []
        for args in self.calls:
            if args[:2] == ("thread", "messages"):
                offsets.append(int(args[args.index("--offset") + 1]) if "--offset" in args else 0)
        return offsets

    def assert_call_rejected(self):
        with self.assertRaisesRegex(ValueError, "无法核实 PMO 当前工具调用"):
            native.require_pmo()

    def test_locates_active_top_level_bash_on_latest_page(self):
        expected = {8: [0], 9: [0, 1], 16: [0, 8], 100: [0, 92]}
        for count, offsets in expected.items():
            with self.subTest(count=count):
                self.reset_thread(count)
                self.assertEqual([item["depth"] for item in self.messages], list(range(count)))
                self.assertEqual(self.messages[-1]["depth"], count - 1)
                self.assertEqual(self.messages[-1]["message"]["role"], "assistant")
                native.require_pmo()
                self.assertEqual(self.message_offsets(), offsets)

    def test_real_page_shape_for_100_messages_latest_page(self):
        self.reset_thread(100)
        page = self.default_page(92)
        self.assertEqual(page["total"], 100)
        self.assertEqual(page["offset"], 92)
        self.assertEqual(page["limit"], 8)
        self.assertEqual(len(page["messages"]), 8)
        self.assertFalse(page["hasMore"])
        self.assertIsNone(page["nextOffset"])
        self.assertEqual(page["messages"][-1]["depth"], 99)
        self.assertEqual(page["messages"][-1]["message"]["role"], "assistant")
        native.require_pmo()
        self.assertEqual(self.message_offsets(), [0, 92])

    def test_accepts_all_active_states_and_running_delegation(self):
        for state in ("input-streaming", "input-available", "executing", "running"):
            with self.subTest(state=state):
                self.reset_thread(16)
                self.messages[-1]["message"]["parts"][0]["state"] = state
                self.delegate("running")
                native.require_pmo()
                self.assertEqual(self.message_offsets(), [0, 8])
                self.assertIn(("personal", "run", "r_dispatch", "--json"), self.calls)

    def test_dm_fallback_without_personal_run(self):
        self.reset_thread(100)
        native.require_pmo()
        self.assertEqual(self.message_offsets(), [0, 92])

    def test_identity_and_environment_gates_preserved(self):
        cases = [
            ("bot disabled", lambda self: self.bot.update(enabled=False)),
            ("bot slug", lambda self: self.bot.update(slug="other")),
            ("bot id missing", lambda self: self.bot.pop("id")),
            ("thread id mismatch", lambda self: self.thread.update(id="t_other")),
            ("parent thread", lambda self: self.thread.update(parentThreadId="t_parent")),
            ("dm fallback mismatch", lambda self: self.bot.update(dmThreadId="t_other")),
        ]
        for label, mutate in cases:
            with self.subTest(label=label):
                self.reset_thread(9)
                mutate(self)
                with self.assertRaises(ValueError):
                    native.require_pmo()
        with self.subTest(label="worker environment"):
            self.reset_thread(9)
            with mock.patch.dict(os.environ, {"HERDR_PANE_ID": "hc:1"}):
                with self.assertRaises(ValueError):
                    native.require_pmo()
        with self.subTest(label="non-local api"):
            self.reset_thread(9)
            with mock.patch.dict(os.environ, {"ALMA_API_URL": "http://example.test"}):
                with self.assertRaises(ValueError):
                    native.require_pmo()

    def test_personal_run_identity_gates_preserved(self):
        cases = [
            ("bot mismatch", lambda self: self.personal.update(botId="bot_other")),
            ("kind mismatch", lambda self: self.personal.update(kind="direct")),
            ("thread mismatch", lambda self: self.personal.update(threadId="t_other")),
            ("id mismatch", lambda self: self.personal.update(id="r_other")),
        ]
        for label, mutate in cases:
            with self.subTest(label=label):
                self.reset_thread(16)
                self.delegate("running")
                mutate(self)
                with self.assertRaises(ValueError):
                    native.require_pmo()
        for label, origin in (
            ("origin bot mismatch", {"botId": "bot_other", "kind": "dispatch", "runId": "r_dispatch"}),
            ("origin kind mismatch", {"botId": "bot_pmo", "kind": "direct", "runId": "r_dispatch"}),
        ):
            with self.subTest(label=label):
                self.reset_thread(16)
                self.thread["metadata"] = {"personalRun": origin}
                self.personal = {
                    "id": "r_dispatch",
                    "threadId": THREAD,
                    "botId": self.bot["id"],
                    "kind": "dispatch",
                    "status": "running",
                }
                with self.assertRaises(ValueError):
                    native.require_pmo()

    def test_rejects_malformed_pagination(self):
        def initial(mutator):
            def hook(offset, page):
                if offset == 0:
                    mutator(page)
                return page
            return hook

        def latest(mutator):
            def hook(offset, page):
                if offset > 0:
                    mutator(page)
                return page
            return hook

        cases = [
            ("missing messages", initial(lambda p: p.pop("messages"))),
            ("missing total", initial(lambda p: p.pop("total"))),
            ("missing offset", initial(lambda p: p.pop("offset"))),
            ("missing limit", initial(lambda p: p.pop("limit"))),
            ("missing hasMore", initial(lambda p: p.pop("hasMore"))),
            ("missing nextOffset", initial(lambda p: p.pop("nextOffset"))),
            ("missing missingMessageIds", initial(lambda p: p.pop("missingMessageIds"))),
            ("total type", initial(lambda p: p.update(total="9"))),
            ("total bool", initial(lambda p: p.update(total=True))),
            ("total zero", initial(lambda p: p.update(total=0, messages=[], hasMore=False, nextOffset=None))),
            ("offset type", initial(lambda p: p.update(offset="0"))),
            ("offset mismatch", latest(lambda p: p.update(offset=0))),
            ("limit type", initial(lambda p: p.update(limit="8"))),
            ("limit mismatch", latest(lambda p: p.update(limit=7, hasMore=False, nextOffset=None))),
            ("hasMore type", initial(lambda p: p.update(hasMore="false"))),
            ("hasMore mismatch", latest(lambda p: p.update(hasMore=True, nextOffset=9))),
            ("nextOffset type", initial(lambda p: p.update(nextOffset="8"))),
            ("nextOffset mismatch", initial(lambda p: p.update(nextOffset=9))),
            ("nextOffset non-null at end", latest(lambda p: p.update(nextOffset=9))),
            ("missing ids non-empty", latest(lambda p: p.update(missingMessageIds=["m1"]))),
            ("missing ids type", initial(lambda p: p.update(missingMessageIds="m1"))),
            ("empty page", latest(lambda p: p.update(messages=[]))),
            ("duplicate ids", latest(lambda p: p["messages"][1].update(id=p["messages"][0]["id"]))),
            ("message thread mismatch", latest(lambda p: p["messages"][-1].update(threadId="t_other"))),
            ("message payload thread mismatch",
             latest(lambda p: p["messages"][-1]["message"].update(threadId="t_other"))),
        ]
        for label, hook in cases:
            with self.subTest(label=label):
                self.reset_thread(9)
                self.page_hook = hook
                self.assert_call_rejected()

    def test_rejects_cross_page_total_drift(self):
        self.reset_thread(16)

        def drift(offset, page):
            if offset == 8:
                page.update(total=17, hasMore=True, nextOffset=16)
            return page

        self.page_hook = drift
        self.assert_call_rejected()

    def test_rejects_empty_thread(self):
        self.reset_thread(9)
        self.messages = []
        self.assert_call_rejected()

    def test_rejects_inactive_tool(self):
        for state in ("output-available", "completed", "error", "idle"):
            with self.subTest(state=state):
                self.reset_thread(9)
                self.messages[-1]["message"]["parts"][0]["state"] = state
                self.assert_call_rejected()

    def test_rejects_call_superseded_by_later_assistant_message(self):
        self.reset_thread(9)
        self.messages[5] = message_row("m5", "assistant", [bash_part()], depth=5)
        self.messages[7] = message_row("m7", "assistant", [{"type": "text", "text": "later"}], depth=7)
        self.messages[8] = message_row("m8", "assistant", [{"type": "text", "text": "latest"}], depth=8)
        self.assert_call_rejected()

    def test_rejects_call_only_on_earlier_page(self):
        self.reset_thread(16)
        self.messages[0] = message_row("m0", "assistant", [bash_part()], depth=0)
        self.messages[-1] = message_row("m15", "assistant", [{"type": "text", "text": "latest"}], depth=15)
        self.assert_call_rejected()

    def test_rejects_non_generating_thread(self):
        self.reset_thread(16)
        self.thread["isGenerating"] = False
        with self.assertRaisesRegex(ValueError, "不是活动的 @pmo 顶层线程"):
            native.require_pmo()

    def test_rejects_delegation_not_running(self):
        for status in ("done", "completed", "failed", "cancelled"):
            with self.subTest(status=status):
                self.reset_thread(16)
                self.delegate(status)
                with self.assertRaisesRegex(ValueError, "PMO 委派已结束或身份不符"):
                    native.require_pmo()

    def test_rejects_forged_tool_call_parts(self):
        cases = []

        def edit_type(self):
            self.messages[-1]["message"]["parts"][0]["type"] = "tool-Edit"

        def user_role(self):
            self.messages[-1]["message"]["role"] = "user"

        def child_row(self):
            self.messages[-1]["parentToolCallId"] = "call_parent"

        def child_part(self):
            self.messages[-1]["message"]["parts"][0]["parentToolCallId"] = "call_parent"

        def wrong_part_layer(self):
            self.messages[-1]["message"]["parts"] = [{"type": "text", "text": "not a tool"}]
            self.messages[-1]["parts"] = [bash_part()]

        cases = [
            ("tool type", edit_type),
            ("user role", user_role),
            ("child row", child_row),
            ("child part", child_part),
            ("part outside message.parts", wrong_part_layer),
        ]
        for label, mutate in cases:
            with self.subTest(label=label):
                self.reset_thread(9)
                mutate(self)
                self.assert_call_rejected()


if __name__ == "__main__":
    unittest.main()
