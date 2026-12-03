---
name: mema-twin
description: 个人分身：工作类偏好沉淀与 persona prompt 编译，经交付任务流注入执行；v0.4 起带执行计划层（两档路由、步骤打卡与防跳步门、open_questions 咨询 owner、执行经验 playbook 闭环）与升级提示。用户修改/审阅工作产物后，把其中的规则类偏好合并沉淀到 twin.write（执行经验走步骤记录→夜间 playbook，工具用法走该工具的技能文档；禁止再同步本地记忆文档）；开工前 task_start 取分身 prompt 并建档；版本更新在用户要求或夜间编译定时任务自动执行时走 compile/submit（编译口径见 mema-twin-governance skill）。
---

# mema-twin 使用引导

> 对齐服务端 **v0.9.0**。动作全集、入参与基础语义以 `twin(action="help")` 为准——**调用动作前先查一次 help**；v0.6 起可单查省上下文：`twin(action="help", data={"topic":"<动作名>"})`（全量模式不变，会话内查一次即可）。本文件不复述入参。下文只写三样：何时用哪个动作的路由、执行门、help 未覆盖或与实测不符的口径。
> **夜间治理/编译会话不需要本 skill**：twin_nightly_compile 两支线与 compile/submit 编译口径在 `mema-twin-governance` skill（唯一真源），本文件只留指向它的路由。
>
> **v0.6 增量**：① `data` 顶层未知键会被硬拒（附 `allowed`/`did_you_mean`——拼写错键看报错即自纠）；② 新动作 `evidence`：void 前定位 memory_id 用（只读，不回正文）；③ resolve 支持 `tickets` 批量裁定（多维未命中一次裁完）；④ plan_set 可传 `start_first=true` 省一次首步打卡；⑤ compile 响应带 `source_ids_suggested`，submit 直接复制。
> **v0.6.2–0.6.3 增量**：⑥ resolve(canonicalize) 过相似确认门（新值与现有值近似或撞正名/别名 → 打回 require_confirm，核对 all_values 非重复后带 confirm=true 重试）；⑦ write 响应新增 similar_existing（字面相似的既有证据，纯词法提示不拦截）与 orphan_pending_tickets（你此前被拒的挂票疑似已被本次取代）；⑧ pending/resolve 按快照来源区分引导（`content_source`：write 来源可直接照抄；task_start 来源的快照是建档 brief 非偏好正文——照抄 write 会产出垃圾证据，仅在含真实偏好时重写后再 write）。

## 查证协议（任何动作之前，先于分流；2026-10-22 立）

下事实性结论、提建议、写交付物之前四步走完再动手：

1. **理解诉求**：对方到底要什么——问的事、要的产出、没明说的预期
2. **拆解**：依赖哪些事实假设，逐条摊开（"我以为"全部显性化——隐假设是误判主源）
3. **定维度**：每个假设属哪个维度——机制（怎么工作）/ 数据（是多少）/ 决策（定了什么）/ 意图（想要什么）/ 外部（行业客观）
4. **多维度查证**：每维先定位产地，再选入口：
   - 机制 → 实现处：grep / 读代码 / 冒烟；系统有自省接口的优先 help / status
   - 数据 → 记录处：日志 / 数据库 / 统计脚本 / CHANGELOG
   - 决策 → 决策处：mema memory recall / 聊天记录 / 会议纪要
   - 意图 → 人：问需求方（task_start 的前置清单即此维度的机制化）
   - 外部 → 官网 / 检索，走双源规则

硬规则（两条，无例外）：**产地答不出 = 这句话不准写**（说不出事实从哪来，等于没查证）；**没找到 ≠ 不存在**（检索无果一律升格问 owner、走 open_questions，禁止把检索失败当结论）。自查口诀：开口前问自己——这个结论依赖哪几个事实？每个从哪来？
> 已决例外（v0.8.3 立，v0.9.0 改）：开工取项目规矩**不再查 mema**——task_start 建档时传 `project`（brief 里出现项目名就照抄传入；未传且服务端从 brief 词法命中清单内唯一项目时自动注入并标 `matched_by:"brief_match"`），响应 `project_rules_md` 即该项目规矩（只回 `project_rules_supplement`＝有未编译增补，以它为准——见「何时用」开工取项目规矩条）；**两键都缺席＝该项目还没有规矩，直接继续开工**，不重试、不升格问 owner。

> 本协议是用户级 MEMORY.md「硬规则：查证协议」的操作手册：判"要不要查"归本地硬规则，本文件管"怎么查"。

## 分流规则（先判这个，再选工具）

- **事件/事实/进展**（做了什么、何时交付、结论是什么）→ `memory.remember`
- 先问可移植性：换宿主、换工具还成立吗？出现参数名、接口路径、调用步骤、报错处理、工具选路 → 不是规则，拆出去
- **规则**（剩下的、不照做用户会打回的话）→ `twin(action="write")`，必带三字段 work_type / audience / purpose（选码见下节）。例外：工具名只是在说产物格式；你明确说过「以后动笔前都要这样做」的步骤（判据见下条）；owner 个人对产出物的偏好走 `scope="global"`（三字段全省，判据见下条）
- **沉淀的是写法，不是业务口径**：换一个需求、或换一个项目仍适用、且非项目特有约定的产出物要求才 `twin.write`；本次需求的**一次性**事实（字段/状态/权限模型、话术、决议）进交付物或 mema `memory.remember`；**项目特有的长期做事规矩不走这里**——走下条 `scope="project"`；一条里混着就只写写法那半
- **某项目特有的做事规矩**（出题/评审/交付在这个项目里怎么做事）→ write 传 `scope="project"` + `project=<清单内项目名>`（三字段全省）。判据一句话：换宿主、换机器、换工具还成立，且只对这个项目成立 → 项目规矩。边界：宿主/机器特定的操作坑（本机路径、端口、环境配置）留宿主本地记忆，不进 twin；事实/进展/部署档进 mema；owner 个人偏好（换项目仍成立）→ scope="global"
- **执行经验**（为某目的用哪个工具、失败怎么降级、哪一步做法值得沿用）→ 步骤 reflection（迁 done 时带，一个任务通常 0–2 条）或 tool_log(task_id, note)，夜间评估提炼进 playbook；不要 write。工具自身的参数用法 → 该工具的技能文档。助记：稿子会被打回的是规则，稿子没差、只是路走弯了的是 playbook
- **不限工种、对该受众都成立的口径类要求**（详略/口吻/禁忌）→ `scope="audience"` 写一条（受众=这东西给谁看）
- **owner 个人对产出物的偏好**（格式与排版/写法习惯/措辞解释规则），换一个受众、换一个工种仍然成立 → `scope="global"` 写一条（三字段全省）。判据只问内容：把受众和工种都换掉，这条一个字都不用改吗？不用改 → 个人偏好；要改 → 按会变的那个维度写。例：表格表头灰底加粗 → 个人偏好；给领导的东西要简洁 → 受众级；周报按 star 结构写 → 工种级。拿不准才写当前工种并在收尾汇总提一句（个人偏好层优先级最低：工种 persona/受众画像另有规定时以它们为准，不报冲突不确认）。项目规矩（project_rules_md / project_rules_supplement）高于 persona、受众画像与个人偏好层：同一件事项目规矩另有规定时按项目规矩执行（仍低于你当场的指示）
- **禁止双写**：工作偏好 `twin.write` 自持（v0.5.0 起存 twin 自有库，不进 mema）；事件性事实仍走 mema `memory.remember`；同一条偏好不得同时写两处（拆分后 mema-twin 桶已冻结），也不要再同步到宿主的本地记忆文档/笔记。用时从 twin 取（task_start 自动注入，其他场景 `twin(action="get")`）
- write 响应 `duplicate=true`（同 work_type 内容完全相同，词法去重）＝**幂等成功**——偏好已存在，勿重试、勿改写重发

## 何时用

- 用户修改/审阅了工作产物（PPT、文档、汇报、设计……）或显式要求沉淀工作偏好 → `twin(action="write")`。**合并沉淀**：同一任务的一系列修改汇总为少量高质量条目，不要每改一处就写一条；拿不准且复用价值不高的，不写；用户改的是业务口径而不是写法（需求方拍板、字段/列名更正），不写
  - 任务流内（执行/改稿/返工现场）沉淀带 `task_id`：缺省维度沿用该任务的三维度（task_start 已归一，不会写错桶；scope=audience 时不继承 work_type；显式传入优先，响应 dims_inherited 列出继承项）
  - 响应 `cross_type_echo`+`echo_guidance`（软提示）：同一段文字已写在 ≥2 个其他工种——考虑改传 `scope="audience"` 写受众级一条，或确认逐工种都需要（格式与结构类若是 owner 个人偏好，经确认后 `scope="global"` 写一条并 void 工种级副本；依赖受众/工种的仍逐工种写）；一次性异常不写
  - 交付稿的**采纳 / 忽略 / 要求修改**等隐式行为同样是偏好信号，一并观察沉淀（判据同上）；一次性异常不写，业务口径修订不写
- 用户表述是「对该受众的通用要求」（如"给领导的东西都要简洁白话"，不限工作类型）→ write 传 `scope="audience"`（work_type 省略）：落为受众级偏好，夜间自动抽象进该受众画像，对该受众的任何任务开工时自动注入（audience_profile_md / 雏形）
- 用户表述是**个人对产出物的偏好**（"我所有文档的表格表头都要灰底加粗"——换受众、换工种仍成立）→ write 传 `scope="global"`（三字段全省）：落为个人偏好层证据（glb），夜间自动编入 `global_rules_md`，所有任务开工时恒注（缺省底色，优先级最低）。判据：把受众和工种都换掉这条一个字不用改。**不要当场反问确认**（owner 2026-11-29 拍板：默认以 persona 为主，拿不准写工种级并在收尾汇总提一句）
- 用户**重复强调**已沉淀过的偏好（同一件事说了第二遍）→ 检查它的 scope：若此前只沉淀在单个工作类型下，当场确认"是否对该受众都适用"，是则按上一条补写受众级沉淀
- 开始一件工作类产出任务（先于 plan、先于动手）→ `twin(action="task_start")`：建档并注入该工作性质的分身 prompt，严格按其中的偏好/结构/前置清单执行——例外：`global_rules_md`（个人偏好层）是缺省底色，与本工种 persona、`audience_profile_md` 或你当场的指示对同一点另有规定时以后者为准，不报冲突、不确认；项目规矩（project_rules_md）高于 persona、受众画像与个人偏好层——同一件事项目规矩另有规定时按项目规矩执行（仍低于你当场的指示）；材料不齐全按前置清单向用户确认或要求补齐；进行中任务自动让位
  - 带 audience 时另注该受众画像（audience_profile_md，通用口径参考，格式结构以本类型为准）
  - 响应 `persona_supplement`：该 work_type **尚未编译**的偏好增补（上限 10 条），与 persona prompt 冲突时**以增补为准**（增补比已落版 prompt 新）
  - 响应 `playbook_md`（active playbook 注入，work_type → global 两级回退）：执行经验，v0.8.1 起话术定版——**与你的任务目标重叠的条目（对照条目开头的目的段判断），其首选路径就是默认执行路径，必须按它执行**；偏离仅限三情形（① 条目目的段与本任务目标不匹配 ② 与当前环境事实冲突 ③ owner/用户当次明确指示与条目冲突——按指示走，用户当次意图优先于沉淀经验），偏离须 tool_log(task_id, note) 记原因；按 playbook 执行失败不追责：先走条目内降级链，降级也失败 tool_log 记失效条目后按实际环境走。`tool_panel`＝工具面板节摘要（开局选通道先看它，全文在 playbook_md）；**键缺席＝该 playbook 无工具面板节，不是出错**。**连续性分级**：同宿主轻注入（全文 + 近期验证提示），换宿主重注入（+ 降级链提示，仅未传 tools 时附 `available_tools_required`）。工具面板比对结果看 note 末尾 + 字段（0.7.5 起三态）：传了 `available_tools` 且面板比对执行后 → 回执「已按本宿主工具面板比对」+ `available_tools_checked=true`，有缺口见 `tool_gap`（修缺口走条目内降级链 + tool_log；无缺口=面板均已在场，无需再传）；没传 → `available_tools_required=true`（字面义：本次确实没传）+ note 末尾劝传，下次 task_start 补传即可；两键皆无 = 面板比对未执行（playbook 无工具面板条目）或无 playbook 注入
- 本工种尚无专属 persona 时（v0.8.0 Q4 起）**不再注同域 donor 全文**：有在世证据 → 证据原文 `persona_supplement` + 个人偏好层（格式缺省由它承担）；零证据新工种 → 只回 `fallback_pointer` 指针 + `fallback_persona_note`（含 donor 与 get 指路、格式缺省先按个人偏好层、**首单结构骨架引导**：先出骨架请用户确认再展开，别按臆测模板整篇写完）——拿到指针就按 note 的 get 路径自取参考或按骨架引导做，别把字段缺席当故障
- 建档后走计划流（详见「执行流」）：`plan_set` 建步骤 → `step_update` 打卡 → 计划有变 `plan_revise`；会话级 todo 用 `twin(action="todo")` 读写
- 走了非常规工具路径（失败/重试/降级、首次打通的新路子）→ `twin(action="tool_log")`（口径见「执行流」）
- 查任务 → `twin(action="task_recent")` / `twin(action="task_get")`；**task_recent 不回交付稿正文**（0.7.6 指针化：行内只有 `deliverable_chars`，响应附取稿指引，这是省略不是出错）——要交付稿全文走 `task_get(task_id=…)` 专口
- 交付稿完成 → `twin(action="task_submit")` 即收口（submit 是终点，无评审环；交付稿落盘 `deliverables/task-<id>.md` 留档）。**收口门**：建档任务的未闭环步骤会被整笔打回（附 open_steps 清单），逐条对账打卡后再交；**沉淀门**（v0.8.1）：无带 task_id 的 tool_log 且无步骤反思且未声明 → 收口被打回一次（gate=sediment_gate）。无新经验就带 `no_sediment=true`（可附 no_sediment_reason ≤200 字符）声明收口；有就先 tool_log 一条再交；**一次往返收口**（v0.4.7）：task_submit 直接带 `steps`（同 step_update 批量结构，须属本任务）先补打卡再收口——被拒时响应带 `steps_applied`（打卡已落库、幂等），按 open_steps 补齐直接重交即可，无需重新打卡；响应 `steps_reflection_not_written`＝补打卡中 reflection 未写入的条数（步骤已 done，补 step_update 无效）——这些反思改走 `tool_log(task_id, note)`；用户看过稿子后的修改意见按**合并沉淀**口径走 twin.write（写法类才写）
- 要返工改稿 → `twin(action="task_revise")`（仅 submitted；brief/deliverable_md/revision_reason 至少其一）。revise 不恢复 todos，但会按 task_resume 同款重注入分身（persona + 未编译增补 + 受众画像 + 个人偏好层 + 项目规矩（任务带 project 时），v0.4.8 起/项目规矩 v0.9 起；含无专属 persona 时的 fallback，v0.8.0 Q4 后仅零证据指针档）——resume/revise 可传 project=<名> 覆盖或 project_clear=true 清除任务项目；子任务回 planning 重走并记 lineage：parent_task_id + iteration 递增，未完结步骤深拷贝到新 task_id
- 中断/隔日继续 → `twin(action="task_resume")`（仅进行中 planning，自动恢复 todos 并再注入分身，同样带 persona_supplement、项目规矩（任务带 project 时，v0.9）与 fallback——两档口径同上文 fallback 条）；不再做的进行中任务用 `twin(action="task_close")` 显式关闭（**关闭前先经用户确认**，不要自行清理）；失败必须显式标 `outcome=failed`（缺省 superseded），否则结果列与未完成任务无法区分
- **同会话重复注入省 token**：同一会话再次 task_start/task_resume/task_revise 同 work_type，且上文注入返回的 persona_version 仍在场（未被上下文压缩）→ 传 `have_persona_version=<上文版本号>`，版本未变则不再重复注入全文；上文不可见就**不要传**（服务端会照常全文注入，宁可重复不可缺席）——**尤其 revise：跨会话返工是常态，别从任务行抄 persona_version 当 have 申报**（会短路掉全文注入，分身缺席）
- **同会话第二次建档起 task_start 不回 `guidance`（v0.6.7 起）**：这是**省略不是出错**——task_id、persona 注入、persona_supplement、playbook 等其余字段照常返回，不要重试、不要当接口异常排查；首次建档仍带 guidance。
- **开工取项目规矩（v0.9.0）**：任务属于某项目 → task_start 传 `project=<清单内名>`（brief 出现项目名照抄传入即可，归一门负责归一——清单内名/别名/中文名都收）。响应 `project_rules_md`＝该项目编译版规矩；`project_rules_supplement`＝未编译原文增补（以它为准，比编译版新）；`project_match_note`（置顶）＝服务端按 brief 字面自动命中注入，若与本任务无关按其中指引清除或重开。**project_rules_md 与 supplement 两键都缺席＝该项目还没有沉淀规矩，不是出错**——照常开工，不重试。响应带 `project_rules_md` 时记下 `project_rules_version`：同会话后续 task_start/task_resume/task_revise 同项目传 `have_project_rules_version=<上文版本>`（响应回 `project_rules_unchanged=true` 无正文属正常；上文不可见就不要传，宁重复不缺席）；`project_rules_stale_notice`＝有作废条款待夜编重编，按 note 向用户提一句即可。任务流外单独看某项目规矩：`twin(action="get", data={"project":"<名>"})`（名字未命中会附清单打回，只读不落票）
- **write 项目规矩的条件化确认**：命中别名或清单有近似名时响应附 `project_similar_note`（「已写入 X，近似项 Y，请对比确认」）——瞄一眼 description 确认没写错桶；精确命中只回显解析结果
- **预匹配多命中**：响应附 `project_match_candidates` 时按清单列出让用户选，**勿自动猜**——本次不注入项目规矩照常开工，选定后下次显式传 project
- **受众画像同款短路（v0.6.8）**：响应带 `audience_profile_md` 时记下 `audience_profile_code` 与 `audience_profile_version`；同会话后续 task_start/task_resume/task_revise 涉及同受众时传 `have_audience_versions={"<受众裸码>": <版本>}`（aud-<合法裸码> 自动归一；中文名/别名不用于申报），版本未变则画像全文不再重复注入；上文不可见就不要传（宁重复不缺席）；键不合法不影响任务——`have_audience_versions_unknown` 警告的 ignored/total 每次都在，合法码清单仅本宿主首次警告全量附上、之后为一句话指针（实时清单可 `twin(action="taxonomy", kind="audience")` 随时重取；权威裸码以响应回显 `audience_profile_code` 为准）
- write 响应提示"有偏好未编译" → **不要**立即 compile，也不要每写一条就播报：任务收尾（或用户问起）时非阻塞汇总一句（如"分身积累了 N 条新偏好，要不要现在整理？"）；是否整理由用户拍板，或交给夜间编译定时任务统一处理
- v0.5.0 起 twin 不再产生 `mema_notices`（语义冲突检测随拆分退役，重复防线=写时词法去重 `duplicate=true`）——响应里见到该键属旧版残留，忽略
- 响应带 `twin_notices`（**升级提示**）：按其 agent_instruction 告知用户**一次**，不自动升级、不重复提醒（比对 GitHub 版本，同版本 7 天抑制；`MEMA_TWIN_UPDATE_CHECK=0` 可关）
- 用户明确要求更新分身 → **开一次性独立会话按 `mema-twin-governance` skill 执行 compile→submit**（编译口径、硬预算自检、冲突裁定全在那；会话隔离是避免新旧 persona 冲突的唯一硬手段，勿在同一会话继续交付任务）。用户要求在当前会话整理就直接执行；强模型建议提一次即可，不要反复劝说换会话。夜间定时任务自动执行同一 skill，不在本文件展开
- 手动补评估/落执行经验（非夜间）→ `task_evaluate` → `playbook_submit`，溯源与落版口径同 `mema-twin-governance` skill
- 整理个人偏好（owner 说「整理一下我的个人偏好」或个人偏好层首版播种）→ `compile(work_type="glb")` → `submit(work_type="glb", …)`（预算 2000 字符单帽，产物首行固定让位头，判为不入的证据 id 照抄进 source_ids 并列晨报建议作废）
- playbook 需回退 → `twin(action="playbook_rollback")`：`key` 必填，`version` 省略回上一版；零阻力、不删历史（语义同 persona `rollback`）
- 冲突裁定"新替旧/撤销新写的"的执行动作是 `twin(action="void")`：行级作废、全链路排除、不可逆；曾入编译的证据会自动触发该类型夜间重编剔除该条款（响应 `persona_stale=true` 显式标记；个人偏好层 glb 证据同款，警示走 `global_rules_stale_notice`）；受众级证据作废会改变证据计数 → 触发画像重抽象（响应 `audience_stale` 列出受众）；项目证据作废同款（v0.9：响应 `project_stale` 列出项目裸码，`project_rules_stale_notice` 提示待重编）。memory_id 未知先 `twin(action="evidence")` 列索引（v0.6：按 status/work_type 过滤，不回正文全文）
- `write` 的 `client` 填宿主标识（如 kimi / zcode；HTTP 接入时若头里已带 `X-Mema-Client` 则无需再传）
- `status` 稳定带 `plan_stats`，键名全集：tasks_total / tasks_planned / steps_total / steps_failed / steps_skipped / steps_backfilled / open_blocking_questions / tasks_unevaluated / tasks_submitted / submitted_with_plan（采纳率=后者÷前者，分母 0 无读数；历史 submitted 会稀释，看增量任务）/ tool_usage_total / tool_usage_fail / sediment_declared / sediment_declared_empty / sediment_silent（v0.8.1 沉淀门看板，口径见 notes）/ playbooks（0.7.6 起带 size_chars/over_budget/rule_count；global 回退注入时 `playbook_key="global"`）/ **notes**（各关键字段一句话口径）/ **global_rules**（个人偏好层 version/size_chars/over_budget/evidence_count，桶全空不出键）/ **projects**（v0.9 每项目 version/size_chars/over_budget/evidence_count，全空不出键）/ **global_candidates**（跨工种词法同文候选，辅助面——已分叉措辞的副本机器找不到）/ **audit**（v0.4.6 起 action 级调用审计：total/failed/unreachable/fail_rate/last_24h/top_actions，`MEMA_TWIN_AUDIT=0` 关闭；unreachable 为 v0.4 历史冻结值，v0.5.0 起不再新增）/ **playbook_rejected**（明细数组 `[{key,count,last_check,last_at}]`，按 key 记落版被拒）
  - 顶层 `nightly_rejected` 才是「夜间拒绝落版计数」（键缺席即 0）；`plan_stats.playbook_rejected` 是**数组不是计数**，别按数字读
  - **status 判空**：`uncompiled` / `audience_stale` 返回 `{}`，`persona_stale` / `project_stale` / `nightly_rejected` 是**键缺席**即空；plan_stats **可能整桶缺席**（仅 status 内部软失败时缺席，空库仍返回全零桶），其 `audit` / `playbook_rejected` 同理按「键缺席 或 空容器」处理——一律等价处理，别因为没看到键就以为字段缺失或去查源码
  - **版本明细只回当前行（v0.6.7 起）**：各类型 `versions` 数组只含 active 当前版本，**不是历史丢失**；历史版本经 `twin(action="get", data={"work_type": ..., "version": N})` 按需查（带 version 时不附未编译增补）。
- `status` 返回 scan_notice 时：按其 agent_instruction 询问用户是否创建/更新夜间任务（当前 spec 是单一任务 `twin_nightly_compile`，**从响应的 setup.tasks 取 spec 原文**建到宿主平台，不要凭记忆写）。处置口径四条：
  - **更新现有任务，不要再建第二个**：提醒是积压驱动的（v0.6.1）——有积压超 3 天未消化才出；缺评估支线的纯编译任务会让未评估任务积压不消化、持续提醒，升级成合并 spec（两支线：评估在前、编译在后）后按积压消化节奏自消失
  - 夜间任务的 prompt 指到 **`mema-twin-governance` skill**（夜间会话只读它）
  - 提示出现后 **3 天内全局静默属正常**（多宿主最多 3 天问一次，由第一个看到的 agent 提问；积压消化即自消失——v0.6.1 积压驱动判据）
  - 夜间任务会话领走的章在积压全部消化后清除（task_evaluate origin=scheduled，条件清：积压未消化时保留），白天人类会话重新可见
- **首次**交付产出物时提醒一次（不是每次）：后续修改尽量交给 Agent 而非手动改——改稿过程中的写法要求才能被沉淀
- 用户要求撤销/回退某版分身 → `twin(action="rollback")`：零阻力直接执行（不删历史、版本号不回收），**不要建议重新编译代替回滚**
- 用户问"现在分身长什么样 / 把 vN 给我看看" → `twin(action="get")` 读 persona 全文（work_type 传 `aud-<受众>` 读受众画像）。读 active 时响应附未编译增补 `persona_supplement`（v0.4.8 起，指定历史版本/受众画像不附）——上下文被压缩后取回分身就用它，别只拿 prompt 全文漏了增补

## 三字段选码（归一门：清单硬约束，未命中必问用户）

- write / task_start 之前**必须**手上有枚举清单——先查不是为了省撞票：预查让你拥有完整分类视野，**自主对齐已有口径，owner 不需要被打断来裁值**（撞票按归一门拍板必须问 owner）；闭眼写大概率造出第二个「文档撰写」，且立新码会让体系语义密度被稀释（不可逆）。同一会话首次先 `twin(action="taxonomy")`（kind=work_type|audience|purpose|project，**可传数组或 `"all"` 一次取全**——多类形状判别式=响应有无 `kinds` 键）查清单，从清单里选最贴的 canonical code（或其别名/中文名）作为三字段的值——不要凭记忆造说法；已查过的清单会话内直接复用（清单动态：用户裁定后新码/新别名立即生效，届时重查对应 kind）。**选码/归一用完整版**（完整别名面只在完整响应里）；会话内重复拉取省 token 用 `compact=true`（code/zh/aliases 前 5+description 前 60）
- 清单里确实没有合适项时，给**你认为最合适的原始值**：写入会被**整笔打回**（错误 fields 附 all_values 全量清单+选码说明+similar 近似标注；v0.6.2 起票据带正文快照与宿主归属，跨会话裁定也有上下文）——此时**必须问用户**二选一：① 归一到已有值 → resolve(map)（原值进别名表，同一说法终身只问这一次）；② 创建新值 → resolve(canonicalize)（新码即刻进清单；v0.6.2 起带相似确认门——打回 require_confirm 时核对 all_values 确认非重复后带 confirm=true 重试）。用户说"不在意"→ 选最贴近的已有值；用户说"这条不写"→ resolve(reject) 并放弃本次（**reject 后不得再拿原值重试**）。裁定完成后按 resolve 响应的 content_source 引导重试（v0.6.3）：write 来源可直接照原文重试 write；task_start 来源的快照是建档 brief 非偏好正文——含真实偏好时重写后再 write，**不要照抄**（会产出垃圾证据）；resolve 报"已裁定不可重复裁定"说明他方已裁定，直接重试写入即可
- write 成功响应带 `similar_existing`（字面相似的既有证据，纯词法提示、不拦截）与 `orphan_pending_tickets`（同宿主挂票疑似已被本次写入取代）：后者确认确实被取代后 resolve(reject) 关闭——只关被取代的，别误关不同维度的票
- 不要硬凑近义枚举、也不要给"其他"——枚举里没有 other，杂项不配当分类
- write/task_start 涉及项目时，kind 清单加查 `project`（`taxonomy` 数组或 "all" 一次取全；project 条目带 description=项目说明，选码先读说明选对——近似名项目如「金营/金营二期」靠 description 区分）。清单里没有该项目时：给最贴的原始值 → 打回 → 问用户二选一（resolve(map) 归到已有项目 / resolve(canonicalize) 新建——**canonicalize 必须带 description**（≤200 字符），并顺带问一句「有正式全名或常用简称吗」收进 aliases）
- 白天裁定入口：`twin(action="pending")` 列待裁票据（夜间任务晨报只汇总，**不代裁**，留你在场时裁）

## 执行流（v0.4：计划、打卡、疑问升级）

建档任务默认走计划——计划通道与 persona 注入是并列的，别只做了 task_start 就动手。各动作 schema 与基础门见 help，此节只补 help 没有的口径。

- **两档路由（必须遵守）**：凡 task_start 建档的任务默认属重复执行型工作——开工前**必须**先 `twin(action="plan_set")` 列出步骤计划再动手。唯一豁免是无重复执行价值的一次性事务（问候、查即时信息、无产出物的一问一答），这类不建档；**既已建档即默认走计划，没有"这个任务比较简单"的例外**。拿不准要不要建计划时，建。
- `plan_set`：没把握、或你确认不了的点写进 open_questions，**要紧的标 blocking 先与用户澄清再推进关联步骤**（服务端会拦），答复经 `plan_revise(answers=…)` 写回解锁。task_start 后紧接建计划时 **task_id 可省略**——恰一个 planning 任务时自动回退（响应 `task_id_resolved`+`resolved_brief` 回显被解析任务，核对 brief 再用返回的 task_id）；被拒附清单时显式传 task_id
- `step_update`：**三门**（顺序固定）：blocking 疑问未解答 → 依赖未闭环 → 已有单一 in_progress 时推进会被拒。跳过打卡直接干完的属追认，补 step_update(done) 即可，不影响收口。**批量**（v0.4.7）：`steps=[{step_id,status,reason?,reflection?}]`（1..50）+ 顶层 `task_id` 必填（跨任务拒），一次往返打多步卡；单事务任一条被拒整笔回滚（`failed_index` 标位），`applied`/`noop` 分列
  - **同状态重复打卡幂等**（v0.4.6）：返回 `ok + no_op + consecutive_noop`（不报错、不改库、不刷新计时）。**看到 `no_op` 说明你没有推进**——连续第 3 次起 guidance 会明示空转并给出口，此时停止打卡，改走：① 重试/换路径，失败就 `step_update(failed, reflection=…)`；② 计划要改 `plan_revise`；③ 任务无价值 `task_close`
  - 响应可能带 **`stall_advisory`**（独立键，**不是** warnings）：该步骤 in_progress 超过 30 分钟无推进时的出口指引（同一步骤 30 分钟内只提示一次）。正常推进中的长步骤（编译 persona、写长 PRD）会误触发——忽略即可；确已卡住再按指引走
- `plan_revise`：中途换路/砍步骤走这里，不要静默绕过依赖
- `tool_log`：**只记失败/重试/降级与首次成功的非常规路径**，常规重复成功不记。入参是 `entries` 数组（1..50 条，每条 `{tool, purpose, outcome: success|fail|degraded, note?, skill_digest?}`，可选 task_id）——不要按单条字段平铺传。note 记法：工具超时换备用成功（outcome=degraded，记换成了什么）/ 报错重试后通过（outcome=success，记首次失败原因）/ 彻底失败换路径（outcome=fail，记改走了什么）
- task_submit 对未建计划的交付回一条**经验沉淀提醒**（v0.8.1 起同通用沉淀门）：免计划任务无 tool_log 时收口会被沉淀门打回，带 `no_sediment=true` 可声明放行——重复执行型工作下次开工先 plan_set，一次性事务下次不必建档；warning 里会注明本次是声明留痕还是 tool_log 已过门
