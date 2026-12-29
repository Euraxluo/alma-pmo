"""alma-pmo V3 · 项目运行时脚本（由 @pmo 在 Alma 工具调用内执行）。

命令：init / card（别名 intake）/ start / bind / status / sync / review / continue / rework / rebase / finish / reject / cancel /
recover（只读恢复入口）/ migrate-board（把旧看板仍存在的卡复制到主看板 todo 列，不改旧板）

card（intake）——先建卡、不建 worktree、不依赖 Herdr Workspace：
    project.py --path <项目根> card --task F001.T01 --repo <alias> --title "<标题>" --brief "<需求>"
        [--scope <相对路径>]... [--gate git|http|browser] [--kind implement|test|docs] [--mode single|parallel]
        [--accept "<验收标准>"] [--card <已有原生卡ID>]
    · 在主看板 To do 列建「[task] title」卡并登记到索引；data["runs"] 不变，不建工作树、不启动执行。
    · 验收从 --brief 的「验收」段提取，或用 --accept 给出。
    · --title 必须同时含中文和英文字母（如「中文 · English」），否则拒绝；init --name 同样校验。
    · 卡体固定分节：## 原始需求 / ## 验收 / ## 仓库 / ## 范围 / ## 验收证据 / ## Run；建卡写前 5 节，
      start 派工后把 Run ID 追加进「## Run」（board edit --body，已含该 Run ID 则不重复）。worker_message
      用同一 card_body 生成派工消息头部。
    · --card：把已经手工建好（如 `alma board add`）且仍在本看板 todo 列的原生卡登记为交付卡，不再新建。
    · 之后 `start` 同一 --task/--repo/--title 即复用该卡：补 --cwd/--workspace/卡体后派工，不建第二张卡；
      brief 以 start 为准并追加到卡体「## 派工说明」。

start：登记任务、预留工作树与主卡并派工；同一 task 重复 start 幂等返回已有 Run。
    --copy（仅首次派工）：scope 与根检出未提交改动重叠时不拒绝，按根检出工作区当前内容复制进任务树并在 run 记录
    copiedPaths（来源 root-workspace + sha256）；finish --integrate 对这些路径不再因根检出脏而拒绝，但要求根检出
    内容仍与记录一致，ff 前只 stash 这些路径、ff 后 pop；pop 冲突则保留 stash 并报错指引。
其余命令均以 --run 指定 Run；status 只读，finish/reject/cancel 结算，rebase 为外部仓重锚恢复路径
（锚点过期两种来源：用户在根检出自行 commit；同仓其他任务 finish --integrate 推进集成分支。判定依据是 Run 自己的
integrationBase 是否等于根检出 HEAD；成功后 base/integrationBase 换为新锚点、旧回执作废、必须重新 review）。
写锁：所有写命令（含 sync）在 validate_index 之后调用 ensure_writer；索引顶 controlThread 记录持有线程与租约，
另一 PMO 线程在租约有效期内写入会被拒绝；status 只读输出 controlThread。首次取得租约或换手时把控制线程
alma project assign 归入本项目（幂等；失败只记 assignError，status errors 提示，不阻塞写命令）。
status/recover 顶层输出 resumeCommand（alma://thread/<控制线程>）、boardId、activeRuns。

bind：把一个已在运行的 herdr chat 登记为某任务（intake 卡）的实现 Run，不重发任务、不建工作树、不调 board run。
    project.py --path <项目根> bind --task F001.T01 --pane hc:t123 [--run-id R0007] [--scope <相对路径>]... [--worktree <该 chat 的 Git 根>]
    · 前置：任务已 card 登记、该卡无活动 Run、该 pane 未被其他 Run/卡占用、chat 的 Git 根在本项目 .worktrees/<alias>/ 下的任务树内。
    · 卡没有原生 chat 关联（Alma 无 attach 接口）：只 board edit 对齐卡的 cwd/workspace/agent 并追加 Run；后续 status/sync 按 pane 直接读 herdr。
    · 回执 Run ID 以 bind 返回值为准；执行者停工后 sync --run ID --reopen 进 Review，再照常 review/finish。

--dry-run（card / start，只读预览，普通终端可用，豁免 require_pmo）：
    start 跑完全部只读前置后返回 dryRun 报告（将复用/新建的卡、预估 Run ID、工作树、分支、base/integrationBase、
    scope 检查与是否建议 --copy、--copy 将复制的路径+sha256、workspace 目标、gate、agent、租约）；
    card 返回将建卡标题、卡体前 5 节与同编号卡冲突。不写索引、不建树、不建卡、不取租约、不调 alma 写接口。
worktree 守卫：launch 的 git worktree add 报错含 herdr/guard/protected/refus 时，说明这是 herdr 守卫拦截而非 git 错误，
给出三条解除路径（herdr 允许 / 手工建树后重试 start / bind 已运行 chat），stage=reserved 保留；其他 git 错误原样透传。

recover（`recover --project` 等价）：机器重启/会话丢失后只读找回现场。先 status 再 sync 原卡，不重复派工：
不 save、不改索引、不建 worktree、不派工、不 acquire/release 租约。输出 project/board/root、controlThread（mine/expired）、
counts、cards、活跃 runs 与 nextSteps（0 卡→先 card；pending 或 stage != attached→核实现场后用原命令重试；
运行中/评审中→status --run / sync --run；todo 的 intake 卡未派工→start）。
"""

import argparse
import contextlib
import datetime
import fcntl
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

import codex_trust
import native
from native import alma, command, current_time, get, git, matching_workspace, require, unique

SCHEMA = 3
# 项目级 PMO 写锁（Project Writer Lease）：同一项目同一时刻只允许一个 @pmo 会话写入。
# 可用 env ALMA_PMO_LEASE_SECONDS 覆盖（便于测试）。
LEASE_SECONDS = 1800
CLOSED = {"accepted", "rejected", "superseded", "cancelled", "failed"}
STOPPED = {"idle", "done", "sleeping", "archived", "shell_only"}


def save(root, data):
    folder = root / ".alma"
    with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, folder / "project-runtime.json")


@contextlib.contextmanager
def locked(root):
    descriptor = os.open(root / ".alma", os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def lease_seconds():
    try:
        value = int(os.environ.get("ALMA_PMO_LEASE_SECONDS") or LEASE_SECONDS)
    except ValueError:
        value = 0
    return value if value > 0 else LEASE_SECONDS


def _lease_time(value):
    """ISO 时间 → aware datetime；无法解析返回 None（按无主处理）。"""
    try:
        moment = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return moment.replace(tzinfo=datetime.timezone.utc) if moment.tzinfo is None else moment


def lease_record(thread_id, acquired_at, now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    return dict(threadId=thread_id, acquiredAt=acquired_at, leaseUntil=(
        now + datetime.timedelta(seconds=lease_seconds())).isoformat(timespec="seconds"),
        updatedAt=now.isoformat(timespec="seconds"))


def _holder(data, now):
    """当前有效持锁记录；无字段/字段损坏/已过期 → None。"""
    control = data.get("controlThread")
    if not isinstance(control, dict) or not control.get("threadId") or not control.get("leaseUntil"):
        return None
    until = _lease_time(control["leaseUntil"])
    return control if until and until > now else None


def ensure_writer(data):
    """写命令前调用：确认当前线程（ALMA_THREAD_ID）持有或接管项目写锁，否则 ValueError。"""
    mine = os.environ.get("ALMA_THREAD_ID")
    require(mine, "缺少 ALMA_THREAD_ID，无法确认写入会话")
    now = datetime.datetime.now(datetime.timezone.utc)
    holder = _holder(data, now)
    if holder and holder["threadId"] != mine:
        remaining = max(1, math.ceil((_lease_time(holder["leaseUntil"]) - now).total_seconds()))
        raise ValueError("项目正由另一 PMO 会话写入：线程 %s 持有写锁，剩余约 %d 秒（leaseUntil %s）；"
                         "请等其完成或租约过期后重试，status 可查看 controlThread；"
                         "续接请回原控制线程 alma://thread/%s 或 alma thread notify %s \"<追问>\""
                         % (holder["threadId"], remaining, holder["leaseUntil"], holder["threadId"], holder["threadId"]))
    acquired = (holder.get("acquiredAt") if holder else None) or now.isoformat(timespec="seconds")
    if not holder or holder["threadId"] != mine or not (
            data.get("controlThreadProject") or {}).get("threadId") == mine:
        _assign_control_thread(data, mine, now)
    data["controlThread"] = lease_record(mine, acquired, now)
    return data["controlThread"]


def _assign_control_thread(data, thread_id, now):
    """首次取得租约或换手时，把控制线程归入本项目（幂等）。失败不阻塞写命令：只记 assignError，status 提示。"""
    record = dict(threadId=thread_id, state="skipped", at=now.isoformat(timespec="seconds"))
    if data.get("projectId"):
        try:
            record["state"] = native.project_assign(thread_id, data["projectId"])
        except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
            data["assignError"] = dict(threadId=thread_id, projectId=data["projectId"], message=str(exc)[:200],
                                       at=record["at"])
            return
    data.pop("assignError", None)
    data["controlThreadProject"] = record


def control_view(data):
    """status/recover 共用：控制线程续接入口。"""
    control = lease_state(data)
    thread_id = control.get("threadId")
    return dict(resumeCommand="alma://thread/" + thread_id if thread_id else None,
                boardId=data["boardId"], controlThreadState=native.thread_state(thread_id) if thread_id else None)


def lease_state(data):
    """status 用：只读视图，不改索引。"""
    control = data.get("controlThread")
    now = datetime.datetime.now(datetime.timezone.utc)
    mine = os.environ.get("ALMA_THREAD_ID")
    if not isinstance(control, dict) or not control.get("threadId") or not control.get("leaseUntil"):
        return dict(threadId=None, leaseUntil=None, active=False, mine=False)
    view = dict(threadId=control["threadId"], leaseUntil=control["leaseUntil"],
                active=_holder(data, now) is not None, mine=bool(mine) and control["threadId"] == mine)
    if not view["active"]:
        view["expired"] = True
    return view


def valid_key(value):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}", value), "编号或仓库名无效 " + value)
    return value


def repo_path(root, data, alias):
    record = data["repos"][alias]
    repo = Path(record["path"]) if record.get("external") else root / (root.name + "-" + valid_key(alias))
    require(not repo.is_symlink() and repo.resolve() == repo and record.get("path", str(repo)) == str(repo),
            "仓库路径变化或目录为链接")
    return repo


def parse_repos(spec):
    """`alias` → (alias, None); `alias=/abs/path` → (alias, Path)."""
    result = {}
    for item in spec.split(","):
        item = item.strip()
        alias, _, path = item.partition("=")
        valid_key(alias)
        path = Path(path).expanduser() if path else None
        require(path is None or (path.is_absolute() and ".." not in path.parts), "外部仓库路径必须是绝对路径: " + item)
        require(alias not in result or result[alias] == path, "仓库别名重复: " + alias)
        result[alias] = path
    return result


def read_index(root):
    index = root / ".alma/project-runtime.json"
    require(not index.is_symlink() and not index.parent.is_symlink(), "项目索引和目录不能是链接")
    data = native.read_json(index)
    require(data["schema"] in (2, SCHEMA) and Path(data["root"]) == root, "索引版本或项目根目录不匹配")
    return data


def board(data):
    info = get("boards/" + data["boardId"])
    meta = info["board"]
    require(meta["id"] == data["boardId"] and meta.get("cwd") == data["root"], "看板目录不匹配")
    require(meta["parallel"] == 0 and not meta.get("follow"), "请检查主看板自动派工设置")
    return info


def initialize(root, args):
    require(root != Path.home() and root.parent != root, "请指定独立项目目录")
    valid_title(args.name, "--name")
    repos = parse_repos(args.repos)
    index = root / ".alma/project-runtime.json"
    require(not index.is_symlink(), "项目索引不能是链接")
    # 已有索引时保持现有行为：不改写 boardId/projectId。无索引时允许 .alma、.worktrees 与索引备份存在。
    allowed = {".alma", ".worktrees"}
    if root.exists() and not index.exists():
        require(all(child.name in allowed for child in root.iterdir()), "仅初始化全新项目，目标目录已有内容")
    folder = root / ".alma"
    require(not folder.is_symlink(), "项目元数据目录不能是链接")
    folder.mkdir(parents=True, exist_ok=True)
    with locked(root):
        if index.exists():
            data = read_index(root)
            require(data["schema"] == SCHEMA, "旧项目只读，不升级或覆盖")
            require(data["name"] == args.name and sorted(repos) == sorted(data["repos"]), "名称或仓库集合与原项目不匹配")
        else:
            require(all(child.name.startswith("project-runtime.json") for child in folder.iterdir()),
                    "此目录已有其他项目数据")
            data = dict(schema=SCHEMA, name=args.name, root=str(root),
                        repos={key: {"dir": root.name + "-" + key} for key in repos},
                        runs=[], tasks={}, projectId=None, boardId=None, createdBy=os.getenv("ALMA_THREAD_ID"),
                        controlThread=lease_record(os.getenv("ALMA_THREAD_ID"), current_time()))
            save(root, data)
        project = unique([item for item in get("workspaces") if item.get("path") == str(root)], "项目")
        if not project:
            require(not data["projectId"], "原项目暂不可见，保留已登记 ID")
            alma("project", "create", args.name, "--path", str(root))
            project = unique([item for item in get("workspaces") if item.get("path") == str(root)], "项目")
        require(project and project["name"] == args.name and data["projectId"] in (None, project["id"]),
                "项目名称、目录或 ID 冲突")
        data["projectId"] = project["id"]
        save(root, data)
        def find_board():
            return unique([item for item in get("boards")["boards"] if item.get("cwd") == str(root)], "主看板")
        found = find_board()
        if not found:
            require(not data["boardId"], "原看板暂不可见，保留已登记 ID")
            alma("board", "new", args.name, "--cwd", str(root), "--parallel", "0", "--project")
            found = find_board()
        require(found and found["name"] == args.name and data["boardId"] in (None, found["id"]), "主看板冲突")
        data["boardId"] = found["id"]
        save(root, data)
        board(data)
        for key in sorted(repos):
            repo = repo_path(root, data, key)
            require(not repo.is_symlink(), "仓库目录不能是链接")
            record = data["repos"][key]
            if record.get("external"):
                # 已登记的外部仓库：只校验现场，不改写记录
                require((repo / ".git").exists() and Path(git(repo, "rev-parse", "--show-toplevel")).resolve() == repo,
                        "外部仓库目录不匹配: " + str(repo))
                continue
            if repos[key] is not None:
                # 新登记外部仓库（普通检出或 linked worktree 均可）
                repo = repos[key]
                require(repo.is_dir() and (repo / ".git").exists(), "外部仓库不存在或不是 Git 仓库: " + str(repo))
                require(not repo.is_symlink() and repo.resolve() == repo, "外部仓库目录不能是链接")
                require(Path(git(repo, "rev-parse", "--show-toplevel")).resolve() == repo, "外部仓库根目录错误")
                branch = git(repo, "branch", "--show-current")
                require(branch, "外部仓库处于 detached HEAD，请先检出分支")
                record.update(external=True, machine="local", branch=branch, dir=repo.name, path=str(repo),
                              integratedHead=git(repo, "rev-parse", "HEAD"), workspaceId=None)
                save(root, data)
                continue
            if not (repo / ".git").is_dir():
                require(not record.get("path") and (not repo.exists() or not any(repo.iterdir())), "仓库目录冲突或已丢失")
                command("git", "init", "-b", "main", str(repo))
            require(Path(git(repo, "rev-parse", "--show-toplevel")).resolve() == repo, "仓库根目录错误")
            if not record.get("path"):
                if not git(repo, "rev-list", "--all", "--max-count=1"):
                    require(not git(repo, "status", "--porcelain"), "初始化目录内已有变更")
                    git(repo, "commit", "--allow-empty", "-m", "Initialize " + key)
                record.update(machine="local", integratedHead=git(repo, "rev-parse", "HEAD"), dir=repo.name, path=str(repo), workspaceId=None)
                save(root, data)
        return dict(schema=SCHEMA, project=data["projectId"], board=data["boardId"], root=str(root),
                    repos={key: {"external": bool(data["repos"][key].get("external")),
                                 "path": data["repos"][key]["path"]} for key in sorted(data["repos"])})


ACCEPT_HEAD = re.compile(r"(?mi)^\s{0,3}(?:#+\s*|[-*]\s+|\d+[.)]\s+)?(?:\*\*)?验收(?:标准|条件|方式)?(?:\*\*)?\s*[:：]?\s*$")


TITLE_HINT = "名称须同时含中文和英文字母，形如「中文 · English」，例如「看板命名模板 · Card Naming」"


def valid_title(value, label="--title"):
    """看板/卡片命名模板：必须同时含 CJK 与 ASCII 字母（本项目硬规则，不满足即拒绝）。"""
    text = (value or "").strip()
    require(text and not text.startswith("-") and re.search(r"[\u3400-\u4dbf\u4e00-\u9fff]", text)
            and re.search(r"[A-Za-z]", text), "%s 无效：%s" % (label, TITLE_HINT))
    return text


def extract_acceptance(brief):
    """从 brief 里提取「验收」段：标题行之后到下一个标题行（# 开头或『XX：』独立行）之前。"""
    lines = brief.splitlines()
    for index, line in enumerate(lines):
        if not ACCEPT_HEAD.match(line):
            continue
        body = []
        for follow in lines[index + 1:]:
            if re.match(r"^\s{0,3}(#+\s|[-*]\s+|\d+[.)]\s+)?(?:\*\*)?[\u4e00-\u9fffA-Za-z]{1,12}(?:\*\*)?\s*[:：]\s*$", follow):
                break
            body.append(follow)
        text = "\n".join(body).strip()
        if text:
            return text
    return ""


CARD_SECTIONS = ["## 原始需求", "## 验收", "## 仓库", "## 范围", "## 验收证据", "## Run"]
RUN_SECTION = CARD_SECTIONS[-1]


def card_body(task, title, brief, accept, repo, scope, gate, runs=()):
    """交付主卡的统一卡体（唯一来源）：intake 建卡、派工消息头部、Run 登记共用同一组分节与顺序。"""
    scope_text = "\n".join("- " + item for item in scope) if scope else "待派工时确定（start --scope）"
    run_text = "\n".join("- " + line for line in runs) if runs else "派工后登记（start 后追加 Run ID）"
    return "\n".join([
        title if title.startswith("[") else "[" + task + "] " + title, "",
        "## 原始需求", brief.strip(), "",
        "## 验收", (accept or "待补充验收标准（start 派工前请补全）").strip(), "",
        "## 仓库", repo, "",
        "## 范围", scope_text, "",
        "## 验收证据", "gate=" + (gate or "git") + "（所需证据类型；http/browser 的回执须含 EVIDENCE 行）", "",
        RUN_SECTION, run_text,
    ])


def run_line(run):
    """Run 节的一行：Run ID + 动作 + 分支/工作树（+ 会话 Pane）。"""
    line = run["id"] + " " + run.get("action", "start") + " · 分支 " + run["branch"] + " · 工作树 " + run["worktree"]
    return line + (" · 会话 " + run["paneId"] if run.get("paneId") else "")


def append_run(body, run):
    """把 Run 追加进卡体「## Run」节；已含该 Run ID 则原样返回（幂等）。缺节时补在末尾。"""
    body = (body or "").rstrip("\n")
    head, mark, tail = body.rpartition(RUN_SECTION)
    if mark and re.search(r"(?<![A-Za-z0-9_])" + re.escape(run["id"]) + r"(?![A-Za-z0-9_])", tail):
        return body
    line = "- " + run_line(run)
    if not mark:
        return body + ("\n\n" if body else "") + RUN_SECTION + "\n" + line
    tail = tail.replace("派工后登记（start 后追加 Run ID）", "").rstrip("\n")
    return head + mark + "\n" + (tail + "\n" if tail else "") + line


def card_project(root, data, args, info):
    """card/intake：只在主看板建 To do 卡并登记任务，不建 worktree、不依赖 workspace、不动 data["runs"]。"""
    name, key = valid_key(args.task), valid_key(args.repo)
    require(re.fullmatch(r"[\w-]+\.[\w-]+", name), "任务编号须为 功能.任务 形式，如 F001.T01")
    require(key in data["repos"], "仓库未登记: " + key)
    require(args.brief.strip(), "任务说明不可为空")
    require(name not in data["tasks"], "同编号任务已登记（card 或已派工），请用 start 派工或 status 查看")
    repo = repo_path(root, data, key)
    prefix = "[" + name + "]"
    existing = [card for card in info["cards"] if card["title"].startswith(prefix)]
    gate = args.gate or ({"api":"http", "web":"browser"}.get(key, "git") if (args.kind or "implement") == "implement" else "git")
    accept = (args.accept or "").strip() or extract_acceptance(args.brief)
    scope = args.scope or []
    valid_title(args.title)
    title = prefix + " " + args.title.strip()
    reused = bool(args.card)
    dry = bool(getattr(args, "dry_run", False))
    if args.card:
        card = get_card(args.card)
        require(card["boardId"] == data["boardId"], "指定卡片不在本看板")
        require(card["column"] == "todo", "指定卡片不在 todo 列，不能登记为待派工交付卡")
        require(all(item["id"] == card["id"] for item in existing), "看板已有同编号主卡，不能再用 --card 登记另一张")
    else:
        if not dry:
            require(not existing, "看板已有同编号主卡: " + ", ".join(item["id"] for item in existing))
        body = card_body(name, title, args.brief, accept, str(repo), scope, gate)
        if dry:
            # 只读预览：不建卡、不写索引。同名/同编号冲突只报告不拒绝，由调用方决定。
            return dict(dryRun=True, readOnly=True, action="card", task=name, title=title, repo=str(repo),
                        wouldCreate=not existing, conflict=[dict(id=item["id"], title=item["title"]) for item in existing],
                        registered=False, cardId=args.card, column="todo", runs=len(data["runs"]),
                        gate=gate, accept=accept, scope=scope, kind=args.kind or "implement", mode=args.mode or "single",
                        preview=body.split("\n" + RUN_SECTION)[0])
        alma("board", "add", data["boardId"], title, "--body", body, "--cwd", str(repo))
        card = unique([item for item in board(data)["cards"] if item["title"] == title], name)
        require(card and not card.get("chat") and card["column"] == "todo" and card["cwd"] == str(repo),
                "建卡请求未确认，请先对账看板，避免重复建卡")
    task = dict(feature=name.split(".")[0], title=args.title.strip(), repo=key, first=None, cardId=card["id"],
                intake=dict(brief=args.brief, scope=scope, gate=gate, kind=args.kind or "implement",
                            mode=args.mode or "single", accept=accept, at=current_time()), failures=0)
    data["tasks"][name] = task
    save(root, data)
    return dict(task=name, card=card["id"], title=card["title"], column=card["column"], registered=reused,
                runs=len(data["runs"]), repo=str(repo))


def dispatch_body(data, run):
    """复用 intake 卡派工时的卡体：以 start 的 brief 为准，追加「## 派工说明」。"""
    return worker_message(data, run) + "\n\n## 派工说明\n" + run["brief"].strip()


def record_run(data, run):
    """派工后把 Run 登记进卡体「## Run」节（alma board edit --body）；已含该 Run ID 则不重复、不调用。"""
    current = get_card(run["cardId"]).get("body") or ""
    body = append_run(current, run)
    if body != current.rstrip("\n"):
        alma("board", "edit", run["cardId"], "--body", body)
    return body


def ensure_codex_trust(target, repo, root, agent, context):
    """启动 Codex 前的固定前置：在真实 CODEX_HOME 按规范化 cwd 去重登记 projects 信任。
    只对主仓已 trusted 的受管 worktree 生效；其他情况跳过（不自动授予未知目录），
    显式非 trusted 条目保留并报错停止。非 Codex agent 直接跳过。"""
    try:
        return codex_trust.ensure_trust(target, repo=repo, project_root=root, agent=agent)
    except ValueError as error:
        raise ValueError(context + "：Codex 目录信任前置失败（" + str(error) + "）") from None


def prepare_workspace(root, data, key, agent, dry=False):
    """定位/创建 Herdr Workspace，返回 workspace_id。dry=True 只读：不 alma herdr new、不写索引，不在线时返回 None。"""
    repo = repo_path(root, data, key)
    record = data["repos"][key]
    workspace = matching_workspace(repo)
    if dry:
        return workspace["workspace_id"] if workspace else None
    if not workspace:
        require(not record["workspaceId"], "原 Herdr Workspace 不在线，请先检查")
        ensure_codex_trust(repo, repo, root, agent, "创建 Herdr Workspace")
        alma("herdr", "new", "--new-workspace", "--cwd", str(repo), "--title",
             data["name"] + " · " + key, "--agent", agent)
        workspace = matching_workspace(repo)
    require(workspace and record["workspaceId"] in (None, workspace["workspace_id"]), "Workspace 身份变化")
    record["workspaceId"] = workspace["workspace_id"]
    record["workspaceFolder"] = workspace.get("folder")
    record["workspaceLabel"] = workspace.get("label") or workspace.get("name")
    save(root, data)
    return record["workspaceId"]


def migrate_board(root, data, args, info):
    """migrate-board --from <旧boardId>：只复制、不删除。旧看板仍存在的卡按 title/body/cwd 复制到主看板 todo 列；
    主看板已有同标题卡则跳过。不登记到 data["tasks"]（后续用 card/start --card 登记）。"""
    source = args.source
    require(re.fullmatch(r"b_[\w-]+", source) and source != data["boardId"], "旧看板 ID 无效或与当前主看板相同")
    old = get("boards/" + source)
    require(old["board"]["id"] == source, "旧看板 ID 不匹配")
    titles = {card["title"] for card in info["cards"]}
    migrated, skipped = [], []
    for card in old["cards"]:
        if not (card.get("title") or "").strip():
            continue
        if card["title"] in titles:
            skipped.append(dict(id=card["id"], title=card["title"]))
            continue
        alma("board", "add", data["boardId"], card["title"], "--body", card.get("body") or "",
             *(["--cwd", card["cwd"]] if card.get("cwd") else []))
        created = unique([item for item in board(data)["cards"] if item["title"] == card["title"]], card["title"])
        require(created and created["column"] == "todo" and created.get("cwd", card.get("cwd")) == card.get("cwd"),
                "建卡请求未确认，请先对账看板，避免重复建卡: " + card["title"])
        titles.add(card["title"])
        migrated.append(dict(id=created["id"], source=card["id"], title=card["title"], cwd=created["cwd"]))
    return dict(board=data["boardId"], source=source, migrated=migrated, skipped=skipped)


def get_card(card_id):
    item = get("boards/cards/" + card_id)["card"]
    require(item is not None, "未找到任务卡 " + card_id)
    return item


def check_tree(run):
    repo = Path(run["repo"])
    tree = Path(run["worktree"])
    require(tree.resolve() == tree and repo.resolve() == repo and (repo / ".git").exists(), "工作树路径异常")
    require(tree.is_dir() and Path(git(tree, "rev-parse", "--show-toplevel")).resolve() == tree, "工作树已失效")
    require(git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir") ==
            git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"), "工作树与仓库不匹配")
    require(git(tree, "branch", "--show-current") == run["branch"], "工作分支变化")
    git(tree, "merge-base", "--is-ancestor", run["base"], "HEAD")
    return git(tree, "rev-parse", "HEAD")


def run_by_id(data, ident):
    item = unique([run for run in data["runs"] if run["id"] == ident], ident)
    require(item, "没有这个 Run: " + str(ident))
    return item


def current_run(data, run):
    task = data["tasks"][run["task"]]
    require(task["current"] == (run.get("reviewOf") or run["id"]), "原执行已被替代，请重新核对主卡")
    return task


def checked_card(data, run):
    card = get_card(run["cardId"])
    require(card["boardId"] == data["boardId"] and card["id"] == run["cardId"] and
            card["title"] == run["title"] and card["cwd"] == run["worktree"] and
            card["workspace"] == run["workspaceId"], "卡片归属、名称或启动目标变化")
    return card


def validate_index(data):
    require(data["schema"] == SCHEMA, "V2 项目只读，请用 status；禁止自动迁移")
    require(any(item["id"] == data["projectId"] and item.get("path") == data["root"]
                for item in get("workspaces")), "Alma 项目关联丢失")
    active = [run for run in data["runs"] if run["state"] not in CLOSED]
    writers = [run["worktree"] for run in active if run["writer"]]
    require(len(set(writers)) == len(writers), "工作树被重复认领")
    require(len({run["id"] for run in data["runs"]}) == len(data["runs"]), "重复 Run ID")
    for run in active:
        task = current_run(data, run)
        repo = repo_path(Path(data["root"]), data, task["repo"])
        tree = Path(data["root"]) / ".worktrees" / task["repo"] / valid_key(run["treeId"])
        require(run["repo"] == str(repo) and run["worktree"] == str(tree) and tree.resolve() == tree
                and run["workspaceId"] == data["repos"][task["repo"]]["workspaceId"], "执行对象绑定异常")
        if run.get("cardId") and not run.get("reviewOf"):
            require(task["cardId"] == run["cardId"], "交付主卡不匹配")
    return board(data)


def verify_roots(data, integrating=None):
    for alias, record in data["repos"].items():
        repo = repo_path(Path(data["root"]), data, alias)
        expected = {record["integratedHead"]}
        if integrating and integrating["repo"] == str(repo):
            expected.add(integrating["head"])
        if record.get("external"):
            # 外部仓库：根检出可能带着用户的未提交改动，只锚定分支与集成基线；
            # 脏文件与任务的重叠由 reserve 的 scope 检查提前拒绝，ff-only 本身也不会覆盖。
            require(record["machine"] == "local" and git(repo, "branch", "--show-current") == record.get("branch")
                    and git(repo, "rev-parse", "HEAD") in expected,
                    alias + " 集成分支已切换或集成基线已变化，需重验")
            continue
        require(record["machine"] == "local" and git(repo, "branch", "--show-current") == "main" and
                git(repo, "rev-parse", "HEAD") in expected and not git(repo, "status", "--porcelain", "-uall"),
                alias + " 根检出有未提交修改或集成基线已变化，需重验")


def _porcelain_paths(out):
    """解析 `git status --porcelain -z` 输出为路径集合。调用方必须用 raw=True，strip 会吃掉首行状态列。"""
    entries = out.split("\0")
    paths, i = set(), 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if not entry:
            continue
        code, path = entry[:2], entry[3:]
        paths.add(path)
        if code[0] in "RC":  # rename/copy：-z 格式下一个条目是原路径
            if i < len(entries):
                paths.add(entries[i])
                i += 1
    return paths


def dirty_paths(repo):
    """根检出未提交改动（tracked+untracked，展开到文件）。"""
    return _porcelain_paths(git(repo, "status", "--porcelain", "-z", "-uall", raw=True))


def ignored_paths(repo):
    """根检出被 .gitignore 匹配、实际存在于磁盘的文件。git 视为可丢弃，但对用户是工作成果，ff 会静默覆盖。"""
    out = git(repo, "ls-files", "--others", "--ignored", "--exclude-standard", "-z", raw=True)
    return {p for p in out.split("\0") if p}


def _hits(paths, scope):
    return sorted(path for path in paths
                  if any(path == prefix or path.startswith(prefix + "/") for prefix in scope))


def sibling_trees(data, alias, repo):
    """同一 common-dir 下的其他 worktree（含用户自建的），排除根检出。用于 scope∩dirty 多树扫。"""
    out = git(repo, "worktree", "list", "--porcelain", raw=True)
    trees = [line[9:] for line in out.splitlines() if line.startswith("worktree ")]
    return [Path(t) for t in trees if t != str(repo) and Path(t).is_dir()]


def check_scope_dirty(data, alias, scope, exclude_tree=None):
    """scope 与根检出未提交改动（含 ignored）重叠的路径。scope 为空跳过。
    多树：同 common-dir 的其他 worktree 也扫，返回 [(tree, [paths])]；根检出在首位（tree=None）。"""
    if not scope:
        return []
    repo = repo_path(Path(data["root"]), data, alias)
    result = [(None, _hits(dirty_paths(repo) | ignored_paths(repo), scope))]
    for tree in sibling_trees(data, alias, repo):
        if exclude_tree and str(tree) == str(exclude_tree):
            continue  # 本轮任务树的干净由 check_scope 负责
        try:
            hits = _hits(dirty_paths(tree) | ignored_paths(tree), scope)
        except (ValueError, OSError, subprocess.SubprocessError):
            continue
        if hits:
            result.append((str(tree), hits))
    return [(t, h) for t, h in result if h]


COPIED_NOTE = ("本 Run 以 --copy 启动：下列路径在派工时与根检出未提交改动重叠，已按根检出工作区当前内容复制进任务树"
               "（未提交、不属于任何提交），执行者在其上继续修改并随本任务提交；集成时要求根检出这些文件保持派工时内容。")


def copy_dirty(root_repo, tree, paths):
    """把根检出工作区当前内容（非 HEAD 版本）复制进任务树。目录类路径递归复制文件；符号链接原样保留。"""
    copied = []
    for path in paths:
        source, target = root_repo / path, tree / path
        files = sorted(source.rglob("*")) if source.is_dir() and not source.is_symlink() else [source]
        for item in files:
            if item.is_dir() and not item.is_symlink():
                continue
            rel = item.relative_to(root_repo).as_posix()
            target_file = tree / rel
            target_file.parent.mkdir(parents=True, exist_ok=True)
            if item.is_symlink():
                target_file.unlink(missing_ok=True)
                target_file.symlink_to(os.readlink(item))
                content = os.readlink(item).encode()
            else:
                content = item.read_bytes()
                target_file.write_bytes(content)
                shutil.copymode(item, target_file)
            copied.append(dict(path=rel, sha256=hashlib.sha256(content).hexdigest()))
    return copied


def preview_copy(root_repo, paths):
    """--dry-run 用：与 copy_dirty 同样的文件枚举规则，只算 path+sha256，不写任何文件。"""
    items = []
    for path in paths:
        source = root_repo / path
        files = sorted(source.rglob("*")) if source.is_dir() and not source.is_symlink() else [source]
        for item in files:
            if item.is_dir() and not item.is_symlink():
                continue
            if not item.exists() and not item.is_symlink():
                continue  # 已删除的 tracked 文件：ff 不涉及工作区内容
            content = os.readlink(item).encode() if item.is_symlink() else item.read_bytes()
            items.append(dict(path=item.relative_to(root_repo).as_posix(), sha256=hashlib.sha256(content).hexdigest()))
    return items


def copied_still_dirty(run, data):
    """集成前校验 copiedPaths：根检出这些文件必须仍是未提交状态且内容与 start --copy 记录一致。
    返回 [路径]（仍脏且 sha 一致，ff 前需要 stash）；用户已提交（不再脏）的路径跳过；sha 变化则拒绝。"""
    repo = run["repo"]
    dirty = dirty_paths(repo) | ignored_paths(repo)
    fresh = []
    for item in run["copiedPaths"]["paths"]:
        path = item["path"]
        if path not in dirty:
            continue  # 用户在任务期间已提交/还原该文件：ff 不会覆盖本地修改，无需 stash
        source = Path(repo) / path
        digest = hashlib.sha256(source.read_bytes()).hexdigest() if source.is_file() else None
        require(digest == item["sha256"],
                "根检出 " + path + " 在 start --copy 之后又被修改（与派工时复制的内容不一致），"
                "请用户确认该文件去留后再重试 finish: " + path)
        fresh.append(path)
    return fresh


def stale_base(run, data):
    """实现 Run 的锚点落后于集成分支（其他任务集成推进）；review/continue/finish 都会被拒，需 rebase。"""
    base = data["repos"][data["tasks"][run["task"]]["repo"]]["integratedHead"]
    return (bool(run["writer"]) and not run.get("reviewOf") and run.get("integrationBase")
            and run["integrationBase"] != base and git(run["repo"], "rev-parse", "HEAD") != run.get("head"))


def root_at_candidate(run):
    """根检出 HEAD 已是候选提交：ff 已完成（通常是 pop 冲突后重试），不再走校验/stash/ff/pop，直接结算。"""
    return git(run["repo"], "rev-parse", "HEAD") == run["head"]


def rebase_run(root, data, args):
    """把任务树重锚到根检出当前 HEAD。覆盖两种锚点过期：用户在外部仓上自行 commit；同仓其他任务
    finish --integrate 推进了集成分支（此时 integratedHead 已同步，只看它会误判「未漂移」，故按任务自己的
    integrationBase 判定）。单阶段、前置严格、冲突即 abort；成功后作废旧回执并强制重新 review。"""
    run = run_by_id(data, args.run)
    task = current_run(data, run)
    require(run["writer"] and not run.get("reviewOf") and run["kind"] != "review", "只能 rebase 实现 Run，评审 Run 不是重锚对象")
    require(not any(item.get("reviewOf") == run["id"] and item["state"] not in CLOSED for item in data["runs"]),
            "先 cancel 活动评审再 rebase")
    require(run["stage"] == "attached" and run["state"] in ("running", "waiting_review", "changes_requested")
            and not run.get("pending"), "Run 当前状态不能 rebase")
    repo = repo_path(root, data, task["repo"])
    record = data["repos"][task["repo"]]
    require(record.get("external"), "rebase 仅用于外部仓")
    # 原执行必须已停（比 cancel 严格：不走两阶段中断）
    card = checked_card(data, run)
    live, session = observe_run(run, card, native.workspaces())
    require(live in STOPPED, "原执行仍在运行，请先 cancel 或等它停止")
    new_head = git(repo, "rev-parse", "HEAD")
    require(git(repo, "branch", "--show-current") == record.get("branch"), "根检出已切分支，rebase 无法确定目标")
    old_anchor, old_base = run["integrationBase"], run["base"]
    require(new_head != old_anchor, "锚点未漂移，无需 rebase")
    git(repo, "merge-base", "--is-ancestor", old_anchor, new_head)  # 集成分支只能前进
    # 快照：abort 后四项全等校验
    tree = Path(run["worktree"])
    before = (git(tree, "rev-parse", "HEAD"), git(tree, "branch", "--show-current"),
              git(tree, "status", "--porcelain", "-uall", raw=True), git(tree, "diff", raw=True))
    gitdir_before = sorted(p.name for p in Path(git(tree, "rev-parse", "--git-dir")).iterdir())
    # 新锚点上不能有 scope 内的脏改动，否则 rebase 完也 ff 不了
    overlap = _hits(dirty_paths(repo) | ignored_paths(repo), run["scope"])
    require(not overlap, "根检出 scope 内有未提交改动，rebase 后仍无法集成，请用户先提交/暂存: " + ", ".join(overlap[:5]))
    try:
        git(tree, "rebase", "--onto", new_head, run["integrationBase"])
    except ValueError:
        # 冲突文件从 git status 的 UU/AA/DU/UD 取（CONFLICT 行在 stdout，native.command 只收 stderr）
        conflict_files = sorted(l[3:] for l in git(tree, "status", "--porcelain", raw=True).splitlines()
                                if l[:2] in ("UU", "AA", "DU", "UD", "AU", "UA", "DD"))
        # 冲突 → abort → 校验回原状 → 报冲突文件；绝不留 in-progress 现场让 check_tree 失明
        try:
            git(tree, "rebase", "--abort")
        except ValueError:
            raise ValueError("rebase 冲突且 abort 失败，请手动: git -C " + str(tree) + " rebase --abort | 冲突: "
                             + ", ".join(conflict_files or ["?"])) from None
        after = (git(tree, "rev-parse", "HEAD"), git(tree, "branch", "--show-current"),
                 git(tree, "status", "--porcelain", "-uall", raw=True), git(tree, "diff", raw=True))
        gitdir_after = sorted(p.name for p in Path(git(tree, "rev-parse", "--git-dir")).iterdir())
        require(after == before and gitdir_after == gitdir_before, "abort 后未回到原状，请人工核对: " + str(tree))
        raise ValueError("rebase 冲突已撤回，任务树原状保留；冲突文件: " + ", ".join(conflict_files[:8])
                         + " — 请 rework 解决后重试") from None
    # 成功：重锚 + 作废旧回执 + 强制重 review。base/integrationBase 是锚点（用户 HEAD），不是任务 HEAD
    new_head_after = git(tree, "rev-parse", "HEAD")
    git(tree, "merge-base", "--is-ancestor", new_head, new_head_after)  # 任务提交必须在新锚点之上
    run.setdefault("rebased", []).append(dict(fromAnchor=old_anchor, toAnchor=new_head,
                                              fromBase=old_base, taskHead=new_head_after, at=current_time()))
    for key in ("receipt", "head", "reopenedAt", "remindedAt", "interruptSent"):
        run.pop(key, None)
    run.update(base=new_head, integrationBase=new_head, stage="attached")
    if run["state"] == "changes_requested":
        # 被退回的候选换基后仍可 rework（rework 门禁要求 parent.head == 当前提交）；无需重 review，返工后照常评审
        run["head"] = new_head_after
    record["integratedHead"] = new_head
    save(root, data)
    return dict(run=run["id"], rebased=True, anchor=new_head, taskHead=new_head_after, requiresReview=True, card=run.get("cardId"))


def check_scope(run, head):
    tree = run["worktree"]
    require(not git(tree, "status", "--porcelain", "-uall"), "执行工作树存在未提交文件")
    if not run["writer"]:
        require(head == run["base"], "只读执行产生了提交")
        return
    paths = git(tree, "diff", "--no-renames", "--name-only", "-z", run["integrationBase"], head).split("\0")
    changed = list(filter(None, paths))
    for path in changed:
        require(any(prefix == "." or path == prefix or path.startswith(prefix + "/") for prefix in run["scope"]),
                "变更范围越界: " + path)
    # 第二道闸：执行者 `git add -f` 可把 ignored 路径带进提交，ff 会静默覆盖根检出同名文件且 git 无法找回。
    # 用根检出的实际 ignored 文件集合比对（任务树里该文件可能不存在，check-ignore 查不出）。
    clash = _hits(ignored_paths(run["repo"]), changed)
    require(not clash, "变更触及根检出被忽略的本地文件，ff 会静默覆盖且无法找回: " + ", ".join(clash[:5]))


def check_team_trees(data, run):
    alias = current_run(data, run)["repo"]
    record = data["repos"][alias]
    allowed = {item["worktree"] for item in data["runs"] if item["repo"] == run["repo"]}
    trees = git(run["repo"], "worktree", "list", "--porcelain").splitlines()
    actual = {line[9:] for line in trees if line.startswith("worktree ")}
    if record.get("external"):
        # 外部仓库里用户自己的 worktree 不归 PMO 管，只审计本项目的任务树目录
        owned = str(Path(data["root"]) / ".worktrees" / alias) + "/"
        actual = {tree for tree in actual if tree.startswith(owned)} | {run["repo"]}
    require(actual <= allowed | {run["repo"]}, "团队出现未登记的工作树")
    for tree in actual - {run["repo"], run["worktree"]}:
        latest = next(item for item in reversed(data["runs"]) if item["worktree"] == tree)
        if latest["state"] in CLOSED and latest.get("head"):
            require(check_tree(latest) == latest["head"] and not git(tree, "status", "--porcelain", "-uall"),
                    "团队执行期间其他已冻结工作树有变化: " + tree)


def worker_message(data, run):
    boundary = ("不得修改、删除、移动、重置或提交本任务允许范围外的本树文件、其他仓库、主检出、Git 元数据、"
                "业务运行态或持久化数据。实测只在本任务工作树或系统临时副本中进行，仅监听 127.0.0.1；"
                "结束后只停止本轮自行启动的进程、浏览器页面并清理自己的临时文件，禁止按端口清场、关闭他人浏览器或触碰主仓状态。"
                "接口/页面验收由本 Run 使用 Alma 原生 browser/iab/preview 或既有工具实测，不得要求 PMO 代跑浏览器或探针。")
    role = "只读核验，不得改文件或提交。" if not run["writer"] else (
        "仅改指定树中的 " + ", ".join(run["scope"]) + "，本地提交到任务分支，禁止推送。")
    if run.get("copiedPaths"):
        role += " 注意：" + COPIED_NOTE + " 路径: " + ", ".join(item["path"] for item in run["copiedPaths"]["paths"]) + "。"
    team = ""
    if run["executor"] == "swarm" and run.get("reworkOf"):
        team = ("你是本次返工的 Swarm 协调者：继续使用原 Swarm（" + (run.get("team", {}).get("id") or "ID 见 PMO 指令") + "），不要新建 Swarm、不要更换成员；"
                "用 alma swarm 点名原成员按退回项修正，收齐各自 @coordinator [done] 后结算，回报同一 Swarm ID。")
    elif run["executor"] == "swarm":
        team = ("你是本次 Swarm 唯一协调者，先读原生 swarm 技能，用 alma swarm 在本树创建这些成员："
                + ",".join(run["members"]) + "。仅首名成员可按本任务的写入许可写入，其余只读。"
                "必须收齐各自 @coordinator [done] 回执并结算；不得提前归档。回报真实 Swarm ID。")
    if run["executor"] == "legion":
        team = ("你是这次只读 Legion 指挥者。先读 legion 技能，只使用本地小队 " + run["squad"] +
                "，成员 " + ",".join(run["members"]) + "。复核本地 Base；只由 legion 派工。"
                "保留人工确认，等待时回报 BLOCKED 和 Operation ID，不代签。收齐成员回执和 debrief 后回报。")
    receipt = ("最终回复第一行严格为 PMO " + run["id"] + " PASS <git rev-parse HEAD 的完整值>，失败把 PASS 换成 FAIL。"
               "不得加标题或标点。第二行起列实际命令、结果、变更范围和缺口。不要写管理索引。")
    if run.get("gate", "git") != "git":
        receipt += (" 另须单独一行以 EVIDENCE: 开头并用 | 分隔：gate=" + run["gate"] +
                    " | result=PASS或FAIL | method=实际工具或命令 | target=http://127.0.0.1:<显式端口>/<路径> | "
                    "checks=实际步骤与结果 | errors=0或具体错误")
    intake = (data["tasks"].get(run["task"]) or {}).get("intake") or {}
    brief = run["brief"] if run.get("reworkOf") or run.get("previous") else intake.get("brief") or run["brief"]
    card = card_body(run["task"], run["title"], brief,
                     intake.get("accept") or extract_acceptance(run["brief"]), run["repo"], run["scope"], run["gate"],
                     [run_line(run)])
    return "\n".join(filter(None, ["硬边界（优先于本卡任务说明）：" + boundary, role, card, team,
        "项目 " + data["name"] + " / " + run["task"] + " / " + run["id"],
        "工作树 " + run["worktree"] + " 分支 " + run["branch"] + " 基线 " + run["base"],
        "只在 127.0.0.1 实测，运行资料放专属临时目录。禁止关其他进程、全局清理、写全局记忆或操作项目卡。",
        receipt ]))


def lease_view(data):
    """dry-run 报告的租约段：只读，不 ensure_writer、不改 controlThread。"""
    holder, mine = _holder(data, datetime.datetime.now(datetime.timezone.utc)), os.environ.get("ALMA_THREAD_ID")
    return dict(free=holder is None, mine=bool(holder) and holder["threadId"] == mine,
                holder=holder["threadId"] if holder else None)


def existing_dry_report(data, run, args):
    """已有同编号任务（Run 已预留/已在跑）时的 start --dry-run：只描述现场，绝不进 launch、不建树。
    幂等语义与真实 start 一致——同参数重试 start 续接的就是这个 Run。"""
    tree, repo = Path(run["worktree"]), Path(run["repo"])
    try:
        tree_state = "exists" if tree.exists() else "absent"
        hits = check_scope_dirty(data, data["tasks"][run["task"]]["repo"], run["scope"], exclude_tree=tree)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        tree_state, hits = "unknown", []
        scope_error = str(error)
    else:
        scope_error = None
    root_hits = next((h for t, h in hits if t is None), [])
    copy = bool((run.get("copiedPaths") or {}).get("paths"))
    return dict(dryRun=True, readOnly=True, action="start", existingRun=run["id"], estimatedRunId=False,
                state=run["state"], stage=run["stage"], kind=run["kind"], title=run["title"],
                cardId=run.get("cardId"), cardMode="reuse", repo=str(repo), worktree=str(tree), treeId=run["treeId"],
                branch=run["branch"], base=run["base"], integrationBase=run["integrationBase"],
                scope=run["scope"], gate=run["gate"], agent=run["agent"], mode=run.get("mode"),
                executor=run.get("executor"), members=run.get("members") or [], squad=run.get("squad"),
                treeState=tree_state, worktreeWouldBeCreated=run["stage"] == "reserved" and tree_state == "absent",
                scopeCheck=dict(ok=not root_hits, rootHits=root_hits, siblingHits=[(t, h) for t, h in hits if t is not None],
                                copy=copy, suggestCopy=False, blocked=False, error=scope_error),
                workspace=dict(workspaceId=run.get("workspaceId"), folder=run.get("workspaceFolder"),
                               wouldCreate=False),
                target=dict(run.get("target") or {}),
                copyPreview=preview_copy(repo, root_hits) if (copy and root_hits) else [],
                paneId=run.get("paneId"), lease=lease_view(data),
                nextStep=("重试同一条 start 命令续接（幂等，不建第二张卡）" if run["stage"] != "attached"
                          else "Run 已派工在跑，用 status --run " + run["id"] + " 跟进，不要重复 start"))


def reserve(root, data, args, info):
    """start/continue/review/rework 的预留。start --dry-run 时跑完全部只读前置后返回 (dry-run 报告, "dry")，
    不写索引、不建树、不建卡、不取租约、不调 alma 写接口。"""
    parent = run_by_id(data, args.run) if args.action != "start" else None
    dry = bool(getattr(args, "dry_run", False)) and not parent
    intake = None  # 仅首次派工分支会赋值；parent 路径（review/continue/rework）必须保持 None
    if parent:
        require(not parent.get("reviewOf"), "请使用实现或测试 Run ID")
        require(not getattr(args, "copy", False), "--copy 仅首次派工可用，continue/rework/review 不接受")
        child = unique([item for item in data["runs"] if item.get("previous") == args.run
                        and item["action"] == args.action and item["state"] not in CLOSED], args.run)
        if child:
            require(child["brief"] == args.brief and child["agent"] == (args.agent or parent["agent"]),
                    "同轮请求内容冲突")
            return child, False
        task = current_run(data, parent)
        name = parent["task"]
        key = task["repo"]
        kind = "review" if args.action == "review" else ("fix" if args.action == "rework" else parent["kind"])
        agent = args.agent or parent["agent"]
        schedule, executor, squad, members = "single", "direct", None, []
        scope = parent["scope"] if kind != "review" else []
        gate = parent["gate"]
        if args.action == "rework" and parent["executor"] == "swarm":
            schedule, executor, squad, members = "single", parent["executor"], parent.get("squad"), list(parent["members"])
        elif kind != "review" and parent["executor"] != "direct":
            raise ValueError("团队任务请先由原团队完成；禁止自动转为直接派工")
    else:
        key, name = valid_key(args.repo), valid_key(args.task)
        valid_title(args.title)
        require(key in data["repos"] and re.fullmatch(r"[\w-]+\.[\w-]+", name), "请用登记的仓库及 功能.任务 编号")
        kind, agent = args.kind, args.agent or "pi"
        task = data["tasks"].get(name)
        intake = task if task and task.get("first") is None else None
        schedule, executor, squad = args.mode, args.executor, args.squad
        members = [valid_key(member.strip()) for member in args.members.split(",")] if args.members else []
        if executor == "direct":
            require(not members and not squad, "直接执行不能绑定团队")
        else:
            require(len(members) >= 2 and len(set(members)) == len(members) and "coordinator" not in members,
                    "团队需要 --members 指定至少两个不同成员")
            require((executor == "legion") == bool(squad), "仅 Legion 需要 --squad")
        scope = args.scope or []
        require(all(prefix and not Path(prefix).is_absolute() and ".." not in Path(prefix).parts
                    and str(Path(prefix)) == prefix for prefix in scope), "--scope 需要仓库相对文件名或目录")
        require(kind == "test" or scope, "写入任务必须给出 --scope 文件或目录，可重复")
        gate = args.gate or ({"api":"http", "web":"browser"}.get(key, "git") if kind == "implement" else "git")
        if intake:
            require(task["repo"] == key and task["title"] == args.title.strip(), "已有同编号 intake 任务，--repo/--title 须与建卡时一致")
        elif task:
            original = run_by_id(data, task["first"])
            require(task["repo"] == key and task["title"] == args.title and original["brief"] == args.brief and
                    (kind, agent, schedule, executor, squad, members, scope, gate) ==
                    tuple(original[field] for field in ("kind","agent","mode","executor","squad","members","scope","gate")),
                    "已有同编号任务且请求冲突，请先查看 status")
            current = run_by_id(data, task["current"])
            if dry:  # 已有 Run（含 stage=reserved 被守卫拦下的）时 dry-run 只读描述现场，绝不能落到 launch 建树
                return existing_dry_report(data, current, args), "dry"
            return current, False
    require(args.brief.strip(), "任务说明不可为空")
    require(executor != "legion" or kind == "test", "Legion 暂只允许本机只读任务，产品写入请用 direct 或 Swarm")
    if squad:
        require(not native.local_squad(data, squad, members).get("activeOp"), "小队已有活动 Operation，禁止重派")
    verify_roots(data)
    repo = repo_path(root, data, key)
    sibling_hits = []
    copy = bool(getattr(args, "copy", False)) and not parent
    if not parent:
        # 只在首次派工时查；continue/rework/review 不查（它们不碰根检出，留给 finish --integrate 重查）
        # 根检出命中 → 拒绝；其他同 common-dir 树命中 → 不拒但写进 run，status 时作为 errors 提示
        hits = check_scope_dirty(data, key, scope)
        root_hits = next((h for t, h in hits if t is None), [])
        sibling_hits = [(t, h) for t, h in hits if t is not None]
        if not dry and not (copy and root_hits):  # --copy 且重叠 → 降级放行，树建好后按根检出工作区当前内容复制
            require(not root_hits, "--scope 与根检出未提交改动重叠，请缩小范围或先提交/暂存"
                    "（如需 PMO 接手未提交改动，请先 commit 后用 rebase 重锚）: " + ", ".join(root_hits[:5]))
    base = git(repo, "rev-parse", "HEAD")
    integration_base = base
    ident = "R%04d" % (len(data["runs"]) + 1)
    reuse = False
    if parent:
        require(parent["state"] in ("running", "changes_requested", "failed", "cancelled", "blocked") and
                not parent.get("pending"), "当前状态不能发起下一轮")
        integration_base = parent["integrationBase"]
        require(base == integration_base, "集成分支已推进（候选基于旧锚点 " + integration_base[:9] + "，集成分支现为 "
                + base[:9] + "），请先 rebase --run " + parent["id"] + " 重锚后重新 review，不能复用旧基线")
        base = check_tree(parent)
        check_scope(parent, base)
        if args.action == "review":
            require(parent["kind"] != "fix" or base != parent["base"], "返工必须有新提交")
            require(parent["writer"] and parent["state"] == "running" and base != integration_base,
                    "需要已提交的开发候选且不能重复评审")
            freeze(data, parent, base, "PASS", args.team)
        else:
            require(not any(item.get("reviewOf") == parent["id"] and item["state"] not in CLOSED
                            for item in data["runs"]), "仍有活动评审")
            if args.action == "rework":
                if parent["state"] == "blocked":
                    require((args.resolution or "").strip(), "连续三次退回，需要 --resolution 写明新的解决方案")
                    parent["resolution"] = args.resolution.strip()
                    task["failures"] = 0
                require(parent["state"] in ("changes_requested", "blocked") and parent["head"] == base,
                        "仅可从已退回的冻结候选返工")
            else:
                require(parent["state"] in ("running", "cancelled", "failed"), "请先处理评审或阻塞")
                if parent["state"] == "running":
                    freeze(data, parent, base, None, args.team)
            prior_card = checked_card(data, parent)
            live, session = observe_run(parent, prior_card, native.workspaces())
            reuse = (live in ("idle", "sleeping", "done") and not parent.get("boundBy") and parent["agent"] == agent and
                     parent["executor"] in ("direct", "swarm") and parent["state"] not in CLOSED and
                     session.get("agentSessionId") and session["agentSessionId"] == parent["session"]["agentSessionId"])
            require(executor != "swarm" or reuse, "Swarm 返工必须复用原协调者会话")
            require(reuse or live in STOPPED or parent["state"] in CLOSED, "原执行状态不明，禁止重派")
            if not reuse:
                require(live in ("archived", "shell_only", "missing") and prior_card["column"] == "review",
                        "需先确认原执行停止且主卡可复用")
    tree_id = parent["treeId"] if reuse else ident
    tree = root / ".worktrees" / key / tree_id
    branch = parent["branch"] if reuse else "task/" + name + "/" + ident
    require(tree.resolve() == tree and (reuse or dry or not tree.exists()), "工作树路径被占用或为链接")
    feature = name.split(".")[0]
    if not parent:
        if intake:
            require(task["cardId"] and any(card["id"] == task["cardId"] for card in info["cards"]),
                    "intake 登记的主卡已不在看板，请先对账")
        else:
            require(not any(card["title"].startswith("[" + name + "]") for card in info["cards"]), "已有主卡")
        task = intake or dict(feature=feature, title=args.title, repo=key, first=ident, cardId=None, failures=0)
    workspace = prepare_workspace(root, data, key, agent, dry=dry)
    title = "[" + name + "] " + task["title"]
    if kind == "review":
        title = "[" + name + "][review " + ident + "] " + task["title"]
    if dry:
        # 只读预览：在全部只读前置（intake 一致性、scope 格式与脏路径、兄弟树、主卡冲突、workspace）之后返回，
        # 不写索引、不建树、不建卡、不取租约、不调 alma 写接口
        return dict(dryRun=True, readOnly=True, action="start", task=name, kind=kind, title=title, repo=str(repo),
                    cardMode="reuse" if intake else "create", cardId=task.get("cardId") if intake else None,
                    cardTitle=title if intake else None,
                    runId=ident, estimatedRunId=True, worktree=str(tree), treeId=tree_id, branch=branch,
                    base=base, integrationBase=integration_base,
                    scopeCheck=dict(ok=not root_hits, rootHits=root_hits, siblingHits=sibling_hits, copy=copy,
                                    suggestCopy=bool(root_hits) and not copy,
                                    blocked=bool(root_hits) and not copy),
                    workspace=dict(workspaceId=workspace, folder=str(repo), wouldCreate=workspace is None),
                    target=dict(workspaceId=workspace, workspaceFolder=str(repo), cwd=str(tree)),
                    gate=gate, agent=agent, mode=schedule, executor=executor, members=members, squad=squad,
                    copyPreview=preview_copy(repo, root_hits) if (copy and root_hits) else [],
                    lease=lease_view(data)), "dry"
    run = dict(id=ident, task=name, title=title, action=args.action, brief=args.brief, kind=kind,
               agent=agent, state="reserved", stage="reserved", mode=schedule, executor=executor,
               members=members, squad=squad, scope=scope, gate=gate, writer=kind not in ("test", "review"),
               workspaceId=workspace, workspaceFolder=str(repo), repo=str(repo), treeId=tree_id,
               worktree=str(tree), branch=branch, base=base, integrationBase=integration_base,
               groupName=data["name"] + " · " + feature, threadId=os.environ["ALMA_THREAD_ID"],
               started=current_time(), target=dict(workspaceId=workspace, workspaceFolder=str(repo), cwd=str(tree)),
               executionContext=dict(kind="alma-thread", threadId=os.environ["ALMA_THREAD_ID"], workspaceId=workspace))
    if sibling_hits:
        run["siblingDirty"] = sibling_hits
    if copy and root_hits:
        run["copiedPaths"] = dict(source="root-workspace", copiedAt=current_time(),
                                  paths=[p for p in root_hits])
        run["brief"] = args.brief + "\n\n" + COPIED_NOTE + " 路径: " + ", ".join(root_hits)
    if parent:
        run["previous"] = parent["id"]
        if kind == "review":
            run["reviewOf"] = parent["id"]
            parent.update(state="waiting_review", reviewId=ident)
        else:
            run["cardId"] = parent["cardId"]
            if reuse:
                run.update(paneId=parent["paneId"], session=parent["session"].copy())
            if args.action == "rework":
                run["reworkOf"] = parent["id"]
                if executor == "swarm" and parent.get("team"):
                    run["team"] = dict(parent["team"])
            else:
                run["replacesRunId"] = parent["id"]
            if parent["state"] not in CLOSED:
                parent.update(state="superseded", supersededBy=ident, finished=current_time())
    if intake:
        run["cardId"] = task["cardId"]
        run["intakeCard"] = True
        task["intake"].update(dispatchBrief=args.brief, dispatchedAt=current_time())
    if kind != "review":
        task["current"] = ident
        task["first"] = task["first"] or ident
    data["tasks"][name] = task
    data["runs"].append(run)
    save(root, data)
    return run, True


# 经验匹配：herdr 守卫拦截 worktree add 的典型报错词。范围偏宽——含这些词的普通 git 错误也可能被包装成守卫说明
# （原文完整保留在说明里，仍可按 git 错误处理）；漏判时守卫报错按原样透传。
GUARD_HINT = re.compile(r"herdr|guard|protected|refus", re.I)


def guard_message(run, detail):
    return ("这是 herdr 对 worktree 的守卫拦截，不是 git 错误：git worktree add 被 herdr 拒绝（" + detail[:300] + "）。"
            "Run " + run["id"] + " 保留在 stage=reserved（已预留、未建树、未派工），不会重复建树。解除方法三选一："
            "1) 在 herdr 中为该 workspace（" + str(run["workspaceId"]) + "）允许 worktree add，然后重试同一条 start 命令续接；"
            "2) 在允许的终端手工建好任务树（git -C " + run["repo"] + " worktree add -b " + run["branch"] + " "
            + run["worktree"] + " " + run["base"] + "），重试同一 start 命令会直接复用该树；"
            "3) 已在该任务树上运行 chat 时用 bind --task " + run["task"] + " --pane <pane> --worktree " + run["worktree"]
            + " 登记接管。不要绕过守卫直接在根检出操作。")


def add_task_worktree(run):
    """git worktree add；herdr 守卫类报错转成带固定路径说明的错误，其他 git 错误原样透传。"""
    try:
        git(run["repo"], "worktree", "add", "-b", run["branch"], str(run["worktree"]), run["base"])
    except ValueError as error:
        if GUARD_HINT.search(str(error)):
            raise ValueError(guard_message(run, str(error))) from None
        raise


def launch(root, data, run):
    tree = Path(run["worktree"])
    if run["stage"] == "reserved":
        if not tree.exists():
            add_task_worktree(run)
        require(check_tree(run) == run["base"], "工作树在派工前漂移")
        if run.get("copiedPaths"):
            # 树已建在 base 上，现在把根检出未提交内容盖上去；执行者在此基础上继续改并提交（提交后 check_scope 自然放行）
            run["copiedPaths"]["paths"] = copy_dirty(Path(run["repo"]), tree, run["copiedPaths"]["paths"])
            run["copiedPaths"]["rootHead"] = run["base"]
        else:
            check_scope(run, run["base"])  # 带复制内容的树本就不干净，跳过；执行者提交后由 check_scope 把关
        run["stage"] = "tree_ready"
        save(root, data)
    if not run.get("cardId"):
        if run["stage"] == "tree_ready":
            run["stage"] = "adding_card"
            save(root, data)
            alma("board", "add", data["boardId"], run["title"], "--body", worker_message(data, run),
                 "--workspace", run["workspaceId"], "--cwd", run["worktree"], "--agent", run["agent"])
        card = unique([item for item in board(data)["cards"] if item["title"] == run["title"]], run["task"])
        require(card and not card.get("chat") and card["column"] == "todo" and
                card["cwd"] == run["worktree"] and card["workspace"] == run["workspaceId"],
                "建卡请求未确认，保留预留记录，不重复创建")
        run["cardId"] = card["id"]
        if not run.get("reviewOf"):
            data["tasks"][run["task"]]["cardId"] = card["id"]
        run["stage"] = "bound"
        save(root, data)
    card_id = run["cardId"]
    if run["stage"] in ("bound", "tree_ready"):
        if run["stage"] == "tree_ready" and not run.get("paneId"):
            body = dispatch_body(data, run) if run.get("intakeCard") else worker_message(data, run)
            alma("board", "edit", card_id, "--cwd", str(tree), "--workspace", run["workspaceId"],
                 "--body", body, "--agent", run["agent"])
        card = checked_card(data, run)
        require(card["column"] in ("todo", "review"), "主卡不允许派工")
        if not run.get("paneId"):
            # 新会话启动点：正式 Run / 可控 Swarm 的成员都在该 worktree 的 cwd 启动 Codex，
            # 启动前先完成受管 worktree 的目录信任前置，失败则停在未派工状态可重试同一 start。
            ensure_codex_trust(tree, run["repo"], root, run["agent"], "派工启动 " + run["id"])
        run.update(state="starting", stage="dispatching", historyCursor=len(card.get("history", [])))
        save(root, data)
        if run.get("paneId"):
            require(card.get("chat", {}).get("paneId") == run["paneId"], "续卡会话变化")
            alma("board", "send", card_id, worker_message(data, run))
        else:
            alma("board", "run", card_id)
    card = checked_card(data, run)
    require(card.get("chat") and len(card.get("history", [])) > run["historyCursor"] and
            card["column"] in ("doing", "review"), "派工回执未确认，禁止重复启动")
    pane = card["chat"]["paneId"]
    require(run.get("paneId") in (None, pane), "原会话未续接")
    if run.get("reviewOf"):
        require(pane != run_by_id(data, run["reviewOf"])["paneId"], "评审不能使用开发 Pane")
    run["paneId"] = pane
    run["executionContext"]["paneId"] = pane
    save(root, data)
    for attempt in range(8):
        try:
            live, session = observe_run(run, card, native.workspaces())
            require(live not in ("missing", "offline", "shell_only"), "等待 Agent 启动")
            if session.get("agentSessionId") or attempt == 7:
                break
        except ValueError:
            if attempt == 7:
                raise
        time.sleep(1)
    run.update(state="running", stage="attached", session=session)
    save(root, data)
    record_run(data, run)
    alma("herdr", "group", "set", run["groupName"], "--pane", pane)
    return dict(run=run, live=live)


def observe_run(run, card, spaces):
    """native.observe 的入口包装：start 来的 Run 直接委托；bind 来的 Run 卡上没有原生 chat 关联
    （Alma 没有 attach 已运行 pane 的接口），改为按 pane 直接读 herdr，并核对 cwd/agent/Session 未切换。"""
    if card.get("chat") or not run.get("boundBy"):
        return native.observe(run, card, spaces)
    pane = run["paneId"]
    session = run["session"]
    found = native.chat_for(spaces, pane)
    require(found, "绑定的会话已不在 Herdr: " + pane)
    space, chat = found
    require(space["workspace_id"] == run["workspaceId"] and chat.get("agent") == run["agent"],
            "绑定会话所在工作区或 Agent 已变化")
    folder = Path(run["worktree"])
    cwd = Path(chat.get("cwd") or "").expanduser().resolve()
    require((folder == cwd or folder in cwd.parents) and
            Path(git(cwd, "rev-parse", "--show-toplevel")).resolve() == folder, "Pane 实际 Git 目录不符")
    session = dict(session, tabId=chat.get("tab_id") or session.get("tabId"), cwd=str(cwd))
    require(session["tabId"], "实际 Tab 丢失")
    turns = native.get("herdr/chat/turns?pane=" + urllib.parse.quote(pane, safe=":"))
    live_id = turns.get("session_id")
    require(not live_id or not session.get("agentSessionId") or live_id == session["agentSessionId"], "Herdr Session 身份冲突")
    if live_id:
        session["agentSessionId"] = live_id
    return chat["status"], session


def bind_run(root, data, args, info):
    """把已在运行的 herdr chat 登记为任务的实现 Run（intake 卡或尚无 Run 的主卡）。
    绝不重发任务、不新建 worktree、不调 board run：只登记 Run 并把卡的 cwd/workspace/agent 对齐到该 chat。"""
    name = valid_key(args.task)
    require(re.fullmatch(r"[\w-]+\.[\w-]+", name), "任务编号须为 功能.任务 形式，如 F001.T01")
    task = data["tasks"].get(name)
    require(task, "任务未登记：先用 card（已有卡用 card --card <卡ID>）登记该卡，再 bind")
    key = task["repo"]
    repo = repo_path(root, data, key)
    record = data["repos"][key]
    card = next((item for item in info["cards"] if item["id"] == task["cardId"]), None)
    require(card, "任务主卡已不在看板，请先对账")
    require(card["column"] in ("todo", "doing", "review"), "主卡已结算，不能 bind")
    active = [item for item in data["runs"] if item["state"] not in CLOSED]
    held = [item["id"] for item in active if item.get("cardId") == card["id"] or item["task"] == name]
    require(not held, "该卡已有活动 Run（" + ", ".join(held) + "），不能 bind；续接请 sync/status")
    pane = args.pane
    require(re.fullmatch(r"hc:[A-Za-z0-9_-]+", pane or ""), "--pane 须为 herdr pane id，如 hc:t123")
    busy = [item["id"] for item in active if item.get("paneId") == pane]
    others = [item["id"] for item in info["cards"] if item["id"] != card["id"]
              and (item.get("chat") or {}).get("paneId") == pane]
    require(not busy and not others, "该 pane 已被占用（Run %s；卡 %s），不能 bind" % (
        ", ".join(busy) or "-", ", ".join(others) or "-"))
    require(not (card.get("chat") or {}).get("paneId") or card["chat"]["paneId"] == pane,
            "主卡已关联其他会话 " + str((card.get("chat") or {}).get("paneId")) + "，不能 bind 到 " + pane)
    ident = args.run_id or "R%04d" % (len(data["runs"]) + 1)
    require(re.fullmatch(r"R\d{4}", ident), "--run-id 须形如 R0007")
    require(not any(item["id"] == ident for item in data["runs"]), "Run ID 已存在: " + ident)
    spaces = native.workspaces()
    found = native.chat_for(spaces, pane)
    require(found, "pane 不是 Herdr 中的 agent chat: " + pane)
    space, chat = found
    require(chat.get("agent") and chat.get("tab_id"), "该 pane 没有 Coding Agent 会话")
    require(record.get("workspaceId") == space["workspace_id"], "该 chat 所在 Workspace 不是本仓库登记的 Workspace")
    cwd = Path(chat.get("cwd") or "").expanduser().resolve()
    tree = Path(git(cwd, "rev-parse", "--show-toplevel")).resolve()
    owned = root / ".worktrees" / key
    require(tree != owned and tree.is_relative_to(owned) and tree.resolve() == tree,
            "该 chat 的工作目录不在本项目任务树目录内（须在 " + str(owned) + "/<树> 下）: " + str(cwd))
    tree_id = tree.relative_to(owned).as_posix()
    require(valid_key(tree_id) == tree_id, "任务树目录名无效: " + tree_id)
    if args.worktree:
        require(Path(args.worktree).expanduser().resolve() == tree, "--worktree 与该 chat 的实际 Git 根不一致: " + str(tree))
    branch = git(tree, "branch", "--show-current")
    require(branch, "任务树处于 detached HEAD，请在该 chat 内先检出分支")
    head = git(tree, "rev-parse", "HEAD")
    try:
        base = git(tree, "merge-base", head, record["integratedHead"])
    except ValueError:
        base = head  # 无共同祖先（候选尚未基于集成分支）时直接取 HEAD
    session = dict(machine="local", workspaceId=space["workspace_id"], tabId=chat["tab_id"], paneId=pane,
                   agent=chat["agent"], cwd=str(cwd))
    turns = native.get("herdr/chat/turns?pane=" + urllib.parse.quote(pane, safe=":"))
    if turns.get("session_id"):
        session["agentSessionId"] = turns["session_id"]
    intake = task.get("intake") or {}
    scope = args.scope or list(intake.get("scope") or [])
    require(all(prefix and not Path(prefix).is_absolute() and ".." not in Path(prefix).parts
                and str(Path(prefix)) == prefix for prefix in scope), "--scope 需要仓库相对文件名或目录")
    run = dict(id=ident, task=name, title="[" + name + "] " + task["title"], action="bind",
               brief=intake.get("dispatchBrief") or intake.get("brief") or "", kind="implement",
               agent=chat["agent"], state="running", stage="attached", mode=intake.get("mode") or "single",
               executor="direct", members=[], squad=None, scope=scope, gate=intake.get("gate") or "git", writer=True,
               workspaceId=space["workspace_id"], workspaceFolder=str(repo), repo=str(repo), treeId=tree_id,
               worktree=str(tree), branch=branch, base=base, integrationBase=base, groupName=data["name"] + " · " + name.split(".")[0],
               threadId=os.environ["ALMA_THREAD_ID"], started=current_time(), historyCursor=0,
               target=dict(workspaceId=space["workspace_id"], workspaceFolder=str(repo), cwd=str(tree)),
               executionContext=dict(kind="alma-thread", threadId=os.environ["ALMA_THREAD_ID"],
                                     workspaceId=space["workspace_id"], paneId=pane),
               paneId=pane, session=session, cardId=card["id"], intakeCard=bool(task.get("intake")), boundBy="bind")
    data["runs"].append(run)
    task["first"] = task.get("first") or ident
    task["current"] = ident
    save(root, data)
    alma("board", "edit", card["id"], "--cwd", str(tree), "--workspace", run["workspaceId"], "--agent", run["agent"],
         "--body", append_run(card.get("body") or "", run))
    fresh = get_card(card["id"])
    require(fresh["cwd"] == str(tree) and fresh["workspace"] == run["workspaceId"] and
            (fresh.get("chat") or {}).get("paneId", pane) == pane, "卡片对齐未确认，请先对账看板（Run 已登记，勿重复 bind）")
    return dict(run=ident, task=name, card=card["id"], pane=pane, worktree=str(tree), branch=branch, head=head,
                base=base, agent=chat["agent"], boundBy="bind", resent=False, column=fresh["column"])


def freeze(data, run, head, verdict, team_id):
    require(run["stage"] == "attached" and check_tree(run) == head, "提交不匹配或任务未启动")
    check_scope(run, head)
    verify_roots(data)
    card = checked_card(data, run)
    spaces = native.workspaces()
    live, session = observe_run(run, card, spaces)
    proof = native.receipt(run, card, live, session, head)
    require(not verdict or proof["verdict"] == verdict, "实际回执结论不符: " + proof["verdict"])
    if verdict == "PASS" and run.get("gate", "git") != "git":
        require(not proof.get("gateError"), "验收证据不合规: " + str(proof.get("gateError")))
    if run.get("reviewOf"):
        parent = run_by_id(data, run["reviewOf"])
        require(parent["state"] == "waiting_review" and parent["reviewId"] == run["id"] and
                run["repo"] == parent["repo"] and run["base"] == parent["head"] and
                parent["worktree"] != run["worktree"] and parent["paneId"] != run["paneId"] and
                parent["session"]["agentSessionId"] != session["agentSessionId"], "独立评审身份或候选不匹配")
    if run.get("receipt"):
        require(run["receipt"]["digest"] == proof["digest"] and run["head"] == head,
                "冻结提交或回执已变更，不能复用原评审")
    team = native.team_report(data, run, team_id, spaces, closing=True)
    if team:
        check_team_trees(data, run)
        run["team"] = team
    run.update(session=session, head=head, receipt=proof)


def integrate_copied(root, data, run, paths):
    """copiedPaths 内根检出仍脏的文件挡住 ff：只 stash 这些路径（git stash push --all -- <paths>，含
    untracked/ignored），ff 后 pop。pop 冲突不猜：保留 stash 并报错指引；此时 ff 已是事实，先把 integratedHead
    推进并落盘（否则 verify_roots 会把重试 finish 拒在门外），用户处理完 stash 后重试 finish 完成结算。"""
    repo = run["repo"]
    try:
        git(repo, "stash", "push", "--all", "-m", "pmo-copied " + run["id"], "--", *paths)
    except ValueError as exc:
        raise ValueError("copiedPaths 暂存失败，未做快进，pending 已撤回: " + str(exc)[:200]) from None
    try:
        git(repo, "merge", "--ff-only", run["head"])
    except ValueError as exc:
        try:
            git(repo, "stash", "pop")
        except ValueError:
            run["stashKept"] = dict(ref="stash@{0}", paths=paths, head=None)
            save(root, data)
            raise ValueError("快进被拒且 copiedPaths 暂存恢复失败：stash 保留为 stash@{0}，请用户核对后 "
                             "git stash show -p stash@{0} && git stash pop；pending 已撤回: " + str(exc)[:200]) from None
        raise ValueError("快进被拒（分叉），已恢复暂存的 copiedPaths，pending 已撤回: " + str(exc)[:200]) from None
    try:
        git(repo, "stash", "pop")
    except ValueError:
        run["stashKept"] = dict(ref="stash@{0}", paths=paths, head=run["head"])
        data["repos"][data["tasks"][run["task"]]["repo"]]["integratedHead"] = run["head"]
        run["integrated"] = True
        save(root, data)
        raise ValueError("copiedPaths 暂存恢复冲突：根检出用户未提交改动与任务提交改了同一处，stash 已保留为 stash@{0}（"
                         + ", ".join(paths[:5]) + "），未自动处理。请用户在根检出先 git stash show -p stash@{0} 核对："
                         "接受任务版本则 git reset -q -- <冲突文件> && git checkout -- <冲突文件> && git stash drop；"
                         "要保留自己的改动则手工合并后 git stash drop。本 Run 已快进到 " +
                         run["head"][:9] + "，处理后重试 finish 完成结算") from None


def settle(root, data, run):
    pending = run["pending"]
    outcome = pending["outcome"]
    task = current_run(data, run)
    if pending["integrate"]:
        repo = run["repo"]
        require(check_tree(run) == run["head"], "冻结版本已变")
        check_scope(run, run["head"])
        verify_roots(data, run)
        require(git(repo, "rev-parse", "HEAD") in (run["integrationBase"], run["head"]), "集成基线已经变化，需重验"
                "（其他任务已集成推进集成分支，ff-only 拒绝）")
        if not root_at_candidate(run):
            stash_paths = copied_still_dirty(run, data) if run.get("copiedPaths") else []
            if not stash_paths:
                try:
                    git(repo, "merge", "--ff-only", run["head"])
                except ValueError as exc:
                    raise ValueError("快进被拒（根检出有 scope 内未提交改动或分叉），pending 已撤回，"
                                     "可 cancel 或请用户提交后重试 finish: " + str(exc)[:200]) from None
            else:
                integrate_copied(root, data, run, stash_paths)
        require(git(repo, "rev-parse", "HEAD") == run["head"], "快进结果与冻结提交不同")
        data["repos"][task["repo"]]["integratedHead"] = run["head"]
        run["integrated"] = True
        save(root, data)
    if run.get("cardId"):
        card = checked_card(data, run)
        note = "[PMO " + run["id"] + " " + outcome + "] " + run.get("head", "") + "\n" + pending["note"]
        if note not in card["body"]:
            alma("board", "edit", run["cardId"], "--body", card["body"] + "\n\n" + note)
        if card["column"] != "done":
            alma("board", "move", run["cardId"], "done")
        card = checked_card(data, run)
        require(card["column"] == "done" and note in card["body"], "尚未确认原生卡片结算")
    run.update(state=outcome, evidence=pending["note"], finished=current_time())
    del run["pending"]
    if run.get("reviewOf"):
        parent = run_by_id(data, run["reviewOf"])
        if outcome == "rejected":
            task["failures"] += 1
            parent["state"] = "blocked" if task["failures"] >= 3 else "changes_requested"
            parent["feedback"] = run["evidence"]
        elif outcome != "accepted":
            parent.update(state="running", reviewId=None)
    save(root, data)
    return {outcome: run["id"], "card":run.get("cardId"), "head":run.get("head"), "task":run["task"]}


def cancel_ready(root, data, run):
    if not run.get("cardId"):
        require(run["stage"] in ("reserved", "tree_ready"), "卡片创建尚未确认，请先对账")
        return True
    card = checked_card(data, run)
    if not card.get("chat") and not run.get("boundBy"):
        return card["column"] == "todo" and run["stage"] == "bound"
    spaces = native.workspaces()
    live, session = observe_run(run, card, spaces)
    if run["executor"] != "direct":
        team = native.team_report(data, run, None, spaces)
        if run["executor"] == "legion" and team["state"] not in ("won", "lost", "ended"):
            return False
        if run["executor"] == "swarm" and not team["done"]:
            return False
        for member in team["members"].values():
            located = native.chat_for(spaces, member.get("pane"))
            if located and located[1].get("status") not in STOPPED:
                return False
    if live == "working" and not run.get("interruptSent"):
        require(session.get("agentSessionId") and session["agentSessionId"] == run["session"].get("agentSessionId")
                and session["agent"] in ("pi", "codex"), "无法安全停止，保留原执行")
        run["interruptSent"] = current_time()
        save(root, data)
        alma("herdr", "keys", "--pane", run["paneId"], "escape")
        return False
    return ((live in STOPPED and card["column"] != "doing") or
            (live == "missing" and card["chat"].get("status") == "gone" and card["column"] == "review"))


def close_run(root, data, args):
    run = run_by_id(data, args.run)
    outcome = {"finish":"accepted", "reject":"rejected", "cancel":"cancelled"}[args.action]
    note = args.reason if args.action == "cancel" else args.evidence
    require(note.strip(), "必须给出具体结论或取消原因")
    head = getattr(args, "head", None)
    integrate = getattr(args, "integrate", False)
    if run["state"] in CLOSED:
        require(run["state"] == outcome and (not head or run.get("head") == head) and
                run.get("evidence") == note.strip() and bool(run.get("integrated")) == integrate, "与已结算结果冲突")
        return {outcome: run["id"], "existing":True, "card":run.get("cardId")}
    current_run(data, run)
    pending = dict(outcome=outcome, note=note.strip(), integrate=integrate)
    if run.get("pending"):
        require(run["pending"] == pending and (not head or run.get("head") == head), "与未结算操作冲突")
        return settle(root, data, run)
    if args.action == "cancel":
        require(not any(item.get("reviewOf") == run["id"] and item["state"] not in CLOSED for item in data["runs"]),
                "先取消活动评审")
        if args.team:
            run["team"] = native.team_report(data, run, args.team, native.workspaces())
        run.update(state="cancel_pending", cancelReason=note.strip())
        save(root, data)
        if not cancel_ready(root, data, run):
            return {"cancelPending": run["id"], "reason":"执行者或团队未确认停止，保留写入权，稍后重试 cancel"}
    else:
        require(run["state"] in ("running", "waiting_review"), "当前执行不可结算")
        require(args.action != "reject" or run.get("reviewOf"), "reject 仅用于关联评审")
        require(not integrate or run["writer"], "只读任务不能集成")
        if args.action == "reject":
            freeze(data, run, head, None, args.team)
            if run["receipt"]["verdict"] != "FAIL":
                require(run.get("gate", "git") != "git" and run["receipt"].get("gateError"),
                        "实际回执结论不符: " + run["receipt"]["verdict"] +
                        "；仅真实 FAIL 或证据契约不合规的 PASS 可 reject")
                run["rejectBasis"] = "invalid-evidence"
        else:
            freeze(data, run, head, "PASS", args.team)
        if run["writer"]:
            require(run.get("reviewId"), "必须先 review 并通过独立评审")
            review = run_by_id(data, run["reviewId"])
            require(review["state"] == "accepted" and review.get("reviewOf") == run["id"] and
                    review["head"] == head and review["base"] == head and review["receipt"]["verdict"] == "PASS"
                    and review["receipt"]["agentSessionId"] != run["receipt"]["agentSessionId"], "缺少本轮独立评审")
            require(checked_card(data, review)["column"] == "done", "评审卡未结算")
            require(head != run["integrationBase"] and (run["kind"] != "fix" or head != run["base"]), "缺本轮实现提交")
            if run.get("gate", "git") != "git":
                require(not review["receipt"].get("gateError"),
                        "独立评审证据契约不合规: " + str(review["receipt"].get("gateError")))
            if not integrate:
                anchor = data["repos"][data["tasks"][run["task"]]["repo"]]["integratedHead"]
                try:
                    git(run["repo"], "merge-base", "--is-ancestor", anchor, head)
                except (ValueError, subprocess.SubprocessError):
                    raise ValueError("候选 " + head[:9] + " 基于旧锚点 " + run["integrationBase"][:9] +
                                     "，集成分支已推进到 " + anchor[:9] + "，不能证明可快进；请 rebase --run " + run["id"] +
                                     " 重锚后重新 review") from None
            else:
                # ff 前最后一道：reserve 到 finish 可能隔数小时，用户可能新增了 scope 内的改动
                if root_at_candidate(run):
                    # ff 已完成（pop 冲突后重试）：根检出的 UU/脏文件是用户待处理的现场，不再是 ff 阻塞项；
                    # 跳过 scope 脏检查与 copiedPaths sha 校验，settle 直接结算
                    pass
                else:
                    hits = check_scope_dirty(data, data["tasks"][run["task"]]["repo"], run["scope"])
                    copied = set(copied_still_dirty(run, data)) if run.get("copiedPaths") else set()
                    root_hits = [p for p in next((h for t, h in hits if t is None), []) if p not in copied]
                    require(not root_hits, "快进前发现根检出 scope 内有未提交改动，请用户先提交或暂存后重试 finish: "
                            + ", ".join(root_hits[:5]))
    run["pending"] = pending
    save(root, data)
    try:
        return settle(root, data, run)
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError):
        # settle 任何失败都撤回 pending，否则 finish 重试会卡在「与未结算操作冲突」、cancel 也被拒
        run.pop("pending", None)
        save(root, data)
        raise


def repair_card(root, data, args):
    run = run_by_id(data, args.run)
    current_run(data, run)
    require(run["stage"] == "attached" and run["state"] in ("running", "waiting_review")
            and not run.get("pending"), "只能对账未结算的已挂接卡片")
    card = checked_card(data, run)
    live, session = observe_run(run, card, native.workspaces())
    require(live in ("done", "idle", "sleeping") and session.get("agentSessionId")
            and session["agentSessionId"] == run["session"].get("agentSessionId"), "未确认原执行已停止")
    head = check_tree(run)
    bound = bool(run.get("boundBy"))
    if args.reopen:
        require(card["column"] in (("todo",) if bound else ()) + ("doing", "done", "review"), "非可恢复列")
        check_scope(run, head)
        native.receipt(run, dict(card, column="review"), live, session, head)
        if card["column"] != "review":
            alma("board", "move", run["cardId"], "review")
            require(checked_card(data, run)["column"] == "review", "卡片回到 Review 未确认")
        run["reopenedAt"] = current_time()
    else:
        require(card["column"] in (("todo",) if bound else ()) + ("review", "doing") and not run.get("receipt")
                and not run.get("remindedAt") and run["state"] == "running" and run["executor"] == "direct", "只能在原执行上补证一次")
        run["remindedAt"] = current_time()
        save(root, data)
        text = ("仅补交上一轮真实回执，不改代码、不重复提交或派发。不能完成请明确 FAIL 并列缺口。\n"
                + worker_message(data, run).splitlines()[-1])
        if bound:  # bind 来的卡没有原生 chat 关联：直接对该 pane 说，不经 board send
            alma("herdr", "send", "--pane", run["paneId"], text)
        else:
            alma("board", "send", run["cardId"], text)
    save(root, data)
    return dict(run=run["id"], card=run["cardId"], reconciled="review" if args.reopen else "reminded")


def inspect_project(root, data, info, args):
    write = args.action == "sync"
    active, history, errors = [], [], []
    cards = {card["id"]:card for card in info["cards"]}
    spaces = native.workspaces()
    selected = [run for run in data["runs"] if (not args.task or args.task == run["task"]) and
                (not args.run or args.run == run["id"])]
    require(selected or not (args.task or args.run), "没有找到指定任务或 Run")
    if data["schema"] == 2:
        return dict(project=data["projectId"], board=data["boardId"], counts=info["board"]["counts"],
                    readOnly=True, schema=2, runs=[{key:run.get(key) for key in
                    ("id", "task", "state", "cardId", "paneId", "head")} for run in selected], errors=[])
    registered = {run.get("cardId") for run in data["runs"]} | {task.get("cardId") for task in data["tasks"].values()}
    assign_error = data.get("assignError")
    if assign_error:
        errors.append([assign_error["threadId"], "控制线程 %s 未归入本项目（%s）：alma project show 看不到该 PMO 会话；"
                       "可在该线程重试写命令，或手动 alma project assign %s %s"
                       % (assign_error["threadId"], assign_error["message"], assign_error["threadId"],
                          assign_error["projectId"])])
    for ident in cards.keys() - registered:
        errors.append([ident, "未登记卡片，需按范围对账"])
    # 外部仓 drift 提示：用户在根检出上自己 commit 后 HEAD≠锚点，所有 start/finish 会被 verify_roots 拒绝
    for alias, record in data["repos"].items():
        if not record.get("external"):
            continue
        try:
            repo = repo_path(Path(data["root"]), data, alias)
            head, branch = git(repo, "rev-parse", "HEAD"), git(repo, "branch", "--show-current")
            if head != record["integratedHead"]:
                errors.append([alias, "集成分支已推进（锚点 " + record["integratedHead"][:9] + " → 当前 " + head[:9]
                               + "），需 rebase --run 重锚后才能继续派工或集成"])
            if branch != record.get("branch"):
                errors.append([alias, "根检出已切到其他分支（" + str(branch) + "），与登记的 " + str(record.get("branch")) + " 不符"])
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            errors.append([alias, "外部仓无法读取: " + str(exc)[:120]])
    for run in selected:
        try:
            recycled = not run.get("reviewOf") and data["tasks"][run["task"]]["current"] != run["id"]
            summary = dict(run=run["id"], task=run["task"], state=run["state"], card=run.get("cardId"),
                           kind=run["kind"], executor=run["executor"], gate=run.get("gate"),
                           head=run.get("head"), session=run.get("session"))
            if run.get("copiedPaths"):
                summary["copiedPaths"] = run["copiedPaths"]
            if run.get("stashKept"):
                summary["stashKept"] = run["stashKept"]
            if run["state"] in CLOSED:
                history.append(summary)
                if recycled or not run.get("cardId"):
                    summary["live"] = "frozen"
                    continue
                card = checked_card(data, run)
                require(card["column"] == "done", "已结算任务卡被重新打开")
                # 已结算 Run 的任务树通常已被删除（worktree remove）：不再触碰树目录，会话核实失败也不报错
                if not Path(run["worktree"]).is_dir():
                    summary["live"] = "frozen"
                    continue
                summary["live"], _ = observe_run(run, card, spaces)
                if summary["live"] in ("missing", "offline"):
                    errors.append([run["id"], "历史会话不可核实，保留冻结结果，禁止冒充恢复"])
                continue
            active.append(summary)
            for tree_path, paths in run.get("siblingDirty", []):
                errors.append([run["id"], "同仓其他树有 scope 内未提交改动，集成后该树 merge 会冲突: "
                               + tree_path + " → " + ", ".join(paths[:3])])
            if run.get("pending") or run["stage"] != "attached":
                summary["checkpoint"] = run.get("pending", {}).get("outcome", run["stage"])
                errors.append([run["id"], "操作中断：核实现场后用原命令恢复，不可再次派工"])
                continue
            card = checked_card(data, run)
            require(card["column"] != "done", "提前结单，缺少验收回执")
            head = check_tree(run)
            if stale_base(run, data):
                errors.append([run["id"], "候选基于旧锚点 " + run["integrationBase"][:9] + "，同仓其他任务已把集成分支推进到 "
                               + data["repos"][data["tasks"][run["task"]]["repo"]]["integratedHead"][:9]
                               + "：先 cancel 活动评审，再 rebase --run " + run["id"] + " 重锚并重新 review"])
            live, session = observe_run(run, card, spaces)
            if write and session.get("agentSessionId"):
                run["session"] = session
            column = "doing" if card["column"] == "todo" and run.get("boundBy") else card["column"]  # bind 卡无原生 chat，停在 todo
            summary.update(column=column, live=live, session=session, head=head,
                           dirty=bool(git(run["worktree"], "status", "--porcelain")),
                           reply=(card.get("lastReply") or "")[:750])
            if run["executor"] != "direct" and (getattr(args, "team", None) or run.get("team")):
                summary["team"] = native.team_report(data, run, getattr(args, "team", None), spaces)
                if write:
                    run["team"] = summary["team"]
            if live in ("missing", "offline", "shell_only"):
                errors.append([run["id"], "执行会话异常: " + live])
            if column == "doing":
                signal = [head, live, card.get("updatedAt"), summary["reply"], summary.get("team")]
                digest = hashlib.sha256(json.dumps(signal, sort_keys=True).encode()).hexdigest()
                changed = run.get("signal") and run["signal"] != digest
                last = current_time() if changed else run.get("progressAt", card.get("updatedAt") or run["started"])
                if write:
                    run.update(signal=digest, progressAt=last)
                elapsed = datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(last.replace("Z", "+00:00"))
                if live in STOPPED or elapsed.total_seconds() >= 1800:
                    summary["stalled"] = True
                    errors.append([run["id"], "Doing 无进展或执行已停，先核实现场，不重派"])
            elif column == "review" and run["state"] == "running":
                try:
                    proof = native.receipt(run, card, live, session, head)
                    summary["verdict"] = proof["verdict"]
                    if proof.get("gateError"):
                        summary["gateError"] = proof["gateError"]
                except ValueError as exc:
                    errors.append([run["id"], str(exc)])
        except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
            errors.append([run["id"], str(exc)])
    if write:
        save(root, data)
    return dict(schema=SCHEMA, project=data["projectId"], board=data["boardId"], counts=info["board"]["counts"],
                repos={alias: dict(external=bool(record.get("external")), branch=record.get("branch") or "main",
                                   integratedHead=record["integratedHead"])
                       for alias, record in data["repos"].items()},
                tasks=len(data["tasks"]),
                deliveries=sum(1 for task in data["tasks"].values()
                               if task.get("current") and run_by_id(data, task["current"])["state"] == "accepted"),
                controlThread=lease_state(data), active=active, history=history, errors=errors,
                activeRuns=[item["run"] for item in active], assignError=assign_error, **control_view(data))


def _resume_command(data, run):
    """中断 Run 的续接命令文本：只复述原命令（start/finish/cancel 幂等续接），不另起派工。"""
    ident = run["id"]
    action = run.get("action", "start")
    if run.get("pending"):
        outcome = run["pending"].get("outcome")
        integrate = " --integrate" if run["pending"].get("integrate") else ""
        if outcome == "cancelled":
            return 'cancel --run %s --reason "%s"' % (ident, run["pending"].get("note", "<原取消原因>"))
        if outcome in ("accepted", "rejected"):
            return ('%s --run %s --head %s --evidence "%s"' % (
                "finish" if outcome == "accepted" else "reject", ident, run.get("head") or "<HEAD>",
                run["pending"].get("note", "<原验收结论>"))) + integrate
    if run.get("reviewOf"):
        parent = run_by_id(data, run["reviewOf"])
        base = '%s --run %s --brief "%s"' % (action if action in ("review", "continue") else "review", parent["id"],
                                             run.get("brief", "<原说明>"))
    elif action in ("review", "continue", "rework") and run.get("previous"):
        base = '%s --run %s --brief "%s"' % (action, run["previous"], run.get("brief", "<原说明>"))
    else:
        task = data["tasks"][run["task"]]
        parts = ["start", "--task", run["task"], "--repo", task["repo"], "--title", task["title"],
                 "--brief", run.get("brief") or task.get("intake", {}).get("dispatchBrief") or "<原派工说明>"]
        for item in run.get("scope") or task.get("intake", {}).get("scope") or []:
            parts += ["--scope", item]
        base = " ".join(shlex.quote(str(part)) for part in parts)
    extra = " --integrate" if (run.get("pending") or {}).get("integrate") else ""
    return base + extra


def recover_project(root, data, info, args):
    """只读恢复入口：复用 inspect_project 的检查（write=False），不改索引、不派工、不动租约。"""
    view = inspect_project(root, data, info, args)
    cards = {card["id"]: card for card in info["cards"]}
    task_of = {task.get("cardId"): name for name, task in data["tasks"].items() if task.get("cardId")}
    runs_of = {}
    for run in data["runs"]:
        if run["state"] not in CLOSED and run.get("cardId"):
            runs_of.setdefault(run["cardId"], []).append(run["id"])
    listed = [dict(id=card["id"], title=card.get("title"), column=card.get("column"), chat=bool(card.get("chat")),
                   task=task_of.get(card["id"]), run=runs_of.get(card["id"], []))
              for card in info["cards"] if card.get("column") != "done" or card["id"] in runs_of]
    listed.sort(key=lambda item: ({"todo": 0, "doing": 1, "review": 2}.get(item["column"], 3), item["id"]))
    interrupted, watching, resume = [], [], {}
    for run in data["runs"]:
        if run["state"] in CLOSED:
            continue
        item = dict(id=run["id"], task=run["task"], state=run["state"], stage=run.get("stage"),
                    column=cards.get(run.get("cardId"), {}).get("column"), pending=run.get("pending"),
                    reviewOf=run.get("reviewOf"))
        if run.get("copiedPaths"):
            item["copiedPaths"] = run["copiedPaths"]
        if run.get("stashKept"):
            item["stashKept"] = run["stashKept"]
        match = next((active for active in view["active"] if active["run"] == run["id"]), None)
        if match:
            item.update(live=match.get("live"), stalled=match.get("stalled"), verdict=match.get("verdict"))
        if run.get("pending") or run["stage"] != "attached":
            interrupted.append(item)
            resume[run["id"]] = _resume_command(data, run)
        else:
            watching.append(item)
    prefix = "project.py --path " + shlex.quote(str(data["root"]))
    steps = []
    if not info["cards"]:
        steps.append(dict(reason="看板无卡：先建卡再派工", command=(
            prefix + ' card --task Fxxx.Txx --repo <alias> --title "<标题>" --brief "<需求>" --scope <相对路径>')))
    for run in interrupted:
        note = ("操作中断：核实现场后用原命令重试" if run["pending"] else
                "派工中断在 %s：先对账看板/工作树，再用原 start 命令续接（幂等，不建第二张卡）" % run["stage"])
        steps.append(dict(run=run["id"], reason=note, command=prefix + " status --run " + run["id"]))
        steps.append(dict(run=run["id"], reason=note, command=prefix + " " + resume[run["id"]]))
    for run in watching:
        if run["column"] in ("doing", "review") or run["state"] in ("running", "starting", "waiting_review"):
            steps.append(dict(run=run["id"], reason="执行进行中：只观察，不重派", command=prefix + " status --run " + run["id"]))
            steps.append(dict(run=run["id"], reason="核实后对账进度", command=prefix + " sync --run " + run["id"]))
    for item in listed:
        task = data["tasks"].get(item["task"]) if item["task"] else None
        if item["column"] == "todo" and task and task.get("intake") and not item["run"] and not task.get("current"):
            intake = task["intake"]
            parts = [prefix, "start", "--task", item["task"], "--repo", task["repo"], "--title", task["title"], "--brief", "<派工说明>"]
            for scope in intake.get("scope") or []:
                parts += ["--scope", scope]
            steps.append(dict(card=item["id"], reason="待办卡尚未派工",
                              command=prefix + " " + " ".join(shlex.quote(str(part)) for part in parts[1:])))
    control = view.get("controlThread") or lease_state(data)
    control["expired"] = not control.get("active", False)
    if control["threadId"] and control["expired"]:
        if view.get("controlThreadState") == "archived":
            steps.insert(0, dict(reason="原控制线程 %s 已归档：找不到可续接会话，才用 alma bot ask pmo 新开" % control["threadId"],
                                 command='alma bot ask pmo --title "<项目简称>" "<追问>"'))
        else:
            steps.insert(0, dict(reason="控制线程租约已过期但线程仍在：先在原线程追问，不要新开 PMO 会话",
                                 command=prefix + " status", thread=control["threadId"],
                                 notify='alma thread notify %s "<继续/追问 %s：…>"' % (control["threadId"], data["name"]),
                                 resume=view["resumeCommand"]))
    return dict(schema=view["schema"], project=data["projectId"], board=data["boardId"], boardId=data["boardId"],
                root=data["root"], readOnly=True, assignError=view.get("assignError"),
                counts=view["counts"], controlThread=control, cards=listed,
                countsDetail=dict(cards=len(listed), activeRuns=len(interrupted) + len(watching), interrupted=len(interrupted)),
                runs=interrupted + watching, nextSteps=steps, errors=view["errors"],
                resumeCommand=view["resumeCommand"], controlThreadState=view.get("controlThreadState"),
                activeRuns=[item["id"] for item in interrupted + watching])


def parse():
    parser = argparse.ArgumentParser(description="alma-pmo V3 · 一张交付主卡，多轮可追溯执行")
    parser.add_argument("--path", required=True, type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    create = commands.add_parser("init")
    create.add_argument("--name", required=True)
    create.add_argument("--repos", required=True,
                        help="逗号分隔；`alias` 在项目根新建仓库，`alias=/abs/path` 登记已有仓库或 worktree")
    start = commands.add_parser("start")
    start.add_argument("--task", required=True)
    start.add_argument("--repo", required=True)
    start.add_argument("--title", required=True)
    start.add_argument("--brief", required=True)
    start.add_argument("--agent")
    start.add_argument("--kind", choices=["implement", "test", "docs"], default="implement")
    start.add_argument("--mode", choices=["single", "parallel"], default="single")
    start.add_argument("--executor", choices=["direct", "swarm", "legion"], default="direct")
    start.add_argument("--squad")
    start.add_argument("--members", default="")
    start.add_argument("--scope", action="append", help="允许修改的相对文件或目录，可重复")
    start.add_argument("--gate", choices=["git", "http", "browser"],
                       help="所需验收证据类型，不代表 PMO 自行执行探针")
    start.add_argument("--dry-run", action="store_true",
                       help="只读预览：跑完 start 的全部只读前置（intake 一致性、scope 格式与脏路径、兄弟树、workspace、租约），"
                            "输出将复用/新建的卡、预估 Run ID、工作树、分支、基线与 --copy 将复制的路径+sha；"
                            "不写索引、不建树、不建卡、不取租约；普通终端也可用")
    start.add_argument("--copy", action="store_true",
                       help="scope 与根检出未提交改动重叠时降级：按根检出工作区当前内容复制进任务树并记录 copiedPaths，"
                            "集成时校验 sha256 并 stash/pop；仅首次派工可用")
    card = commands.add_parser("card", aliases=["intake"],
                               help="先在主看板建 To do 卡并登记任务，不建 worktree、不依赖 workspace")
    card.add_argument("--task", required=True, help="功能.任务 编号，如 F001.T01")
    card.add_argument("--repo", required=True)
    card.add_argument("--title", required=True)
    card.add_argument("--brief", required=True, help="原始需求；可含「验收」段，自动提取为验收标准")
    card.add_argument("--accept", help="验收标准；缺省时从 --brief 的「验收」段提取")
    card.add_argument("--kind", choices=["implement", "test", "docs"], default="implement")
    card.add_argument("--mode", choices=["single", "parallel"], default="single")
    card.add_argument("--scope", action="append", help="允许修改的相对文件或目录，可重复；可留到 start 再给")
    card.add_argument("--gate", choices=["git", "http", "browser"], help="所需验收证据类型")
    card.add_argument("--card", help="登记已手工建好且在本看板 todo 列的原生卡 ID，不再新建")
    card.add_argument("--dry-run", action="store_true",
                      help="只读预览：输出将建的卡标题、卡体前 5 节与同编号卡冲突检查；不建卡、不写索引；普通终端也可用")
    bind = commands.add_parser("bind", help="把已在运行的 herdr chat 登记为任务的实现 Run（不重发任务、不建树、不 board run）")
    bind.add_argument("--task", required=True, help="已 card 登记的任务编号，如 F001.T01")
    bind.add_argument("--pane", required=True, help="该 chat 的 herdr pane id，如 hc:t123")
    bind.add_argument("--run-id", help="指定 Run ID（形如 R0007）；缺省顺延")
    bind.add_argument("--scope", action="append", help="允许修改的相对文件或目录，可重复；缺省用建卡时的范围")
    bind.add_argument("--worktree", help="显式确认该 chat 的 Git 根目录，须与实际一致")
    for verb in ("status", "sync"):
        view = commands.add_parser(verb)
        view.add_argument("--task")
        view.add_argument("--run")
        if verb == "sync":
            view.add_argument("--team")
            repair = view.add_mutually_exclusive_group()
            repair.add_argument("--reopen", action="store_true", help="核实已停原会话真实回执后恢复 Review")
            repair.add_argument("--remind", action="store_true", help="续原卡补证一次，不重新启动")
    recover = commands.add_parser("recover", help="只读恢复入口：重启/会话丢失后找回现场，不派工")
    recover.add_argument("--project", action="store_true", help="兼容 flag，无效果：recover 始终针对 --path 项目")
    recover.add_argument("--task", help="只看指定任务")
    recover.add_argument("--run", help="只看指定 Run")
    migrate = commands.add_parser("migrate-board", help="把旧看板仍存在的卡复制到主看板 todo 列（只复制，不改旧板）")
    migrate.add_argument("--from", required=True, dest="source", help="旧看板 ID，如 b_xxx")
    reb = commands.add_parser("rebase")
    reb.add_argument("--run", required=True)
    for verb in ("review", "continue", "rework", "finish", "reject", "cancel"):
        action = commands.add_parser(verb)
        action.add_argument("--run", required=True)
        if verb in ("review", "continue", "rework"):
            action.add_argument("--brief", required=True)
            action.add_argument("--agent")
        if verb == "rework":
            action.add_argument("--resolution")
        if verb in ("review", "continue", "rework"):
            action.add_argument("--copy", action="store_true", help=argparse.SUPPRESS)  # 仅供 reserve 给出明确拒绝
        if verb in ("finish", "reject"):
            action.add_argument("--head", required=True)
            action.add_argument("--evidence", required=True)
        if verb == "finish":
            action.add_argument("--integrate", action="store_true")
        if verb == "cancel":
            action.add_argument("--reason", required=True)
        action.add_argument("--team")
    return parser.parse_args()


def main():
    args = parse()
    if args.action == "intake":
        args.action = "card"
    dry = bool(getattr(args, "dry_run", False))  # card/start --dry-run：只读预览，与 status/recover 一样豁免 require_pmo
    if args.action not in ("status", "recover") and not dry:
        native.require_pmo()
    root = args.path.expanduser().resolve()
    if args.action == "init":
        return initialize(root, args)
    with locked(root):
        data = read_index(root)
        if data["schema"] == 2:
            require(args.action in ("status", "recover"), "旧项目只读，不自动迁移")
            return inspect_project(root, data, board(data), args)
        info = validate_index(data)
        if args.action in ("status", "sync"):
            if args.action == "sync" and (args.reopen or args.remind):
                require(args.run and not args.team and not args.task, "单独指定 --run 后核实恢复")
                ensure_writer(data)
                return repair_card(root, data, args)
            require(not getattr(args, "team", None) or args.run, "绑定团队需指定 --run")
            if args.action == "sync":
                ensure_writer(data)  # sync 会写回 session/signal/team，属于写命令
            return inspect_project(root, data, info, args)
        if args.action == "recover":
            return recover_project(root, data, info, args)  # 只读：不 ensure_writer、不 save
        if dry:  # 只读预览：不 ensure_writer（不取租约、不改控制线程归属）；他人持有有效租约时如实拒绝
            holder = _holder(data, datetime.datetime.now(datetime.timezone.utc))
            if holder and holder["threadId"] != os.environ.get("ALMA_THREAD_ID"):
                raise ValueError("项目正由另一 PMO 会话写入：线程 %s 持有写锁（leaseUntil %s），dry-run 可预览，但实际 start 会被拒绝"
                                 % (holder["threadId"], holder["leaseUntil"]))
        else:
            ensure_writer(data)
        if args.action == "rebase":
            return rebase_run(root, data, args)
        if args.action == "card":
            return card_project(root, data, args, info)
        if args.action == "bind":
            return bind_run(root, data, args, info)
        if args.action == "migrate-board":
            return migrate_board(root, data, args, info)
        if args.action in ("start", "continue", "review", "rework"):
            run, new = reserve(root, data, args, info)
            if new == "dry":
                return run
            if dry:  # 兜底：任何 --dry-run 都不得进入 launch（launch 会 git worktree add / board run）
                raise ValueError("dry-run 内部状态异常：未取得只读报告，已中止，未执行任何写操作")
            if not new and (run["state"] in CLOSED or run["stage"] == "attached"):
                return dict(existingRun=run["id"], state=run["state"], card=run.get("cardId"))
            return launch(root, data, run)
        return close_run(root, data, args)


if __name__ == "__main__":
    try:
        report = main()
        print(json.dumps(report, ensure_ascii=False, indent=2))
        sys.exit(2 if report.get("errors") or report.get("cancelPending") else 0)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        sys.exit("项目操作未完成，请核对索引和实际对象，避免重复派工。 " + str(error))
