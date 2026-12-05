# mema-twin（迷码分身）

> **English summary below.** 本文档以中文为主，顶部提供英文摘要。

个人分身：把用户在工作产物（PPT、文档、汇报、设计……）中反复体现的偏好、规则、
结构习惯沉淀为按工作性质分维度的记忆，再编译成**版本化、可溯源的 persona prompt**，
在开工前注入给 Agent——让 Agent 的产出越来越像用户本人。

## English Summary

mema-twin is a personal work twin with its own preference store (self-contained
since v0.5.0, no mema dependency in the default form). It extracts reusable work
preferences (style, structure, wording, pre-flight checklists) into
dimension-tagged evidence with full text, compiles them into versioned persona
prompts per work type (33 work types / 9 audiences / 8 purposes in v1), and serves
the active prompt to agents before they start a piece of work. Preferences and
compiled prompts both live in twin's own SQLite (prompts also mirrored to files
for fallback and human review).

## 工作原理

```
工作产出/修改 ──twin.write(三字段强制归一)──▶ twin_evidence 偏好正文（带维度标签，自持 twin.sqlite3）
                                                    │
                              compile：取素材包 ────┘    ← 夜间定时任务/手动触发，Agent 提示
                                │
                                ▼
                  当前会话模型编译（建议强模型）
                                │
                                ▼
              twin.submit ──▶ twin.sqlite3 版本表 ──▶ prompts/ 文件镜像（降级+可视化）
                                │
                                ▼
        开工前 twin.get ──▶ 注入 plan / 执行流（严格按分身 prompt 执行）
```

设计要点（详见 `~/ZCodeProject/docs/mema-avatar-design-2026-09-02.md`）：

- **Agent 抽象、产品归一（v0.3.8 归一门）**：三字段（工作性质/受众/用途）未命中
  清单即**整笔打回**（错误附动态清单——从 DB 实时读，治理追加/自建码立刻可见）并落
  pending 裁定票据，Agent **必须问用户**：归一到已有值（resolve map，原值进别名表、
  同一说法终身只问一次）或创建新值（resolve canonicalize，新码即刻入列）。无 other
  杂项桶——真长尾走 canonicalize 立新码。设计公理：阻断只配灾难拦截（验证门）与数据
  入口正确性（归一门），质量类提议交互一律砍。（v0.3.0 移除 embed 近邻档：语义选码
  由 LLM 对清单完成即可。）
- **偏好本体自持（v0.5.0 拆分）**：偏好正文存 twin 自有 `twin.sqlite3` 的
  `twin_evidence.content`（正文与维度标签同库，compile 直接本地取材，无外部
  依赖），不再写 mema（mema-twin 桶退役中）；写时词法去重——同 work_type 内容
  完全相同返回 `ok + duplicate=true`（幂等成功，勿重试）；枚举注册表、待裁长尾、
  prompt 版本同库不变。
- **DB 为准、文件镜像降级**：`prompts/<work_type>/vN.md` + `active.md`；
  交付稿在 task_submit 时落 `deliverables/task-N.md`。画像人级全局，本地无 workspace 维度。
- **编译执行者＝宿主 Agent**（twin 不自配模型）：compile 返回素材包，会话模型编译后
  submit 回库，版本记录来源 memory ids 与编译模型。建议在强模型会话中执行编译。
- **交付任务流（机制改造自 plan-mode；v0.3.8 删评审环）**：`planning → submitted
  （终态）` / superseded——task_submit 即交付收口并落盘审计文件，无评审环（评审
  verdict 无下游消费者，用户反馈走对话 → twin.write 主路径；判据：换一个需求、或换一个
  项目仍适用、且非项目特有约定的写法才沉淀，业务口径不沉淀，项目特有的长期做事规矩走 write(scope="project")（v0.9））；task_resume（仅
  planning）恢复 todos 续作、task_revise（仅 submitted）返工记 lineage；
  task_start / task_resume / task_revise 即 persona prompt 注入点
  （v0.4.8 起 revise 链路同款注入 persona/未编译增补/受众画像/个人偏好层/项目规矩/playbook——项目规矩 v0.9）。
- **定时任务挂 Agent 端（单一夜间编译任务）**：twin 自身不起调度；status 里的
  scan_notice 提醒 Agent 征询用户后在宿主平台建夜间 persona 编译任务（每天：吸收未编译
  偏好、作废条款重编、受众画像重抽象）。v0.6.1 起提醒为**积压驱动**：存在待编译积压
  （未编译偏好/条款待重编/画像待重抽象/经验待评估）且超过 3 天未落版消化才提醒
  （积压明细随 backlog 字段在场），消化即自消失；夜间任务会话领走的章当晚由
  task_evaluate(origin=scheduled) 清除，白天人类会话重新可见。
- **新偏好即时生效**：task_start/task_resume 注入 persona 时同步携带该工作性质的
  未编译偏好增补（persona_supplement，冲突以增补为准，上限 10 条）；夜间定时任务把
  增补自动编译进新版本。（v0.3.8 删双跑提议：rollback 免费且可逆，事前确认无价值。）
- **夜间编译验证门（瘦身版）**：夜间（`origin=scheduled`）落版前过确定性检查——只拦灾难
  形态：素材回声（复述素材包标记，标题类子串 + 节标题行首匹配；active 旧版含同标记时
  沿袭降级为警告防自锁）与分区标题（ATX 零标题即畸形稿），未过拒绝落版（validation_failed，
  active 不变、证据未消耗、次晚自动重试）；**空转阻尼**：提交不含任何新证据且非 stale
  触发时拒绝（no_new_evidence，防版本号空转）；证据未全覆盖（类型=
  在世证据超集、画像=集合相等）与交互式违规只警告不拦。连续被拒不落版累计于 status 的
  `nightly_rejected`（成功落版即清）——持续被拒与空转闭环的唯一出口信号。工具参数残留
  与链接只提醒不拦（v0.7.1：submit 响应 warnings 的「工具条款残留/工具条款提醒」
  两提醒，两种来源照常落版）。
- **全量投影编译**：compile 素材为该类型**全部在世证据**（不分编译状态，排除作废）——
  每版从头重编，弱底稿不遗传、证据库是唯一事实源；配套编译规则三件套：含义稳定表达自由
  （证据未动的规则不得变含义，合并/条件化/重组自由）、硬预算（类型 10000 字符/70 条、
  画像 4000/40，超限强制合并淘汰并写明依据；v0.9.3 起溯源标注不计入预算，
  注入面自动剥除）、变更分级记录（v0.9.2 走 submit 的
  changelog_md 独立列不进正文：语义变更须归因证据 id 或预算；旧契约写在正文文末的
  节由 submit 自动并轨）；v0.3.9 增简练优先（最小可执行表述，禁为省字符抽象掉动作/条件/例外）与素材包
  受众/用途维度标签。status 附带各版本体积曲线（size_chars，v0.9.2 起为纯注入面，
  v0.9.3 起按剥除溯源标注后的长度计，历史数值同步重算无断点）与
  active 超预算标记。
  证据正文与索引同库自持；`twin.sqlite3` 是偏好唯一副本（备份见下文「备份」节，
  迁移 JSONL 冷备可经 import 重建）——不做 find 语义兜底召回（v0.3.9 退役：可能
  召回不相干记忆属伪造素材）。
- **冲突/重复防线（v0.5.0）**：重复底线=写时词法去重——同 work_type 内容完全相同
  返回 `ok + duplicate=true`（幂等成功，勿重试；近似/语义重复不检测）；`void` 动作
  作废证据（行级、全链路排除、不可逆）；曾入编译的证据被作废触发 `persona_stale`
  夜间自动重编，受众侧经 audience_stale 计数差重抽象；素材包常驻「已作废条款」节
  防旧版参考带回作废条款。status 附 open_tasks 治理计数。
- **同域 fallback 注入（v0.4.5，#956 F4 拍板；0.7.2 起分两档）**：该工种尚无专属
  persona 时按有无在世证据分档——有在世证据：task_start/task_resume 注入同域最成熟
  工种（活证据最多，tie-break 版本→code）的 persona 全文垫底 + 其余同域候选各一行
  摘要 + 降级声明（格式结构可参考、有权威来源以权威为准、内容业务规则不适用）；零证据
  新工种：不注全文（同域模板口径可能不适用），只回 `fallback_pointer` 指针 +
  `fallback_persona_note`（含 donor 实名与 get 指路）。专属 persona 落版（含 mirror
  降级读到）自动退出。三层注入链自洽：受众层迁口径 → 域层借格式结构 →
  工种层专属。custom 码按 domain 判定（canonicalize 入口归一空白）。
- **执行计划层（v0.4）**：建档任务默认走计划（两档路由：无重复执行价值的一次性事务
  才豁免建档，既已建档必须 `plan_set` 后动手）——plan_set 落 `twin_plan_steps` 六态
  步骤（pending/in_progress/done/failed/blocked/skipped；done∪skipped=闭环）与
  open_questions，直接放行无审批门；to=in_progress 过三门（blocking 疑问 → 依赖
  （依赖满足=done∪skipped）→ 单一 in_progress）；pending 直跳 done/failed 自动标
  backfilled（允许补打卡，审计可见）；failed 必带 reflection（服务端硬门）。收口门：
  task_submit 建档任务未闭环步骤整笔打回（附 open_steps 清单），闭环后 outcome=success
  落任务行；task_close 显式关闭时未闭环步骤批量 skipped(reason=closed)。plan_revise
  支持 remove/update/add/answers 四类修订单次提交（固定顺序执行），answers 写回
  open_questions 解锁 blocking；task_resume/task_revise 深拷贝未完结步骤到新 task_id
  （origin_step_id 溯源、depends_on 重映射，旧代已终结依赖剥除）。中断续作历史
  （transitions）只增不删。
- **执行经验 playbook 闭环（v0.4）**：任务闭环后夜间任务 `task_evaluate` 按水位
  （twin_meta 单调推进）打包执行记录（reflection/tool_log/步骤路径）出素材包 → 会话
  模型提炼 playbook（per work_type，独立表 `twin_playbooks`，与 persona 版本互不相扰）
  → `playbook_submit` 落版（`playbooks/<key>/` 镜像；origin=scheduled 过验证门：素材
  回声 G1/无标题 G2/溯源校验/空转阻尼，交互式只警告）；task_start/task_resume 注入
  active playbook（work_type 两级回退到 global，0.7.6 起响应 `playbook_key`
  标注实际来源、回退时 note 明示「global 通用」）——**连续性分级**：同一宿主
  （last_used_client）重复使用只轻注入全文+近期验证提示，换宿主重注入并要求
  `available_tools`（下次 task_start 传，服务端逐条比对工具面板回 `tool_gap`）；
  playbook 话术 v0.8.1 定版：与任务目标重叠条目（对照目的段）的首选路径是默认
  执行路径，偏离仅限三情形（目的段不匹配 / 环境事实冲突 / 用户当次明确指示——按指示走）且须 tool_log 留痕，
  按 playbook 执行失败不追责（先走条目内降级链）。`playbook_rollback` 同
  persona rollback 语义。
- **升级提示（v0.4）**：daemon 线程每 24h 拉 GitHub（raw + API 双通道）比对 pyproject
  版本，`twin_notices` 随 ok 响应携带（update_available 7 天/版本抑制；post_upgrade
  首装建基线不发）；版本单源 importlib.metadata（回落仓库 pyproject）。env
  `MEMA_TWIN_UPDATE_CHECK=0` 关闭。

## 工具（单工具动作式）

`twin(action, data)`，动作：

| 动作 | 说明 |
|------|------|
| `write` | 沉淀一条工作偏好。必填 content/work_type/audience/purpose（未命中清单整笔打回+动态清单+裁定票据，问用户 map/canonicalize 后重试）；任务流内沉淀可传 `task_id`——缺省维度沿用该任务的三维度（scope=audience 时不继承 work_type；显式传入优先，响应 `dims_inherited` 列出继承项）；对某受众的通用偏好传 `scope=audience`（work_type 省略），进该受众画像；owner 对产出物本身的偏好（格式与排版/写法习惯/措辞解释规则，换受众换工种仍成立）传 `scope=global`（三字段全省），进个人偏好层 glb——响应带 `same_text_copies`（跨工种/受众级词法同文副本+守门句，逐条确认 void）与误吸软提示；普通写入遇个人偏好层同条回 `glb_echo`（防重复分叉）；同 work_type 内容完全相同返回 `duplicate=true`（词法去重，幂等成功，勿重试）；同文已存在于 ≥2 个其他工种时回 `cross_type_echo`+`echo_guidance`（软提示不拦截），scope=audience 写入阈值 1，同受众活跃行超 5000 回 `cross_type_echo_skipped`。判据：换一个需求、或换一个项目仍适用、且非项目特有约定才沉淀；业务口径不沉淀；**项目特有的长期做事规矩走 `scope=project` + `project=<清单内项目名>`（v0.9，三字段全省；归一门硬门+canonicalize 强制项目说明+条件化对比确认 `project_similar_note`；落 proj-{code} 哨兵行，产物永不混入 persona/受众画像/个人偏好层）** |
| `get` | 取某工作性质的 persona prompt（开工前调用）；v0.9 可传 `project=<清单内项目名>`（code/中文名/别名）读该项目规矩（active 附 `project_rules_supplement`+`project_rules_stale_notice`，打回只读不落票）；可选 `version` 取历史版本全文；`aud-{受众}` 可读受众画像；`glb` 读个人偏好层（v0.8.0：`global_rules_note` 让位声明 + `global_rules_supplement` 独立键）；读 active 时附未编译增补 persona_supplement（v0.4.8，指定历史版本/受众画像不附）与 `global_rules_pointer`（个人偏好层取回指针，v0.8.0） |
| `compile` | 取编译素材包（旧版本 prompt 编译参考 + **全部在世证据**（全量投影，v0.6 起超预算只警告不截断：`MEMA_TWIN_COMPILE_BUDGET_CHARS` 默认 60000，对齐 playbook 素材闸）+ 已作废条款清单 + 编译规则（稳定律/硬预算/变更分级）），独立会话执行、做完即弃；`work_type=glb` 取个人偏好层素材包（v0.8.0，预算 2000 字符，产物首行固定让位头）；`work_type=proj-<项目裸码>` 取项目规矩素材包（v0.9，预算 2000 字符单帽无条数帽，该项目全部证据，无受众参考节）；v0.6 响应附 `evidence_ids`/`source_ids_suggested`/`voided_ids` 结构化数组——submit 的 `source_memory_ids` 直接复制 `source_ids_suggested`，无需解析素材包正文；v0.7.1 起证据含工具参数片段/链接时响应附 `tool_clause_flags`（memory_id/level/kinds/snippets），素材包对应证据行尾带 `<!-- tool-flag -->` 标注 |
| `submit` | 提交编译产物，落版本并写镜像（返回 `supersedes`），回写证据编译标记；`prompt_md` ≤100000 字符（glb 个人偏好层与 proj-<项目裸码> 项目规矩 ≤20000，v0.8.0/v0.9）；夜间定时任务落版传 `origin=scheduled`（过**验证门**：素材回声/缺分区标题拒绝、无新证据空转阻尼拒绝，均在 status 的 nightly_rejected 累计；证据未全覆盖与交互式违规只警告；工具参数残留与链接只提醒不拦，v0.7.1） |
| `rollback` | 回滚 persona 版本（零阻力）：`version` 省略回上一版，传 n 回指定版；不删历史、版本号不回收；目标已是 active 时返回 `already_active=true`（v0.6 显式 no-op 布尔，非错误）；glb 个人偏好层同款可回滚（v0.8.0），proj-<项目裸码> 项目规矩同款（v0.9），回滚到含已作废条款的版本会重标 stale 并附警告 |
| `status` | 版本概况（含体积/超预算标记；v0.9.3 起 size_chars 按剥除溯源标注后的注入面长度计）、受众画像（audience_profiles）与重抽象队列（audience_stale）、条款作废待重编（persona_stale）、未编译统计、pending 数量（归一门待裁票据）、夜间被拒计数（nightly_rejected）、进行中任务计数（open_tasks）、执行计划统计（plan_stats：任务/步骤各态/backfilled/open blocking 疑问/tool_usage/playbooks/playbook_rejected/采纳率 submitted_with_plan÷tasks_submitted——分母 0 无读数，历史 submitted 会稀释、看增量任务）、定时任务安装提醒 ；v0.8.0：`global_rules`（个人偏好层 version/size_chars/over_budget/evidence_count，桶全空不出键）与 `global_candidates`（跨工种词法同文候选辅助面）；v0.9：`projects`（每项目 version/size_chars/over_budget/evidence_count，全空不出键）与 `project_stale`（键缺席即空） |
| `taxonomy` | 列枚举清单（动态：含治理追加别名与自建 canonical；kind ∈ work_type/audience/purpose/project（v0.9），v0.4.7 起**可传数组一次取多类或 `"all"`**——多类形状判别式=响应有无 `kinds` 键、顶层 count_total；`compact` 仅接受布尔 true）；成功响应恒附顶层 `kind_hint`（v0.9.1：kind 全枚举+project 清单指引——不查 help 直调时的发现面；报错响应不附） |
| `pending` / `resolve` | 归一门待裁票据的查看与治理（map=归一并进别名表 / canonicalize=立新码入列（带 description 选码说明；与现有值相似需 confirm 二次确认）/ reject=不入体系且不得重试原值）；pending 的 `status` ∈ pending\|mapped\|canonicalized\|rejected（其余打回），items 带 `content_preview`/`content_chars`/`client`（v0.6.2 票据快照：被拒写入的正文全文在 resolve 响应按需取，3 步闭环零丢失）；v0.6 resolve 支持 `tickets=[...]` 批量裁定（1..20 条，与单条互斥；confirm 预扫摘出疑似重复票不进事务，余票单事务全落/全回滚带 `failed_index`） |
| `evidence` | v0.6 新增：列偏好证据索引（只读，定位 `memory_id` 用，不回正文全文）；`status` ∈ uncompiled\|compiled\|void、`work_type`（含 glb 个人偏好层证据，v0.8.0；proj-<项目裸码> 列项目规矩证据，v0.9）、`limit`（默认 50 上限 200） |
| `task_start` | 开工建档并注入 persona prompt + 未编译增补 + 个人偏好层 `global_rules_md`（v0.8.0，缺省底色优先级最低，`have_global_rules_version` 同款申报短路）+ active playbook（连续性分级；v0.8.1 起 `tool_panel`＝工具面板节摘要，键缺席=无面板节不是出错）；`have_persona_version` 申报同会话已注入版本，未变则省略重复注入；带 audience 时注入受众画像 `audience_profile_md`/雏形（v0.6.8：`have_audience_versions`={受众裸码: 版本} 同款申报短路，aud-<合法裸码> 自动归一、中文名/别名不用于申报，未识别键软忽略并回 `have_audience_versions_unknown` 警告——ignored/total 每次都在，合法码清单仅宿主首次全量附上、之后指针，可 taxonomy(kind=audience) 实时重取）；audience/purpose 可选，给了值必须在清单内；可选 `available_tools`（工具名列表，服务端与 playbook 工具面板比对回 `tool_gap`）；该工种尚无专属 persona 时（v0.8.0 Q4）：有证据→证据原文 `persona_supplement`+个人偏好层（不再注同域 donor 全文）；零证据→只回 `fallback_pointer` 指针不注全文，专属落版自动退出；v0.9 项目规矩：可选 `project=<清单内项目名>`（brief 出现项目名照抄传入即可；未命中建档前打回附清单无半建任务；未传且服务端按 brief 词法命中清单内唯一项目时自动注入标 `matched_by:"brief_match"`，多命中附 `project_match_candidates`）→ 注入 `project_rules_md` 编译版（`project_rules_note` 带优先级声明：低于你当场指示高于 persona/受众/个人偏好）或 `project_rules_supplement` 原文增补；**两键都缺席=该项目还没有规矩，照常开工不是出错**；响应带 `project_rules_md` 时记下 `project_rules_version`；`have_project_rules_version` 申报短路（`project_rules_unchanged=true` 属正常）；`project_match_note` 置顶=自动命中说明与退出口（resume/revise 可 `project_clear` 清除） |
| `plan_set` | 建档任务列步骤计划（v0.4 执行计划层）：steps（title/depends_on）+ open_questions（可标 blocking），直接放行开工；重复调用即重排（未完结步骤标 skipped(replanned)，done 保留）；v0.6 可选 `start_first=true`——计划落库即把无依赖且未被 blocking 锚定的首步标 in_progress（省一次 step_update 往返；全部首步被锚定时响应 `start_first_skipped=true` 说明原因） |
| `step_update` | 步骤状态机打卡（六态；to=in_progress 过三门：blocking 疑问→依赖→单一 in_progress）；done/failed 闭环（failed 必带 reflection；done 可带 reflection 记「下次怎么做」，夜间提炼进 playbook——须迁 done 那一次带，后补不写入（响应明示「未写入」并指路 tool_log）；pending 直跳标 backfilled 追认） |
| `plan_revise` | 修订单次提交：steps_remove（仅 pending 且不被本代未删步骤依赖）/ steps_update（改 deps/状态走状态机）/ steps_add / answers（open_questions 写回解锁 blocking） |
| `tool_log` | 批量记工具经验（v0.4.7 批量：entries 1..50 条；tool/purpose/outcome ∈ success/fail/degraded，可附 note/skill_digest；字段帽 tool≤100/purpose≤500/note≤500/skill_digest≤500）；带 task_id 的记录进 task_evaluate 素材（playbook 素材），不带 task_id 的只留痕——工具路径/踩坑类经验写 note，不要 twin.write |
| `task_submit` | 提交交付稿并收口（**submit 即终点**，v0.3.8 无评审环），落盘 `deliverables/task-N.md`；建过计划的任务收口门拦未闭环步骤；v0.8.1 沉淀门：无带 task_id 的 tool_log 且无步骤反思且未声明时收口被打回一次（gate=sediment_gate），带 `no_sediment=true`（可附 no_sediment_reason≤200）声明放行留痕，有任一记录则零感知；未建计划任务的经验通路只有 tool_log，重复型工作下次先 plan_set；outcome 自动 success；open blocking 疑问仅警告；交付后：用户对产物的反馈里，对写法的通用要求（换一个需求、或换一个项目仍适用、且非项目特有约定）走 twin.write 沉淀，项目特有的长期做事规矩走 write(scope="project")（v0.9），本次需求的业务口径变更不沉淀，本次执行中没来得及记的路径与踩坑走 tool_log(task_id, note)——此时步骤都已 done，补 step_update(done) 带 reflection 不会写入；v0.4.7 起可带 `steps`（同 step_update 批量结构且须属本任务）先补打卡再收口一次往返，steps 已落库后被拒时响应带 `steps_applied`，修正后直接重试无需重新打卡 |
| `task_resume` / `task_revise` / `task_close` | 续作进行中任务（仅 planning，恢复 todos + 深拷贝未完结计划到新 task_id）/ 已交付任务修订返工（仅 submitted，子任务回 planning 记 lineage + 同款深拷贝；v0.4.8 起按 task_resume 同款注入 persona/未编译增补/受众画像/项目规矩/playbook（v0.9），不恢复 todos；两动作均可 `project=<名>` 覆盖或 `project_clear=true` 清除任务项目（v0.9，作用于子任务行））/ 显式关闭进行中任务（outcome=failed\|superseded，未闭环步骤批量 skipped(closed)） |
| `task_evaluate` | 打包水位后已闭环任务的执行记录（reflection/tool_log/步骤路径）出 playbook 素材包（夜间任务调用；水位单调，可显式补评估） |
| `playbook_submit` / `playbook_rollback` | playbook 落版（origin=scheduled 过验证门：溯源/素材回声 G1/无标题 G2/空转阻尼；交互式只警告）与回滚（省略 version 回上一版） |
| `task_recent` / `task_get` | 任务列表 / 单任务全量 |
| `todo` | 会话 todo 读写（plan-mode 同款语义） |

## 维度枚举 v1

work_type 33 项（六域：规格与执行/分析与复盘/记录与同步/说服与传播/教学与传授/法律与契约——
按产出物目标分类，v0.3.9 重划）、
audience 9 项、purpose 8 项（v0.3.8 删 other 杂项桶）。每个维度值带 **description 选码说明**
（v0.6.2：适用边界+易混淆项，canonicalize 立码时可带，≤200 字符）；taxonomy 完整版带
说明、compact 带 description 前 60 字符（v0.9）。**project 维度（v0.9，mema #1796）**：
起步清单为空，项目经 resolve(canonicalize) 人工授权逐个建立——**必须带 description**
（≤200 字符项目说明，进清单渲染供选对），可带 aliases（正式全名/常用简称）；清单见
`mema_twin/taxonomy.py` 或 `twin(action="taxonomy")`（动态）。
**写前不强制预查清单**（撞票打回的 fields 自带 all_values 全量+说明+similar 近似标注，
当场裁定即可），但预查更优：Agent 拥有完整分类视野自主对齐，owner 不被打断。真长尾经
用户 canonicalize 立新码进清单（与现有值相似时需 confirm 二次确认，防清单膨胀）。

## 快速开始（GitHub 安装）

前置：无外部依赖——偏好本体自持 twin.sqlite3（v0.5.0 起不再读写 mema）。

```bash
uv tool install git+https://github.com/billy12151/mema-twin
```

MCP 客户端配置（Claude Desktop / Cursor / 通用 stdio 均可）：

```json
{
  "mcpServers": {
    "mema-twin": {
      "command": "mema-twin",
      "env": {
        "MEMA_TWIN_CLIENT_ID": "你的客户端名"
      }
    }
  }
}
```

装好 skill 引导：仓库根 `make install-skill` 把 `skill/SKILL.md`（交互工作流）与
`skill-governance/SKILL.md`（夜间治理/编译会话专用）分发到三宿主技能目录
（zcode / jingleAI / workbuddy，cp 保留源文件），Agent 才知道何时调 `twin.write` / `task_start`。

## 开发（本地源码）

```bash
git clone https://github.com/billy12151/mema-twin
cd mema-twin
uv venv && uv pip install -e ".[test]"
.venv/bin/pytest -q          # 跑测试
```

**v0.6.0 行为变更（宿主适配须知）**：

1. **data 顶层未知键硬拒**（v0.6 B8）：任何动作的 `data` 传入未声明键 → `invalid_input`
   + `allowed`（合法键清单）+ `did_you_mean`（近邻提示，无命中为 null）。此前冗余键
   静默忽略；传了宿主自定义扩展键的宿主请清理后再升级。
2. **未知 action 错误形态变化**（A2 schema enum 副作用）：`action` 不在 27 个合法值内
   时由 MCP 参数校验层拒为 ToolError 协议错误（此前是结构化 `invalid_input`+actions
   清单）。合法动作清单见工具描述 enum 或 help。
3. 响应 prose 键域冻结（B7）：新增动作的说明文字键只准复用
   guidance/hint/note/next/session_note/warnings/stall_advisory/twin_notices 或既有
   `*_note`/`scan_notice` 家族（persona_supplement_note/audience_profile_note/
   fallback_persona_note/playbook_note 等已在产，豁免列举），不准发明新键族；
   结构化数据键（如 fallback_from/fallback_pointer）不在 prose 冻结范围。

环境变量：

| 变量 | 默认 | 说明 |
|------|------|------|
| `MEMA_TWIN_DB_PATH` | `<项目>/twin.sqlite3` | twin 自有库路径 |
| `MEMA_TWIN_PROMPTS_DIR` | `<项目>/prompts` | prompt 文件镜像目录 |
| `MEMA_TWIN_PLAYBOOKS_DIR` | `<项目>/playbooks` | playbook 文件镜像目录 |
| `MEMA_TWIN_DELIVERABLES_DIR` | `<项目>/deliverables` | 交付物文件目录 |
| `MEMA_TWIN_MEMA_URL` | 未设 | 网关定位端点（v0.5.0 语义收窄：仅多租户形态需要——twin 经网关 `/whoami` 把请求 token 解析为租户）；单用户自持形态无需设置 |
| `MEMA_TWIN_MEMA_TOKEN` | 未设 | v0.5.0 起不再被消费（数据面拆分退役）；仅保留在多租户互斥名单——设了 `MEMA_TWIN_USERS_DIR` 时仍禁止设置 |
| `MEMA_TWIN_USERS_DIR` | 未设 | 多租户形态开关：指向鉴权网关的 users 目录。设置后 twin 进入多租户形态——账本/镜像按租户落 `users/<uid>/twin.sqlite3` 与 `users/<uid>/twin-files/`，宿主各自在 MCP 配置带 `Authorization` 头（**裸 token 即可，`Bearer ` 前缀可省略**——twin 自动补齐；写谁的库由网关裁决）；与 `MEMA_TWIN_MEMA_TOKEN`/`MEMA_TWIN_DB_PATH`/三个镜像目录 env 互斥，仅支持 http 传输 |
| `MEMA_TWIN_TRANSPORT` | `stdio` | `stdio`（默认，单机零运维）或 `http`（多 Agent 共接，mema 同款形态） |
| `MEMA_TWIN_HTTP_HOST` / `MEMA_TWIN_HTTP_PORT` | `127.0.0.1` / `8765` | http 模式监听地址；端点 `/mcp`，无状态直调（免 initialize） |
| `MEMA_TWIN_CLIENT_ID` | `zcode` | 宿主客户端默认身份（zcode/kimi/...）。http 模式下连接头 `X-Mema-Client` 是权威身份（`data.client` 只能与头一致或省略，不一致打回，堵跨宿主冒充）；stdio 无头时 `data.client` > 本 env。审计落账按 client 归因（v0.5.0 起 X-Mema-Agent-Id 头随 mema 数据面退役） |
| `MEMA_TWIN_UPDATE_CHECK` | 开启 | `0`/`false`/`off` 关闭版本更新检查（daemon 线程，24h 一次，失败静默） |
| `MEMA_TWIN_UPDATE_STATE_PATH` | `~/.local/share/mema-twin/update_state.json` | 更新检查状态文件（抑制窗口/升级基线） |
| `MEMA_TWIN_AUDIT` | 开启 | `0`/`false`/`off` 关闭 action 级审计日志（v0.4.6：每次调用落 `twin_audit` 表一行——action/ok/error/耗时/client/task_id/step_id，不记正文；环形保留近 2 万行）。观测件：写失败静默不击穿工具响应；`status` 的 `plan_stats.audit` 给计数/失败率/top 动作 |
| `MEMA_TWIN_STALL_MINUTES` | `30` | 挂墙 advisory 阈值（分钟）：某步骤 in_progress 超过该时长无推进，后续 ok 响应附出口指引（`stall_advisory` 独立键，不占 warnings）。提示冷却为固定 30 分钟独立常量，不随本阈值走 |
| `MEMA_TWIN_STALL_ADVISORY` | 开启 | `0`/`false`/`off` 单独关闭挂墙 advisory（与审计开关解耦：可只留 advisory 或只留审计） |
| `MEMA_TWIN_COMPILE_BUDGET_CHARS` | `60000` | v0.6：persona compile 素材包软闸（字符数）。超闸**只警告不截断**（全量投影拍板不破，防证据堆积失控）；对齐 playbook 素材包 60k 先例 |

## 多 Agent 共接（http 模式）

mema 天然多 Agent，twin 同样支持：一个 http 进程服务所有客户端，偏好汇入同一
人级画像，各宿主用 MCP 配置里的 `X-Mema-Client` 头标识自己（twin 审计落账可见）：

```bash
MEMA_TWIN_TRANSPORT=http .venv/bin/mema-twin   # 监听 127.0.0.1:8765/mcp
```

```json
{ "mcpServers": { "mema-twin": {
    "type": "http", "url": "http://127.0.0.1:8765/mcp",
    "headers": { "X-Mema-Client": "zcode" } } } }
```

宿主身份规则：http 模式下 `X-Mema-Client` 头是权威（mema `_identity_mismatch`
同款语义——`data.client` 与头不一致直接打回，`data.client` 只在 stdio 无头时
作为显式归属手段，兜底回落 `MEMA_TWIN_CLIENT_ID` env）。脏值/重复头/非字符串
一律打回，不会静默记错归属；http 绑定仅允许 loopback（X-Mema-* 头不是鉴权，
对外暴露等于开放身份伪造）。会话 todo / 任务流按 `session` 参数隔离（仅
task_start/task_resume/task_revise/task_submit/todo 五动作接受该参数）。stdio 模式
不受影响，仍是单机默认。

## 远端部署（多租户 sidecar 形态）

mema 部署在远端（带鉴权网关）且要服务多个用户时：twin 与网关同机部署，
`MEMA_TWIN_MEMA_URL` 指向网关 loopback `/mcp`（whoami 定位用），`MEMA_TWIN_USERS_DIR`
指向网关 users 目录，即进入多租户形态：

- 宿主 Agent 的 MCP 配置携带**自己的** `Authorization` 头（**裸 token 即可，
  `Bearer ` 前缀可省略**，twin 自动补齐），twin 透传给网关——偏好写谁的库由
  网关按 token 裁决，twin 全程不落盘任何凭证；
- 租户身份经网关 `/whoami` 解析（token → user_id），twin 账本与文件镜像按
  租户落 `users/<uid>/twin.sqlite3` 与 `users/<uid>/twin-files/`——与该用户
  memory.sqlite3 同目录（目录归网关），twin 自持账本独立于 memory.sqlite3，
  core 的库迁移对 twin 文件零接触；
- `X-Mema-Client` 头仍是宿主归属标识（非鉴权）；除 `help` 外，缺头/坏
  token 一律打回（unauthorized / tenant_unavailable 三态错误面（unauthorized / tenant_unavailable / gateway_unreachable））；
- 安全边界：twin 仍只绑 loopback（身份头不是鉴权，隧道即边界）；twin 连接
  挂 SQLite authorizer，引擎级只许碰 `twin_*` 表。

单用户自托管（不设 `MEMA_TWIN_USERS_DIR`）保持原形态：自有 twin.sqlite3，无需
任何 mema 相关 env。systemd 模板见 `deploy/mema-twin.service`（`<...>` 占位符
按部署填值）。

## 备份（自托管）

v0.5.0 起偏好正文存 twin 自有库（`twin_evidence.content`）——`twin.sqlite3` 是
偏好唯一副本。云端部署已并入网关侧统一备份；自托管用户需自配备份，最小方案是
systemd timer 定时 `VACUUM INTO` 快照：

```bash
sqlite3 <twin-base>/twin.sqlite3 "VACUUM INTO '/backup/twin-$(date +%F).sqlite3'"
```

迁移期的 mema 桶导出件（JSONL）归档为冷备——无指针行的新插来源全靠它，可随时
经 import 回填重建。

## 迁移（mema 桶 → twin 自持库）

v0.5.0 前偏好正文存 mema 的 `mema-twin` 桶（twin 侧只存指针）。升级后两步回填：

1. mema 侧导出（mema 仓脚本，ro 连接，产出 JSONL）：`python scripts/export_twin_bucket.py`
2. twin 侧回填：`python -m mema_twin.import_mema <jsonl>`；多租户形态显式指定
   租户：`python -m mema_twin.import_mema <jsonl> --tenant <uid>`

按 memory_id 双模式分流：已有指针行回填正文（维度/编译状态保留），缺失行按
维度标签新插（沿用原 id）；mema 侧已 retire/superseded 的行跳过。结束后输出
核对报告（回填/新插/跳过/冲突/无标签计数 + 对账：桶 active 数 ≈ 回填+新插+跳过）。
幂等可重跑：已回填行自动跳过；import 不做词法去重（迁移数据原样入）。

## 本地 Console

`mema-twin-console` 启动本地审查台（默认 `127.0.0.1:8766`，仅绑 loopback，自动
开浏览器）：浏览偏好证据、persona/playbook 版本、任务账本，写面（void 等动作）
进程内直调。**仅 default（单用户）形态可用，多租户形态不支持**——云端用户经
SSH 隧道在本地以 default 形态跑。存量指针数据未回填时（twin_meta 无 import_done
标记且存在空正文行）顶部提示运行 import。

## 开发

```bash
.venv/bin/python -m mema_twin.server   # 手动跑 server (stdio)
```

## 路线图

- **阶段 0 原型自用**：表 + 归一 + 手动编译 + 注入，吃自己狗粮验证"越来越像"
- **阶段 1 开源试用**：GitHub 公开仓库分发（`uv tool install git+...`），验证留存与
  "越来越像"结论（许可证已定 Apache-2.0——twin 实现简单，闭源买不到保护，开源是信任
  与采用率的前提；官方 MCP Registry 暂不上，其包类型只认 npm/PyPI/NuGet/Cargo/OCI/MCPB，
  Python 包的最小路径是 PyPI，当前选择跳过）
- **阶段 2 收费拍板**：收费叙事在 mema-team（团队多人画像、组织级治理、托管）——那是
  协调价值而非代码价值；twin 保持开源作为其漏斗顶部，凭留存数据决定形态

## 设计文档

`~/ZCodeProject/docs/mema-avatar-design-2026-09-02.md`（已确认/现状/建议/待确认四分区）
