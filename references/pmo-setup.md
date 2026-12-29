# alma-pmo（@pmo）零启动配置与更新指南

本页说明一个全新 Alma 实例如何接入 `alma-pmo` Skill，以及 Skill 更新后如何保持 @pmo 的提示词和全局路由同步。

## 1. alma-pmo 是什么

- **alma-pmo**（PMO = Project Management Officer），在这套 Skill 中是一个 Alma **personal Bot**，固定 `slug = pmo`。
- 它不是 @alma，不是 Coding Agent，也不是旧的 `alma agent create` 自定义角色；旧版 `agent-prompt.txt` 已废弃，不再使用。
- @pmo 是**项目管理的唯一写入者**：只有它在当前 Alma 顶层 Bash 工具调用内运行 `scripts/project.py` 的写命令。Coding Agent 写产品代码；@pmo 管项目、卡片、Run、Worktree、评审、证据与集成。

## 2. 三块配置与唯一来源

| 部分 | 运行位置 | Skill 中的唯一来源 |
|---|---|---|
| Skill 合同与脚本 | `~/.config/alma/skills/alma-pmo/` | `SKILL.md`、`scripts/`、`references/` |
| @pmo Bot 提示词 | Alma Bot 自己的 `.../bots/<id>/SOUL.md` | `references/pmo-soul.md`（通过 `alma bot soul pmo set` 写入） |
| 全局 @alma 路由 | `~/.config/alma/SOUL.md` | `references/alma-routing.md`（带 `alma-pmo:pmo-routing` 标记块） |

`manifest.json` 记录 Skill 版本、`runtime_schema`、默认 Bot 字段和上述模板路径；`scripts/sync_pmo_setup.py` 用它做幂等安装/升级同步。

## 3. 前置条件

- Alma 已安装、已启动，且 `alma` CLI 可用（`alma bot list` 能正常返回）。
- 本机有 Bash、Python 3 和 Git；`alma-pmo` 脚本只使用 Python 3 标准库，不需要额外依赖。
- 本 Skill 的**完整目录**已放到 `~/.config/alma/skills/alma-pmo/`（必须含 `manifest.json`、`scripts/`、`references/`）。
- 如需更换技能目录，必须同步修改 Bot SOUL 中引用的 `SKILL.md` 路径与全局路由段中的路径。

```bash
SKILL_DIR="$HOME/.config/alma/skills/alma-pmo"
test -f "$SKILL_DIR/SKILL.md"
test -f "$SKILL_DIR/manifest.json"
test -f "$SKILL_DIR/scripts/project.py"
test -f "$SKILL_DIR/scripts/native.py"
test -f "$SKILL_DIR/scripts/sync_pmo_setup.py"
test -d "$SKILL_DIR/references"
```

不要只复制 `SKILL.md` 一个文件；项目创建、门禁和证据校验都依赖同目录的 `scripts/`。

## 4. 零启动安装（推荐：一次同步）

```bash
SKILL_DIR="$HOME/.config/alma/skills/alma-pmo"

# 首次安装：创建 @pmo（如缺失）、启用、写入 SOUL、并入全局路由标记块
python3 -B "$SKILL_DIR/scripts/sync_pmo_setup.py" --apply

# 只读核对：无漂移时退出 0
python3 -B "$SKILL_DIR/scripts/sync_pmo_setup.py" --check
```

`--apply` 会逐项处理：

1. 若 `alma bot show pmo` 不存在：按 `manifest.json` 的默认字段执行 `alma bot create "alma-pmo" --slug pmo ...`。
2. 若 @pmo 未启用：执行 `alma bot update pmo --enabled true`。
3. 若 Bot SOUL 与 `references/pmo-soul.md` 不一致：执行 `alma bot soul pmo set ...`。
4. 若 `~/.config/alma/SOUL.md` 没有路由标记块：追加 `references/alma-routing.md` 的带标记内容；若已有标记块但过期则原位替换。

它**不会**修改项目数据、Bot 模型/预算、Bot ID、或全局 SOUL 中标记块以外的内容。`--check` 只读，发现缺失或漂移会以非零退出并给出原因。

等价的底层命令如下（用于理解或手工恢复；不要重复创建已有 Bot）：

```bash
if ! alma bot show pmo >/dev/null 2>&1; then
  alma bot create "alma-pmo" \
    --slug pmo \
    --avatar "📋" \
    --color "#9a6374" \
    --description "alma-pmo，负责项目创建、多仓开发、看板与工作树、评审、EVIDENCE 验收和交付协调。"
fi
alma bot soul pmo set "$(cat "$SKILL_DIR/references/pmo-soul.md")"
alma bot update pmo --enabled true
```

## 5. Skill 更新时怎么处理

Skill 会更新，不能假设 Bot 的 SOUL 和全局路由会自动跟着变。固定流程：

1. 用新版本完整替换 `~/.config/alma/skills/alma-pmo/`；不要删除 `~/AlmaProjects` 里的项目数据。
2. 查看 `manifest.json` 的 `version` / `runtime_schema`。当前 `runtime_schema` 为 3；旧 schema 2 项目仍只读，不做隐式迁移。
3. 执行同步并核对：

```bash
python3 -B "$SKILL_DIR/scripts/sync_pmo_setup.py" --apply
python3 -B "$SKILL_DIR/scripts/sync_pmo_setup.py" --check
```

同步职责划分：

| 更新内容 | 生效方式 |
|---|---|
| `SKILL.md`、`scripts/` | @pmo 每次处理项目请求时重新读取/调用，直接随 Skill 目录生效，不需要重建 Bot。 |
| `references/pmo-soul.md` | Bot 的 SOUL 是 Alma 中保存的快照；必须由 `sync_pmo_setup.py --apply` 写入，脚本仅在内容变化时更新。 |
| `references/alma-routing.md` | 由脚本写入 `~/.config/alma/SOUL.md` 的带标记块；只替换该块，保留其他全局规则。 |
| `manifest.json` | 版本与默认 Bot 字段来源；已存在的 Bot 保留其 ID、名称、模型、预算，不因升级改变。 |

### 旧版未标记路由的迁移

旧安装可能已经有手工写入的 `## 项目请求` 段（其中的 `alma bot ask pmo` 没有标记）。脚本为避免重复，检测到这种情况会返回 `legacy` 并不自动追加新块。一次性迁移：把旧的“项目请求”段替换为 `references/alma-routing.md` 的完整内容（含 `<!-- alma-pmo:pmo-routing:start -->` / `end -->`），然后重新执行 `--apply`。之后每次 Skill 更新都可自动同步。旧版 `project-manager:pmo-routing` 标记块会由脚本自动原位升级。

### 建议纳入部署流程

如果 Skill 由 dotfiles、镜像或仓库更新，在上传/拷贝 Skill 目录后追加：

```bash
python3 -B "$HOME/.config/alma/skills/alma-pmo/scripts/sync_pmo_setup.py" --check || \
python3 -B "$HOME/.config/alma/skills/alma-pmo/scripts/sync_pmo_setup.py" --apply
```

脚本本身不常驻、不监听文件变化；由安装/更新流程显式调用即可。

## 6. 验证安装

```bash
python3 -B "$HOME/.config/alma/skills/alma-pmo/scripts/sync_pmo_setup.py" --check --json

alma bot show pmo --json | python3 -c '
import json, sys
bot = json.load(sys.stdin)
assert bot.get("enabled") is True, "pmo is not enabled"
assert bot.get("slug") == "pmo", "slug must be pmo"
print("PMO OK:", bot["id"], bot.get("soulPath"))
'

python3 -B "$HOME/.config/alma/skills/alma-pmo/scripts/project.py" --help
```

- `--check` 应返回 `ok: true`，Exit 0；Bot SOUL、全局路由块与 Skill 模板一致。
- `alma bot show pmo` 应显示 `slug=pmo`、`enabled=true`，并输出本机自动生成的 Bot ID 与 SOUL 路径。
- `project.py --help` 应列出 `init/start/status/sync/review/continue/rework/finish/reject/cancel`；不应出现已删除的 `probe`、`cleanup`。
- 可选：通过 Alma 给 @pmo 发一次只读检查请求，确认它读取 `SKILL.md` 并通过身份门禁；不要在验证阶段创建项目或推送。

## 7. 常见故障

| 症状 | 处理 |
|---|---|
| `未找到 @pmo Bot` | 运行 `sync_pmo_setup.py --apply`，或按第 4 节手动创建 `slug=pmo` 的 Bot。 |
| `不是活动的 @pmo 顶层线程` | 确认 `enabled=true`；确认是从 @pmo 的 DM 或真实 `alma bot ask pmo` 委派线程调用，而不是普通终端/Worker。 |
| `仅允许 @pmo 在当前 Alma 工具调用内写入` | 不要在普通 shell 直接运行写命令；由 @pmo 在顶层 Alma 工具调用中执行，状态查询用 `status`。 |
| `PMO 委派已结束或身份不符` / `无法核实 PMO 当前工具调用` | 先核对 `thread info` 的 `personalRun` 与 `personal run` 是否仍为 `running`。@alma dispatch 结束或预算结束即委派 done（`personalRun status != running`），此时 @pmo 写命令被拒是正确保护，不代表项目交付；续做需 @alma 重新委派或 @pmo 私聊 DM。项目交付状态以 `status`/`recover` 的 Run、独立评审 PASS 回执和集成头为准（Run finish + 独立评审 PASS + 集成到集成分支）。若委派仍在运行，再核对最新页当前顶层 assistant 消息中是否有匹配的活跃 `tool-Bash`；不要放宽门禁。 |
| 只有 `SKILL.md`，脚本报错找不到 | 重新复制完整 `alma-pmo/` 目录，保留 `manifest.json`、`scripts/` 与 `references/`。 |
| @alma 不知道要调用 @pmo | 运行 `sync_pmo_setup.py --check`；检查 `~/.config/alma/SOUL.md` 是否有带标记的 `alma bot ask pmo` 路由块。 |
| 升级后 Bot 行为仍是旧提示词 | 执行 `sync_pmo_setup.py --apply`；Bot SOUL 是快照，不会随 Skill 文件自动改写。 |
| 全局 SOUL 已有旧路由段，脚本报 `legacy` | 按第 5 节做一次标记块迁移；之后即可自动同步。 |

## 8. 维护约定

- **Bot 提示词唯一来源**：`references/pmo-soul.md`。本机希望定制时，修改该模板（或维护自己的 Skill 分支）后再 `--apply`，不要只编辑 `bots/<id>/SOUL.md` 造成下次更新漂移。
- Bot 的模型、预算等实例设置由各机自行通过 `alma bot update` 或 Alma UI 管理，与 Skill 无关。
- 项目状态永远属于项目目录：`~/AlmaProjects/<项目>/...`；更新 Skill、Bot SOUL 或路由块都不能触碰这些项目数据和旧 schema 2 项目。
- 每个 Alma 的 `bot_...` ID、`dmThreadId`、SOUL 路径都不同，任何文档、脚本和路由都不要硬编码本机 ID。
