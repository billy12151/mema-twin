"""偏好与治理动作（v0.3.8 从 server.py 拆出）：write / get / taxonomy / pending /
resolve / void / status。

write 经归一门（v0.3.8 B）：三维度值未命中清单即整笔打回（附动态清单 + 裁定
票据），Agent 必须问用户 resolve(map|canonicalize) 后重试——首写即问，不留
杂项桶。taxonomy 动态化：清单从 twin_types 实时读（治理追加/自建码立刻可见）。
"""
from __future__ import annotations

import datetime as _dt
import json
import sqlite3

from . import db, flow, identity, normalize, scan, store, taxonomy, templates

_RAW_MAX_CHARS = 200      # 三维度值：短枚举说法
_CONTENT_MAX_CHARS = 8000  # 偏好正文

# S6（v0.6.1）：write hint 同 client+work_type+版本 第二次起省略——指引非契约，
# 重复沉淀场景每次都带同一句是纯 token 税（实测卡点 6）。duplicate=true 的
# note 不受影响（幂等提示必须保留）。进程内记忆，重启重现，容量帽防灌爆。
_WRITE_HINT_SEEN: dict[tuple[str, str], int] = {}
_WRITE_HINT_CAP = 4096
# S7（v0.6.1）：相似提示阈值——difflib 字面相似度（纯词法，非语义判定）。
# 0.82 实测校准（方案附记）：同义改写样例 0.93、同条增补样例 0.84（须命中）、
# 无关样例 ~0.30（须不命中）——0.85 会漏增补型，0.82 三点全覆盖；
# quick_ratio 0.75 预筛（quick_ratio≥ratio 恒成立，数学上无漏报）
_SIM_THRESHOLD = 0.82
_SIM_QUICK = 0.75
_SIM_MAX_CHARS = 2000  # 任一侧超长跳过（防 8000² ratio 阻塞请求路径）
_SIM_MAX_ROWS = 100    # 比对集帽：最近 100 行


def _today() -> str:
    return _dt.date.today().isoformat()


def _seen_hint(client: str, code: str, version: int | None) -> bool:
    """S6：同 client+code+active 版本 已提示过 hint → True（本次省略）。
    键含租户前缀（多租户形态同宿主跨租户不串扰——R2 险-3）。"""
    from . import tenant as _tenant
    key = (f"{_tenant.current_tenant() or ''}:{client or ''}", code or "")
    if len(_WRITE_HINT_SEEN) >= _WRITE_HINT_CAP and key not in _WRITE_HINT_SEEN:
        _WRITE_HINT_SEEN.clear()
    ver = int(version) if version is not None else 0
    if _WRITE_HINT_SEEN.get(key) == ver:
        return True
    _WRITE_HINT_SEEN[key] = ver
    return False


def _rank_similar(new_text: str, items: list[dict], text_key: str,
                  threshold: float, project: tuple[str, ...] | None = None) -> list[dict]:
    """公共相似比对核心（v0.6.2 D5 抽取，S7/D5/normalize.similar_values 共用
    护栏：任一侧 >2000 字符跳过、长度差 >4 倍跳过、quick 0.75 预筛、
    ratio≥threshold、最多 3 条、按 ratio 降序）。items 需含 text_key 字段；
    project 指定响应白名单键（None=原条目全字段——调用方必须显式投影，防
    快照/正文全文经相似通道泄漏进响应，R1 P1-2/P1-3）。"""
    from difflib import SequenceMatcher
    if len(new_text) > _SIM_MAX_CHARS:
        return []
    sim: list[dict] = []
    for item in items:
        old = item.get(text_key) or ""
        if not old or len(old) > _SIM_MAX_CHARS:
            continue
        if max(len(old), len(new_text)) > 4 * min(len(old), len(new_text)):
            continue
        sm = SequenceMatcher(None, old, new_text)
        if sm.quick_ratio() < _SIM_QUICK:
            continue
        ratio = sm.ratio()
        if ratio >= threshold:
            out = ({k: item[k] for k in project if k in item}
                   if project else dict(item))
            out["ratio"] = round(ratio, 2)
            sim.append(out)
            if len(sim) >= 3:
                break
    sim.sort(key=lambda x: -x["ratio"])
    return sim


# W3（v0.7.0）：跨工种同文扇出提示——同一段文字已写在同受众其他工种时写入
# 当场可见（软提示不拦截；对「逐工种扇出」的动机案例只能告知代价，不能阻止）。
# 阈值 ≥2 个其他工种（受众级写入阈值 1——工种级副本与受众级偏好该二选一）。
_FANOUT_MIN_TYPES = 2
# 比对窗帽：同受众活跃行数超大时跳过检测（回 cross_type_echo_skipped），
# 不做部分检测——部分结果会误导「只有这几个工种有」。
_FANOUT_SCAN_MAX = 5000


def _cross_type_echo(conn, exclude_wt: str, audience_code: str,
                     exclude_id: int, content: str) -> list[dict] | None:
    """同受众其他工种里的同文行（None=超出比对窗跳过检测）。与 add_local_evidence
    同一去重键 db._dedup_digest（NFKC+空白归一后 sha256，词法判定：措辞改一个字
    即不命中）。aud- 受众级行与已 void 行不在比对集（status 过滤 + aud- 前缀
    ESCAPE 转义排除——裸 _ 是 LIKE 单字符通配，不转义会误排未来 aud* 开头的
    自建工种码）；受众列不相等不比对。比对窗=长度粗筛 n//4..n*4 内的活跃行数
    （去重键规范化后长度几乎不变）。"""
    n = len(content or "")
    rows = conn.execute(
        "SELECT memory_id, work_type, content FROM twin_evidence"
        " WHERE status IN ('uncompiled','compiled') AND audience=?"
        " AND work_type != ? AND work_type NOT LIKE 'aud\\-%' ESCAPE '\\'"
        " AND memory_id != ?"
        " AND LENGTH(content) BETWEEN ? AND ?"
        " ORDER BY memory_id DESC LIMIT ?",
        (audience_code, exclude_wt, exclude_id,
         max(1, n // 4), n * 4, _FANOUT_SCAN_MAX + 1)).fetchall()
    if len(rows) > _FANOUT_SCAN_MAX:
        return None
    digest = db._dedup_digest(content)
    hits: list[dict] = []
    for r in rows:
        if db._dedup_digest(r["content"] or "") == digest:
            hits.append({"memory_id": int(r["memory_id"]),
                         "work_type": r["work_type"] or ""})
    return hits


# ---- v0.8.0 个人偏好层写入比对（正向 same_text_copies / 反向 glb_echo / 误吸提示）----

_SAME_TEXT_SCAN_MAX = 5000   # 比对窗帽（沿 _cross_type_echo 先例），超窗回 skipped
_SAME_TEXT_LIST_CAP = 8      # 响应列表帽（R2-乙 3b：34 份扇出场景响应会膨胀；
                             # total 键给全量数）


def _same_text_copies(conn, exclude_id: int, content: str) -> list[dict] | None:
    """不限受众的词法同文比对（v0.8.0 global 写入用，R2-乙 1b 正向）：工种级 +
    受众级行**含 aud-**（R2-甲 X1——表头规则的已知副本之一就在 aud-engineering），
    排除 glb 自身。返回命中列表（None=超窗跳过）。与 _cross_type_echo 同去重键
    （词法判定：改一字即不命中——局限由调用方的空结果说明转达）。"""
    n = len(content or "")
    digest = db._dedup_digest(content)
    if not digest:
        return []
    rows = conn.execute(
        "SELECT memory_id, work_type, audience, subject, content FROM twin_evidence"
        " WHERE status IN ('uncompiled','compiled') AND work_type != 'glb'"
        " AND work_type NOT LIKE 'proj-%'"  # v0.9：项目规矩不参与跨桶同文比对（拍板1）
        " AND memory_id != ?"
        " AND LENGTH(content) BETWEEN ? AND ?"
        " ORDER BY memory_id DESC LIMIT ?",
        (exclude_id, max(1, n // 4), n * 4, _SAME_TEXT_SCAN_MAX + 1)).fetchall()
    if len(rows) > _SAME_TEXT_SCAN_MAX:
        return None
    hits: list[dict] = []
    for r in rows:
        if db._dedup_digest(r["content"] or "") == digest:
            hits.append({"memory_id": int(r["memory_id"]),
                         "work_type": r["work_type"] or "",
                         "audience": r["audience"] or "",
                         "subject": (r["subject"] or "")[:40]})
    hits.sort(key=lambda h: h["memory_id"])
    return hits


def _glb_echo(conn, exclude_id: int, content: str) -> dict | None:
    """工种级/受众级写入对 glb 桶的反向同文比对（R2-乙 1b）：个人偏好层已有
    同条时提示，防 glb 存在后偏好被重复写回工种层、分叉重生（_cross_type_echo
    以 audience=? 为必要条件，对 glb 行天然失明——必须单独比对）。"""
    digest = db._dedup_digest(content)
    if not digest:
        return None
    rows = conn.execute(
        "SELECT memory_id, subject, content FROM twin_evidence"
        " WHERE work_type='glb' AND status IN ('uncompiled','compiled')"
        " AND memory_id != ?", (exclude_id,)).fetchall()
    for r in rows:
        if db._dedup_digest(r["content"] or "") == digest:
            return {"memory_id": int(r["memory_id"]),
                    "subject": (r["subject"] or "")[:40]}
    return None


def _misfit_names(conn, content: str) -> str | None:
    """global 写入的误吸软提示（R2-乙 P2-6）：正文含工种/受众名或别名时提醒
    「换一个工种还成立吗」。词法子串、不拦截；返回命中的名称串（≤5 个）。"""
    lc = (content or "").lower()
    names: list[str] = []
    for kind in ("work_type", "audience"):
        for t in taxonomy.all_types(kind):
            for cand in (t.zh, t.en, *(t.aliases or ())):
                c = (cand or "").strip().lower()
                if len(c) >= 2 and c not in names and c in lc:
                    names.append(c)
            if len(names) >= 5:
                return "、".join(names[:5])
    return "、".join(names[:5]) if names else None


def _similar_existing(conn, wt_code: str, exclude_id: int, new_text: str) -> list[dict]:
    """S7 相似提示（软通道）：difflib 字面相似度——纯词法非语义判定，不拦截
    不落票，落库后把「库里有长得像的」递给 Agent 自裁（是否 void 新写的）。
    护栏：任一侧 >2000 字符跳过（防 8000² ratio 阻塞）、长度差 >4 倍跳过、
    quick_ratio 预筛、最多 3 条、比对集最近 100 行、排除自身。核心循环已抽
    _rank_similar（D5 孤儿票共用）。"""
    rows = conn.execute(
        "SELECT memory_id, subject, content FROM twin_evidence"
        " WHERE work_type=? AND status IN ('uncompiled','compiled')"
        " AND memory_id != ? ORDER BY memory_id DESC LIMIT ?",
        (wt_code, exclude_id, _SIM_MAX_ROWS)).fetchall()
    items = [{"memory_id": int(r["memory_id"]),
              "subject": r["subject"] or "",
              "content": r["content"] or ""} for r in rows]
    return _rank_similar(new_text, items, "content", _SIM_THRESHOLD,
                         project=("memory_id", "subject"))


def _orphan_tickets(conn, client: str, new_text: str) -> list[dict]:
    """D5 孤儿票提示（v0.6.2）：同宿主此前被拒写入的挂票（有快照）与本次正文
    相似 → 疑似已被本次取代（维度合法化后重试成功），提示 Agent 显式 reject。
    关联口径=同 client+正文相似；mapped/canonicalized 票不进扫描（已裁定）；
    服务端不自动关票（作废动作归 Agent——R2 险-6 guidance 提醒核维度）。
    client 空串（stdio 无头）参与匹配：单机形态全部调用天然同宿主（R2 险-3
    的跨宿主串扰只存在于带头 http 形态，那里 client 非空正常区分）。"""
    if len(new_text) > _SIM_MAX_CHARS:
        return []
    rows = conn.execute(
        "SELECT id AS pending_id, type_kind, raw_value, content_snapshot"
        " FROM twin_pending_values WHERE client=? AND status='pending'"
        " AND content_snapshot != '' ORDER BY id DESC LIMIT ?",
        (client, _SIM_MAX_ROWS)).fetchall()
    items = [{"pending_id": int(r["pending_id"]), "type_kind": r["type_kind"],
              "raw_value": r["raw_value"],
              "content_snapshot": r["content_snapshot"]} for r in rows]
    return _rank_similar(new_text, items, "content_snapshot", _SIM_THRESHOLD,
                         project=("pending_id", "type_kind", "raw_value"))


def _action_write(data: dict) -> dict:
    content = str(data.get("content") or "").strip()
    if not content:
        return {"ok": False, "error": "invalid_input", "field": "content", "reason": "required"}
    if len(content) > _CONTENT_MAX_CHARS:
        return {"ok": False, "error": "invalid_input", "field": "content",
                "reason": f"超出 {_CONTENT_MAX_CHARS} 字符上限"}
    # 受众级沉淀（v0.3.6 AR-5）：scope=audience 表示"对该受众的通用偏好"，
    # 不属于任何工作类型——work_type 可省略，落到 aud-{audience} 证据行。
    # v0.8.0：scope=global 表示"owner 个人对产出物的偏好"（§1 定义：与受众正交、
    # 优先级最低）——三维度全部可省，落到 glb 证据行
    scope = data.get("scope")
    if scope is not None and scope not in ("audience", "global", "project"):
        return {"ok": False, "error": "invalid_input", "field": "scope",
                "reason": "scope 仅接受 audience（受众级偏好）、global（个人偏好）或 "
                          "project（项目规矩）；普通类型偏好不要传"}
    audience_scoped = scope == "audience"
    global_scoped = scope == "global"
    project_scoped = scope == "project"
    # v0.9 互斥硬门（方案 §2.1）：一条证据只落一层。各路径 kinds 循环不含
    # 不属于它的维度，静默忽略不行（R2 对抗 P1-1：普通路径漏查会让项目规矩
    # 静默落成工种证据）——统一显式打回。
    _DIM_KINDS = ("work_type", "audience", "purpose")
    raw_project = str(data.get("project") or "").strip()
    if project_scoped:
        for kind in _DIM_KINDS:
            if str(data.get(kind) or "").strip():
                return {"ok": False, "error": "invalid_input", "field": kind,
                        "reason": "项目规矩不带其他维度——工种/受众/用途与项目正交；"
                                  "若这条依赖工种或受众，它不是项目规矩"}
    else:
        if raw_project:
            return {"ok": False, "error": "invalid_input", "field": "project",
                    "reason": ("个人偏好不带项目维度——换项目仍成立的才是个人偏好"
                               if global_scoped else
                               "写项目规矩用 twin(action=\"write\", data={\"scope\":"
                               " \"project\", \"project\": \"<清单内项目名>\"})")}
    if global_scoped:
        # 个人偏好不带维度（owner 定义：与给谁看、做什么无关）。紧跟 scope 解析、
        # 先于 task_id 查库（R2-甲 D2）；strip 后非空才算传了。
        # v0.9：字面三维度元组，不随 taxonomy.KINDS 扩容（D1——否则 project
        # 缺席键会被 :329 直取 KeyError，R1 P0-1 deploy 级）
        for kind in _DIM_KINDS:
            if str(data.get(kind) or "").strip():
                return {"ok": False, "error": "invalid_input", "field": kind,
                        "reason": "个人偏好不带维度——与给谁看、做什么无关；"
                                  "若这条依赖受众或工种，它不是个人偏好"}
    # work_type 字面 glb 未带 scope=global → 直接打回指路，不铸票（R2-乙 8a：
    # 走归一门会制造一张「glb 归到哪」的裁定义务票）
    if not global_scoped and str(data.get("work_type") or "").strip() == store.GLOBAL_CODE:
        return {"ok": False, "error": "invalid_input", "field": "work_type",
                "reason": "glb 是个人偏好层保留码——写个人偏好用 "
                          "twin(action=\"write\", data={\"scope\": \"global\"})（不带维度）"}
    required = (() if global_scoped else
                ("audience", "purpose") if audience_scoped
                else ("project",) if project_scoped
                else ("work_type", "audience", "purpose"))
    # 任务上下文维度继承（#959，v0.3.10）：改稿/返工现场沉淀偏好时，缺省维度沿用
    # 所属任务行的三维度——task_start 建档时已过归一门（canonical code），重复重判
    # 属多余打扰。显式传入优先于继承；只补必填维度（scope=audience 不继承
    # work_type）；裸写不传 task_id 照旧全显式走归一门（#951 数据入口正确性不动）。
    inherited: list[str] = []
    task_ctx: dict | None = None
    raw_tid = data.get("task_id")
    if raw_tid is not None:
        if isinstance(raw_tid, bool) or not isinstance(raw_tid, (int, str)):
            return {"ok": False, "error": "invalid_input", "field": "task_id",
                    "reason": f"invalid task_id: {raw_tid!r}（任务整数 id，task_recent/task_get 可查）"}
        try:
            tid = int(raw_tid)
        except ValueError:
            return {"ok": False, "error": "invalid_input", "field": "task_id",
                    "reason": f"invalid task_id: {raw_tid!r}（任务整数 id，task_recent/task_get 可查）"}
        if str(tid) != str(raw_tid).strip() and not isinstance(raw_tid, int):
            return {"ok": False, "error": "invalid_input", "field": "task_id",
                    "reason": f"invalid task_id: {raw_tid!r}（任务整数 id，task_recent/task_get 可查）"}
        flow.ensure_schema()  # fresh 库直传 task_id 也走 not_found 判定，而非 no such table
        record = flow.get_task(tid)
        if not record:
            return {"ok": False, "error": "invalid_input", "field": "task_id",
                    "reason": f"任务 #{tid} 不存在（task_recent/task_get 查 id）"}
        task_ctx = record
        for f in required:
            if not str(data.get(f) or "").strip():
                v = str(record.get(f) or "").strip()
                if v:
                    data[f] = v
                    inherited.append(f)
    for f in required:
        if not str(data.get(f) or "").strip():
            reason = ("required"
                      if task_ctx is None
                      else f"required——任务 #{task_ctx.get('id')} 的 {f} 为空，继承不到，请显式传入")
            return {"ok": False, "error": "invalid_input", "field": f, "reason": reason}
        if len(str(data[f])) > _RAW_MAX_CHARS:
            return {"ok": False, "error": "invalid_input", "field": f,
                    "reason": f"超出 {_RAW_MAX_CHARS} 字符上限（维度值应是短枚举说法）"}
    # 用户 tags 剥离 twin: 前缀（对抗 review#13）：维度命名空间只归归一层管
    # （校验先于归一门——轮2 P3-3：miss+脏 tags 不该先制造裁定义务再被打回）
    raw_tags = data.get("tags") or []
    if not isinstance(raw_tags, list):
        return {"ok": False, "error": "invalid_input", "field": "tags",
                "reason": "tags 必须是字符串列表"}
    user_tags = [str(t) for t in raw_tags
                 if not str(t).startswith("twin:") and str(t) != "twin-preference"]
    # v0.6.2 D4（R2 炸-2）：client 提取前置到归一门之前——miss 经 normalize_value
    # 带进票据（client 列），否则票据宿主归属落空串、D5 孤儿匹配上线即死。
    # 副作用声明：脏 client + 归一 miss 的错误优先级从 unmatched_value 变
    # invalid_input（client 校验先行），测试钉住。
    client = identity.effective_client(data) or ""
    conn = db.connect()
    dims: dict = {}
    misses: list[dict] = []
    try:
        # v0.8.0：个人偏好无维度可归一（必填集为空，kinds=()）
        # v0.9（D1/R1 P0-1）：四态全部字面元组——普通路径绝不引用 taxonomy.KINDS，
        # 否则 KINDS 扩 project 后 data["project"] 直取 KeyError → 每笔普通
        # write internal_error（test_write_strips_twin_namespace_tags 实证复现）
        kinds = (() if global_scoped else
                 ("audience", "purpose") if audience_scoped else
                 ("project",) if project_scoped else
                 ("work_type", "audience", "purpose"))
        for kind in kinds:
            # 归一门（v0.3.8）：未命中不落库——收集后整笔打回
            r = normalize.normalize_value(kind, str(data[kind]), conn,
                                          content=content, client=client,
                                          source_kind="write")
            if r.get("error"):
                return {"ok": False, "error": "invalid_input", "field": kind, "reason": r.get("reason")}
            dims[kind] = r
            if not r.get("ok"):
                misses.append(r)
    finally:
        conn.close()
    if misses:
        gate = normalize.gate_reject(misses)
        if gate is not None:
            return gate
        # 全部被并发裁定：dims 已被 gate_reject 就地改写为命中
    if audience_scoped:
        aud_code = dims["audience"]["code"]
        dims["work_type"] = {"ok": True, "kind": "work_type", "raw": "(受众级偏好)",
                             "code": store.audience_profile_code(aud_code),
                             "label_zh": dims["audience"].get("label_zh"), "matched_by": "audience_scope"}
    elif global_scoped:
        # 合成 dims 即响应 dimensions 键（R2-甲 D4）；subject 固定「个人偏好」（D5）
        dims["work_type"] = {"ok": True, "kind": "work_type", "raw": "(个人偏好)",
                             "code": store.GLOBAL_CODE, "label_zh": "个人偏好",
                             "matched_by": "global_scope"}
    elif project_scoped:
        # v0.9 项目规矩落 proj-{code} 哨兵（mema #1796）。六键全补——
        # _evidence_values._code() 以 ok 为闸，缺 ok 会让 work_type 落 NULL
        # 全链静默失效（R1 P1-1）。dims["project"] 已由归一循环填好，勿覆盖。
        dims["work_type"] = {"ok": True, "kind": "work_type",
                             "raw": f"(项目规矩:{dims['project'].get('raw')})",
                             "code": store.project_code(dims["project"]["code"]),
                             "label_zh": dims["project"].get("label_zh"),
                             "matched_by": "project_scope"}
        # 条件化对比确认（拍板5，D10）：raw 与 code casefold 直等=精确正名命中；
        # 别名/模糊命中或清单有近似名 → 附 similar_note 提示对比，精确命中只回显
        _pc = dims["project"]["code"]
        _precise = raw_project.casefold() == _pc.strip().casefold()
        conn2 = db.connect()
        try:
            _rows = db.type_rows(conn2, "project")
        finally:
            conn2.close()
        _sim = normalize.similar_values(
            raw_project, [{"code": r["code"], "zh": r["label_zh"]} for r in _rows
                          if r["code"] != _pc])
        if not _precise or _sim:
            _near = "、".join(s["zh"] for s in _sim[:3])
            note = f"已写入项目「{dims['project'].get('label_zh')}」"
            if _near:
                note += f"，清单存在近似项（{_near}）——请对比 description 确认没写错桶"
            elif not _precise:
                note += "（经别名命中）——请确认解析到了预期项目"
            out_project_note = note
        else:
            out_project_note = None
    # v0.5.0 本地化（#1604）：偏好本体直写 twin_evidence（词法去重 + 本地发号，
    # 事务在 db.add_local_evidence 内）。tags 前缀家族（twin:/twin-preference）
    # 是 mema 桶行的维度外化物，自持库维度就在行上不再需要；user_tags 与
    # source_ref 原样落行（API 契约保留）。
    tags_json = json.dumps(user_tags, ensure_ascii=False)
    source_ref = str(data.get("source_ref") or "")
    subject = str(data.get("subject") or (
        f"受众级偏好：{dims['audience'].get('label_zh') or dims['audience'].get('raw')}"
        if audience_scoped
        else "个人偏好" if global_scoped
        else f"项目规矩：{dims['project'].get('label_zh') or dims['project'].get('raw')}" if project_scoped
        else f"工作偏好：{dims['work_type'].get('raw')}"))
    # v0.5.1：调用方宿主标识随证据行落库（此前只喂审计，证据行没有归因；
    # 页面「写入方」显示的就是这个值）。http 头存在时头是权威，见 identity。
    conn = db.connect()
    try:
        res = db.add_local_evidence(conn, dims, subject=subject, content=content,
                                    tags_json=tags_json, source_ref=source_ref,
                                    client=client)
        mid = res["memory_id"]
        out: dict = {"ok": True, "duplicate": res["duplicate"],
                     "memory_id": mid, "evidence_id": mid,
                     "memory": {"id": mid, "subject": subject},
                     "dimensions": dims}
        if inherited:
            # 继承透明面：哪些维度来自任务行（显式传入的不在此列）
            out["dims_inherited"] = inherited
        if project_scoped and out_project_note:
            # 条件化对比确认（拍板5）：别名/模糊命中或近似名在场才附；精确命中只回显
            out["project_similar_note"] = out_project_note
        # v0.6.2 D5 孤儿票提示（插桩在 dup 分支前，两路共用——R1 P2-6）：同宿主
        # 此前被拒的写入若与本次正文相似，疑似已被本次（维度合法化后）取代——
        # 提示 Agent 显式 reject 关票，服务端不自动关（作废动作归 Agent）
        orphans = _orphan_tickets(conn, client, content)
        if orphans:
            out["orphan_pending_tickets"] = orphans
            out["orphan_guidance"] = (
                "以上挂票疑似已被本次写入取代（维度已合法化）——确认后 "
                "resolve(reject) 关闭。先核对 type_kind/raw_value 是否属本次被拒"
                "写入的维度：不同维度的挂票可能是另一笔未完成写入，勿盲目 reject")
        if res["duplicate"]:
            out["note"] = (f"{'该项目' if project_scoped else '同类型'}已存在内容完全相同的"
                           "偏好（词法去重命中），本次未重复写入；本响应即幂等成功，"
                           "请勿重试、也无需改写")
            return out
        # S7 相似提示（软通道，不拦截）：库里有字面相似的既有偏好时递给 Agent
        # 自裁——相似≠重复，服务端不判语义（v0.5.0 拍板），是否 void 新写的由
        # Agent/用户裁定
        sim = _similar_existing(conn, dims["work_type"]["code"], mid, content)
        if sim:
            out["similar_existing"] = sim
        client_id = client or ""
        wt_code = dims["work_type"]["code"]
        if global_scoped:
            # v0.8.0：个人偏好写入做不限受众的词法同文比对（R2-乙 1b——只做正向
            # 会让 glb 存在后 Agent 把偏好重复写回工种层、分叉重生；含 aud- 行，
            # R2-甲 X1——动机案例的已知副本之一在受众级）。工种级 echo 对 glb 行
            # 天然失明（SQL 以 audience=? 为必要条件），跳过整段防 KeyError
            copies = _same_text_copies(conn, mid, content)
            misfit = _misfit_names(conn, content)
            if misfit:
                out["misfit_hint"] = (f"正文提到具体工种/受众（{misfit}）——"
                                      "换一个工种还成立吗？不成立请改按该维度沉淀")
            if copies is None:
                out["same_text_copies_skipped"] = "over_scan_cap"
            elif copies:
                out["same_text_copies"] = copies[:_SAME_TEXT_LIST_CAP]
                out["same_text_copies_total"] = len(copies)
                out["same_text_copies_guidance"] = (
                    "以上工种级/受众级副本与本次个人偏好同文——确认含义完全相同后 "
                    "void 副本（逐条经 owner 确认，不批量；void 不可逆；已编译副本"
                    "触发该类型夜间重编；来源非个人偏好的——公司规范/模板/受众要求"
                    "——保留）")
            else:
                out["same_text_copies_guidance"] = (
                    "词法同文比对未命中——改一字即不命中；已分叉的措辞副本"
                    "（如表头规则三处措辞不一）机器找不到，需 owner 自查")
        else:
            glb_hit = _glb_echo(conn, mid, content)
            if glb_hit:
                # 反向比对（R2-乙 1b）：个人偏好层已有同条，工种级重复沉淀会分叉
                out["glb_echo"] = glb_hit
                out["glb_echo_guidance"] = (
                    f"个人偏好层已有同条（memory_id={glb_hit['memory_id']}）——"
                    f"若是同一条偏好，勿重复沉淀到{'项目' if project_scoped else '工种'}层"
                    "（void 本条或让它留在原处，经 owner 确认）")
        if not global_scoped and not project_scoped:
            # W3 跨工种扇出提示（软提示不拦截）。插入点必须在 wt_code 赋值之后：
            # 两个分支都要用，放 if audience_scoped 之后会在普通写入分支引用未定义名
            # （NameError 穿出工具面——方案轮 1 P0 实锤）。duplicate=true 已提前返回，
            # 走到这里必然是新写入行（exclude_id=mid 排除自身）。
            echo = _cross_type_echo(conn, wt_code, dims["audience"]["code"],
                                    mid, content)
            if echo is None:
                out["cross_type_echo_skipped"] = "over_scan_cap"
            else:
                wt_list: list[str] = []
                for h in echo:
                    if h["work_type"] not in wt_list:
                        wt_list.append(h["work_type"])
                need = 1 if audience_scoped else _FANOUT_MIN_TYPES
                if len(wt_list) >= need:
                    out["cross_type_echo"] = {
                        "count": len(wt_list),
                        "work_types": wt_list[:8],
                        "memory_ids": [h["memory_id"] for h in echo][:8],
                    }
                    if audience_scoped:
                        out["echo_guidance"] = (
                            "以下工种级偏好与本受众级偏好同文（见 memory_ids）。"
                            "格式与结构类不进受众画像：本条若是格式类，保留工种级副本、"
                            "void 本条；若是口径类，经用户确认后 void 工种级副本"
                            "（void 不可逆；已编译过的副本会触发该类型夜间重编）")
                    else:
                        out["echo_guidance"] = (
                            f"同一段文字已写在 {len(wt_list)} 个其他工种"
                            "（见 work_types/memory_ids）。口径类偏好（详略/口吻/禁忌/"
                            "关注点）应收成受众级：scope=\"audience\" 写一条。格式类若是"
                            "您的个人偏好（换受众、换工种仍成立），经用户确认后 "
                            "scope=global 写一条并 void 工种级副本（void 不可逆；已编译"
                            "的副本会触发该类型夜间重编）；依赖受众/工种的仍逐工种写")
        if global_scoped:
            active = store.get_active(conn, store.GLOBAL_CODE)
            ver = active.get("version") if active else None
            if ver is not None:
                hint = (f"个人偏好层已有 v{ver}；本次偏好已入池未编译——"
                        "夜编会自动编入个人偏好层（compile(work_type=\"glb\")）")
            else:
                hint = ("尚无编译版个人偏好，可 twin(action=\"compile\", "
                        "data={\"work_type\": \"glb\"}) 生成 v1")
            hint += "；个人偏好是缺省底色（优先级最低）：工种 persona/受众画像另有规定时以它们为准"
            if not _seen_hint(client_id, wt_code, ver):
                out["hint"] = hint
        elif audience_scoped:
            zh = dims["audience"].get("label_zh") or dims["audience"]["raw"]
            hint = (f"已沉淀为对「{zh}」的受众级通用偏好（不绑定工作类型）；"
                    "该受众有新证据时，夜间任务会重抽象其画像，"
                    "对该受众的任何任务开工时自动带上")
            if not _seen_hint(client_id, wt_code, None):
                out["hint"] = hint
        elif project_scoped:
            # v0.9 项目专用 hint（R2 对抗 P3-1：普通 else 臂「已有 persona prompt」
            # 话术失真，会诱导错误动作预期）
            _act = store.get_active(conn, wt_code)
            _ver = _act.get("version") if _act else None
            if _ver is not None:
                hint = (f"项目「{dims['project'].get('label_zh')}」已有规矩 v{_ver}；"
                        "本次已入池未编译——夜编项目支线会自动编入，开工注入下次生效")
            else:
                _n = len(db.uncompiled_evidence(conn, wt_code))
                hint = (f"项目「{dims['project'].get('label_zh')}」尚无编译版规矩"
                        f"（未编译 {_n} 条）——可 twin(action=\"compile\", "
                        f"data={{\"work_type\": \"{wt_code}\"}}) 生成 v1，"
                        "或等夜编项目支线统一处理")
            hint += "；项目规矩优先级：低于你当场的指示，高于 persona/受众/个人偏好"
            if not _seen_hint(client_id, wt_code, _ver):
                out["hint"] = hint
        else:
            active = store.get_active(conn, dims["work_type"]["code"])
            ver = active.get("version") if active else None
            if ver is not None:
                hint = (f"{dims['work_type']['label_zh']} 已有 persona prompt v{ver}；"
                        "本次偏好已入池未编译——无需立即整理，"
                        "由用户决定何时 compile，或等定时扫描统一处理")
            else:
                hint = (f"{dims['work_type']['label_zh']} 尚无 persona prompt，"
                        "可 twin(action=\"compile\") 生成 v1"
                        f"（{templates.STRONG_MODEL_NOTE}）")
            if not _seen_hint(client_id, wt_code, ver):
                out["hint"] = hint
    finally:
        conn.close()
    return out


def _plan_stats(conn) -> dict:
    """执行统计面（v0.4 P2，现用现算）：口径=分母为全部任务（不剔 superseded），
    用于趋势观察不作考核（help/status 条目同款声明）。"""
    q = conn.execute
    tasks_total = q("SELECT COUNT(*) AS c FROM twin_tasks").fetchone()["c"]
    tasks_planned = q(
        "SELECT COUNT(DISTINCT task_id) AS c FROM twin_plan_steps").fetchone()["c"]
    steps = q(
        "SELECT status, COUNT(*) AS c FROM twin_plan_steps GROUP BY status").fetchall()
    by = {r["status"]: int(r["c"]) for r in steps}
    wm = int(flow.get_meta("plan_eval_watermark") or 0)
    unevaluated = q(
        "SELECT COUNT(*) AS c FROM twin_tasks WHERE status IN"
        " ('submitted','superseded') AND id > ?", (wm,)).fetchone()["c"]
    # 采纳率观测（v0.4.4 W2）：交付任务里带计划的比例——分母只算 submitted
    # （close/被让位不进），旧库历史 submitted 会稀释读数，看增量任务为主
    tasks_submitted = q("SELECT COUNT(*) AS c FROM twin_tasks"
                        " WHERE status='submitted'").fetchone()["c"]
    submitted_with_plan = q(
        "SELECT COUNT(*) AS c FROM twin_tasks t WHERE t.status='submitted'"
        " AND EXISTS(SELECT 1 FROM twin_plan_steps WHERE task_id=t.id)"
    ).fetchone()["c"]
    tool = q("SELECT COUNT(*) AS c,"
             " SUM(CASE WHEN outcome!='success' THEN 1 ELSE 0 END) AS f"
             " FROM twin_tool_usage").fetchone()
    # 沉淀门看板（v0.8.1）：声明率与门失效不变量。silent 按部署水位过滤——
    # 历史存量从未过门、绝大多数两源皆空，无水位则首晚起夜夜误报（方案 §2.7）
    _since_row = conn.execute(
        "SELECT value FROM twin_meta WHERE key='sediment_gate_since_id'").fetchone()
    _since = int(_since_row["value"]) if _since_row else 0
    sediment_declared = q("SELECT COUNT(*) AS c FROM twin_tasks"
                          " WHERE status='submitted' AND no_sediment=1").fetchone()["c"]
    sediment_declared_empty = q(
        "SELECT COUNT(*) AS c FROM twin_tasks WHERE status='submitted'"
        " AND no_sediment=1 AND (no_sediment_reason IS NULL"
        " OR TRIM(no_sediment_reason)='')").fetchone()["c"]
    sediment_silent = q(
        "SELECT COUNT(*) AS c FROM twin_tasks t WHERE t.status='submitted' AND t.id > ?"
        " AND NOT EXISTS(SELECT 1 FROM twin_plan_steps s WHERE s.task_id=t.id"
        " AND s.reflection IS NOT NULL AND TRIM(s.reflection)!='')"
        " AND NOT EXISTS(SELECT 1 FROM twin_tool_usage u WHERE u.task_id=t.id)"
        " AND t.no_sediment=0", (_since,)).fetchone()["c"]
    playbooks: dict = {}
    for r in q(
            "SELECT key, version, last_used_client, last_used_at, content_md"
            " FROM twin_playbooks"
            " WHERE status='active' ORDER BY key").fetchall():
        content = r["content_md"] or ""
        playbooks[r["key"]] = {
            "active_version": int(r["version"]),
            "last_used_client": r["last_used_client"],
            "last_used_at": r["last_used_at"],
            # v0.7.6 6f：体积可见性（6000/50 纯文案此前零观测面，机器帽 60k=
            # 10 倍静默余量；本地镜像实测 v1→v4 单调涨 1376→5911 字节）
            "size_chars": len(content),
            "over_budget": len(content) > templates.BUDGET_PB_CHARS,
            "rule_count": sum(1 for ln in content.splitlines()
                              if ln.startswith("- ")),  # 顶层口径（IR-2 BUG-3：
            # lstrip 会把嵌套子项也计入，系统性高估条数诱发过早压缩）
        }
    pb_rejects = []
    for key, raw in sorted(flow.list_meta("playbook_reject:").items()):
        try:
            rec = json.loads(raw)
        except (ValueError, TypeError):
            rec = {}
        if not isinstance(rec, dict):
            rec = {}
        pb_rejects.append({"key": key[len("playbook_reject:"):],
                           "count": rec.get("count"), "last_check": rec.get("last_check"),
                           "last_at": rec.get("last_at")})
    out = {
        "tasks_total": tasks_total,
        "tasks_planned": tasks_planned,
        "tasks_submitted": tasks_submitted,
        "submitted_with_plan": submitted_with_plan,
        "steps_total": sum(by.values()),
        "steps_failed": by.get("failed", 0),
        "steps_skipped": by.get("skipped", 0),
        "steps_backfilled": int(q(
            "SELECT COUNT(*) AS c FROM twin_plan_steps WHERE backfilled=1"
        ).fetchone()["c"]),
        "open_blocking_questions": int(q(
            "SELECT COUNT(*) AS c FROM twin_plan_questions"
            " WHERE status='open' AND blocking=1").fetchone()["c"]),
        "tasks_unevaluated": unevaluated,
        "tool_usage_total": int(tool["c"] or 0),
        "tool_usage_fail": int(tool["f"] or 0),
        "sediment_declared": int(sediment_declared),
        "sediment_declared_empty": int(sediment_declared_empty),
        "sediment_silent": int(sediment_silent),
        "playbooks": playbooks,
        # v0.7.6 WS5：比率字段一句话口径（清单 P2 防看板误读；字段名零改动）
        "notes": {
            "submitted_with_plan": "交付时建过计划的比例（分母=tasks_submitted），"
                                   "流程采纳观测非质量指标；历史 submitted 稀释读数，看增量",
            "sediment_declared": "交付时走『无沉淀声明』通道的任务数（含防御性声明——"
                                 "有沉淀也带的；看趋势与增量，不按绝对值定性）",
            "sediment_declared_empty": "其中未带理由的空声明数（『声明为空标出』的落点；"
                                       "连续跳过模式看它与 declared 的比率趋势）",
            "sediment_silent": "部署水位（twin_meta.sediment_gate_since_id）之后交付且经验"
                               "通道全沉默且未声明的任务数——不变量检查：应恒为 0，>0 即门"
                               "失效信号（部署前历史任务不计）",
            "tool_usage_fail": "仅非常规路径（失败/重试/降级/首次成功）计数，非失败率；"
                               "分母口径见 tool_log help",
            "open_blocking_questions": "当前 open 且 blocking 的疑问数；不随任务交付"
                                       "自动关闭，已交付任务的遗留疑问保留计数",
            "tasks_unevaluated": "已收口（含 superseded）且在评估水位后的任务数；"
                                 "显式补评估同样推进水位",
            "steps_backfilled": "追认打卡计数（跳过打卡直接完成的事后补卡，合法，"
                                "非违规跳步）",
            "audit": "环形缓冲近期窗口计数，非全史；unreachable 单列不混入",
        },
    }
    if pb_rejects:
        out["playbook_rejected"] = pb_rejects
    # 审计面（v0.4.6）：调用计数与失败率——观测「agent 困在流程」类循环的直接
    # 指标（step_update/plan_* 高频 + ok 率低即空转信号）。环形缓冲近 2 万条，
    # 计数是近期窗口非全史。审计关闭（MEMA_TWIN_AUDIT=0）时返回 {"enabled": False}。
    stats = _audit_stats()
    if stats:
        out["audit"] = stats
    return out


def _audit_stats() -> dict:
    """审计日志摘要（v0.4.6）：现用现算（SQL 聚合，不全量解析 JSON）。
    unreachable 单列：mema 服务离线期间的失败不该混进「agent 空转失败率」
    （评审 P2-6）。"""
    from . import audit
    stats = audit.stats()
    if stats.get("enabled"):
        stats["last_24h"] = audit.recent_24h()
    return stats


def _global_candidates(conn) -> list[list[dict]] | None:
    """跨工种同文候选（v0.8.0，辅助面——R2-丙「名不副实」降级：只认词法同文，
    对已分叉措辞的动机案例产出为空，不是存量清单的主体）：工种级+受众级行
    （含 aud-，R2-甲 X1）词法同文 ≥2 落点才列。排除 glb 自身与空正文
    （R2-甲 W4 实证：空串与纯空白 digest 相同，不排会出整版假候选）。
    超过比对窗（5000 行）返回 None——status 整键省略，不静默出半扫清单
    （IR-12 B-7 / R1 B-7）。"""
    rows = conn.execute(
        "SELECT memory_id, work_type, audience, subject, content FROM twin_evidence"
        " WHERE status IN ('uncompiled','compiled') AND work_type IS NOT NULL"
        " AND work_type != 'glb' AND work_type NOT LIKE 'proj-%'"
        # v0.9：项目规矩不参与跨工种同文候选（拍板1——永不建议升格 global/工种）
        " AND TRIM(content) != ''"
        " ORDER BY memory_id DESC LIMIT 5001").fetchall()
    if len(rows) > 5000:
        return None  # 超窗：省略键优于看似完整的半扫清单（IR-1 必须修#1）
    groups: dict[str, list[dict]] = {}
    for r in rows:
        content = r["content"] or ""
        if len(content.strip()) < 8:
            continue  # 正文短于 8 字符不聚类（R2-甲 D13：过短同文无裁定价值）
        groups.setdefault(db._dedup_digest(content), []).append({
            "memory_id": int(r["memory_id"]),
            "work_type": r["work_type"],
            "audience": r["audience"] or "",
            "subject": (r["subject"] or "")[:40],
            "content_preview": content[:60] + ("…" if len(content) > 60 else ""),
        })
    out: list[list[dict]] = []
    for items in groups.values():
        if len({i["work_type"] for i in items}) >= 2:
            # 组内成员帽 20（IR-12 B-7：2400 同文行会让 status 回半 MB；20 条
            # 足供裁定，group_total 给全量数）
            shown = sorted(items, key=lambda i: i["memory_id"])[:20]
            shown[0]["group_total"] = len(items)
            out.append(shown)
        if len(out) >= 50:
            break  # 组数帽（R2-甲 D13）
    out.sort(key=lambda g: -len(g))
    return out


def _action_status(data: dict) -> dict:
    # v0.6.4（owner 拍板）：版本/画像明细**永远只回当前行**（active；无 active
    # 回最高版本）——全量历史没有真实消费方（夜间任务只看 uncompiled/stale
    # 信号；宿主只要 active+体积；人工增长曲线走 console 直连；rollback 版本
    # 发现有兜底：省略 version 回上一版、报错自带可用列表、get(version=) 按需）。
    # 响应 17KB→KB 级；历史明细经 get(version=) 按需取。数组缩短对按键消费的
    # 宿主是安全变化。
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT work_type, version, model, status, evidence_count, created_at, prompt_md"
            " FROM twin_prompt_versions ORDER BY work_type, version",
        ).fetchall()
        # v0.6.4：每工种只留当前行（active 优先，无 active 回最高版本）——
        # Python 后滤，实现简单性优先（86 行上限无性能压力）
        keep: dict[str, dict] = {}
        order: list[str] = []
        def _ver(row):
            # 病态 TEXT version 行降级（WS-A，donor 扫描守卫同款）：转换失败
            # 不参与版本比较——status 整库不得因单行腐化瘫痪
            try:
                return int(row["version"])
            except (TypeError, ValueError):
                return None

        for r in rows:
            wt = r["work_type"]
            cur = keep.get(wt)
            if cur is None:
                keep[wt] = dict(r)
                order.append(wt)
                continue
            r_v, c_v = _ver(r), _ver(cur)
            better = ((r["status"] == "active" and cur["status"] != "active")
                      or (r["status"] == cur["status"]
                          and r_v is not None and c_v is not None
                          and r_v > c_v))
            if better:
                keep[wt] = dict(r)
        rows = [keep[wt] for wt in order]
        versions: dict = {}
        audience_profiles: dict = {}
        project_profiles: dict = {}  # v0.9：项目规矩产物（proj- 哨兵，独立可见面）
        glb_row: dict | None = None  # v0.8.0：个人偏好层单例（不进 prompts 桶）
        for r in rows:
            if r["work_type"] == store.GLOBAL_CODE:
                glb_row = r
                continue
            aud = store.split_audience_profile(r["work_type"])
            proj = store.split_project(r["work_type"])
            if aud is not None:
                bucket, limit = audience_profiles, templates.BUDGET_AUD_CHARS
            elif proj is not None:
                bucket, limit = project_profiles, templates.BUDGET_PROJECT_CHARS
            else:
                bucket, limit = versions, templates.BUDGET_TYPE_CHARS
            v = bucket.setdefault(r["work_type"],
                                  {"work_type": r["work_type"], "active": None, "versions": []})
            item = dict(r)
            # v0.9.3：size 剥除溯源标注后计（口径=注入面，标注不计预算）
            size = len(store.strip_src_annotations(item.pop("prompt_md") or ""))
            item["size_chars"] = size  # v0.6.4：当前行体积；完整增长曲线走 console 直连
            v["versions"].append(item)
            if r["status"] == "active":
                v["active"] = r["version"]
                # 硬预算可见面（v0.3.7）：active 正文体积与超预算标记（常显不打扰；
                # 预算的强制力在编译规则，机器不拦）。v0.8.0 三桶三分；v0.9 project 桶
                v["size_chars"] = size
                v["over_budget"] = size > limit
        pending = db.list_pending(conn)
        # 受众画像触发器（AR-2）：证据数 ≠ 画像 evidence_count（或尚无画像）→ 需重抽象
        aud_counts = conn.execute(
            "SELECT audience, COUNT(*) AS n FROM twin_evidence"
            " WHERE audience IS NOT NULL AND work_type IS NOT NULL"
            " AND status != 'void'"  # v0.3.7：作废行不进画像触发计数
            " GROUP BY audience",
        ).fetchall()
        audience_stale: dict = {}
        prof_ev: dict = {}
        for prof in audience_profiles.values():
            if prof["active"] is not None:
                for vr in prof["versions"]:
                    if vr["version"] == prof["active"]:
                        prof_ev[prof["work_type"]] = vr.get("evidence_count")
        for r in aud_counts:
            aud = r["audience"]
            pcode = store.audience_profile_code(aud)
            m = prof_ev.get(pcode)
            if m != r["n"]:
                audience_stale[aud] = {"evidence": r["n"], "profile_evidence": m}
        out: dict = {"ok": True, "prompts": list(versions.values()),
                     "audience_profiles": list(audience_profiles.values()),
                     "audience_stale": audience_stale,
                     "pending_count": len(pending),
                     "uncompiled": db.evidence_stats(conn)}
        # v0.8.0 个人偏好层可见面（桶全空不出键，R2-甲 D15）；版本/证据数 int
        # 归一（IR-2 3c：TEXT 腐化行原样回显会泄漏 'corrupt'/'NaN'）
        if glb_row is not None:
            size = len(store.strip_src_annotations(glb_row["prompt_md"] or ""))  # v0.9.3 剥后计
            try:
                _gver = int(glb_row["version"])
            except (TypeError, ValueError):
                _gver = None
            try:
                _gec = int(glb_row["evidence_count"])
            except (TypeError, ValueError):
                _gec = None
            out["global_rules"] = {
                "version": _gver, "status": glb_row["status"],
                "size_chars": size, "evidence_count": _gec,
                "over_budget": size > templates.BUDGET_GLB_CHARS}
        # v0.9 项目规矩可见面（仿 global_rules 节；全空不出键；int 归一同款）
        if project_profiles:
            projects_out: dict = {}
            for pcode, prof in project_profiles.items():
                bare = store.split_project(pcode)
                ev_n = len(db.alive_evidence(conn, pcode))
                act = None
                for vr in prof["versions"]:
                    if vr.get("version") == prof.get("active"):
                        act = vr
                        break
                try:
                    _pver = int(prof["active"]) if prof.get("active") is not None else None
                except (TypeError, ValueError):
                    _pver = None
                projects_out[bare] = {
                    "version": _pver,
                    "status": (act or {}).get("status"),
                    "size_chars": (act or {}).get("size_chars", 0),
                    "evidence_count": ev_n,
                    "over_budget": ((act or {}).get("size_chars", 0)
                                    > templates.BUDGET_PROJECT_CHARS),
                }
            out["projects"] = projects_out
        cands = _global_candidates(conn)
        if cands is not None:
            out["global_candidates"] = cands
    finally:
        conn.close()
    # v0.3.7 夜间被拒计数（持续被拒/空转闭环的唯一出口信号，成功落版即清）
    flow.ensure_schema()
    rejects = []
    for key, raw in sorted(flow.list_meta("nightly_reject:").items()):
        try:
            rec = json.loads(raw)
        except (ValueError, TypeError):
            rec = {}
        if not isinstance(rec, dict):
            rec = {}
        rejects.append({"work_type": key[len("nightly_reject:"):],
                        "count": rec.get("count"), "last_check": rec.get("last_check"),
                        "last_at": rec.get("last_at")})
    if rejects:
        out["nightly_rejected"] = rejects
    # v0.3.7 条款作废待重编清单（夜间自动重编，成功落版即清）
    stale_list = []
    for key, raw in sorted(flow.list_meta("persona_stale:").items()):
        try:
            rec = json.loads(raw)
        except (ValueError, TypeError):
            rec = {}
        if not isinstance(rec, dict):
            rec = {}
        voided = rec.get("voided")
        stale_list.append({"work_type": key[len("persona_stale:"):],
                           "at": rec.get("at"),
                           "voided": voided if isinstance(voided, list) else []})
    if stale_list:
        out["persona_stale"] = stale_list
    # v0.9 项目规矩条款作废待重编（stale_meta_key 单点映射；键缺席即空，
    # 口径同 persona_stale；裸码出键——R2 复核 R7）
    proj_stale_list = []
    for key, raw in sorted(flow.list_meta("project_stale:").items()):
        try:
            rec = json.loads(raw)
        except (ValueError, TypeError):
            rec = {}
        if not isinstance(rec, dict):
            rec = {}
        voided = rec.get("voided")
        proj_stale_list.append({"project": key[len("project_stale:proj-"):],
                                "at": rec.get("at"),
                                "voided": voided if isinstance(voided, list) else []})
    if proj_stale_list:
        out["project_stale"] = proj_stale_list
    # v0.7.6 WS3b：晨报建议作废待裁清单（latest compile 权威；void 自动剔除条目；
    # version 供 owner 对照 active 版本识别旧清单；IR-1#3：version≠active 时
    # outdated=true 显式标注「清单属旧版」，并发替换错位不用人眼比对）
    cull_list = []
    active_ver_by_code = {}
    for r in rows:
        if r["status"] == "active":
            # IR-4 COS-5：TEXT 腐化行归一 None（不参与 outdated 判定）
            try:
                active_ver_by_code[r["work_type"]] = int(r["version"])
            except (TypeError, ValueError):
                pass
    for key, raw in sorted(flow.list_meta("cull_suggest:").items()):
        try:
            cull_rec = json.loads(raw)
        except (ValueError, TypeError):
            continue  # 脏值当空（照 persona_stale 显示守卫先例）
        if not isinstance(cull_rec, dict) or not cull_rec.get("items"):
            continue
        _cull_code = key[len("cull_suggest:"):]
        # IR-4 COS-5：两侧版本号 int 归一——TEXT 腐化行会字符串≠整数误判 outdated
        _cull_ver = cull_rec.get("version")
        try:
            _cull_ver_i = int(_cull_ver) if _cull_ver is not None else None
        except (TypeError, ValueError):
            _cull_ver_i = None
        cull_list.append({"work_type": _cull_code,
                          "at": cull_rec.get("at"),
                          "version": _cull_ver,
                          "outdated": bool(_cull_ver_i is not None
                                           and active_ver_by_code.get(_cull_code)
                                           != _cull_ver_i),
                          "items": cull_rec.get("items")})
    if cull_list:
        out["cull_suggestions"] = cull_list
    # 治理计数（v0.3.8：open_tasks 仅数 planning——submitted 已是终态）
    out["open_tasks"] = len(flow.open_tasks())
    # 执行统计面（v0.4 P2）：现用现算，趋势观察用不作考核
    try:
        stats_conn = db.connect()
        try:
            out["plan_stats"] = _plan_stats(stats_conn)
        finally:
            stats_conn.close()
    except sqlite3.Error:
        pass  # 软失败：统计面缺失不影响其余 status 输出
    # v0.5.0：mema 桶冲突计数（open_conflicts）随 sink 数据面退役整体移除
    #（拆分后偏好不在 mema，写时语义冲突检测亦不服务 twin——见方案 §3.4）
    try:
        notice = scan.scan_notice()
    except Exception:  # noqa: BLE001 —— 提醒是观测件，任何故障不击穿 status（twin_notices 同款）
        notice = None
    if notice:
        out["scan_notice"] = notice
    return out


def _action_get(data: dict) -> dict:
    # v0.4.8：get 复用 _supplement_payload（读通道补未编译增补）。函数内
    # 延迟 import——顶层会成环（pref → task → compile → pref，2026-11-09 实测）
    from . import task_actions
    wt = str(data.get("work_type") or "").strip()
    proj_name = str(data.get("project") or "").strip()
    if bool(wt) == bool(proj_name):
        return {"ok": False, "error": "invalid_input", "field": "project",
                "reason": ("work_type 与 project 二选一（单目一次只读一个）"
                           if wt else
                           "work_type 或 project 必传其一")}
    if proj_name:
        return _get_project(proj_name, data)
    version = _coerce_version_field(data)
    if version is False:
        return {"ok": False, "error": "invalid_input", "field": "version",
                "reason": f"invalid version: {data.get('version')!r}"}
    conn = db.connect()
    try:
        is_glb = wt == store.GLOBAL_CODE  # v0.8.0 个人偏好层单例短路
        aud = None if is_glb else store.split_audience_profile(wt)
        is_aud = aud is not None
        if is_glb:
            code = wt
        elif is_aud:
            # 受众画像只读通道（AR-6）：aud-{受众码} 可查全文；后缀必须是已知受众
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
                        "reason": "unknown code（先 twin(action=\"taxonomy\") 查码；"
                                  "治理追加值见 pending 票据）"}
        if version is not None:
            rec = store.get_version(conn, code, version)
        else:
            rec = store.get_active(conn, code)
    finally:
        conn.close()
    if version is not None and not rec:
        # 镜像降级下无版本身份（AR-6）：明确报不可版本化读取，不猜
        return {"ok": False, "error": "not_found",
                "reason": f"{code} 不存在版本 v{version}；若处于镜像降级状态，"
                          "版本化读取不可用——不带 version 调 get 可取 active 正文（已剥溯源标注）；"
                          "twin(action=\"status\") 查看版本概况"}
    if is_glb:
        # v0.8.0：个人偏好层读通道（R2-甲 W2——现码对所有非 aud 码一律挂
        # persona_supplement/persona_stale_notice，glb 须走独立键）
        out = {"ok": True, **rec} if rec else {
            "ok": True, "work_type": code, "prompt_md": None,
            "hint": "尚无编译版个人偏好；owner 说「这是我对所有产出的偏好」时 "
                    "twin(action=\"write\", data={\"scope\": \"global\"}) 沉淀，"
                    "积累后 compile(work_type=\"glb\") 生成 v1"}
        if rec and version is None:
            # v0.9.2：active 读=执行态（剥 changelog）；v0.9.3：再剥溯源标注
            out["prompt_md"] = store.strip_src_annotations(out["prompt_md"] or "")
            out.pop("changelog_md", None)
        if rec and version is None:
            out["global_rules_note"] = templates.GLOBAL_RULES_NOTE
        if version is None:
            out.update(task_actions._global_rules_supplement_payload(rec))
            out.update(task_actions._global_rules_stale_notice(
                code, (rec or {}).get("version")))
        return out
    if not rec:
        out: dict = {"ok": True, "work_type": code, "prompt_md": None,
                     "hint": "尚无 persona prompt；可先喂历史产出物或积累偏好后 compile"}
        # v0.4.8 B：读通道补未编译增补（逃生口完整性）——get 是 revise 等链路
        # 「上文不可见」时的取回口，此前只回全文不带增补。仅 work_type 读
        # active 时附；aud- 画像与 versioned 历史读不附（增补锚定 active 语义）
        if not is_aud and version is None:
            supp = task_actions._supplement_payload(code, None)
            if supp:
                out.update(supp)
                out["hint"] = ("该工作性质尚无编译版 persona，以上增补即已沉淀偏好，"
                               "按其执行；积累后可 twin(action=\"compile\") 生成 v1")
        return out
    out = {"ok": True, **rec}
    if version is None:
        # v0.9.2：active 读=执行态纯正文（剥 changelog）；v0.9.3：再剥溯源标注；
        # version=N 审计读保留全文
        out.pop("changelog_md", None)
        out["prompt_md"] = store.strip_src_annotations(out.get("prompt_md") or "")
    if not is_aud and version is None:
        # 同上：active 读取附未编译增补（本地自取，软失败不阻断全文返回）；
        # 不注 _fallback_payload——读通道与执行通道的有意不对称（方案 §1.3）
        out.update(task_actions._supplement_payload(
            code, {"version": rec.get("version")}))
        # v0.7.6 6e/G5：get 是「上下文被压缩/跨会话取回」口（help 明文承诺），
        # 同附 stale 警示与注入面同口径
        out.update(task_actions._persona_stale_notice(code, rec.get("version")))
        # v0.8.0 取回口指针（R2-乙 1a）：上下文压缩后 Agent 只取回工种 persona
        # 会让个人偏好层静默缺席——指针自足
        out["global_rules_pointer"] = (
            "个人偏好层（缺省底色，优先级最低）见 twin(action=\"get\", "
            "data={\"work_type\": \"glb\"})")
    return out


def _get_project(proj_name: str, data: dict) -> dict:
    """v0.9 项目规矩只读通道（mema #1796 做件5，方案 §3.4）：project=清单内名
    （code/中文名/别名精确命中，与 task_start 归一同构）→ proj-{code} 哨兵键读
    active/历史。打回只读不落票据。"""
    from . import task_actions
    version = _coerce_version_field(data)
    if version is False:
        return {"ok": False, "error": "invalid_input", "field": "version",
                "reason": f"invalid version: {data.get('version')!r}"}
    conn = db.connect()
    try:
        rows = db.type_rows(conn, "project")
        hit = None
        want = proj_name.casefold()
        for r in rows:
            cands = [str(r["code"]), str(r["label_zh"])] + list(r.get("aliases") or [])
            if any(want == str(c).strip().casefold() for c in cands if str(c).strip()):
                hit = r
                break
        if hit is None:
            return {"ok": False, "error": "invalid_input", "field": "project",
                    "reason": (f"unknown project: {proj_name!r}——只读动作打回不落票；"
                               "清单见 all_values"),
                    "all_values": normalize.all_values("project", conn)}
        code = store.project_code(hit["code"])
        if version is not None:
            rec = store.get_version(conn, code, version)
            if rec is None:
                # IR1 对抗 P2-2：版本不存在≠项目没规矩——项目可能有 active 版，
                # 误用「没规矩」话术会让调用方跳过取用
                act = store.get_active(conn, code)
                if act is not None:
                    return {"ok": False, "error": "not_found",
                            "reason": (f"{code} 不存在版本 v{version}（当前 active="
                                       f"v{act.get('version')}）——不带 version 调 "
                                       "get 可取 active 正文（已剥溯源标注）；镜像降级状态版本化"
                                       "读取不可用")}
        else:
            rec = store.get_active(conn, code)
        n_uncompiled = len(db.uncompiled_evidence(conn, code))
    finally:
        conn.close()
    out: dict = {"ok": True, "work_type": code, "project": hit["code"],
                 "project_zh": hit["label_zh"]}
    if rec:
        # v0.9.3：active 读=执行态剥溯源标注；version=N 审计读保留全文
        keys = ("version", "prompt_md", "source_memory_ids", "status")
        if version is not None:
            keys = keys + ("changelog_md",)
        out.update({k: rec[k] for k in keys if k in rec.keys()})
        if version is None and "prompt_md" in out:
            out["prompt_md"] = store.strip_src_annotations(out["prompt_md"] or "")
        if version is None:
            out["project_rules_version"] = _version_int_or_none(rec.get("version"))
            out.update(task_actions._project_stale_notice(
                hit["code"], out["project_rules_version"]))
            # IR1 线2 P1-2：active 分支附未编译增补（help/README 双面承诺；
            # glb 读通道同构——「写完到夜编前」的可见性载体）
            out.update(task_actions._project_supplement_payload(hit["code"], rec))
    else:
        out["prompt_md"] = None
        if n_uncompiled:
            supp = task_actions._project_supplement_payload(hit["code"], None)
            out.update(supp)
            out["hint"] = ("该项目尚无编译版规矩，以上增补即已沉淀的项目规矩原文，"
                           "按其执行；可 compile(work_type=\"" + code + "\") 生成 v1")
        else:
            out["hint"] = ("该项目还没有沉淀规矩——task_start 传 project 建档时"
                           "自动注入；沉淀走 write(scope=\"project\")。两键缺席=没规矩"
                           "不是出错，照常开工")
    return out


def _version_int_or_none(v) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _coerce_version_field(data: dict):
    """version 参数矫正（#905-④，get 用）：int / 数字串，≥1、≤2^63-1；
    缺省返回 None，脏值返回 False 由调用方组 invalid_input（口径同 rollback 内联版）。"""
    version = data.get("version")
    if version is None:
        return None
    if isinstance(version, bool) or not isinstance(version, (int, str)):
        return False
    try:
        n = int(version)
    except ValueError:
        n = None
    if (n is None or n < 1 or n > 2**63 - 1
            or (str(n) != str(version).strip() and not isinstance(version, int))):
        return False
    return n


# v0.9.1 发现面提示：丝滑度实测空参只回 work_type 清单，纯工具面 Agent（未装
# skill，三层兜底都在 skill 文案/help/route directive）对 kind 还有 project 等
# 失明——「先取项目清单」一步被跳过，0.9 项目规矩白沉淀。枚举段动态取自 KINDS
# （扩容不漂移），project 指引段为常量。恒附所有成功响应不分支（文案中性全枚举，
# 不用「还支持」句式——对 kind="audience" 的调用方「还支持 audience」是错话）；
# 报错响应不附（invalid kind 的 reason 本就含全枚举与指路）。
_KIND_HINT = ("kind 全枚举：" + "|".join(taxonomy.KINDS) +
              "；kind=project 列项目清单（含项目说明；起步为空，项目经 resolve "
              "canonicalize 建档）；kind 可传数组或 'all' 一次取多类")


def _action_taxonomy(data: dict) -> dict:
    """动态清单（v0.3.8 B3）：twin_types 实时读（治理追加别名/自建 canonical
    立刻可见），内置枚举兜底合并——与归一匹配侧同源。
    v0.4.7：kind 可传数组一次取多类或 'all' 取全部（判别式=响应有无 kinds 键，
    数组传 1 个元素也走 kinds 形状）；compact=true 精简投影（code/zh/aliases 前 5，
    砍 domain/en/is_custom——归一引导靠 aliases，完整版仍是唯一全量面）。
    v0.9.1：成功响应恒附顶层 kind_hint（发现面提示，见 _KIND_HINT 注）——
    报错响应不附。"""
    # v0.7.2 F1：compact 在场非布尔 → 打回（对齐 help 旧承诺；"true"/1 静默当
    # false 会偷偷返回完整投影，宿主以为省了 token 实则没省）。null/缺省=未传
    # 放行；布尔 false=显式要完整版，放行（照 start_first 同款句式）。
    compact_raw = data.get("compact")
    if compact_raw is not None and not isinstance(compact_raw, bool):
        return {"ok": False, "error": "invalid_input", "field": "compact",
                "reason": "compact 仅接受布尔 true；传 \"true\"/1 等非布尔会被打回"
                          "——省 token 请传布尔 true（false/null=要完整版，等于未传）"}
    kind_raw = data.get("kind")
    compact = compact_raw is True
    multi = False
    if isinstance(kind_raw, list):
        kinds = [str(k).strip() for k in kind_raw if str(k).strip()]
        multi = True
    elif kind_raw is None or (isinstance(kind_raw, str) and not kind_raw.strip()):
        kinds = ["work_type"]
    else:
        k = str(kind_raw).strip()
        if k == "all":
            kinds = list(taxonomy.KINDS)
            multi = True
        else:
            kinds = [k]
    bad = [k for k in kinds if k not in taxonomy.KINDS]
    if bad or not kinds:
        return {"ok": False, "error": "invalid_input", "field": "kind",
                "reason": f"expected one of {taxonomy.KINDS}（或数组/'all'），收到 "
                          f"{bad or kind_raw!r}——数组元素是 kind 名（work_type/"
                          "audience/purpose/project），不是工种 code；查某工种的枚举清单"
                          "用 kind='work_type'"}
    seen: set = set()
    kinds = [k for k in kinds if not (k in seen or seen.add(k))]

    def _load(kind: str) -> list[dict]:
        conn = db.connect()
        try:
            rows = db.type_rows(conn, kind)
        finally:
            conn.close()
        merged: dict = {}
        for r in rows:
            desc = r["description"] if "description" in r.keys() else ""
            merged[r["code"]] = {"code": r["code"], "zh": r["label_zh"], "en": r["label_en"],
                                 "domain": r["domain"], "aliases": r["aliases"],
                                 "description": desc or taxonomy.description_for(r["code"]),
                                 "is_custom": bool(r["is_custom"])}
        for t in taxonomy.all_types(kind):
            merged.setdefault(t.code, {"code": t.code, "zh": t.zh, "en": t.en,
                                       "domain": t.domain, "aliases": list(t.aliases),
                                       "description": taxonomy.description_for(t.code),
                                       "is_custom": False})
        items = list(merged.values())
        if compact:
            out_items = []
            for it in items:
                raw = it.get("aliases")
                if isinstance(raw, str):
                    try:
                        import json as _json
                        raw = _json.loads(raw)
                    except ValueError:
                        raw = []
                aliases = list(raw)[:5] if isinstance(raw, list) else []
                # v0.9：compact 附 description 前 60（拍板3——近似名项目如
                # 「金营/金营二期」靠说明选对，砍掉会让选码视野失明；承诺面
                # help/SKILL/README 三处同文「+description 前 60」）
                desc = str(it.get("description") or "")[:60]
                item_out = {"code": it["code"], "zh": it["zh"], "aliases": aliases}
                if desc:
                    item_out["description"] = desc
                out_items.append(item_out)
            return out_items
        return items

    if not multi:
        # 单 kind：形状与历史版本逐键一致（既有条目键断言钉死）+ 顶层 kind_hint
        # （v0.9.1 发现面提示）
        items = _load(kinds[0])
        return {"ok": True, "kind": kinds[0], "count": len(items), "types": items,
                "kind_hint": _KIND_HINT}
    kinds_out: dict = {}
    total = 0
    for k in kinds:
        items = _load(k)
        for it in items:
            it["kind"] = k  # 防客户端拍平三类后错配（code 仅 kind 内唯一）
        kinds_out[k] = {"count": len(items), "types": items}
        total += len(items)
    return {"ok": True, "kinds": kinds_out, "count_total": total,
            "kind_hint": _KIND_HINT}


_PENDING_STATUSES = ("pending", "mapped", "canonicalized", "rejected")


def _action_pending(data: dict) -> dict:
    status = str(data.get("status") or "pending")
    if status not in _PENDING_STATUSES:
        # v0.6 A8-4：此前未知值静默返回 ok+空 items——归因误导（看起来「没有
        # 票据」其实是「查错状态」）。打回列合法值。
        return {"ok": False, "error": "invalid_input", "field": "status",
                "reason": f"status 仅接受 {'|'.join(_PENDING_STATUSES)}，收到 {status!r}"}
    conn = db.connect()
    try:
        rows = db.list_pending(conn, status)
    finally:
        conn.close()
    # v0.6.2 D4：显式投影（防 SELECT * 泄漏全文快照，R1 P1-3）——列表带预览与
    # 字数，全文在 resolve 响应按需取（积压批量全带会 72KB 级爆炸）
    items = []
    for r in rows:
        snap = r.get("content_snapshot") or ""
        items.append({"id": r["id"], "type_kind": r["type_kind"],
                      "raw_value": r["raw_value"],
                      "hit_count": r["hit_count"], "status": r["status"],
                      "resolved_code": r["resolved_code"],
                      "created_at": r["created_at"],
                      "client": r.get("client") or "",
                      "source_kind": r.get("source_kind") or "unknown",
                      "content_preview": snap[:200],
                      "content_chars": len(snap)})
    return {"ok": True, "status": status, "items": items}


def _resolve_ticket(conn, pid, decision, code, new_type,
                    commit: bool = True, confirm: bool = False) -> dict:
    """单票校验+落库（v0.6 B4 从 _action_resolve 抽出，单条/批量共用）。
    事务边界归调用方：commit=True 单条模式即时提交；commit=False 批量模式
    外层统一 commit/rollback（db helper 的 commit 参数随之联动）。

    v0.6.2 D3：canonicalize 相似确认门（新 code/zh 与既有值 ratio≥0.82 或精确
    撞别名 → 无 confirm 打回 require_confirm）；响应附 content_snapshot 全文
    （D4：裁定后 Agent 直接照抄 write，跨会话 3 步闭环零丢失）。"""
    if pid is None or decision not in ("map", "canonicalize", "reject"):
        return {"ok": False, "error": "invalid_input",
                "reason": "需要 pending_id 与 decision ∈ map|canonicalize|reject"}
    row = conn.execute("SELECT * FROM twin_pending_values WHERE id=?", (pid,)).fetchone()
    if not row:
        return {"ok": False, "error": "not_found",
                "reason": f"pending id {pid}"
                          "（pending_id 见写入打回响应 fields.*.pending_id，"
                          "或调 pending 动作查票据）"}
    if row["status"] != "pending":
        # 对抗 review#7：已裁定的 pending 不得重复裁定（重复 map 会把同一别名挂到
        # 第二个 canonical，归一结果由行序决定而非用户裁定）。多宿主并发同值
        # 票据被先裁定时，后来者的正确动作是直接重试原写入（v0.3.8）
        return {"ok": False, "error": "invalid_input",
                "reason": f"pending {pid} 已裁定为 {row['status']}（→{row['resolved_code']}），"
                          "不可重复裁定——若他方已替你裁定，直接重试原写入即可"}
    kind, raw = row["type_kind"], row["raw_value"]
    snap = row["content_snapshot"] or ""
    if decision == "map":
        code = str(code or "").strip()
        known = taxonomy.by_code(kind, code) or \
            any(r["code"] == code for r in db.custom_types(conn, kind))
        if not code or not known:
            return {"ok": False, "error": "invalid_input", "field": "code",
                    "reason": "map 需要已有 canonical code——全部现有值见 all_values",
                    "all_values": normalize.all_values(kind, conn)}
        db.append_alias(conn, kind, code, raw, commit=commit)
        db.set_pending(conn, int(pid), "mapped", code, commit=commit)
    elif decision == "canonicalize":
        nt = new_type or {}
        if not isinstance(nt, dict):
            return {"ok": False, "error": "invalid_input", "field": "new_type",
                    "reason": "new_type 必须是对象 {code,zh,en,domain,description?,aliases?}"}
        desc = str(nt.get("description") or "")
        if len(desc) > 200:
            return {"ok": False, "error": "invalid_input", "field": "new_type.description",
                    "reason": f"description 超出 200 字符上限（收到 {len(desc)}）"}
        # v0.9（mema #1796 拍板3）：project kind 建档强制必填项目说明——
        # 说明进清单渲染供选对（近似名项目如「金营/金营二期」靠它区分）
        if kind == "project" and not desc.strip():
            return {"ok": False, "error": "invalid_input", "field": "new_type.description",
                    "reason": "project 建档必须带项目说明 description（≤200 字符）——"
                              "进清单渲染供选码，近似名项目靠它区分"}
        # v0.9（拍板④）：建档顺带收全名/常用简称进 aliases（1..10），与自动
        # 首别名 [raw] 合并去重；守卫在 db.add_canonical 内逐条过（R1 P1-7）
        nt_aliases_raw = nt.get("aliases")
        if nt_aliases_raw is not None and not isinstance(nt_aliases_raw, list):
            return {"ok": False, "error": "invalid_input", "field": "new_type.aliases",
                    "reason": "aliases 必须是字符串列表（1..10 条）"}
        nt_aliases = [str(a).strip() for a in (nt_aliases_raw or []) if str(a).strip()]
        if len(nt_aliases) > 10:
            return {"ok": False, "error": "invalid_input", "field": "new_type.aliases",
                    "reason": f"aliases 超出 10 条上限（收到 {len(nt_aliases)}）"}
        merged_aliases = list(dict.fromkeys([raw] + nt_aliases))
        # v0.6.2 D3 相似确认门：与批量预扫共用同一 helper（R1 P1-4：单条/预扫
        # 两份逻辑漂移导致批量别名撞检破洞——预扫放行、门内命中=整批回滚）
        new_code = str(nt.get("code") or "").strip()
        new_zh = str(nt.get("zh") or "").strip()
        gate = _canonicalize_similar_gate(conn, kind, new_code, new_zh,
                                          confirm=confirm,
                                          new_aliases=merged_aliases,
                                          casefold_block=(kind == "project"))
        if gate is not None:
            gate["all_values"] = normalize.all_values(kind, conn)
            return gate
        try:
            db.add_canonical(conn, kind, new_code, new_zh, str(nt.get("en") or ""),
                             str(nt.get("domain") or ""), merged_aliases, commit=commit)
            if desc:
                conn.execute(
                    "UPDATE twin_types SET description=? WHERE type_kind=? AND code=?",
                    (desc, kind, new_code))
        except ValueError as e:
            return {"ok": False, "error": "invalid_input", "reason": str(e)}
        code = new_code
        db.set_pending(conn, int(pid), "canonicalized", code, commit=commit)
    else:
        code = None
        db.set_pending(conn, int(pid), "rejected", None, commit=commit)
    out: dict = {"ok": True, "pending_id": int(pid), "decision": decision}
    if code is not None:
        out["resolved_code"] = code
    # v0.6.2 D4：响应附快照全文（reject 也附——裁定者关票前最后一次看到内容）
    # v0.6.3：按 source_kind 区分引导（R2 险-1 二义性——task_start 的快照是建档
    # brief 非偏好正文，照抄 write 会产出垃圾证据）
    source_kind = row["source_kind"] if "source_kind" in row.keys() else ""
    if snap:
        out["content_snapshot"] = snap
        out["content_chars"] = len(snap)
        out["content_source"] = source_kind or "unknown"
        if decision in ("map", "canonicalize", "reject"):
            # task_start 来源的提醒在 reject 时同样附（R2 P2-1：关票前最后一次
            # 看到内容，brief 非偏好的认知在此刻同样有价值）
            if source_kind == "task_start":
                out["content_source_note"] = (
                    "此快照来自 task_start 建档 brief，是任务描述不是偏好——"
                    "照抄 write 会产出垃圾证据；仅当其中确有规则类偏好时"
                    "（执行经验走步骤记录，工具用法走技能文档），"
                    "重写为偏好形式再 write（维度已合法化）")
            elif source_kind == "write" and decision != "reject":
                out["content_source_note"] = ("此快照是偏好正文，可直接照抄 write"
                                              "（维度已合法化）")
    if decision == "reject":
        out["note"] = ("已裁定不入体系。放弃本次写入，不得再拿原值重试"
                       "（票据会复活成新的裁定义务）")
    return out


def _canonicalize_similar_gate(conn, kind: str, new_code: str, new_zh: str,
                               confirm: bool, new_aliases: list[str] | None = None,
                               casefold_block: bool = False) -> dict | None:
    """D3 相似确认门（单条与批量预扫共用，R1 P1-4）：新 code/zh 对既有值
    difflib（quick 0.75/ratio≥0.82，S7 同款常量）+ 既有正名/别名精确撞检
    （短串 difflib 不可靠——「老板」vs「直属上级」ratio 0.28，R1 P2-2）。
    命中且未 confirm → 打回 validation_failed（require_confirm+similar）；
    None=放行。注意 similar 列出的是**被撞的既有码**（非新值）。

    v0.9 project kind（casefold_block=True，方案 §2.3 D6/R2 对抗 P2-3）：
    casefold 等价撞检**独立于 confirm 旁路之前**返回——confirm=true 一击
    穿透也打回（实测 difflib 对 "Mini_Clash" vs "mini_clash" ratio≈0.80<0.82，
    fuzzy 门检不出；normalize 全 casefold 匹配，双行必然解析漂移注错项目）。
    遍历 new_code/new_zh/new_aliases 对既有 code/zh/aliases 全组合，不复用
    单探针 probe（new_zh 在场时 new_code 的大小写变体不被检出）。"""
    existing = normalize.all_values(kind, conn)
    if casefold_block:
        def _cf(s: str) -> str:
            return "".join(str(s or "").strip().casefold().split())
        new_sides = [new_code, new_zh] + list(new_aliases or [])
        new_sides = [_cf(x) for x in new_sides if _cf(x)]
        hits: list[dict] = []
        hit_sides: list[str] = []
        seen_codes: set[str] = set()
        for v in existing:
            existing_sides = [_cf(v["code"]), _cf(v["zh"])]
            existing_sides += [_cf(a) for a in _kind_aliases(conn, kind, v["code"])]
            for ns in new_sides:
                if ns and ns in existing_sides:
                    if v["code"] not in seen_codes:
                        seen_codes.add(v["code"])
                        hits.append({"code": v["code"], "zh": v.get("zh", ""),
                                     "ratio": 1.0})
                        # IR2 对抗 P3-3：提示串列出实际碰撞侧（撞的可能是 pending
                        # raw 别名而非 code/zh——只显 code/zh 会误导排查方向）
                        hit_sides.append(ns)
                    break
        if hits:
            collided = hit_sides[0]
            return {"ok": False, "error": "validation_failed",
                    "similar": hits,
                    "reason": (f"新值与现有值仅大小写/空格差异（撞面「{collided}」）——"
                               "不可 confirm 通过（会建成双行，归一按行序漂移注错项目）；"
                               "同一说法请改走 resolve(map) 归到已有值，或换一个可区分的"
                               "code/中文名；map 也被拒（与自身行已有别名等价）时说明该"
                               "写法已被覆盖——resolve(reject) 关票后用与清单一致的精确"
                               "写法重写即可，无需新值")}
    probe = new_zh or new_code
    fuzzy = normalize.similar_values(probe, existing)
    fuzzy_codes = {v["code"] for v in fuzzy}
    exact_codes = [v["code"] for v in existing
                   if (new_code and new_code == v["code"])
                   or (new_zh and (new_zh == v["zh"]
                       or new_zh.casefold() in _kind_aliases(conn, kind, v["code"])))]
    similar = fuzzy + [{"code": c,
                        "zh": next((v["zh"] for v in existing if v["code"] == c), ""),
                        "ratio": 1.0}
                       for c in exact_codes if c not in fuzzy_codes]
    if not similar:
        return None
    if confirm is True:
        return None  # Agent 已对照 similar 清单确认非重复（承诺语义）
    return {"ok": False, "error": "validation_failed",
            "require_confirm": True,
            "similar": similar,
            "reason": (f"新维度值与现有值疑似重复（{new_code or new_zh!r}）——对照 "
                       "all_values 确认：确属新概念则带 confirm=true 重试（commit 语义："
                       "已对照清单确认非重复）；与现有重复请改走 map")}


def _kind_aliases(conn, kind: str, code: str) -> set[str]:
    """既有码的别名集（D3 精确撞检用）：DB 行优先，内置兜底。"""
    names: set[str] = set()
    row = conn.execute(
        "SELECT label_zh, aliases FROM twin_types WHERE type_kind=? AND code=?",
        (kind, code)).fetchone()
    if row is not None:
        names.add(row["label_zh"] or "")
        try:
            names.update(json.loads(row["aliases"] or "[]"))
        except (ValueError, TypeError):
            pass
    else:
        t = taxonomy.by_code(kind, code)
        if t:
            names.add(t.zh or "")
            names.update(t.aliases)
    return {n.strip().casefold() for n in names if n}


def _resolve_batch(tickets) -> dict:
    """批量裁定（v0.6 B4）：两段式（v0.6.2 D3，R2 炸-1 状态机）——
    ①confirm 预扫：相似命中且未 confirm 的票摘出为 confirm_required[] 条目
    （带 require_confirm+all_values），不进事务；②余票进现有单事务（硬失败仍
    整笔回滚+failed_index，对齐 step_update 批量范式）。响应三键并存：
    resolved[] + confirm_required[] + error——混合结果如实表达。"""
    if not isinstance(tickets, list) or not (1 <= len(tickets) <= 20):
        return {"ok": False, "error": "invalid_input", "field": "tickets",
                "reason": "tickets 需为 1..20 条的列表（每条 {pending_id, decision,"
                          " code?|new_type?, confirm?}）"}
    conn = db.connect()
    try:
        # ① confirm 预扫（只读）：canonicalize 且相似命中且未 confirm 的票摘出
        confirm_required: list[dict] = []
        runnable: list[tuple[int, dict]] = []
        for i, t in enumerate(tickets):
            if not isinstance(t, dict):
                conn.rollback()
                return {"ok": False, "error": "invalid_input", "field": "tickets",
                        "reason": f"tickets[{i}] 必须是对象", "failed_index": i}
            if t.get("decision") == "canonicalize":
                row = conn.execute(
                    "SELECT type_kind, raw_value FROM twin_pending_values WHERE id=?",
                    (t.get("pending_id"),)).fetchone()
                kind = row["type_kind"] if row else None
                if kind is not None:
                    nt = t.get("new_type") or {}
                    # 与单条模式共用相似门 helper（R1 P1-4：预扫放行/门内命中
                    # 的漂移会让批量别名撞检整批回滚）。v0.9（IR1 线1 P2-2）：
                    # 补齐 aliases/casefold_block 两参——project 大小写撞票进
                    # confirm 预扫摘出，而非落步②整批回滚。
                    # IR2 对抗 P2-1：预扫 new_sides 必须含 pending raw（canonicalize
                    # 会把 raw 作首别名挂入——单条门传 merged_aliases，预扫漏 raw
                    # 则 raw 侧撞票预扫放行、事务内绝对块命中 → 整批回滚殃及无辜票）
                    _nt_al = nt.get("aliases")
                    _nt_al = [str(a).strip() for a in _nt_al if str(a).strip()] \
                        if isinstance(_nt_al, list) else []
                    if row["raw_value"] and str(row["raw_value"]).strip():
                        _nt_al = list(dict.fromkeys(
                            _nt_al + [str(row["raw_value"]).strip()]))
                    gate = _canonicalize_similar_gate(conn, kind,
                                                      str(nt.get("code") or "").strip(),
                                                      str(nt.get("zh") or "").strip(),
                                                      confirm=t.get("confirm") is True,
                                                      new_aliases=_nt_al,
                                                      casefold_block=(kind == "project"))
                    if gate is not None:
                        gate.pop("all_values", None)  # 批量条目体积：全量在 required 顶层附一份
                        gate.update({"failed_index": i,
                                     "pending_id": t.get("pending_id")})
                        # IR2 对抗 P3-2：casefold 绝对拒不可 confirm 通过——盖
                        # require_confirm=true 会让顶层 guidance 诱导无效重试
                        if "不可 confirm" not in gate.get("reason", ""):
                            gate["require_confirm"] = True
                        confirm_required.append(gate)
                        continue
            runnable.append((i, t))
        # ② 余票单事务
        resolved: list[dict] = []
        for i, t in runnable:
            fail = {"failed_index": i}
            try:
                r = _resolve_ticket(conn, t.get("pending_id"), t.get("decision"),
                                    t.get("code"), t.get("new_type"),
                                    commit=False,
                                    confirm=t.get("confirm") is True)
            except ValueError as e:
                conn.rollback()
                return {"ok": False, "error": "invalid_input",
                        "reason": str(e), **fail}
            except sqlite3.Error as e:
                conn.rollback()
                return {"ok": False, "error": "internal_error",
                        "reason": str(e), **fail}
            if not r.get("ok"):
                conn.rollback()
                r.update(fail)
                return r
            resolved.append(r)
        conn.commit()
    finally:
        conn.close()
    out: dict = {"ok": True, "resolved": resolved, "applied": len(resolved),
                 "guidance": "全部裁定完成，直接重试原写入即可"}
    if confirm_required:
        out["confirm_required"] = confirm_required
        out["guidance"] = ("部分票疑似与现有维度重复（见 confirm_required）——对照 "
                           "all_values 后带 confirm=true 重试该票，其余已裁定完成")
    return out


def _action_resolve(data: dict) -> dict:
    tickets = data.get("tickets")
    if tickets is not None:
        if "pending_id" in data or "decision" in data:
            return {"ok": False, "error": "invalid_input",
                    "reason": "tickets 批量与单条 pending_id/decision 互斥，二选一"}
        return _resolve_batch(tickets)
    conn = db.connect()
    try:
        return _resolve_ticket(conn, data.get("pending_id"), data.get("decision"),
                               data.get("code"), data.get("new_type"),
                               commit=True,
                               confirm=data.get("confirm") is True)
    finally:
        conn.close()


def _action_void(data: dict) -> dict:
    """作废一条偏好证据（v0.3.7 冲突裁定「新替旧 / 撤销新写的」的执行机制）。

    行级 status='void'，全链路排除（compile 全量集合/增补注入/画像投影/统计）；
    单向不可逆（作废错了：内容仍在 mema，重写一条即可）。曾入编译的证据作废后
    标记 persona_stale → 夜间自动重编剔除该条款；受众侧由 audience_stale 计数差
    触发重抽象。mema 本体的 retire/update 属其治理流程（需用户授权），twin 只管
    自己的证据索引。"""
    mid = data.get("memory_id")
    if isinstance(mid, bool) or not isinstance(mid, (int, str)):
        return {"ok": False, "error": "invalid_input", "field": "memory_id",
                "reason": "memory_id 需是记忆 id 整数"}
    try:
        n = int(mid)
    except ValueError:
        return {"ok": False, "error": "invalid_input", "field": "memory_id",
                "reason": f"invalid memory_id: {mid!r}"}
    if str(n) != str(mid).strip() and not isinstance(mid, int):
        return {"ok": False, "error": "invalid_input", "field": "memory_id",
                "reason": f"invalid memory_id: {mid!r}"}
    if n < 0 or n > 2**63 - 1:
        return {"ok": False, "error": "invalid_input", "field": "memory_id",
                "reason": f"invalid memory_id: {mid!r}"}
    conn = db.connect()
    try:
        row = db.void_evidence(conn, n)
    finally:
        conn.close()
    if row is None:
        return {"ok": False, "error": "not_found",
                "reason": (f"memory_id {n} 不在 twin 证据索引中；"
                           "memory_id 未知先 twin(action=\"evidence\") 列索引定位")}
    out: dict = {"ok": True, "memory_id": n, "work_type": row["work_type"],
                 "was_compiled": row["compiled_version"] is not None,
                 "already_void": bool(row.get("already_void"))}
    if out["already_void"]:
        out["note"] = "该证据已是作废状态，幂等无变更"
        return out
    # v0.6 B7：副作用从 note 长句拼接提为显式键（persona_stale/audience_stale），
    # note 收敛单句——句内「；」+段间「；」双层拼接机器不可拆（评估 P2-3）。
    # note 仍保留人读摘要；键为加法，旧宿主读 note 语义不破。
    wt = row["work_type"]
    if (row["compiled_version"] is not None and wt
            and store.consumes_evidence(wt)):
        # v0.8.0：谓词接管（R1 P0——`==WORK_TYPE` 字面门会让 glb 作废不标 stale，
        # 撤销的偏好继续恒注且无重编触发）；persona_stale:true 对 glb 同义。
        # v0.9：proj- 行标 project_stale 键族+出 project_stale 响应键
        _mark_persona_stale(wt, n)
        if store.split_project(wt) is not None:
            out["project_stale"] = [store.split_project(wt)]
        else:
            out["persona_stale"] = True
    # v0.7.6 WS3a：跨类型传导——他类型 active persona 正文若引用本 id 的 src
    # 标注，衍生条款同样待重编（生产实锤 v25 引 comm_copy 证据 1018/1019 却
    # 永不触发重编）。画像/个人偏好层行不扫（画像走 audience_stale 计数差；
    # glb 走 consumes_evidence 门）
    conn = db.connect()
    cross: list[str] = []
    try:
        for r in conn.execute(
                "SELECT work_type, prompt_md FROM twin_prompt_versions"
                " WHERE status='active'").fetchall():
            w = r["work_type"]
            if (not w or w == wt or w.startswith("aud-")
                    or not store.is_real_work_type(w)):
                continue
            if n in store.extract_src_ids(r["prompt_md"] or ""):
                _mark_persona_stale(w, n)
                cross.append(w)
    finally:
        conn.close()
    if cross:
        out["cross_type_stale"] = cross
    # v0.7.6 WS3b：void 清单内证据 → 从各类型 cull_suggest 清单剔除（条目空删键；
    # 脏 JSON 当空跳过，照显示守卫先例）
    for key, raw in flow.list_meta("cull_suggest:").items():
        try:
            _cull = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if not isinstance(_cull, dict) or not isinstance(_cull.get("items"), list):
            continue
        kept = [i for i in _cull["items"] if i.get("memory_id") != n]
        if len(kept) != len(_cull["items"]):
            if kept:
                _cull["items"] = kept
                flow.set_meta(key, json.dumps(_cull, ensure_ascii=False))
            else:
                flow.delete_meta(key)
    if row["audience"]:
        out["audience_stale"] = [row["audience"]]
    out["note"] = ("作废完成（行保留、全链路排除，不可逆；正文已归档，需要可重写一条"
                   "新偏好）")
    return out


def _action_evidence(data: dict) -> dict:
    """列偏好证据索引（v0.6 B3）：void 死胡同的自纠通道——此前 memory_id 未知
    时 Agent 无任何列举手段（status 只有聚合）。只读、不回正文（content_chars
    代替，控体积；全文走 console）。status/work_type 过滤，limit 默认 50 上限
    200（超限打回附上限，不静默 clamp）。"""
    status = data.get("status")
    if status is not None and status not in ("uncompiled", "compiled", "void"):
        return {"ok": False, "error": "invalid_input", "field": "status",
                "reason": "status 仅接受 uncompiled|compiled|void，收到 "
                          f"{status!r}"}
    limit_raw = data.get("limit")
    limit = 50
    if limit_raw is not None:
        if isinstance(limit_raw, bool) or not isinstance(limit_raw, (int, str)):
            return {"ok": False, "error": "invalid_input", "field": "limit",
                    "reason": f"invalid limit: {limit_raw!r}"}
        try:
            limit = int(limit_raw)
        except ValueError:
            return {"ok": False, "error": "invalid_input", "field": "limit",
                    "reason": f"invalid limit: {limit_raw!r}"}
        if limit < 1:
            return {"ok": False, "error": "invalid_input", "field": "limit",
                    "reason": f"limit 需 ≥1，收到 {limit}"}
        if limit > 200:
            return {"ok": False, "error": "invalid_input", "field": "limit",
                    "reason": f"limit 上限 200，收到 {limit}"}
    conn = db.connect()
    try:
        where, args = [], []
        if status is not None:
            where.append("status=?")
            args.append(status)
        wt = str(data.get("work_type") or "").strip()
        if wt:
            if (wt == store.GLOBAL_CODE or wt.startswith(store.AUD_PREFIX)
                    or wt.startswith(store.PROJECT_PREFIX)):
                # 受众伪类型证据行（work_type=aud-%）、个人偏好层行（glb）与项目
                # 规矩行（proj-%，v0.9）不过 work_type 码解析（resolve 只收
                # work_type 类），直接列匹配
                where.append("work_type=?")
                args.append(wt)
            else:
                code = store.resolve_work_type_code(conn, wt)
                if not code:
                    return {"ok": False, "error": "invalid_input", "field": "work_type",
                            "reason": "unknown code（先 twin(action=\"taxonomy\") 查码）"}
                where.append("work_type=?")
                args.append(code)
        sql = ("SELECT memory_id, work_type, audience, purpose, subject, status,"
               " created_at, length(content) AS content_chars FROM twin_evidence")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY memory_id LIMIT ?"
        args.append(limit)
        rows = conn.execute(sql, args).fetchall()
        # R2 对抗 R5：count 是 LIMIT 后行数，total 是过滤后总数——证据 >limit 时
        # 宿主能看出被截断（total > count）
        count_sql = "SELECT COUNT(*) AS c FROM twin_evidence"
        if where:
            count_sql += " WHERE " + " AND ".join(where)
        total = int(conn.execute(count_sql, args[:-1]).fetchone()["c"])
    finally:
        conn.close()
    items = []
    for r in rows:
        item = dict(r)
        item["memory_id"] = int(item["memory_id"])
        item["content_chars"] = int(item["content_chars"] or 0)
        items.append(item)
    return {"ok": True, "count": len(items), "total": total, "items": items}


def stale_meta_key(code: str) -> str:
    """stale meta 键族单点映射（v0.9 D5，R1 P1-3）：真工种/glb → persona_stale:，
    proj-{code} → project_stale:。submit 三处硬编码（compile_actions 阻尼旁路/
    voided_src 回查/成功清键）与本函数统一走此处——散落硬编码会让 scheduled
    project submit 的作废条款残留门失明（v0.7.6 WS3a 事故形态复发）。"""
    if store.split_project(code) is not None:
        return f"project_stale:{code}"
    return f"persona_stale:{code}"


def _mark_persona_stale(code: str, memory_id: int) -> None:
    """条款作废命中「曾入编译」的证据 → 标记该类型待重编（保守触发：宁可多编
    一次，无 rollback 边界洞）。清除=该 code 成功落版（夜间自动重编为主路径）。
    v0.9：键名经 stale_meta_key 分派（proj- 行落 project_stale: 键族）。"""
    flow.ensure_schema()
    key = stale_meta_key(code)
    raw = flow.get_meta(key)
    try:
        rec = json.loads(raw)
    except (ValueError, TypeError):
        rec = {}
    if not isinstance(rec, dict):
        rec = {}
    voided = rec.get("voided")
    if not isinstance(voided, list):
        voided = []
    if memory_id not in voided:
        voided.append(memory_id)
    rec.update({"at": db.now_iso(), "voided": voided})
    flow.set_meta(key, json.dumps(rec, ensure_ascii=False))
