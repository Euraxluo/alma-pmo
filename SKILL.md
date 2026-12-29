---
name: alma-pmo
description: "alma-pmo（@pmo，slug=pmo 的唯一项目管理 Bot）：含零启动配置与升级同步、项目创建、多仓开发、看板与工作树、评审、EVIDENCE 验收、恢复与交付。"
---

# alma-pmo V3

用户只需说业务需求。入口 @alma 只委派一次：`alma bot ask pmo --title "项目简称" "用户原话及已知位置"`。已有委派跟进原执行，状态查询只读。项目管理写入仅由 @pmo 本人使用当前顶层 Alma Bash 调用下述入口，不回派自己。普通终端、Worker、Subagent 不代管项目。

@pmo 只做项目管理：不写产品代码，不驱动 Chrome/CDP，不启动验收服务，不内置探针。需要接口/页面实测时，由实现 Run 或独立评审 Run 使用 Alma 原生 `alma browser`、`alma iab`、`alma preview` 或既有浏览器/HTTP 工具完成并提交证据；@pmo 只核对证据契约、冻结 SHA、独立会话和变更范围。无身份、缺授权或工具异常就保留现场并回报，禁止伪造上下文、操作数据库、手写索引、直接用原生看板命令修卡或绕过门禁。

## alma-pmo 是什么与零启动配置

- **alma-pmo**（PMO = Project Management Officer）。在本 Skill 里特指 Alma 中的一个 personal Bot，**slug 必须是 `pmo`**。@pmo 是项目管理的唯一写入者，不是 @alma，不是 Coding Agent，也不是旧的 `alma agent` 自定义角色。
- 三块配置互相独立：
  1. **本 Skill**：`~/.config/alma/skills/alma-pmo/`，定义项目合同、流程与脚本。
  2. **@pmo Bot**：身份、SOUL、启用状态和 Bash 调用能力；`native.require_pmo()` 通过 `alma bot show pmo` 校验 slug、启用状态与顶层工具调用。
  3. **全局 @alma 路由**：`~/.config/alma/SOUL.md` 中的项目请求段，负责把项目任务首次交给 `alma bot ask pmo`。
- 全新 Alma 或其他机器首次接入：把本目录**完整**放到 `~/.config/alma/skills/alma-pmo/`（必须含 `manifest.json`、`scripts/` 与 `references/`），按 [`references/pmo-setup.md`](references/pmo-setup.md) 执行 `scripts/sync_pmo_setup.py --apply`；它创建/启用 `slug=pmo` 的 Bot、加载 [`references/pmo-soul.md`](references/pmo-soul.md)，并把 [`references/alma-routing.md`](references/alma-routing.md) 的标记块并入全局 SOUL。
- Bot 的默认显示名为 `alma-pmo`，但 slug 必须为 `pmo`；实际的 `bot_...` ID、`dmThreadId` 和 SOUL 路径由每个 Alma 实例自动生成，**禁止硬编码本机 Bot ID**。
- **Skill 更新**：版本与默认 Bot 字段在 `manifest.json`；`references/pmo-soul.md` 是 Bot 提示词唯一来源，`references/alma-routing.md` 是全局路由唯一来源。替换 Skill 目录后执行 `scripts/sync_pmo_setup.py --apply`，再用 `--check` 确认无漂移；脚本幂等，不触碰项目数据、Bot ID、模型/预算或全局 SOUL 其他段落。版本号变更后须在主检出执行 `--apply` 再 `--check`；执行 Run 不得对真实 HOME 做 apply，只能用临时 HOME 验证。旧版未标记路由需按 `pmo-setup.md` 做一次迁移。
- 本节供安装者、@alma 或维护者阅读；@pmo 运行项目时不要创建、修改或重配自己、其他 Bot 或全局 SOUL。

## 项目关联判定

- @alma 按全局路由先分诊，@pmo 收到委派后再最终核验；当前聊天目录（尤其 Default workspace）不算项目线索。判定依据：用户文字点名的项目/路径/仓库、当前线程所属的非 Default Project，以及 `alma project list` / `alma project show`、`~/AlmaProjects`、主看板和 `.alma/project-runtime.json` 的查重结果。
- **无任何关联**：Default/普通聊天且文字未点名项目、路径或仓库。若需求是新建/做一个项目、前后端 demo 或独立工具，100% 新建项目，默认 `~/AlmaProjects/<短名>`；不要求用户先建 Project，也不反问“关联哪个项目”。若意图是修改但无线索，先只读查重，查不到再问一句。
- **部分关联/多候选**：只给部分项目名、仓库名、路径，或命中多个 Project。唯一匹配才复用；多个候选或信息不足时列候选等用户确认，禁止猜；需求明确点到哪些项目就只处理这些，不扩到无关项目；跨项目时按各自 Project、看板和 runtime 分别核对。
- **明确关联已有项目**：文字点名项目/路径/仓库，或当前线程属于非 Default Project。解析出既有 Project ID、根目录、主看板和 `.alma/project-runtime.json` 并复用原项目，不重复 init/create；文字点名优先于当前线程归属，冲突先澄清。旧项目及 schema 2 仅只读，不重建、不迁移。
- 全局进展按本目录 `references/portfolio.md` 巡检。每个新项目一张手动主看板（`parallel=0`，`follow` 关闭），不 gather。
- 一个 Project 可有多个仓库、长期或临时控制线程和编码会话。`api`、`web` 是逻辑别名，物理仓库加项目短名前缀。Herdr Workspace 按机器与仓库定位，Folder 是仓库目录；卡片“工作区或文件夹”是启动目标；Group 是功能视觉分组，Tab 内有 Pane；Session 是模型上下文。Git 身份按 worktree、cwd、分支、提交确定，不能按标题、where 或 Group 猜。同仓折叠正常。
- 一个可独立验收的仓库任务一张交付主卡，功能前缀跨仓共用。Run 是一次正式执行，不等于聊天轮次；同任务可以连续复用原 Session 和树。独立评审绑定旧候选、单独一张关联卡、不同 Session 和 Worktree，不计作交付。一个工作树最多一个 Writer。Plan 只表达依赖和反馈；需要时 claim、submit、review、resolve、archive，记录对应任务号，Plan 未放行不启动后继任务。

## 吞吐模式与切换

- **一般吞吐（默认）**：没有明确最大吞吐要求，且同一波次可并行的独立任务 ≤ 2（如 API + Web）或只有一条依赖链。默认 1 Writer/任务、最多 2 路独立任务；用 `--mode single`，不启用 Swarm/Legion 批量并发。
- **最大吞吐**：用户明确要求“最大吞吐/全速/尽量并行/压缩周期”，或拆解后同一波次有 ≥ 3 个可独立验收且可并行的任务/切片，且容量、预算、速率允许。独立任务用 `--mode parallel` 批量 `start`，可按任务用 Swarm/Legion；动态并发上限 `min(128, 可并行任务数, 系统容量, 预算/速率限额)`，不凑数。
- @alma 不自行决定并发，只把用户明确的吞吐偏好原样带给 @pmo；@pmo 在拆完任务和依赖后决定初始模式，每个新波次或新需求批次开始前复评一次；已运行任务不打断，切换从下一批派工生效。
- 自动升级：满足最大吞吐条件即切换。自动降级：同一波次可并行任务 ≤ 2、依赖压成单链，或有效并发上限为 1 时回一般吞吐。用户中途明确指定“最大吞吐/低并发/单线程”时优先，作用于未派发任务。
- 每次回报注明当前模式、实际并发上限和触发/降级原因；两种模式共用同一套授权边界、EVIDENCE、冻结 SHA、独立评审和每仓 ff-only 集成点，不得为吞吐降低门禁。

## 唯一入口

每次使用绝对路径，先确认实际参数，不把示例当固定任务。尽量一条 Bash 一次操作，保留真实退出码，不把 curl 或 jq 的成功当作派工成功。

~~~bash
PM=~/.config/alma/skills/alma-pmo/scripts/create_project_bundle.sh
ROOT=~/AlmaProjects/<短名>
"$PM" --path "$ROOT" init --name "项目全名" --repos api,web
# 纳管已有仓库或 worktree：--repos "app=/abs/path/to/repo"（普通检出或 linked worktree 均可）
"$PM" --path "$ROOT" status
~~~

下列命令都接在同一个入口的 `--path` 后。单仓通常 `--repos app`；`alias=/abs/path` 可把用户已有的仓库/worktree 登记进项目（根检出允许有未提交改动，但 `--scope` 不得与之重叠——**含被 .gitignore 忽略的本地文件**，否则 ff 会静默覆盖且无法找回；执行者对 ignored 路径 `git add -f` 会在冻结时被拒。集成走该仓当前分支的 ff-only。用户在根检出上自行 commit、或同仓其他任务 `finish --integrate` 推进集成分支，都会让锚点过期，`status` 会报 drift 指引用 `rebase --run` 重锚。PMO 仅支持大小写不敏感文件系统或大小写一致的仓库；任务树与根检出须在同一文件系统。）。新建项目由 @pmo 自行 init；开发前固定接口、端口、需求、可修改相对文件和验收方法。由 Coding Agent 写产品代码，不让用户手动建项目。独立任务可分别 `start --mode parallel`；不要重复派发。

~~~text
card --task F001.T01 --repo api --title "订单接口 · Order API" --brief "原始需求（可含「验收」段）" --scope server.py --scope tests --gate http
start --task F001.T01 --repo api --title "订单接口 · Order API" --brief "业务、契约、自测、实测证据" --scope server.py --scope tests --mode parallel --gate http
start --task F001.T02 --repo web --title "订单页面 · Order Page" --brief "接口、交互、关键状态与证据" --scope index.html --mode parallel --gate browser
start --task F002.T01 --repo app --kind test --title "只读检查 · Read-only Check" --brief "命令和结论"
~~~

- `card`（别名 `intake`）只建 To do 卡并登记任务，卡体写入「原始需求 / 验收 / 仓库 / 范围 / 验收证据」5 节，`## Run` 留空；之后用同一 `--task/--repo/--title` `start` 即复用该卡，派工后 Run 追加进 `## Run`。直接 `start` 的卡由同一函数生成完整 6 节。
bind --task F009.T01 --pane hc:t13d [--run-id R0024]   # 已运行的 chat 接管已建卡：只登记，不重发、不 board run
start --dry-run --task F001.T01 --repo api --title "订单接口 · Order API" --brief "…" --scope server.py [--copy]   # 只读预览；card --dry-run 同理
status [--task F001.T01 | --run R0001]
recover [--task F001.T01] [--run R0001] [--project]   # 只读恢复视图：卡/Run/回执/锁/集成头 + nextSteps、resumeCommand；不写索引、普通终端可用（--project 仅为兼容 flag）
migrate-board --from <旧看板ID>   # 写命令：把旧看板仍存在的卡复制到当前主看板 todo 列（同标题跳过、不改旧板、不登记任务，之后用 card --card 登记）
sync --run R0001
sync --run R0001 --reopen
sync --run R0001 --remind
continue --run R0001 --brief "同任务下一轮；回报本次命令和实测"
review --run R0001 --brief "本轮冻结提交独立只读验收：接口、关键行为、错误场景和 EVIDENCE"
reject --run R0003 --head <完整候选SHA> --evidence "独立评审失败项和实际结果"
rework --run R0001 --brief "按退回项修正，提交新版本，重新实测"
review --run R0004 --brief "按新候选重新独立验证原要求和退回项"
finish --run R0005 --head <完整新SHA> --evidence "独立评审和证据契约通过"
finish --run R0004 --head <同一完整新SHA> --evidence "评审、证据、范围及授权" --integrate
rebase --run R0001   # 外部仓：锚点过期后重锚——两种情形：用户在根检出自行 commit；同仓其他任务 finish --integrate 推进了集成分支。前置：原执行已停、无活动评审、scope 内无脏；冲突自动 abort 保留原状；成功后旧回执作废必须重新 review
cancel --run R0006 --reason "用户取消原因"
~~~

- **卡体分节契约**（`card` 建卡与 `start` 派工共用同一生成函数，顺序固定）：`## 原始需求` / `## 验收` / `## 仓库` / `## 范围` / `## 验收证据`（写 `gate=` 类型）/ `## Run`。`card` 建卡时写前 5 节，`## Run` 留待派工；`start` 派工成功后把 Run ID、分支、工作树、会话追加进 `## Run`（已含该 Run ID 则不重复），intake 卡另追加 `## 派工说明`，原始需求保持建卡原文。派工消息头部由同一函数生成，硬边界、工作树/基线和回执格式在其后。
- 不预设 Run ID，始终取返回值。写入必须按实际范围给 `--scope` 相对文件或目录，可重复；整仓明确授权才用 `.`。
- `--gate` 只声明独立评审必须提交的验收证据类型，不代表 PMO 执行探针：`git`=代码/提交；`http`=真实接口响应；`browser`=真实页面交互。`--kind docs` 或非服务工作用 `git`；API 用 `http`；页面用 `browser`。不能为省事减弱验收。
- 每卡自动要求最终回执：首行 `PMO Rxxxx PASS|FAIL <完整HEAD>`，次行起列实际命令、结果、变更范围和缺口。`--evidence` 是 PMO 补充说明，不能代替真实回执。验收前不要归档。

## 先建卡，再准备环境

- 任何需求进入 PMO 的第一步是**在项目主看板建交付卡**（To do），把原始需求、验收标准、已知仓库/位置写进卡；workspace、worktree、Run 都是后续步骤，不能让环境准备阻塞需求可见性。看板 0 卡而 PMO 在做 worktree，属于顺序错误。
- 卡是恢复锚点：PMO 会话丢失、机器重启或 Agent 中断时，`project-runtime.json` + 看板卡仍在。重新打开 PMO 会话先 `status`，再对原卡 `sync`，不要重复建卡/重复派工；卡还没建就先建卡。
- 看板名和卡片标题统一用「中文 + 英文」（例如「卡片回调中继加固 · Card Relay Hardening」），便于用户在中英文环境里都能认出。
- **命名规则（脚本硬校验，不满足即拒绝）**：`init --name`、`card --title`、`start --title` 必须同时含中文字符和英文字母，纯中文、纯英文或只有数字都会被拒，报错形如 `--title 无效：名称须同时含中文和英文字母，形如「中文 · English」`。推荐写法「中文 · English」，例如 `--title "看板命名模板 · Card Naming"`；`[F001.T01]` 任务前缀由脚本自动加。`card` 建卡后用 `start` 复用时，`--title` 须与建卡时完全一致（已有校验，不变）。
- PMO 会话是控制线程，不一定显示为看板卡；看板显示的是交付卡。用户找不到 PMO 会话时，用 `alma thread search` 按标题找，卡在项目看板上。

### 运行中 chat 接管与 gather 边界

- 主看板是**手动看板**（`parallel=0`、`follow` 关）：卡由 `card` 建、由 `start` 派工，Alma 不自动跑卡。**禁止 `alma board gather`**：它会把全机所有无卡 agent chat（含其他项目）在本看板建卡，并向每个 chat 发「填卡」消息，污染本看板、打断别的项目会话；`gather` 没有「只收本项目」的范围参数，不能靠参数收窄，只能不用。
- 已运行的 herdr chat 要纳入 PMO 跟进（用户先手动开了 chat 做该任务，或 `start` 中断后 chat 已在跑），**不要 `alma board run <card> --pane P`**：它只接 free chat，且会把派工消息重发一遍；也不要 `alma board send`（同样会发消息）。用 `bind` 只登记、不发消息：

~~~bash
"$PM" --path "$ROOT" bind --task F009.T01 --pane hc:t13d [--run-id R0024] [--scope scripts] [--worktree /abs/tree]
~~~

  前置：任务已 `card` 登记（手工建的卡先 `card --card <卡ID>` 登记）、该卡无活动 Run、该 pane 没被别的 Run/卡占用、该 chat 的 Git 根在本项目 `.worktrees/<alias>/<树>` 下。脚本从 herdr 读 pane/cwd/agent/agentSessionId，branch 从该树读，base=integrationBase=该树 HEAD 与集成分支的 merge-base，登记 `kind=implement、writer=true、state=running、stage=attached、boundBy=bind`，并用 `board edit` 把卡的 cwd/workspace/agent 与 Run 行对齐到该 chat；不重发任务、不建树、不 `board run`。之后 `status/sync/review/finish` 对 bind 来的 Run 与 start 来的一视同仁；执行者停工后 `sync --run ID --reopen` 进 Review（Alma 无「把已运行 pane 挂到卡」的原生接口，bind 的卡在看板上停在 To do，`status` 按 doing 处理，以 `status` 输出为准）。
- 误 gather 后的清理（只删本项目看板上的无关卡，不动其他项目）：
  1. `alma board show <boardId> --json` 列出全部卡，对照 `status` 的 `tasks`/`errors`（「未登记卡片」即候选）和卡 `cwd`/`chat.paneId`，挑出不属于本项目任务的卡（cwd 不在本项目仓或 `.worktrees` 下、标题不带本项目任务前缀）。
  2. 逐张 `alma board card <卡ID>` 核对后 `alma board rm <卡ID>`；已被 gather 发出填卡消息的 chat 不再追加消息，由其原会话自行忽略。
  3. 不要 `alma board delete`、不要动其他项目的看板、不要归档/关闭被 gather 打断的 chat；清理完再 `status` 确认 `errors` 无「未登记卡片」。

### 派工前预览与 worktree 守卫

- **先 dry-run 再 start**：`start --dry-run …`（参数与真实 start 完全一致）跑完全部只读前置后输出 dryRun 报告：将复用/新建的卡、预估 Run ID、工作树路径、分支、base/integrationBase、scope 命中的脏路径（含 ignored 与同仓其他树）、是否建议 `--copy`、`--copy` 将复制的路径+sha256、workspace 目标、gate/agent 与租约归属。它不写索引、不建树、不建卡、不取租约，普通终端也能用（与 `status` 一样豁免 `require_pmo`）；`card --dry-run` 同理预览将建卡标题、卡体前 5 节与同编号卡冲突。
- **`git worktree add` 被 herdr 守卫拦截**（报错含 herdr/guard/protected/refus）时，PMO 报错会明确「这是 herdr 对 worktree 的守卫拦截，不是 git 错误」，Run 保留在 `stage=reserved`，不会重复建树。解除方法三选一：① 在 herdr 中为该 workspace 允许 worktree add，然后重试**同一条** start 命令续接；② 在允许的终端按报错给出的命令手工建好任务树，再重试同一 start（直接复用该树）；③ 已在该任务树上运行的 chat 用 `bind --task … --pane <pane> --worktree <树>` 登记接管。
- 不要绕过守卫直接在根检出操作，也不要换目录/改路径重试；非守卫类 git 错误原样透传，按 git 错误处理。
- **`--copy` 降级**（仅首次 `start` 可用）：当 `--scope` 与根检出未提交改动重叠、且用户暂时不能提交这些改动时，`start --copy` 把重叠路径的**工作区当前内容**（非 HEAD 版本）复制进任务树，并在 Run 的 `copiedPaths` 记录 `path + sha256`（来源 `root-workspace`）；执行者在其上继续改并提交。`finish --integrate` 时对这些路径 stash → ff → pop：用户中途又改了同一文件（sha 与记录不符）则拒绝集成；pop 冲突则保留 `stash@{0}` 并报错指引（接受任务版本：`git reset -q -- <f> && git checkout -- <f> && git stash drop`；要保留自己的改动则手工合并后 `git stash drop`）；此时 ff 已完成，处理后重试同一条 `finish` 直接结算。不带 `--copy` 行为不变（仍拒绝）。

## 验收证据契约

- `gate` 为 `http` 或 `browser` 时，Run 的最终回执除首行外必须单独一行以 `EVIDENCE:` 开头，用 `|` 分隔 `key=value`，且包含 `gate`、`result`、`method`、`target`、`checks`、`errors`。`gate` 必须与任务一致，`result` 必须与首行 PASS/FAIL 一致，`method` 写实际工具或命令，`target` 写真实入口的 `http://127.0.0.1:<显式端口>/<路径>`，`checks` 写实际步骤与结果，`errors` 写 `0`/`none` 或具体错误。
- 示例：

~~~text
EVIDENCE: gate=http | result=PASS | method=curl | target=http://127.0.0.1:4701/api/count | checks=GET 200 count=0；POST x2 -> 1,2；重启后仍为2 | errors=0
EVIDENCE: gate=browser | result=PASS | method=alma browser | target=http://127.0.0.1:4702/ | checks=初始0；点击 #inc -> 1；刷新仍为1；无 console error | errors=0
~~~

- 实现与评审只在当前任务树或系统临时副本中实测，只监听 `127.0.0.1`；测试结束自行停止本轮进程/浏览器页面并清理自己的临时文件。禁止修改或清理主仓运行态、按端口清场、关闭他人浏览器、写全局记忆。
- `review`/`finish` 对非 git 的 PASS 强制校验 EVIDENCE：缺失、字段不全、`result/gate` 不一致或 `target` 不是显式端口的 `127.0.0.1` URL 都失败。可先 `sync --remind` 让原执行补正回执；也可对证据契约不合规的 PASS 评审执行 `reject`（`rejectBasis=invalid-evidence`）再返工；真实 FAIL 直接 `reject`。
- 前后端分离：API 独立评审 `finish` 后，`finish` 实现并 `--integrate` 快进 API 仓的集成分支；页面评审再以该已集成 API 基线联调，并在 `checks` 写明 API SHA 或行为证据。集成是同一冻结 SHA 的 ff-only 快进，不再要求 PMO 再跑一次 `probe --main`；如需验证真实部署或持续预览，另起验证 Run 用原生浏览器/预览能力完成。
- 交付时只能报告实际证据对应的版本、已验证行为、地址是否仍在监听和未验证项；不能把已停止的临时地址当可访问预览。

## 恢复、团队与边界

- **委派 done 不等于项目交付**：@alma 的 dispatch 结束或预算结束导致 `personalRun status != running` 时，`require_pmo()` 拒绝 @pmo 写命令是正确保护，不代表交付完成；续做需 @alma 重新委派或由用户 @pmo 私聊 DM。项目交付状态以 `status`/`recover` 的 Run、独立评审 PASS 回执与集成头为准（Run finish + 独立评审 PASS + 集成到集成分支），不得因委派 done 放宽写入门禁。
- 执行后分段等，先 `status`，再按 Run `sync`。`status`/`recover` 输出 `resumeCommand`（`alma://thread/<控制线程ID>`）与 `controlThread`；用户追问「继续 X 项目」时 @alma 按 [`references/alma-routing.md`](references/alma-routing.md) 路由回原控制线程（`alma thread notify`），不新开 PMO 会话。Doing 长时间无进展、卡停但 Agent 未完、身份不一致时先查原 Pane，不能因 idle 就完成。发生中断只重试完全相同管理命令；出现待确认的外部操作先查原卡，不另派。仅原会话已停且缺回执可 `sync --run ID --remind` 补证一次；卡被提前移到 Done 或 Doing 停滞时，核实原会话回执后 `sync --run ID --reopen` 只恢复 Review，不算通过。普通追问不另建 Run。
- 评审失败先 reject 评审 Run，再 rework 原实现 Run，保留原 SHA，禁止用新业务编号躲避。连续三次失败先阻塞，分析新策略再 rework 加 `--resolution`。评审成功先 finish 评审，再以固定 SHA 按授权快进登记的集成分支。外部仓 `rebase --run` 重锚后候选 SHA 已变，旧回执作废，必须重新 `review`。`finish --integrate` 前会再查一次 scope∩dirty（含 ignored 与同仓其他树），根检出命中则拒绝且 pending 自动撤回，可直接重试。无回执、证据不合规、未验收、失败、被替代、取消、部分仓通过都不等于功能交付。取消先处理关联评审；`cancelPending` 不是已取消，先核实实际停止再重试 cancel；保留未提交变更和树。
- 归档回读不等于恢复成功。live、已归档、仅 shell、离线、丢失与冲突分开。只剩缓存不能冒充原会话，不能强制改 Session 标识或使用他人的 Pane。
- `--mode single|parallel` 是调度；`--executor direct|swarm|legion` 是执行方式，默认 direct。一个 Run 只用一种。Lead 只协调，不重复启动。Subagent 只向父调用回报。团队由卡片里的唯一协调会话使用原生技能派发，必须在回收会话前 `sync --run ID --team <真实 sw_ 或 op_ ID>`；Swarm Message Board、Legion Operation Board 不是 Kanban。
- Swarm 加 `--executor swarm --members author,scout`，成员使用本任务 cwd，最多首位成员按允许范围写入。成员逐一发 `@coordinator [done]` 验证结果，协调者最后结算。写入仍需独立评审。Legion 仅 `--kind test --executor legion --squad sq_实际值 --members 名称1,名称2`；显式本机任务，先查实际 Base、目录、成员，不能 auto 或远端回退；不得代用户确认，不得用手动 stop 冒充 won。缺实际成员、报告、轮次或 debrief 不得结单。
- 不写全局记忆或项目外长期资料；不读取或打印凭据。禁止全局关闭浏览器、按端口清场或停止其他任务的服务。只处理本轮有身份记录的资源，证据另存，禁止清理历史工作树。对外发送、删除、发布、推送另按授权。不要将模拟结果宣称为原生实测。
