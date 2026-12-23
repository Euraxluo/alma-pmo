#!/usr/bin/env python3
"""Create/sync @pmo Bot SOUL and the managed @alma project-routing block."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
MANIFEST = SKILL_DIR / "manifest.json"
ROUTING_START = "<!-- alma-pmo:pmo-routing:start -->"
ROUTING_END = "<!-- alma-pmo:pmo-routing:end -->"
ROUTING_BLOCK = re.compile(
    r"<!--\s*alma-pmo:pmo-routing:start\s*-->.*?"
    r"<!--\s*alma-pmo:pmo-routing:end\s*-->",
    re.S,
)
LEGACY_ROUTING_BLOCK = re.compile(
    r"<!--\s*project-manager:pmo-routing:start\s*-->.*?"
    r"<!--\s*project-manager:pmo-routing:end\s*-->",
    re.S,
)


def normalize(text):
    text = (text or "").replace("\r\n", "\n").strip()
    return "\n".join(line.rstrip() for line in text.splitlines()) + "\n" if text else ""


def fail(message):
    raise ValueError(message)


def alma_executable():
    local = Path.home() / ".local/bin/alma"
    if local.is_file() and os.access(local, os.X_OK):
        return str(local)
    found = shutil.which("alma")
    if not found:
        fail("找不到 alma CLI；请先启动 Alma 并确保 alma 在 PATH 或 ~/.local/bin/alma")
    return found


def alma(*args, allow_failure=False):
    result = subprocess.run(
        [alma_executable(), *args],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode and not allow_failure:
        fail("alma 命令失败: " + (result.stderr or result.stdout or " ".join(args)).strip()[:500])
    return result


def load_manifest():
    if not MANIFEST.is_file():
        fail("缺少 manifest.json: " + str(MANIFEST))
    try:
        data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        fail("manifest.json 不是有效 JSON: " + str(exc))
    for key in ("version", "runtime_schema", "pmo", "soul_template", "routing_template"):
        if key not in data:
            fail("manifest.json 缺字段: " + key)
    for key in ("slug", "name", "avatar", "color", "description"):
        if not data["pmo"].get(key):
            fail("manifest.json 的 pmo 缺字段: " + key)
    return data


def read_template(relative_path):
    path = SKILL_DIR / relative_path
    if not path.is_file():
        fail("缺少 Skill 文件: " + str(path))
    return path.read_text(encoding="utf-8").strip()


def routing_template(manifest):
    body = read_template(manifest["routing_template"])
    if ROUTING_START not in body or ROUTING_END not in body:
        body = ROUTING_START + "\n" + body + "\n" + ROUTING_END
    return body


def show_bot(slug):
    result = alma("bot", "show", slug, "--json", allow_failure=True)
    if result.returncode:
        return None
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        fail("无法解析 alma bot show 输出: " + str(exc))


def bot_soul(bot):
    value = bot.get("soul")
    if value is not None:
        return value
    path = bot.get("soulPath")
    if path and Path(path).is_file():
        return Path(path).read_text(encoding="utf-8")
    return ""


def routing_status(path, expected_block):
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    match = ROUTING_BLOCK.search(text)
    if match:
        if normalize(match.group(0)) == normalize(expected_block):
            return "ok", text
        return "outdated", text
    if LEGACY_ROUTING_BLOCK.search(text):
        return "legacy-block", text
    if "alma bot ask pmo" in text:
        return "legacy", text
    return "missing", text


def write_routing(path, text, expected_block):
    status, current = routing_status(path, expected_block)
    if status == "ok":
        return status
    if status == "legacy":
        return status
    match = ROUTING_BLOCK.search(current)
    if not match:
        match = LEGACY_ROUTING_BLOCK.search(current)
    if match:
        updated = current[:match.start()] + expected_block + current[match.end():]
    else:
        prefix = current.rstrip()
        updated = (prefix + "\n\n" if prefix else "") + expected_block + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    descriptor, temporary = tempfile.mkstemp(
        dir=str(path.parent), prefix=".pmo-soul-", text=True
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(updated)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return "synced"


def run(apply):
    manifest = load_manifest()
    config = manifest["pmo"]
    slug = config["slug"]
    soul_text = read_template(manifest["soul_template"])
    routing_block = routing_template(manifest)
    routing_path = Path.home() / ".config/alma/SOUL.md"
    actions = []
    messages = []

    bot = show_bot(slug)
    if bot is None:
        if not apply:
            fail("未安装 @pmo Bot；请运行 --apply 创建并启用 slug=" + slug + " 的 Bot")
        alma(
            "bot", "create", config["name"],
            "--slug", slug,
            "--avatar", config["avatar"],
            "--color", config["color"],
            "--description", config["description"],
        )
        actions.append("created bot slug=" + slug)
        bot = show_bot(slug)
        if bot is None:
            fail("已调用 alma bot create，但 alma bot show " + slug + " 仍找不到")

    if bot.get("slug") != slug:
        fail("Bot slug 不符合 manifest: " + str(bot.get("slug")))
    if not bot.get("enabled"):
        if not apply:
            fail("@" + slug + " Bot 未启用；请运行 --apply 或 alma bot update " + slug + " --enabled true")
        alma("bot", "update", slug, "--enabled", "true")
        actions.append("enabled bot " + slug)
        bot = show_bot(slug)

    soul_matches = normalize(bot_soul(bot)) == normalize(soul_text)
    if not soul_matches:
        if not apply:
            messages.append("Bot SOUL 与 references/pmo-soul.md 不一致")
        else:
            alma("bot", "soul", slug, "set", soul_text)
            bot = show_bot(slug)
            soul_matches = normalize(bot_soul(bot)) == normalize(soul_text)
            if not soul_matches:
                fail("写入 Bot SOUL 后校验仍不一致")
            actions.append("updated bot SOUL")

    route_state, _ = routing_status(routing_path, routing_block)
    if route_state == "ok":
        pass
    elif route_state == "legacy":
        messages.append(
            "检测到未标记的旧项目路由；为避免重复，不自动追加。"
            "请将 ~/.config/alma/SOUL.md 中旧“项目请求”段替换为 references/alma-routing.md 的带标记内容后重试。"
        )
    elif not apply:
        messages.append("全局 @alma 路由块未安装或已过期: " + str(routing_path))
    else:
        result = write_routing(routing_path, None, routing_block)
        actions.append("synced routing block: " + result)
        route_state, _ = routing_status(routing_path, routing_block)
        if route_state != "ok":
            messages.append("写入路由块后校验未通过: " + route_state)

    final_bot = show_bot(slug)
    final_soul_ok = bool(
        final_bot
        and final_bot.get("slug") == slug
        and final_bot.get("enabled")
        and normalize(bot_soul(final_bot)) == normalize(soul_text)
    )
    final_route, _ = routing_status(routing_path, routing_block)
    ok = final_soul_ok and final_route == "ok" and not messages
    return {
        "ok": ok,
        "mode": "apply" if apply else "check",
        "skill_version": manifest["version"],
        "skill_dir": str(SKILL_DIR),
        "pmo": {
            "slug": slug,
            "exists": final_bot is not None,
            "id": final_bot.get("id") if final_bot else None,
            "enabled": bool(final_bot and final_bot.get("enabled")),
            "soul_synced": final_soul_ok,
        },
        "routing": {"path": str(routing_path), "status": final_route},
        "actions": actions,
        "messages": messages,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Create/sync @pmo Bot SOUL and the managed @alma routing block."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="只读检查安装与同步状态")
    mode.add_argument("--apply", action="store_true", help="创建/更新 @pmo Bot SOUL、启用状态和路由块")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    args = parser.parse_args()
    try:
        report = run(args.apply)
    except (ValueError, OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print("PMO setup sync failed: " + str(exc), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        state = "OK" if report["ok"] else "DRIFT"
        print(f"PMO setup {state} · skill {report['skill_version']} · @{report['pmo']['slug']}")
        print("bot:", report["pmo"])
        print("routing:", report["routing"])
        for action in report["actions"]:
            print("action:", action)
        for message in report["messages"]:
            print("note:", message)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
