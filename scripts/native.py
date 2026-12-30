import datetime
import hashlib
import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

ALMA = "http://127.0.0.1:23001"
HERDR = Path.home() / "Library/Application Support/Alma/herdr"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def command(*args, cwd=None, raw=False):
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=90)
    if result.returncode:
        raise ValueError((result.stderr or result.stdout or "command failed").strip()[:500])
    return result.stdout if raw else result.stdout.strip()


def alma(*args):
    return command(str(Path.home() / ".local/bin/alma"), *args)


def git(path, *args, raw=False):
    return command("git", "--no-optional-locks", "-C", str(path), *args, raw=raw)


def get(endpoint):
    request = urllib.request.Request(ALMA + "/api/" + endpoint)
    for variable, header in [("ALMA_TURN_TOKEN", "X-Alma-Turn-Token"), ("ALMA_THREAD_ID", "X-Alma-Thread-Id"),
                             ("ALMA_TOOL_CALL_ID", "X-Alma-Tool-Call-Id")]:
        if os.environ.get(variable):
            request.add_header(header, os.environ[variable])
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with client.open(request, timeout=15) as response:
        return json.load(response)


def unique(rows, label):
    require(len(rows) <= 1, "多个匹配项，请先核对 " + label)
    return rows[0] if rows else None


def current_time():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


_PMO_ACTIVE_TOOL_STATES = frozenset(("input-streaming", "input-available", "executing", "running"))
_PMO_MESSAGE_LIMIT = 8
_PMO_CALL_ERROR = "无法核实 PMO 当前工具调用，不执行写入"


def pmo_page_integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def pmo_top_level(item, message=None, part=None):
    for value in (item, message, part):
        if value is not None and value.get("parentToolCallId") not in (None, ""):
            return False
    return True


def pmo_message_page(page, thread_id, requested_offset):
    fields = ("messages", "total", "offset", "limit", "hasMore", "nextOffset", "missingMessageIds")
    require(isinstance(page, dict) and all(field in page for field in fields), _PMO_CALL_ERROR)
    messages = page["messages"]
    total = page["total"]
    offset = page["offset"]
    limit = page["limit"]
    has_more = page["hasMore"]
    next_offset = page["nextOffset"]
    missing = page["missingMessageIds"]
    require(isinstance(messages, list) and isinstance(missing, list) and not missing, _PMO_CALL_ERROR)
    require(pmo_page_integer(total) and total > 0, _PMO_CALL_ERROR)
    require(pmo_page_integer(offset) and offset == requested_offset and offset < total, _PMO_CALL_ERROR)
    require(pmo_page_integer(limit) and limit == _PMO_MESSAGE_LIMIT, _PMO_CALL_ERROR)
    require(isinstance(has_more, bool), _PMO_CALL_ERROR)
    expected_more = offset + limit < total
    require(has_more == expected_more, _PMO_CALL_ERROR)
    if expected_more:
        require(pmo_page_integer(next_offset) and next_offset == offset + limit, _PMO_CALL_ERROR)
    else:
        require(next_offset is None, _PMO_CALL_ERROR)
    require(len(messages) == min(limit, total - offset), _PMO_CALL_ERROR)
    seen_ids = set()
    for item in messages:
        require(isinstance(item, dict), _PMO_CALL_ERROR)
        message_id = item.get("id")
        require(isinstance(message_id, str) and message_id and message_id not in seen_ids, _PMO_CALL_ERROR)
        seen_ids.add(message_id)
        require(item.get("threadId") == thread_id, _PMO_CALL_ERROR)
        message = item.get("message")
        require(isinstance(message, dict), _PMO_CALL_ERROR)
        require(message.get("threadId") in (None, thread_id), _PMO_CALL_ERROR)
    return page


def pmo_message_history(thread_id):
    def fetch(offset):
        args = ["thread", "messages", thread_id, str(_PMO_MESSAGE_LIMIT)]
        if offset:
            args.extend(["--offset", str(offset)])
        args.append("--json")
        return pmo_message_page(json.loads(alma(*args)), thread_id, offset)

    first = fetch(0)
    latest_offset = max(0, first["total"] - first["limit"])
    if latest_offset == 0:
        return first["messages"]
    latest = fetch(latest_offset)
    require(latest["total"] == first["total"], _PMO_CALL_ERROR)
    return latest["messages"]


def pmo_active_tool_call(messages, tool_id):
    assistant = [item for item in messages
                 if pmo_top_level(item, item.get("message"))
                 and item["message"].get("role") == "assistant"]
    require(assistant, _PMO_CALL_ERROR)
    latest = assistant[-1]
    parts = latest["message"].get("parts")
    require(isinstance(parts, list), _PMO_CALL_ERROR)
    matching = [part for part in parts if isinstance(part, dict) and part.get("toolCallId") == tool_id]
    require(matching, _PMO_CALL_ERROR)
    for part in matching:
        require(part.get("type") == "tool-Bash"
                and part.get("state") in _PMO_ACTIVE_TOOL_STATES
                and pmo_top_level(latest, latest["message"], part), _PMO_CALL_ERROR)


def require_pmo():
    thread_id = os.getenv("ALMA_THREAD_ID")
    tool_id = os.getenv("ALMA_TOOL_CALL_ID")
    require(thread_id and tool_id, "仅允许 @pmo 在当前 Alma 工具调用内写入，普通终端请用 status")
    require(not any(os.getenv(name) for name in (
        "HERDR_PANE_ID", "HC_TERMINAL_ID", "ALMA_AGENT_ID", "ALMA_SUBAGENT_ID",
        "ALMA_NODE_SUBAGENT_NATIVE", "ALMA_GO_SUBAGENT_URL", "ALMA_NODE_SUBAGENT_PROMPT")),
        "Worker 和子调用不得执行项目管理写操作")
    require(os.getenv("ALMA_API_URL", ALMA).rstrip("/") == ALMA, "项目管理仅允许本机 Alma")
    try:
        bot = json.loads(alma("bot", "show", "pmo"))
    except ValueError:
        raise ValueError(
            "未找到 @pmo Bot；请按 ~/.config/alma/skills/alma-pmo/references/pmo-setup.md "
            "创建 slug=pmo 的 Bot 并加载 SOUL"
        ) from None
    info = json.loads(alma("thread", "info", thread_id, "--json"))
    require(bot.get("enabled") and bot.get("slug") == "pmo" and bot.get("id") and info["id"] == thread_id
            and info.get("isGenerating") and not info.get("parentThreadId"),
            "不是活动的 @pmo 顶层线程；确认 slug=pmo 的 Bot 已启用且当前为顶层调用"
            "（见 references/pmo-setup.md）")
    origin = (info.get("metadata") or {}).get("personalRun") or {}
    if origin:
        require(origin.get("botId") == bot["id"] and origin.get("kind") == "dispatch", "不是 PMO 的委派")
        job = json.loads(alma("personal", "run", origin["runId"], "--json"))
        require(job["id"] == origin["runId"] and job["threadId"] == thread_id and job["botId"] == bot["id"]
                and job["kind"] == "dispatch" and job["status"] == "running", "PMO 委派已结束或身份不符")
    else:
        require(thread_id == bot.get("dmThreadId"), "不是 PMO 私聊或委派线程")
    pmo_active_tool_call(pmo_message_history(thread_id), tool_id)


def thread_info(thread_id):
    require(re.fullmatch(r"[A-Za-z0-9_-]+", thread_id or ""), "线程 ID 无效")
    info = json.loads(alma("thread", "info", thread_id, "--json"))
    require(info.get("id") == thread_id, "线程不存在或身份不符")
    return info


def thread_state(thread_id):
    """只读：控制线程现状 exists / archived / unknown（线程不存在或 CLI 不可用均记 unknown，不抛）。"""
    try:
        info = thread_info(thread_id)
    except (ValueError, OSError, subprocess.SubprocessError):
        return "unknown"
    return "archived" if info.get("archivedAt") or info.get("isArchived") else "exists"


def project_assign(thread_id, project_id):
    """把控制线程归入项目（alma project show 可见）。幂等：已归属返回 already 不再调用；失败抛 ValueError。"""
    require(re.fullmatch(r"[A-Za-z0-9_-]+", project_id or ""), "项目 ID 无效")
    if thread_info(thread_id).get("workspaceId") == project_id:
        return "already"
    alma("project", "assign", thread_id, project_id)
    require(thread_info(thread_id).get("workspaceId") == project_id, "assign 后线程仍未归属本项目")
    return "assigned"


def workspaces():
    return get("herdr/workspaces")["workspaces"]


def matching_workspace(repo):
    """repo 自身的 workspace 精确优先；否则取 folder 为 repo 祖先目录的最深 workspace。
    folder 为 $HOME 或 / 的 workspace（如 "~"）会匹配任意 cwd，绝不作为祖先候选。"""
    repo = Path(repo).expanduser().resolve()
    folders = [(space, Path(space["folder"]).expanduser().resolve())
               for space in workspaces() if space.get("folder")]
    exact = [space for space, folder in folders if folder == repo]
    if exact:
        return unique(exact, str(repo))
    excluded = {Path.home().expanduser().resolve(), Path(repo.anchor)}
    candidates = [(space, folder) for space, folder in folders
                  if folder not in excluded and repo.is_relative_to(folder)]
    if not candidates:
        return None
    deepest = max(len(folder.parts) for _, folder in candidates)
    return unique([space for space, folder in candidates if len(folder.parts) == deepest], str(repo))


def chat_for(spaces, pane):
    return unique([(space, chat) for space in spaces for chat in space.get("chats", [])
                   if chat["pane_id"] == pane], pane)


def pi_log(run, session):
    agent_id = session.get("agentSessionId")
    if session.get("agent") != "pi" or not re.fullmatch(r"[a-zA-Z0-9_-]+", agent_id or ""):
        return None
    folder = Path.home() / ".pi/agent/sessions" / ("--" + run["worktree"].strip("/").replace("/", "-") + "--")
    path = unique(list(folder.glob("*_" + agent_id + ".jsonl")), "Pi Session")
    if not path or path.is_symlink():
        return None
    with path.open() as stream:
        header = json.loads(stream.readline())
    require(header["type"] == "session" and header["id"] == agent_id and header.get("cwd") == run["worktree"],
            "Pi Session 身份不符")
    return path


def observe(run, card, spaces):
    link = card.get("chat") or {}
    prior = run.get("session") or {}
    pane = link.get("paneId")
    space_id = run["workspaceId"]
    require(card["id"] == run["cardId"] and card.get("cwd") == run["worktree"]
            and card.get("workspace") == space_id, "卡片执行目录或工作区不符")
    require(pane and link.get("workspaceId") == space_id and run.get("paneId") in (None, pane),
            "卡片关联会话缺失或切换")
    space = unique([item for item in spaces if item["workspace_id"] == space_id], space_id)
    if space:
        require(Path(space["folder"]).expanduser().resolve() == Path(run["repo"]), "Workspace Folder 不匹配")
    found = chat_for(spaces, pane)
    chat = found[1] if found else None
    if found:
        require(found[0] == space, "Pane 所在工作区变化")
    if not chat or not chat.get("agent"):
        archive = HERDR / "archived-tabs.json"
        records = read_json(archive)["chats"] if archive.is_file() else []
        archived = any(item.get("session") and item["session"] == prior.get("agentSessionId")
                       and item.get("agent") == prior.get("agent") and item.get("workspace_id") == space_id
                       and item.get("cwd") == run["worktree"] for item in records)
        if chat:
            return "shell_only", prior
        if archived:
            return "archived", prior
        return ("missing" if space else "offline"), prior
    folder = Path(run["worktree"])
    cwd = Path(chat.get("cwd") or "").expanduser().resolve()
    require((folder == cwd or folder in cwd.parents) and
            Path(git(cwd, "rev-parse", "--show-toplevel")).resolve() == folder, "Pane 实际 Git 目录不符")
    session = dict(machine="local", workspaceId=space_id, tabId=chat["tab_id"], paneId=pane,
                   agent=chat["agent"], cwd=str(cwd))
    require(chat["agent"] == run["agent"] and session["tabId"], "实际编码 Agent 或 Tab 不匹配")
    seen_file = HERDR / "agents-seen.json"
    seen = read_json(seen_file).get("panes", {}).get(pane, {}) if seen_file.is_file() else {}
    identity = seen.get("agent_session") or {}
    transcript = get("herdr/chat/turns?pane=" + urllib.parse.quote(pane, safe=":"))
    live_id = transcript.get("session_id")
    if (seen.get("tab_id") == chat["tab_id"] and seen.get("workspace_id") == space_id
            and seen.get("agent") == chat["agent"] and seen.get("cwd") == str(cwd)
            and identity.get("kind") == "id" and identity.get("value")):
        require(not live_id or live_id == identity["value"], "Herdr Session 身份冲突")
        live_id = live_id or identity["value"]
    if live_id:
        session["agentSessionId"] = live_id
    for field in ("tabId", "paneId", "agent", "agentSessionId", "workspaceId"):
        if prior.get(field) and session.get(field):
            require(prior[field] == session[field], "会话已切换 " + field)
    return chat["status"], session


def final_message(path, started):
    latest = ""
    with path.open() as stream:
        for line in stream:
            entry = json.loads(line)
            if entry.get("type") != "message" or not entry.get("timestamp"):
                continue
            if datetime.datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")) < started:
                continue
            message = entry["message"]
            if message.get("role") == "user":
                latest = ""
            if message.get("role") == "assistant" and message.get("stopReason") == "stop":
                latest = "\n".join(part["text"] for part in message["content"] if part.get("type") == "text")
    return latest


def gate_evidence(detail, gate, verdict):
    if gate == "git":
        return None, None
    payload = None
    for raw in detail.splitlines():
        line = re.sub(r"^(?:[-*>]\s+|\d+[.)]\s+)", "", raw.strip())
        line = line.replace("**", "").replace("`", "").strip()
        match = re.match(r"(?i)^EVIDENCE\s*[:：]\s*(.+)$", line)
        if match:
            payload = match.group(1).strip()
            break
    if not payload:
        return None, "缺 EVIDENCE 行（gate/result/method/target/checks/errors）"
    fields = {}
    for part in payload.split("|"):
        if "=" not in part:
            return None, "EVIDENCE 须按 key=value | key=value 书写"
        key, value = part.split("=", 1)
        key, value = key.strip().lower(), value.strip()
        if not key or key in fields:
            return None, "EVIDENCE 字段为空或重复"
        fields[key] = value
    required = ("gate", "result", "method", "target", "checks", "errors")
    missing = [name for name in required if not fields.get(name)]
    if missing:
        return None, "EVIDENCE 缺字段: " + ",".join(missing)
    if fields["gate"].lower() != gate:
        return None, "EVIDENCE gate 应为 " + gate
    if fields["result"].upper() != verdict:
        return None, "EVIDENCE result 应与回执一致: " + verdict
    try:
        parsed = urllib.parse.urlparse(fields["target"])
        port = parsed.port
    except ValueError:
        return None, "EVIDENCE target 端口无效"
    if (parsed.scheme not in ("http", "https") or parsed.hostname != "127.0.0.1" or
            port is None or not 1024 <= port <= 65535 or parsed.username or parsed.password):
        return None, "EVIDENCE target 必须是显式端口的 127.0.0.1 URL"
    return fields, None


def receipt(run, card, live, session, head):
    require(live in ("idle", "done", "sleeping", "archived", "shell_only") and card["column"] == "review",
            "需先停止执行并进入 Review，不能用 Done 代替验收")
    require(session.get("agentSessionId"), "未核实 Coding Agent Session ID")
    reply = (card.get("lastReply") or "").strip()
    source = "board"
    path = pi_log(run, session)
    if path:
        latest = final_message(path, datetime.datetime.fromisoformat(run["started"]))
        if latest:
            reply = latest.strip()
            source = "pi"
    require(live not in ("shell_only", "archived") or source == "pi", "已离线的会话需原始执行记录")
    first, _, detail = reply.partition("\n")
    match = re.fullmatch(r"PMO\s+" + re.escape(run["id"]) + r"\s+(PASS|FAIL)\s+" + head,
                         first.strip(" *" + chr(96)))
    require(match and len(detail.strip()) >= 8, "缺本轮真实回执：首行 PMO " + run["id"] +
            " PASS 或 FAIL 加完整 HEAD；次行写实测命令、结果与范围。不得用 --evidence 替代")
    evidence, evidence_error = gate_evidence(detail, run.get("gate", "git"), match[1])
    return dict(run=run["id"], verdict=match[1], head=head, source=source, pane=session["paneId"],
                agentSessionId=session["agentSessionId"], summary=detail.strip()[:1200],
                gateEvidence=evidence, gateError=evidence_error,
                digest=hashlib.sha256(reply.encode()).hexdigest(), captured=current_time())


def local_squad(data, squad_id, members):
    require(re.fullmatch(r"sq_[A-Za-z0-9]+", squad_id or ""), "必须指定已配置的本机 Squad ID")
    squad = json.loads(alma("legion", "status", "--squad", squad_id, "--json"))
    require(squad["id"] == squad_id and squad["cwd"] == data["root"] and
            squad.get("projectId") in (None, data["projectId"]), "Squad 项目不匹配")
    require(squad["orders"].get("base") in ("here", "local") and squad["orders"].get("noPushMain"),
            "仅允许显式本机、禁止推送的 Squad；不允许 auto 或远端降级")
    units = [slot["unit"] for slot in squad["slots"]]
    require(all(unit.get("base") in (None, "here", "local") for unit in units), "成员 Base 非本机")
    available = {unit["callsign"] for unit in units if unit["role"] != "cmd"}
    require(set(members) <= available, "成员不属于该 Squad")
    return squad


def swarm_timestamp(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else None


def swarm_brief_recipients(post, run, members):
    """本轮 brief 收件人：显式有效列表优先，空列表只用原生 member brief 逐字精确恢复。"""
    seq = post.get("seq")
    message = f"本轮协调者 brief 无效，seq={seq}"
    require(type(seq) is int, message)
    recipients = post.get("to")
    require(isinstance(recipients, list), message)
    if recipients:
        require(all(isinstance(name, str) and name in run["members"] for name in recipients)
                and len(set(recipients)) == len(recipients), message)
        return recipients
    text = post.get("text")
    matches = []
    if isinstance(text, str):
        for name in run["members"]:
            brief = (members.get(name) or {}).get("brief")
            if isinstance(brief, str) and brief and text == "@" + name + " " + brief:
                matches.append(name)
    require(len(matches) == 1, message)
    return matches


def swarm_rework_instruction(post, run, name):
    recipients = post.get("to")
    body = post.get("text")
    return (bool(run.get("reworkOf")) and post.get("agent") == "coordinator"
            and isinstance(recipients, list) and name in recipients
            and all(recipient in run["members"] for recipient in recipients)
            and isinstance(body, str) and "返工" in body
            and re.search(rf"(?<![\w@])@{re.escape(name)}(?![\w-])", body) is not None
            and re.search(rf"\b{re.escape(run['id'])}\b", body) is not None
            and type(post.get("seq")) is int)


def swarm_report(data, run, team_id, spaces, closing):
    require(re.fullmatch(r"sw_[a-zA-Z0-9]+", team_id or ""), "请用 --team 绑定实际 Swarm ID")
    info = get("herdr/swarm?id=" + team_id)
    swarm = info["swarm"]
    members = {item["name"]: item for item in info["members"]}
    require(swarm["id"] == team_id and swarm["workspaceId"] == run["workspaceId"] and
            members["coordinator"]["pane"] == run["paneId"], "Swarm 协调者或 Workspace 不匹配")
    started = datetime.datetime.fromisoformat(run["started"].replace("Z", "+00:00"))
    earliest = started
    if run.get("reworkOf"):
        earliest = min(datetime.datetime.fromisoformat(item["started"].replace("Z", "+00:00"))
                       for item in data["runs"] if item["task"] == run["task"])
    require(datetime.datetime.fromisoformat(swarm["createdAt"].replace("Z", "+00:00")) >= earliest,
            "不能复用旧 Swarm")

    def current(post):
        timestamp = post.get("time")
        if not isinstance(timestamp, str):
            return False
        try:
            return datetime.datetime.fromisoformat(timestamp.replace("Z", "+00:00")) >= started
        except (TypeError, ValueError):
            return False

    report = dict(id=team_id, members={}, done=(swarm.get("done") or {}).get("seq"))
    if closing:
        require(report["done"] and set(members) == {"coordinator", *run["members"]}, "Swarm 成员不齐或未结算")
        require(any(post["agent"] == "coordinator" and post.get("kind") == "done" and
                    post["seq"] == report["done"] and current(post) for post in info["posts"]), "缺少协调者结算")
        briefs = {name: [] for name in run["members"]}
        for post in info["posts"]:
            if post.get("agent") != "coordinator":
                continue
            if post.get("kind") == "brief":
                stamp = swarm_timestamp(post.get("time"))
                require(stamp, f"本轮协调者 brief 无效，seq={post.get('seq')}")
                if stamp < started:
                    continue
                recipients = swarm_brief_recipients(post, run, members)
            elif current(post):
                recipients = [name for name in briefs if swarm_rework_instruction(post, run, name)]
            else:
                continue
            for name in recipients:
                briefs[name].append(post["seq"])
    for name, member in members.items():
        if name == "coordinator":
            continue
        pane = member["pane"]
        require(name in run["members"] and pane and pane != run["paneId"], "未登记的成员或 Pane")
        located = chat_for(spaces, pane)
        require(located and located[0]["workspace_id"] == run["workspaceId"] and
                Path(located[1]["cwd"]).resolve() == Path(run["worktree"]), "成员超出授权工作树或已离线 " + name)
        posts = [post for post in info["posts"] if post["agent"] == name]
        last = posts[-1] if posts else {}
        identity = get("herdr/chat/turns?pane=" + urllib.parse.quote(pane, safe=":"))
        if closing:
            require(identity.get("session_id") and member["state"] in ("waiting", "done", "idle", "stopped")
                    and last.get("kind") == "done" and current(last) and "coordinator" in last.get("to", [])
                    and briefs[name] and max(briefs[name]) < last["seq"] < report["done"] and "[done]" in last["text"]
                    and not re.search(r"\bFAIL(?:ED)?\b|未通过|不通过", last["text"], re.I), "缺有效成员回执 " + name)
        report["members"][name] = dict(pane=pane, session=identity.get("session_id"), seq=last.get("seq"))
    if closing:
        require(len({member["session"] for member in report["members"].values()}) == len(run["members"]),
                "Swarm 成员会话重复")
    return report


def legion_report(data, run, team_id, spaces, closing):
    squad = local_squad(data, run["squad"], run["members"])
    operation = unique([item for item in (squad.get("activeOp"), squad.get("lastOp"))
                        if item and item["id"] == team_id], "Operation")
    require(operation and operation["lead"] == "herdr:" + run["paneId"] and
            operation["squadId"] == run["squad"], "Operation 不属于本次指挥会话")
    require(operation["startedAt"] >= datetime.datetime.fromisoformat(run["started"]).timestamp() * 1000,
            "不能复用旧 Operation")
    report = dict(id=team_id, phase=operation["phase"], state=operation["state"],
                  round=operation.get("round"), members={}, debriefs=len(operation["debriefs"]))
    if closing:
        require(operation["state"] == "won" and operation["debriefs"] and operation.get("endedAt")
                and operation["rounds"] and all(item.get("endedAt") for item in operation["rounds"])
                and any(item["kind"] == "debrief" and item.get("data", {}).get("state") == "won"
                        for item in operation["feed"]), "Legion 闸门、轮次或 debrief 尚未完成")
        require({item["callsign"] for item in operation["members"]} == set(run["members"]), "Legion 成员不齐")
    for member in operation["members"]:
        name = member["callsign"]
        pane = (member.get("ref") or "").removeprefix("herdr:")
        progress = [event["at"] for event in operation["feed"] if event.get("who") == name
                    and event.get("kind") == "report" and event.get("text", "").strip()]
        if closing:
            actual = chat_for(spaces, pane)
            require(member.get("ref") == "herdr:" + pane and actual and pane != run["paneId"] and
                    actual[1].get("agent") and Path(actual[1]["cwd"]).resolve() in
                    (Path(data["root"]), Path(run["worktree"]), Path(run["repo"])) and progress and
                    any(event.get("kind") == "spawn" and event.get("who") == name and event["at"] < progress[-1]
                        for event in operation["feed"]), "缺少 Legion 成员身份或执行回执 " + name)
        report["members"][name] = dict(pane=pane or None, reports=progress)
    return report


def team_report(data, run, team_id, spaces, closing=False):
    stored = run.get("team", {}).get("id")
    require(not stored or team_id in (None, stored), "不能更换已绑定团队")
    team_id = stored or team_id
    if run["executor"] == "direct":
        require(not team_id, "普通执行不能绑定团队")
        return None
    require(team_id and not any(item.get("team", {}).get("id") == team_id and item["task"] != run["task"]
                                for item in data["runs"]), "必须绑定本轮唯一的 Swarm 或 Operation")
    if run["executor"] == "swarm":
        return swarm_report(data, run, team_id, spaces, closing)
    return legion_report(data, run, team_id, spaces, closing)
