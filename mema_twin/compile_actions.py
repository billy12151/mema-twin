"""persona 编译与版本动作（v0.3.8 从 server.py 拆出）：compile / submit /
rollback + 夜间验证门 + 证据取数。

v0.3.8 删双跑（设计文档 D）：compare_hint/compare_offer 及 persona_origin/
compare_prev/compare_offered 三族 meta 退役（rollback 可再滚回，事前确认无
价值）；get 的 version 参数、零阻力 rollback、验证门 G1/G2、空转阻尼、
nightly_rejected 保留，构成质量安全网。
"""
from __future__ import annotations

import json
import os
import re

from . import db, flow, identity, store, taxonomy, templates, toolcheck
from .pref_actions import _mark_persona_stale, stale_meta_key

# v0.6 B6：persona 素材包软闸（不截断——全量投影拍板 v0.3.7 不破）。默认对齐
# playbook 素材包既有 60k 闸先例（templates.py）；env 可调，非法值回落默认
# （audit.py 解析先例）并在响应 warnings 提示。
_COMPILE_BUDGET_CHARS = 60000

# v0.8.0 个人偏好层 submit 灾难帽（persona/画像共用 100000）：glb 成本乘在所有
# 任务上，帽取更紧值；2000 软预算仍只靠编译规则
_GLB_CAP_CHARS = 20_000

# v0.9.2 变更记录（mema #1816）：changelog_md 上限量并轨后最终值（超帽 warning
# 照常落版，见 _action_submit）。占位符=夜编照抄 spec 示例的**整串原文**（轮 2
# 对抗裁决：不用通用尖括号正则——它会把「<新增规则X，取代 123>」这类单行真
# 记录当占位符吞掉，恰是有害方向；白名单只吞已知占位串，自造尖括号形态当真
# 记录落库属无害侧，素材包子节可见可后清）。残留探测=裸行/加粗行首短语（宽松
# warning，不切）
_CHANGELOG_MAX_CHARS = 20_000
_CHANGELOG_SPEC_PLACEHOLDERS = ("<分级变更记录，归因到证据 id>",)
_CHANGELOG_PHRASE_RE = re.compile(r"^(?:\*\*)?版本间变更")


def _changelog_residue_lines(body: str) -> tuple[str | None, str | None]:
    """正文残留探测（轮 2 P3：围栏感知）：返回 (裸行短语行, 围栏内标题行)。
    裸行=非围栏、行首/加粗「版本间变更」短语（旧契约非 ATX 形态滞留正文）；
    围栏内=代码栏内的「版本间变更」ATX 标题行（split 不切栏内——编译者把节
    写进围栏时正文永久携带该节且零信号，此处补唯一观测信号）。"""
    loose: str | None = None
    fenced: str | None = None
    fence_len = 0
    fence_char = ""
    for ln in body.splitlines():
        m = store._FENCE_LINE_RE.match(ln)
        if m:
            marker = m.group(1)
            if fence_len == 0:
                fence_len, fence_char = len(marker), marker[0]
            elif marker[0] == fence_char and len(marker) >= fence_len:
                fence_len, fence_char = 0, ""
            continue
        if fence_len > 0:
            if fenced is None and store._CHANGELOG_HEADING_RE.match(ln):
                fenced = ln
            continue
        if loose is None and _CHANGELOG_PHRASE_RE.match(ln.strip()):
            loose = ln
    return loose, fenced

# S6（v0.6.1）：静态指引 note 同 client 第二次起省略——指引非契约，且素材包
# 内嵌同句（templates.py compile_playbook_material / compile_prompt_material），
# 抑制后信息不丢。容量帽防脏 client 灌爆。
# v0.7.6 N2 通道化：compile / task_evaluate / task_start guidance 三通道各自
# 独立 set——曾共用一套 set，任一通道先行会吞掉其他通道的**首次**指引
# （运行时复现：compile 先行 → task_start 首次建档 guidance 被吞，违反
# SKILL「首次建档仍带 guidance」承诺；0.6.9 已立过「task_start 不可复用
# compile 共用 set」原则但当时只改了码表 note）。
_STATIC_NOTE_SHOWN: dict[str, set[str]] = {}
_STATIC_NOTE_CAP = 4096


def suppress_static_note(client: str | None, note: str,
                         channel: str = "compile") -> str | None:
    """同 client+channel 第二次起返回 None（省略 note 键）；首次返回原文本。
    键含租户前缀（多租户形态同宿主跨租户不串扰——R2 险-3）。"""
    from . import tenant as _tenant
    key = f"{_tenant.current_tenant() or ''}:{client or ''}"
    shown = _STATIC_NOTE_SHOWN.setdefault(channel, set())
    if key in shown:
        return None
    if len(shown) >= _STATIC_NOTE_CAP:
        shown.clear()
    shown.add(key)
    return note


def reset_static_notes() -> None:
    """测试辅助：清全部通道的静态指引频控态。"""
    _STATIC_NOTE_SHOWN.clear()


def _compile_budget() -> tuple[int, str | None]:
    raw = (os.environ.get("MEMA_TWIN_COMPILE_BUDGET_CHARS") or "").strip()
    if not raw:
        return _COMPILE_BUDGET_CHARS, None
    try:
        v = int(raw)
        if v <= 0:
            raise ValueError(raw)
    except ValueError:
        return (_COMPILE_BUDGET_CHARS,
                f"MEMA_TWIN_COMPILE_BUDGET_CHARS={raw!r} 非法，回落默认 "
                f"{_COMPILE_BUDGET_CHARS}")
    return v, None


def _read_evidence_rows(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """本地取正文（v0.5.0 自持，#1604）：rows 为 twin_evidence 行（SELECT * 自带
    content），不再逐条外呼 mema。content 空的行是迁移前旧指针行——跳过并报
    missing_content（运行 `python -m mema_twin.import_mema` 回填）。"""
    evidence: list[dict] = []
    skipped: list[dict] = []
    for r in rows:
        mid = r["memory_id"]
        content = r.get("content") or ""
        if not str(content).strip():
            skipped.append({"memory_id": mid,
                            "reason": "missing_content（旧指针行待迁移："
                                      "python -m mema_twin.import_mema 回填）"})
            continue
        evidence.append({
            "id": mid,
            "subject": r.get("subject") or "",
            "content": content,
            "audience": r.get("audience"),
            "purpose": r.get("purpose"),
        })
    return evidence, skipped


def _fetch_evidence(conn, code: str) -> tuple[list[dict], list[dict]]:
    """compile 证据（v0.3.7 全量投影）：该类型**全部在世证据**（uncompiled+compiled，
    排除 void）——每版从头重编，弱底稿不遗传、作废行天然不在场；与验证门
    G3 期望集同源（alive_evidence）。"""
    rows = db.alive_evidence(conn, code)
    if not rows:
        return [], []
    return _read_evidence_rows(rows)


def _compile_audience_profiles(conn, code: str) -> list[dict]:
    """compile 素材包的受众画像参考（AR-4）：按该类型证据出现频次取 ≤3 个
    **已有画像**的受众（轮1 P2-4：先过滤有画像再 LIMIT，防无画像受众挤占名额）；
    无画像的受众不塞原始证据（原始通道只有注入雏形一条）。"""
    rows = conn.execute(
        "SELECT e.audience AS audience, COUNT(*) AS n FROM twin_evidence e"
        " WHERE e.work_type=? AND e.audience IS NOT NULL AND e.work_type NOT LIKE 'aud-%'"
        " AND EXISTS (SELECT 1 FROM twin_prompt_versions p"
        "             WHERE p.work_type='aud-'||e.audience AND p.status='active')"
        " GROUP BY e.audience ORDER BY n DESC LIMIT 3",
        (code,),
    ).fetchall()
    out: list[dict] = []
    for r in rows:
        prof = store.get_active(conn, store.audience_profile_code(r["audience"]))
        if prof is None or not (prof.get("prompt_md") or "").strip():
            continue
        t = taxonomy.by_code("audience", r["audience"])
        out.append({"audience": r["audience"],
                    "zh": (t.zh if t else r["audience"]),
                    "version": prof.get("version"),
                    "prompt_md": prof["prompt_md"]})
    return out


def _action_compile(data: dict) -> dict:
    wt = str(data.get("work_type") or "").strip()
    if not wt:
        return {"ok": False, "error": "invalid_input", "field": "work_type", "reason": "required"}
    conn = db.connect()
    try:
        is_glb = wt == store.GLOBAL_CODE  # v0.8.0 个人偏好层单例短路（不走 work_type 枚举）
        proj = None if is_glb else store.split_project(wt)
        aud = None if (is_glb or proj is not None) else store.split_audience_profile(wt)
        if is_glb:
            code = wt
        elif proj is not None:
            # v0.9 项目规矩路（mema #1796）：proj-{bare} 裸码必须命中 project 清单
            if not store._is_known_project(conn, proj):
                return {"ok": False, "error": "invalid_input", "field": "work_type",
                        "reason": (f"unknown project code: {wt!r}（合法项目先 "
                                   "twin(action=\"taxonomy\", data={\"kind\": \"project\"}) 查）")}
            code = wt
        elif aud is not None:
            if not store._is_known_audience(conn, aud):
                return {"ok": False, "error": "invalid_input", "field": "work_type",
                        "reason": (f"unknown audience code: {aud!r}"
                                   "（合法受众码先 twin(action=\"taxonomy\", "
                                   "data={{\"kind\": \"audience\"}}) 查）")}
            code = wt
        else:
            code = store.resolve_work_type_code(conn, wt)
            if not code:
                return {"ok": False, "error": "invalid_input", "field": "work_type",
                        "reason": "unknown code；先 twin(action=\"taxonomy\") 查码或治理 pending"}
        t = None if (is_glb or proj is not None) else taxonomy.by_code("work_type", code)
        active = store.get_active(conn, code)
        identity.effective_client(data)  # 身份校验 fail-fast（与入口同款）
        if aud is not None:
            # 受众画像素材（AR-2）：该受众全部证据（不分 compiled），本地取正文
            rows = db.audience_evidence(conn, aud)
            evidence, skipped = _read_evidence_rows(rows)
            audience_profiles = None
            # 已作废条款按 audience 查（评审轮1 P1-2——受众相关行的 work_type 各不
            # 相同）；取数放证据之后（评审轮2 P3-5：并发 void 落在两查询之间时，
            # 「素材含该条+stale 次晚自愈」比「整条消失」安全）
            voided = db.voided_audience_evidence(conn, aud)
        elif proj is not None:
            # v0.9 项目规矩素材（proj-{bare} 单桶，类型语义取数；无受众参考节）
            evidence, skipped = _fetch_evidence(conn, code)
            audience_profiles = None
            voided = db.voided_evidence(conn, code)
        else:
            # 个人偏好层走类型语义取数（单桶：alive/voided 按 work_type='glb'）
            evidence, skipped = _fetch_evidence(conn, code)
            audience_profiles = None if is_glb else _compile_audience_profiles(conn, code)
            voided = db.voided_evidence(conn, code)
    finally:
        conn.close()
    # v0.7.1 W3.2（沉淀质量治理）：toolcheck 标注——命中的证据条目写 tool_flag
    # （templates.compile_prompt_material 渲染成行尾 <!-- tool-flag -->），响应带
    # tool_clause_flags。帽（方案 §3 W3.2）：每证据 snippets ≤3（单条 ≤40 已在
    # toolcheck 截）、flags 按证据条数 ≤12，超出部分时 flags_total 记命中证据总数。
    # _read_evidence_rows 被 task_actions 复用，标注只能加在这里不能加在那里。
    tool_flags: list[dict] = []
    for e in evidence:
        hs = toolcheck.scan(e.get("content") or "")
        if not hs:
            continue
        e["tool_flag"] = "hard" if any(h["level"] == "hard" for h in hs) else "soft"
        tool_flags.append({
            "memory_id": int(e["id"]),
            "level": e["tool_flag"],
            "kinds": sorted({h["kind"] for h in hs}),
            "snippets": [h["snippet"] for h in hs[:3]],
        })
    if is_glb:
        title_zh = "个人偏好"
    elif proj is not None:
        conn_t = db.connect()
        try:
            title_zh = next((r["label_zh"] for r in db.type_rows(conn_t, "project")
                             if r["code"] == proj), proj)
        finally:
            conn_t.close()
    elif aud is not None:
        at = taxonomy.by_code("audience", aud)
        title_zh = at.zh if at else aud
    else:
        title_zh = t.zh if t else code
    material = templates.compile_prompt_material(
        aud or code, title_zh, active, evidence,
        audience_profiles=audience_profiles, audience_mode=aud is not None,
        global_mode=is_glb, project_mode=proj is not None, voided=voided)
    # v0.5.0：mema 冲突警示节（conflict_warning）随 sink 数据面退役整体移除
    #（偏好已自持，写时语义冲突检测不再服务 twin——方案 §3.4）

    out: dict = {"ok": True, "work_type": code,
                 "current_version": (active or {}).get("version"),
                 "evidence_count": len(evidence), "material": material,
                 "note": templates.STRONG_MODEL_NOTE,
                 "session_note": ("本会话仅用于编译，完成 submit 后即弃。请告知用户："
                                  "后续交付任务建议换新会话重新开始（编译会话内新旧 persona "
                                  "同屏，换会话是唯一硬隔离）；新会话 task_start 会自动注入新版"),
                 "next": ("用当前会话模型按素材包编译出 prompt_md（纯正文，不含"
                          "「版本间变更」节）后，调 twin(action=\"submit\", "
                          "data={work_type, prompt_md, changelog_md, "
                          "source_memory_ids, model})——source_memory_ids 直接复制"
                          "本响应的 source_ids_suggested 原样（勿手抄素材包正文标记，"
                          "勿凭记忆构造）；changelog_md 传变更分级记录（语义变更"
                          "逐条归因到证据 id 或预算要求，不进正文）")}
    # v0.6.1 S6：静态 note 同 client 第二次起省略（指引非契约；session_note/next
    # 恒在）。compile 与 task_evaluate 共用同一抑制 set。
    suppressed = suppress_static_note(identity.effective_client(data),
                                      out.get("note"))
    if suppressed is None:
        out.pop("note", None)
    # v0.6 B1：submit 的 source_memory_ids 直接复制，无需解析素材包正文 [id] 标记
    # （fetch-then-parse 是 G3 警告与 scheduled 阻尼「疑似漏列」的共同根源）。
    # evidence_ids=素材包在场证据；source_ids_suggested=在世全集（含缺正文 skipped
    # 行——G3 期望集与 submit 对账集同源，照抄即全覆盖）；voided_ids=已作废排除。
    out["evidence_ids"] = [int(e["id"]) for e in evidence]
    out["source_ids_suggested"] = ([int(e["id"]) for e in evidence]
                                   + [int(s["memory_id"]) for s in skipped])
    out["voided_ids"] = [int(r["memory_id"]) for r in (voided or [])]
    if tool_flags:
        if len(tool_flags) > 12:
            out["tool_clause_flags"] = tool_flags[:12]
            out["flags_total"] = len(tool_flags)
        else:
            out["tool_clause_flags"] = tool_flags
    # v0.6 B6：软闸只警告不截断（超闸 = 证据堆积信号，处置建议随 warnings 进场）
    budget, env_warn = _compile_budget()
    if env_warn:
        out.setdefault("warnings", []).append(env_warn)
    # v0.9.3：素材包总长保持原文计（闸的是真实发给编译模型的上下文体，
    # 含带标注围栏——非注入面预算口径）
    if len(material) > budget:
        out.setdefault("warnings", []).append(
            f"素材包 {len(material)} 字符超预算 {budget}，全量投影保留（不截断）；"
            "建议 void/归档陈旧证据或拆分受众画像")
    if skipped:
        out["skipped_evidence"] = skipped
    return out


def _coerce_source_ids(value) -> list[int]:
    """review#10：只收 int / 数字字符串列表；"123" 这类可迭代脏值会拆成 1/2/3。
    上界 2^63-1（对抗轮2 P3-4）：超大 int 到 SQLite 绑定才抛 OverflowError，
    会落成"版本已建、响应 internal_error"的半成品——矫正层直接打回。"""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("source_memory_ids must be a list of memory ids")
    out: list[int] = []
    for i in value:
        if isinstance(i, bool) or not isinstance(i, (int, str)):
            raise ValueError(f"invalid memory id: {i!r}")
        try:
            n = int(i)
        except ValueError:
            raise ValueError(f"invalid memory id: {i!r}")
        if str(n) != str(i).strip() and not isinstance(i, int):
            raise ValueError(f"invalid memory id: {i!r}")
        if n < 0 or n > 2**63 - 1:
            raise ValueError(f"invalid memory id: {i!r}（需在 0..2^63-1 内）")
        out.append(n)
    return out


# ---- 夜间编译验证门（v0.3.7 瘦身版：只拦灾难形态）----
#
# 只保留 G1 素材回声 / G2 分区标题 两条 blocking 检查（误报率近零、必为真故障、
# 次晚自愈），仅对 origin=scheduled 拦截。G3/G4 证据覆盖降为纯警告（漏列由增补
# 注入兜底 + 次晚重编自愈，空转由阻尼兜住）；G5 体积漂移删除（防线 = 编译规则
# 硬预算 + status 体积可见）。配套两条闭环信号：
#   ① 空转阻尼：scheduled 提交不吸收任何新证据且非 stale 触发 → 拒绝落版，
#      防「夜夜 mint 新版空转」；
#   ② nightly_reject 计数：被拒（含阻尼）累计于 twin_meta，status 常显——
#      持续被拒与持续空转两个闭环的唯一出口信号，不复活 hint/三通道体系。
# 交互式 submit 永不拦（用户治理压过自动化），违规只渲染进 warnings。


def _material_echo_marker(text: str) -> str | None:
    """素材回声标记检测（G1）：标题类整串子串；节标题类行首标题匹配——
    复述素材包但把节标题降/升层级（# 编译规则）也命中（对抗轮2 P3-1）。"""
    if not text:
        return None
    hit = next((m for m in templates.MATERIAL_TITLE_MARKERS if m in text), None)
    if hit:
        return hit
    return next((m for m in templates.MATERIAL_SECTION_MARKERS
                 if re.search("(?m)^#{1,6}[ \\t]*" + re.escape(m), text)), None)


def _gate_check(conn, code: str, prompt_md: str,
                source_ids: list[int]) -> tuple[list[dict], list[str]]:
    """验证门主体。返回 (blocking_violations, warnings)：blocking 仅 G1（含自锁
    守卫——active 旧版本身含同标记时新稿沿袭降级为警告，防「交互式落一次含标记
    版本 → 夜夜被拦」的自锁链）/ G2；G3/G4 为警告字符串（G3 期望集 = 该类型全部
    在世证据，超集语义——漏列由增补兜底、次晚自愈，不值得拦）。"""
    violations: list[dict] = []
    warnings: list[str] = []
    old_md = (store.get_active(conn, code) or {}).get("prompt_md") or ""
    echo = _material_echo_marker(prompt_md)
    if echo:
        if _material_echo_marker(old_md):
            warnings.append(f"产物含素材包标记「{echo}」——当前 active 版也含该标记"
                            "（沿袭旧版，非回声证据）；若非有意引用请人工清理")
        else:
            violations.append({"check": "material_echo",
                               "detail": f"产物复述了素材包内容（含标记「{echo}」）——疑似编译失败"})
    # G2 分区标题：ATX 口径（setext 不识别——夜间素材包约定即 ATX，且人工通道不拦）；
    # 与 G1 行首匹配同款宽容（中文输出「##标题」无空格也认，评审轮2 P2-3）
    if not re.search(r"(?m)^#{1,6}[ \t]*\S", prompt_md):
        violations.append({"check": "no_headings",
                           "detail": "产物没有任何 Markdown 标题——编译规则要求按固定分区组织"})
    aud = store.split_audience_profile(code)
    if aud is not None:
        # G4 画像（警告）：集合相等口径——数量对但 id 错会让 stale 假性清零
        expected = {r["memory_id"] for r in db.audience_evidence(conn, aud)}
        actual = set(source_ids)
        if actual != expected:
            missing = sorted(expected - actual)
            extra = sorted(actual - expected)
            warnings.append(
                f"[验证门:画像证据集不符] source_memory_ids {len(actual)} 条，该受众共 "
                f"{len(expected)} 条证据（漏列 {missing}，多报 {extra}——多报/漏报/混入"
                "他受众 id 都会让画像吸收数失真、audience_stale 随之失真；也可能是素材包"
                "生成后该受众新写入了证据，次晚自愈）")
    else:
        # G3 类型（警告）：超集语义，期望集 = 全部在世证据（与 compile 全量投影同源）
        alive = {r["memory_id"] for r in db.alive_evidence(conn, code)}
        missing = sorted(alive - set(source_ids))
        if missing:
            warnings.append(
                f"[验证门:证据未全覆盖] 该工作性质仍有 {len(missing)} 条在世证据未被本版吸收"
                f"（missing_ids={missing}；可能是编译会话漏列，也可能是素材包生成后新写入"
                "了证据）：它们将继续以增补注入，且夜间任务会因未编译数>0 重复编译本类型")
    # v0.7.1 W3.3（沉淀质量治理 D9）：工具参数残留与链接只提醒不拦——
    # 硬档（参数片段）与软档（链接/内部域名）都进 warnings，两种 origin 照常落版；
    # 「验证门被拒不改产物」不适用于这两条（spec/gov SKILL 已写明显式口径）。
    hits = toolcheck.scan(prompt_md)
    hard = [h for h in hits if h["level"] == "hard"]
    soft = [h for h in hits if h["level"] == "soft"]
    if hard:
        warnings.append(_render_violation({
            "check": "tool_clause_residue",
            "detail": _format_tool_hits(hard)}))
    if soft:
        warnings.append(_render_violation({
            "check": "tool_clause_soft",
            "detail": _format_tool_hits(soft)}))
    # v0.7.6 WS3a G5：正文 src 标注须 ⊆ 申报 source_ids——跨类型引用或漏申报
    # 会让 void 永远触发不了本类型重编（生产实锤 v25 引 comm_copy 证据
    # 1018/1019）。只警告不拦（两 origin 同；可能为正文引文，人工核对）。
    extra_src = sorted(store.extract_src_ids(prompt_md) - set(source_ids))
    if extra_src:
        warnings.append(
            "[验证门:src标注未申报] 正文 src 标注含未申报来源 "
            f"{extra_src}——跨类型引用或漏申报；void 这些 id 不会触发本类型"
            "重编（可能为正文引文，请人工核对来源申报）")
    # v0.9.3 两条 warning 级检查（预算强制力在编译规则，不硬拦）：
    # ①变体标注：宽正则（toolcheck 豁免族）检出但不匹配 _SRC_TAG_RE 标准形态
    #   ——变体既不被剥（strip 与 extract 同集）也不被统计，三面全盲；围栏豁免
    #   （栏内示例不报，TYPE/AUD 合法含围栏）。实现走 toolcheck 公共 helper。
    # ②堆砌：标注不计预算后防往标注里堆 id 污染 void 定位与溯源（单条 >8 id，
    #   或总字符>剥后正文 30% 且 >400 字符——30% 单阈值落在实测合法分布内：
    #   本地库最高 32.9%、在役最高 28.8%）。
    fence_outside = {i for i, inside in enumerate(store._fence_mask(prompt_md))
                     if not inside}
    variants = toolcheck.src_comment_variants(prompt_md, fence_outside)
    if variants:
        shown = "；".join(f"L{v['line']}「{v['snippet']}」" for v in variants[:5])
        warnings.append(
            "[验证门:src标注变体] 检出非标准形态的 src 注释（不会被剥除出注入面、"
            "也不参与溯源统计）："
            f"{shown}——请改写为标准形态 <!-- src: <id[, id…]> --> 或删除")
    _stripped_body = store.strip_src_annotations(prompt_md)
    # 标注字符=剥除差值（仅栏外；CRLF 归一的 \r 计入属接受面，现库 0 处）
    _src_chars = len(prompt_md) - len(_stripped_body)
    # max_ids 限栏外（与 _src_chars 同口径——栏内示例多 id 不误报，轮 1 线 2）
    outer_text = "\n".join(ln for k, ln in enumerate(prompt_md.splitlines())
                           if k in fence_outside)
    max_ids = 0
    for m in store._SRC_TAG_RE.finditer(outer_text):
        ids = re.split(r"[\s,;，、]+", m.group(1).strip())
        max_ids = max(max_ids, len([x for x in ids if x]))
    if (max_ids > 8
            or (_src_chars > len(_stripped_body) * 0.3 and _src_chars > 400)):
        warnings.append(
            "[验证门:src标注堆砌] 溯源标注只列该条规则的真实来源 id（单条 ≤8 个，"
            f"总量不超过剥后正文 30%）；当前单条最大 {max_ids} id、标注共 {_src_chars} "
            f"字符（剥后正文 {len(_stripped_body)} 字符）——请收敛到真实来源，堆砌会污染 "
            "void 定位与溯源")
    return violations, warnings


_GATE_CHECK_NAMES = {"material_echo": "素材回声", "no_headings": "缺分区标题",
                     "tool_clause_residue": "工具条款残留",
                     "tool_clause_soft": "工具条款提醒"}


def _format_tool_hits(hits: list[dict], cap: int = 8) -> str:
    """submit 提醒 detail：最多列 8 项，溢出时注明总项数与总行数。"""
    shown = "；".join(f"L{h['line']} {h['kind']}「{h['snippet']}」"
                      for h in hits[:cap])
    if len(hits) > cap:
        lines = len({h["line"] for h in hits})
        more = f"（共 {len(hits)} 项 / {lines} 行，仅列前 {cap} 项）"
    else:
        more = ""
    return shown + more


def _render_violation(v: dict) -> str:
    """交互式路径的违规文案（warnings 保持纯字符串列表，既有断言口径不破坏）。"""
    return f"[验证门:{_GATE_CHECK_NAMES.get(v['check'], v['check'])}] {v['detail']}"


def _bump_nightly_reject(code: str, check: str) -> None:
    """scheduled 被拒（验证门/空转阻尼）累计计数：持续被拒闭环的唯一出口信号。"""
    flow.ensure_schema()
    raw = flow.get_meta(f"nightly_reject:{code}")
    try:
        rec = json.loads(raw)
    except (ValueError, TypeError):
        rec = {}
    if not isinstance(rec, dict):
        rec = {}
    rec.update({"count": int(rec.get("count") or 0) + 1,
                "last_check": check, "last_at": db.now_iso()})
    flow.set_meta(f"nightly_reject:{code}", json.dumps(rec, ensure_ascii=False))


def _clear_nightly_reject(code: str) -> None:
    """本 code 成功落版（任意 origin）即清计数——含人工 compile 重出出口。"""
    flow.ensure_schema()
    if flow.get_meta(f"nightly_reject:{code}") is not None:
        flow.delete_meta(f"nightly_reject:{code}")


_REJECT_HINT = ("本次未落版：active 未变、证据未消耗，次晚自动重试；连续被拒不落版会在 "
                "status 的 nightly_rejected 累计显示——如需立即处理请人工 compile 重出后"
                "交互式 submit（不带 origin，不受门限制）")


def _action_submit(data: dict) -> dict:
    for f in ("work_type", "prompt_md"):
        if not str(data.get(f) or "").strip():
            return {"ok": False, "error": "invalid_input", "field": f, "reason": "required"}
    try:
        source_ids = _coerce_source_ids(data.get("source_memory_ids"))
    except ValueError as e:
        return {"ok": False, "error": "invalid_input", "field": "source_memory_ids",
                "reason": str(e)}
    origin = data.get("origin")
    if origin is not None and origin != "scheduled":
        # AR-7 白名单：origin 只标记夜间定时任务来源，交互式编译不要传
        return {"ok": False, "error": "invalid_input", "field": "origin",
                "reason": "origin 仅接受 scheduled（夜间定时任务来源标记），交互式编译不要传"}
    prompt_md = str(data["prompt_md"])
    # v0.9.2 变更记录出正文（mema #1816）：changelog_md 可选参数 + 自动并轨。
    # 位置钉死：str 强转之后、灾难帽之前——G1/G5/toolcheck/voided_src 全部检测
    # 面只见纯正文（生产实锤：变更尾巴合法携带 <!-- src: --> 历史归因，不前置
    # 剥除则证据 void 后 voided_src_residue 夜夜误拒死循环）。不变量：落库
    # prompt_md 永不含文末「版本间变更」节；正文中间残留只 warning 不拦（防误
    # 吃正文，人工核对）。
    changelog_raw = data.get("changelog_md")
    changelog_md = ""
    changelog_warnings: list[str] = []
    if changelog_raw is not None:
        if not isinstance(changelog_raw, str):
            # 不静默 str() 强转：归因无痕丢失无 warning，与 source_ids 严格打回
            # 口径一致（invalid_input 不进 nightly_rejected——占位符启发式已消化
            # 最常见垃圾形态，非字符串近乎不存在，不可见风险知情接受）
            return {"ok": False, "error": "invalid_input", "field": "changelog_md",
                    "reason": "需是字符串（变更记录不静默强转）"}
        stripped = changelog_raw.strip()
        # 占位符判定：仅认 spec 示例整串原文（夜编照抄未填形态）。不用通用
        # 尖括号正则——它会把「<新增规则X，取代 123>」单行真记录吞掉且恰好
        # 落在软提醒不覆盖的 scheduled 通道（有害方向）；自造尖括号串当真记录
        # 落库是无害侧（素材包子节可见），轮 2 对抗裁决
        if stripped and stripped not in _CHANGELOG_SPEC_PLACEHOLDERS:
            changelog_md = stripped
    body, tail, tail_atx, residual = store.split_changelog(prompt_md)
    if tail is not None:
        if not body.strip():
            return {"ok": False, "error": "invalid_input", "field": "prompt_md",
                    "reason": "剥除文末「版本间变更」节后正文为空——产物只有变更记录没有规则"}
        _tail_chars = len(tail)
        _tail_atx_hint = ("；注意节内含其他 ATX 标题，可能有正文被一并并入/丢弃，"
                          "请人工核对" if tail_atx else "")
        if changelog_md:
            _hint = ("——正文节远长于参数，请人工核对归因是否丢失"
                     if _tail_chars > 2 * len(changelog_md) and _tail_chars > 500 else "")
            changelog_warnings.append(
                f"[变更记录] 正文文末「版本间变更」节（{_tail_chars} 字符）已丢弃，"
                f"以 changelog_md 参数（{len(changelog_md)} 字符）为准{_hint}{_tail_atx_hint}")
        else:
            changelog_md = tail
            changelog_warnings.append(
                f"[变更记录] 正文文末「版本间变更」节（{_tail_chars} 字符）已自动并入 "
                f"changelog_md——旧契约兼容通道，下次请直接传 changelog_md 参数"
                f"{_tail_atx_hint}")
    if residual:
        changelog_warnings.append(
            "[变更记录] 正文中间仍有行首「版本间变更」标题，未自动处置——请人工核对"
            "（机器不拦防误吃正文）")
    else:
        _loose, _fenced = _changelog_residue_lines(body)
        if _loose:
            _snippet = _loose.strip()[:40]
            changelog_warnings.append(
                "[变更记录] 正文残留疑似变更记录的非标题形态（"
                f"{_snippet}{'…' if len(_snippet) >= 40 else ''}）——未自动切，请人工核对")
        if _fenced:
            changelog_warnings.append(
                "[变更记录] 正文代码围栏内含「版本间变更」标题——围栏内不自动处置，"
                "请人工清理（变更记录走 changelog_md 参数，不进正文）")
    prompt_md = body
    if len(changelog_md) > _CHANGELOG_MAX_CHARS:
        # 帽量并轨后最终值；超帽 warning 照常落版不硬拒——硬拒=invalid_input
        # 不进 nightly_rejected，旧契约宿主夜夜空转无自愈出口（轮 2 B P2 论证）
        changelog_warnings.append(
            f"[变更记录] changelog_md {len(changelog_md)} 字符超 {_CHANGELOG_MAX_CHARS} 帽"
            "——照常落版，请下次编译压缩")
    # 灾难帽按 kind：persona/画像共用 100000；个人偏好层 20000——它的成本乘在
    # 所有任务上（v0.8.0；2000 软预算仍只靠编译规则，机器不拦）。v0.9 项目规矩
    # 20000 同档（每项目产物只乘在该项目任务上，量级同 glb；owner 拍板③ 2000
    # 软帽+本灾难帽双层，与 glb 现行结构同构——R2 复核拍板符合性判断②）。
    # v0.9.3：灾难帽保持按原文长度计（失控闸从严，不随预算口径剥 src 放宽）
    _wt_raw = str(data["work_type"]).strip()
    if _wt_raw == store.GLOBAL_CODE or store.split_project(_wt_raw) is not None:
        _cap = _GLB_CAP_CHARS
    else:
        _cap = 100_000
    if len(prompt_md) > _cap:
        # 轮2 P3-3：失控的编译会话不配变成每次注入的全额负担
        return {"ok": False, "error": "invalid_input", "field": "prompt_md",
                "reason": f"过长（{len(prompt_md)} 字符，上限 {_cap}）——编译产物应精炼"}
    conn = db.connect()
    try:
        is_glb = _wt_raw == store.GLOBAL_CODE  # v0.8.0 个人偏好层单例短路
        proj = None if is_glb else store.split_project(_wt_raw)
        aud = None if (is_glb or proj is not None) else store.split_audience_profile(_wt_raw)
        if is_glb:
            code = _wt_raw
        elif proj is not None:
            # v0.9 项目规矩（mema #1796）：裸码必须命中 project 清单
            if not store._is_known_project(conn, proj):
                return {"ok": False, "error": "invalid_input", "field": "work_type",
                        "reason": (f"unknown project code: {_wt_raw!r}（合法项目先 "
                                   "twin(action=\"taxonomy\", data={\"kind\": \"project\"}) 查）")}
            code = str(data["work_type"])
        elif aud is not None:
            # 受众画像伪类型（AR-1/AR-6）：不走 work_type 枚举，校验受众段
            if not store._is_known_audience(conn, aud):
                return {"ok": False, "error": "invalid_input", "field": "work_type",
                        "reason": (f"unknown audience code: {aud!r}"
                                   "（合法受众码先 twin(action=\"taxonomy\", "
                                   "data={{\"kind\": \"audience\"}}) 查）")}
            code = str(data["work_type"])
        else:
            code = store.resolve_work_type_code(conn, str(data["work_type"]))
            if not code:
                return {"ok": False, "error": "invalid_input", "field": "work_type",
                        "reason": "unknown code（先 twin(action=\"taxonomy\") 查码；"
                                  "治理追加值见 pending 票据）"}
        # v0.3.7 对账（评审轮2 P1-1）：source_ids 与该 code 在世证据集合对账——
        # 去重（重复 id 虚增 evidence_count、画像 stale 永差）；多余 id（幽灵/已
        # 作废/他类型）scheduled 直接拒（确定性错误零误报，次晚自愈），交互式剔除
        # + 警告。不做对账则幽灵 id 会让「基座收缩旁路」永久放行空转、画像侧
        # 夜夜落版 stale 永不清零。
        aud_for_alive = store.split_audience_profile(code)
        if aud_for_alive is not None:
            alive_ids = {r["memory_id"] for r in db.audience_evidence(conn, aud_for_alive)}
        else:
            alive_ids = {r["memory_id"] for r in db.alive_evidence(conn, code)}
        seen: set[int] = set()
        deduped = [i for i in source_ids if not (i in seen or seen.add(i))]
        dup_removed = len(source_ids) - len(deduped)
        extra = sorted(set(deduped) - alive_ids)
        source_ids = deduped
        if extra and origin == "scheduled":
            _bump_nightly_reject(code, "foreign_ids")
            return {"ok": False, "error": "validation_failed", "origin": "scheduled",
                    "work_type": code,
                    "violations": [{"check": "foreign_ids",
                                    "detail": (f"source_memory_ids 含 {len(extra)} 个不在"
                                               f"该类型在世证据集合内的 id（{extra}——"
                                               "幽灵 id/已作废/他类型），拒绝落版")}],
                    "reason": "夜间落版未过验证门：source ids 与在世证据集合不符",
                    "hint": _REJECT_HINT}
        if extra:
            # 交互式：多余 id 剔除后落版（保留会让基座旁路永久放行空转）
            source_ids = [i for i in deduped if i not in set(extra)]
        # v0.7.6 WS3b：晨报建议作废清单（缺席=保留现存，显式传才替换；id 须属
        # 本次申报集——建议只能针对本版实际审阅过的证据）
        cull_raw = data.get("cull_suggestions")
        cull_items: list[dict] | None = None
        if cull_raw is not None:
            if (not isinstance(cull_raw, list) or len(cull_raw) > 50
                    or any(not isinstance(x, dict)
                           or isinstance(x.get("memory_id"), bool)
                           or not isinstance(x.get("memory_id"), int)
                           or not str(x.get("reason") or "").strip()
                           or len(str(x.get("reason")).strip()) > 200
                           for x in cull_raw)):
                return {"ok": False, "error": "invalid_input",
                        "field": "cull_suggestions",
                        "reason": "需是 [{memory_id:int, reason≤200字符}] 数组（≤50 条）"}
            _cull_bad = sorted({int(x["memory_id"]) for x in cull_raw}
                               - set(source_ids))
            if _cull_bad:
                return {"ok": False, "error": "invalid_input",
                        "field": "cull_suggestions",
                        "reason": ("memory_id 不在本次 source_memory_ids 内"
                                   "（建议只能针对本版申报过的证据）: "
                                   f"{_cull_bad}")}
            cull_items = cull_raw
        # v0.3.7 验证门（瘦身版）：G1/G2 拦 scheduled；G3/G4 只警告；空转阻尼
        violations, gate_warnings = _gate_check(conn, code, prompt_md, source_ids)
        if origin == "scheduled":
            flow.ensure_schema()
            if violations:
                _bump_nightly_reject(code, violations[0]["check"])
                return {"ok": False, "error": "validation_failed", "origin": "scheduled",
                        "work_type": code, "violations": violations,
                        "reason": "夜间落版未过验证门：" + "；".join(v["detail"] for v in violations),
                        "hint": _REJECT_HINT}
            active = store.get_active(conn, code)
            if (active is not None and active.get("version") is not None
                    and {str(i) for i in source_ids}
                    <= {str(i) for i in (active.get("source_memory_ids") or [])}
                    and flow.get_meta(stale_meta_key(code)) is None):
                # 证据基座收缩旁路（评审轮1 P1-1）：void 之后期望集收缩（E ⊊ old），
                # 受众画像/类型的重抽象提交必是旧 source 集的真子集——必须放行，
                # 否则 void 驱动的重编被阻尼永久拦死、stale 永不清零。只有
                # old ⊆ E（基座未缩）且 source ⊆ old 才是真·无新证据空转。
                if aud is not None:
                    expected = {str(r["memory_id"])
                                for r in db.audience_evidence(conn, aud)}
                else:
                    expected = {str(r["memory_id"])
                                for r in db.alive_evidence(conn, code)}
                old = {str(i) for i in (active.get("source_memory_ids") or [])}
                if old <= expected:
                    _bump_nightly_reject(code, "no_new_evidence")
                    return {"ok": False, "error": "no_new_evidence", "origin": "scheduled",
                            "work_type": code,
                            "reason": ("提交的 source_memory_ids 未包含任何 active 版"
                                       "未吸收的新证据（疑似编译会话漏列），拒绝空转落版"),
                            "hint": _REJECT_HINT}
        # v0.7.6 WS3a：落版前回查正文 src（素材在途期 void 场景：旧素材含已
        # void 条款）——新稿仍引用已作废条款时 scheduled 拒（作废条款不得随新稿
        # 落版永久常驻、全信号链失明）；交互式不拦，落版后保留 stale 并警告。
        # ensure_schema 前置（IR-4 BUG-1 回归：interactive 路径此前无人建
        # twin_meta 表，fresh 库首次人工 submit 必炸 no such table）
        flow.ensure_schema()
        _voided_src: list[int] = []
        _stale_unreadable = False
        stale_raw = flow.get_meta(stale_meta_key(code))
        if stale_raw:
            try:
                _stale_rec = json.loads(stale_raw)
            except (ValueError, TypeError):
                _stale_rec = None
            if not isinstance(_stale_rec, dict):
                # IR-4 BUG-3：脏 meta 不得当清白——解析失败=无法验证作废条款
                # 已剔除，保守走拒/保留分支（其余读面脏值当空是显示面，这里
                # 是防线面，语义必须从严）
                _stale_unreadable = True
            else:
                _voided = set(_stale_rec.get("voided") or [])
                _voided_src = sorted(store.extract_src_ids(prompt_md) & _voided)
        if (_voided_src or _stale_unreadable) and origin == "scheduled":
            _check = "voided_src_residue" if _voided_src else "stale_meta_corrupt"
            _detail = (f"新稿正文仍引用已作废证据 {_voided_src} 的 src 标注"
                       "（素材在途期作废场景）——落版会把作废条款带回 active；"
                       "按素材包「已作废条款」节剔除后次晚重试"
                       if _voided_src else
                       "persona_stale 记录损坏无法解析——无法验证作废条款已剔除，"
                       "保守拒绝；人工 compile 核对后重试")
            _bump_nightly_reject(code, _check)
            return {"ok": False, "error": "validation_failed", "origin": "scheduled",
                    "work_type": code,
                    "violations": [{"check": _check, "detail": _detail}],
                    "reason": "夜间落版未过验证门：正文引用已作废条款",
                    "hint": _REJECT_HINT}
        rec = store.create_version(conn, code,
                                   prompt_md,
                                   source_ids,
                                   model=str(data.get("model") or ""),
                                   changelog_md=changelog_md)
        if store.consumes_evidence(code):
            # v0.8.0：真类型 + 个人偏好层都消耗证据（R1 实证：此前 `==WORK_TYPE`
            # 字面门会让 glb 永不消耗→次晚起每夜 no_new_evidence 拒）
            marked = db.mark_compiled(conn, source_ids, rec["version"], code)
        else:
            # 画像派生不消耗证据（AR-2）：aud- 行永远保持 uncompiled 给类型编译
            marked = 0
    finally:
        conn.close()
    rec["ok"] = True
    rec["supersedes"] = rec.pop("superseded_version")  # 落版即裁决：本版取代的旧 active 版本
    rec["changelog_chars"] = len(changelog_md)  # v0.9.2 变更记录观测面（不计入正文预算）
    is_profile = store.classify_code(code) == store.CODE_KIND_AUDIENCE_PROFILE  # 第三语义，禁改谓词
    is_glb = code == store.GLOBAL_CODE
    if is_profile:
        rec["derived"] = True
        rec["note"] = ("受众画像版本：派生自该受众全部证据，不消耗证据"
                       "（对应类型证据仍属各自编译队列）")
    if origin == "scheduled":
        # 夜间任务在转的信号（v0.3.8：origin 仅服务验证门/阻尼与停转保险丝，
        # 双跑提议已删）——scheduled 落版无条件刷新，空转由阻尼拦
        flow.ensure_schema()
        flow.set_meta("last_scheduled_compile_at", db.now_iso())
    if violations:
        # 交互式落版（scheduled 有违规已在上方 return）：违规只警告不拦
        rec.setdefault("warnings", []).extend(_render_violation(v) for v in violations)
    if extra:
        # 交互式：多余 id 已剔除落版（评审轮2 P1-1——保留会让基座旁路永久放行空转）
        rec.setdefault("warnings", []).append(
            f"[对账] source_memory_ids 含 {len(extra)} 个不在在世证据集合内的 id，"
            f"已剔除：{extra}")
    if dup_removed:
        rec.setdefault("warnings", []).append(
            f"[对账] source_memory_ids 去重剔除 {dup_removed} 个重复 id")
    if gate_warnings:
        # G3/G4 证据覆盖警告（两 origin 同出；信息含原 leftover/aud 吸收数口径）
        rec.setdefault("warnings", []).extend(gate_warnings)
    if changelog_warnings:
        # v0.9.2 变更记录通道 warning（并轨/双带/超帽/残留）——公共组装段，
        # glb/proj 提前 return 与 scheduled 成功路径都可达
        rec.setdefault("warnings", []).extend(changelog_warnings)
    if (origin != "scheduled" and rec.get("supersedes") is not None
            and not changelog_md):
        # v0.9.2 交互软提醒（owner 拍板③）：重编未附变更记录→归因链断；首版
        # （supersedes=None）无链可断不提醒；scheduled 由夜编 spec 教传参不提醒
        # （病态 TEXT active 行 supersedes=None → 仅漏发不误发）
        rec.setdefault("warnings", []).append(
            "[变更记录] 本次未附变更记录（changelog_md），上一版归因链在本版将断——"
            "如无语义变更可忽略")
    _clear_nightly_reject(code)  # 成功落版（任意 origin）即清被拒计数（人工重出出口）
    flow.ensure_schema()
    # v0.7.6 WS3a：清 stale 前回查正文 src（scheduled 残留已在落版前拒绝；
    # 交互式残留则保留 stale 重编信号，本版未真正剔除）
    if _voided_src:
        rec.setdefault("warnings", []).append(
            "[验证门:src标注已作废] 新稿仍引用已作废证据 "
            f"{_voided_src} 的 src 标注——persona_stale 保留（本版未真正剔除"
            "作废条款，夜间/人工需再重编）")
    elif _stale_unreadable:
        # IR-4 BUG-3：脏 meta 保守保留重编信号，不静默清除
        rec.setdefault("warnings", []).append(
            "[验证门:stale记录损坏] persona_stale 记录无法解析（腐化）——保守保留"
            "重编信号未验证剔除，请人工核对（twin(action=\"status\") 看 persona_stale）")
    elif flow.get_meta(stale_meta_key(code)) is not None:
        flow.delete_meta(stale_meta_key(code))  # 作废条款已被本版吸收剔除
    # v0.9 项目规矩：产物超 2000 软帽时落版回执显眼警告（owner 拍板③软帽 +
    # R2 对抗 P2-4：观察面——status/backlog 提醒每 3 天，此处即时可见）。
    # v0.9.3：按剥除溯源标注后的注入面长度计（标注不计预算）
    _stripped_len = len(store.strip_src_annotations(prompt_md))
    if store.split_project(code) is not None and _stripped_len > templates.BUDGET_PROJECT_CHARS:
        rec.setdefault("warnings", []).append(
            f"[预算超限] 项目规矩 v{rec['version']} 正文 {_stripped_len} 字符超 "
            f"{templates.BUDGET_PROJECT_CHARS} 软帽（灾难帽 {_GLB_CAP_CHARS} 内放行）——"
            "该项目每次 task_start 恒注全文，建议下次编译按序压缩（同源合并/示例外置）")
    # v0.7.6 WS3b：晨报建议作废清单落库（缺席=保留现存清单）
    if cull_items is not None:
        flow.set_meta(f"cull_suggest:{code}", json.dumps(
            {"at": db.now_iso(), "version": rec["version"],
             "items": [{"memory_id": int(x["memory_id"]),
                        "reason": str(x["reason"]).strip()} for x in cull_items]},
            ensure_ascii=False))
    rec["evidence_marked_compiled"] = marked
    replaced = f"取代 v{rec['supersedes']}" if rec["supersedes"] is not None else "首个版本"
    if is_glb:
        # v0.8.0：个人偏好层的落版回执——申报键是 have_global_rules_version
        # （R2-甲 W：(a) 照 persona 写会让宿主传 have_persona_version，若工种
        # persona 恰好同版本号会误短路致分身缺席）；缺让位头只软警告不拦
        first = next((ln.strip() for ln in prompt_md.splitlines() if ln.strip()), "")
        if first != templates.GLOBAL_RULES_YIELD_HEADER:
            rec.setdefault("warnings", []).append(
                "[验证门:缺让位头] 首行不是固定让位头（"
                "「" + templates.GLOBAL_RULES_YIELD_HEADER + "」）——任何通道取到"
                "正文都应自带「优先级最低」声明，请补首行后重提交（不拦）")
        rec["session_note"] = (f"请提醒用户：个人偏好 v{rec['version']} 已生效（{replaced}），"
                               "后续任务 task_start 自动注入；同会话重复注入可传 "
                               f"have_global_rules_version={rec['version']} 省重复全文。"
                               "本编译会话到此收尾即弃。")
        return rec
    if store.split_project(code) is not None:
        # v0.9 项目规矩落版回执（申报键 have_project_rules_version，glb 分支同构）
        rec["note"] = templates.STRONG_MODEL_NOTE
        rec["session_note"] = (f"请提醒用户：项目规矩 v{rec['version']} 已生效（{replaced}），"
                               "后续 task_start(project=…) 自动注入；同会话重复建档同项目可传 "
                               f"have_project_rules_version={rec['version']} 省重复全文。"
                               "本编译会话到此收尾即弃。")
        return rec
    rec["session_note"] = (f"请提醒用户：v{rec['version']} 已生效（{replaced}），"
                           "建议后续任务换新会话重新开始（新会话 task_start 自动注入新版 persona）；"
                           f"若用户坚持在本会话继续，下次 task_start 传 have_persona_version={rec['version']}"
                           " 即不再重复注入全文。本编译会话到此收尾即弃。")
    return rec


def _action_rollback(data: dict) -> dict:
    """回滚 persona 版本（零阻力：无确认、无警告、无拦截——即使效果是新版本
    习得的能力从 active 消失）。version 省略回上一版，传 n 回指定版。"""
    wt = str(data.get("work_type") or "").strip()
    if not wt:
        return {"ok": False, "error": "invalid_input", "field": "work_type", "reason": "required"}
    version = data.get("version")
    if version is not None:
        if isinstance(version, bool) or not isinstance(version, (int, str)):
            return {"ok": False, "error": "invalid_input", "field": "version",
                    "reason": "version 需是版本号整数（或省略回上一版）"}
        try:
            n = int(version)
        except ValueError:
            n = None
        # 上界 2^63-1：超范围 int 到 SQLite 绑定会抛 OverflowError（对抗#1），
        # 属调用方参数错误，应在矫正层打回而非落兜底 internal_error
        if (n is None or n < 1 or n > 2**63 - 1
                or (str(n) != str(version).strip() and not isinstance(version, int))):
            return {"ok": False, "error": "invalid_input", "field": "version",
                    "reason": f"invalid version: {version!r}"}
        version = n
    conn = db.connect()
    try:
        if wt == store.GLOBAL_CODE:  # v0.8.0 个人偏好层单例短路
            code = wt
        else:
            proj = store.split_project(wt)
            aud = None if proj is not None else store.split_audience_profile(wt)
            if proj is not None:
                # v0.9 项目规矩同样可回滚（mema #1796 做件4：每项目独立 rollback）
                if not store._is_known_project(conn, proj):
                    return {"ok": False, "error": "invalid_input", "field": "work_type",
                            "reason": (f"unknown project code: {wt!r}（合法项目先 "
                                       "twin(action=\"taxonomy\", data={\"kind\": \"project\"}) 查）")}
                code = wt
            elif aud is not None:
                # 受众画像同样可回滚（轮1 P1-2）：夜间抽象坏了也要能一键回上一版
                if not store._is_known_audience(conn, aud):
                    return {"ok": False, "error": "invalid_input", "field": "work_type",
                            "reason": (f"unknown audience code: {aud!r}"
                                       "（合法受众码先 twin(action=\"taxonomy\", "
                                       "data={{\"kind\": \"audience\"}}) 查）")}
                code = wt
            else:
                code = store.resolve_work_type_code(conn, wt)
                if not code:
                    return {"ok": False, "error": "invalid_input", "field": "work_type",
                            "reason": "unknown code；先 twin(action=\"taxonomy\") 查码或治理 pending"}
        try:
            out = store.activate_version(conn, code, version)
        except ValueError as e:
            return {"ok": False, "error": "invalid_input", "reason": str(e)}
    finally:
        conn.close()
    out["ok"] = True
    if out.get("already_active"):
        # v0.6 B2：显式布尔不再 pop——与 void(already_void)/step_update(no_op)
        # 口径对齐，宿主按「ok + 显式 no-op 布尔」机器判别，不必读作文
        out["note"] = f"v{out['version']} 已是 active，未做变更（幂等 no-op）"
    else:
        out["rolled_back_from"] = out.pop("superseded_version")
        out["guidance"] = ("已切换 active 版本。旧版本仍在库、可再 rollback 回来"
                           "（不删历史）；版本号不回收，下次 submit 继续 MAX+1。")
        # 回滚复活作废条款守卫（评审轮2 P2-2）：激活的目标版 source 集与该 code
        # 的作废证据有交集 → 重标 persona_stale（夜间重编剔除），否则作废条款
        # 静默常驻旧 active 且无任何信号
        try:
            rolled_ids = {int(i) for i in (out.get("source_memory_ids") or [])}
        except (TypeError, ValueError):
            rolled_ids = set()
        if rolled_ids:
            conn = db.connect()
            try:
                voided = {r["memory_id"] for r in db.voided_evidence(conn, code)}
            finally:
                conn.close()
            revived = sorted(rolled_ids & voided)
            if revived:
                for mid in revived:
                    _mark_persona_stale(code, mid)
                _sk = ("project_stale" if store.split_project(code) is not None
                       else "persona_stale")
                out["warnings"] = [f"回滚目标版的来源含已作废证据 {revived}：已重标 "
                                   f"{_sk}，夜间任务将重编剔除该条款"]
    return out
