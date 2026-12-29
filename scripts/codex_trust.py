"""PMO 的 Codex 目录信任前置（启动前置包装的等效实现）。

Codex 只在 CODEX_HOME/config.toml 的 [projects."<规范化路径>"] 精确命中
trust_level = "trusted" 时跳过「Trust this folder」提示。PMO worktree 是新建目录，
因此必须在启动 Codex 之前完成登记。本模块只负责这一步，不启动/不代理 Codex：

  * 只对「已验证的受管 worktree」写入：路径必须位于 <项目根>/.worktrees/<alias>/<tree>，
    是 git worktree 根、与登记主仓库共享 common-dir，且主仓库本身在 Codex 配置中已是
    trusted（用户已信任主仓）。主仓库不在 trusted 列表时一律跳过，不自动授予未知目录。
  * 按规范化路径（realpath）去重；已有 trusted 条目直接返回，不重复写。
  * 已有非 trusted 条目（例如显式 untrusted）原样保留并报错停止，不覆盖用户决定。
  * 仅追加新的 [projects."..."] 表，原文逐字保留；fcntl 排他锁 + 同目录临时文件 +
    fsync + os.replace 原子替换；不触碰 hooks / approvals / 其他配置。
"""

import fcntl
import json
import os
import stat
import subprocess
import tempfile
import tomllib
from pathlib import Path


def codex_home():
    """实际生效的 CODEX_HOME（环境变量优先，否则 ~/.codex）。"""
    value = os.environ.get("CODEX_HOME", "").strip()
    return Path(value).expanduser() if value else Path.home() / ".codex"


def normalize(path):
    return Path(path).expanduser().resolve()


def _config_path():
    return codex_home() / "config.toml"


def _read_text(path):
    with path.open("r", encoding="utf-8", newline="") as stream:
        return stream.read()


def _projects(text):
    projects = tomllib.loads(text).get("projects", {})
    return projects if isinstance(projects, dict) else {}


def _trusted(entry):
    return isinstance(entry, dict) and entry.get("trust_level") == "trusted"


def _find_entries(projects, target):
    found = []
    for key, value in projects.items():
        try:
            if normalize(key) == target:
                found.append((key, value))
        except (OSError, ValueError):
            continue
    return found


def _git(path, *args):
    result = subprocess.run(["git", "--no-optional-locks", "-C", str(path), *args],
                            capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise ValueError((result.stderr or result.stdout or "git failed").strip()[:300])
    return result.stdout.strip()


def _atomic_write(path, text):
    """同目录临时文件 fsync + 保留权限 + os.replace + 目录 fsync；失败不留临时文件。"""
    mode = stat.S_IMODE(path.stat().st_mode)
    folder = path.parent
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", dir=folder,
                                         prefix=".config.toml.pmo-", delete=False) as stream:
            temporary = stream.name
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
        temporary = None
        dir_fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def _verify_managed(target, repo, project_root):
    """target 必须是 project_root/.worktrees/<alias>/<tree> 的 git worktree 根，且属于 repo。"""
    if repo is None or project_root is None:
        return "缺少主仓库或项目根，无法验证受管工作树"
    base = normalize(project_root) / ".worktrees"
    try:
        relative = target.relative_to(base)
    except ValueError:
        return "目标不在项目受管 .worktrees 下"
    if len(relative.parts) != 2:
        return "目标不是 <alias>/<tree> 两级的受管工作树"
    if not target.is_dir() or not (target / ".git").exists():
        return "受管工作树不存在或不是 git worktree"
    try:
        if normalize(_git(target, "rev-parse", "--show-toplevel")) != target:
            return "目标不是 git worktree 根"
        if normalize(_git(target, "rev-parse", "--path-format=absolute", "--git-common-dir")) != \
                normalize(_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")):
            return "工作树与主仓库不匹配"
    except (ValueError, OSError, subprocess.SubprocessError):
        return "无法验证受管工作树"
    return None


def ensure_trust(target, *, repo=None, project_root=None, agent="codex"):
    """启动 Codex 前确保 target 目录受信任。

    返回 dict(action=..., target=...)：trusted（已存在）/ added（本次追加）/
    skipped（不适用或不满足条件，未写入）。显式非 trusted 条目保留并抛 ValueError。
    """
    target = normalize(target)
    if not str(agent or "").lower().startswith("codex"):
        return dict(action="skipped", target=str(target), reason="not-codex")
    config = _config_path()
    if not config.is_file():
        return dict(action="skipped", target=str(target), reason="no-codex-config")
    try:
        original = _read_text(config)
        projects = _projects(original)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return dict(action="skipped", target=str(target), reason="codex-config-unreadable")

    repo_norm = normalize(repo) if repo is not None else None
    entries = _find_entries(projects, target)
    if entries:
        if any(_trusted(value) for _, value in entries):
            return dict(action="trusted", target=str(target))
        raise ValueError("Codex 配置里该目录被显式标记为非 trusted，保留原配置并停止自动启动: " + str(target))

    if repo_norm is None:
        repo_norm = target
        if not any(_trusted(v) for _, v in _find_entries(projects, repo_norm)):
            return dict(action="skipped", target=str(target), reason="main-repo-untrusted")
        return dict(action="trusted", target=str(target))  # 主仓本身已 trusted，无需写
    repo_entries = _find_entries(projects, repo_norm)
    if not any(_trusted(value) for _, value in repo_entries):
        return dict(action="skipped", target=str(target), reason="main-repo-untrusted")
    if target == repo_norm:
        return dict(action="trusted", target=str(target))
    problem = _verify_managed(target, repo_norm, project_root)
    if problem:
        return dict(action="skipped", target=str(target), reason=problem)

    table = "[projects." + json.dumps(str(target), ensure_ascii=False) + "]\ntrust_level = \"trusted\"\n"
    separator = "" if not original else ("\n" if original.endswith("\n") else "\n\n")
    updated = original + separator + table
    try:
        parsed = _projects(updated)
    except tomllib.TOMLDecodeError as error:
        raise ValueError("追加信任条目后 TOML 校验失败，未写入: " + str(error)) from None
    if not any(_trusted(value) for _, value in _find_entries(parsed, target)):
        raise ValueError("追加信任条目后校验未命中目标目录，未写入")

    lock = codex_home() / "pmo-trust.lock"
    descriptor = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        # 持锁后重读，防止其他进程刚写入同一条目或显式 untrusted
        current = _read_text(config)
        if current != original:
            try:
                current_projects = _projects(current)
            except tomllib.TOMLDecodeError:
                raise ValueError("Codex 配置在加锁期间变化且无法解析，未写入") from None
            existing = _find_entries(current_projects, target)
            if existing:
                if any(_trusted(value) for _, value in existing):
                    return dict(action="trusted", target=str(target))
                raise ValueError("Codex 配置里该目录被显式标记为非 trusted，保留原配置并停止自动启动: " + str(target))
            if not any(_trusted(value) for _, value in _find_entries(current_projects, repo_norm)):
                return dict(action="skipped", target=str(target), reason="main-repo-untrusted")
            original = current
            separator = "" if not original else ("\n" if original.endswith("\n") else "\n\n")
            updated = original + separator + table
            _projects(updated)
        _atomic_write(config, updated)
    finally:
        os.close(descriptor)
    return dict(action="added", target=str(target))
