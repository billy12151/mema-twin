"""交付任务流动作（v0.3.8 从 server.py 拆出）：task_start / task_submit /
task_resume / task_revise / task_close / task_recent / task_get / todo + 注入
helpers（persona 注入 / 未编译增补 / 受众画像）。

v0.3.8：评审环删除（task_submit 即终点并落盘交付物文件，task_review/
task_pending 退役）；task_start 经归一门（三维度未命中整笔打回 + 裁定票据，
建档之前，无半建任务）；双跑提议（persona_compare_offer）删除。
"""
from __future__ import annotations

import json
import sqlite3

from . import db, exec_actions, flow, identity, normalize, store, taxonomy, templates
from . import project_match
from .compile_actions import _read_evidence_rows

# v0.9（mema #1796 做件7）：project_context_check 常驻键退役——它指向的
# mema project_rule 查询在新世界里无的放矢（mema 生产从未有过该标签数据，
# 移除零风险；#1794 发版内容属设计内过渡）。取项目规矩改 twin 原生注入：
# task_start 传 project / brief 预匹配自动命中 → project_rules_md；
# 两键缺席 = 该项目还没有规矩（方案 §3.5）。


def _task_persona(conn, code: str | None) -> dict | None:
    if not code:
        return None
    return store.get_active(conn, code)


def _coerce_available_tools(value) -> list[str] | None:
    """task_start 的 available_tools 自报矫正（v3.2-②）：None 透传；非空字符串
    列表收下（≤50 项、每项 ≤100 字符）；脏值打回。存任务行供 tool_gap 计算。"""
    if value is None:
        return None
    if not isinstance(value, list):
        raise ValueError("available_tools 必须是字符串列表")
    out: list[str] = []
    for i, t in enumerate(value):
        s = str(t).strip()
        if not s:
            raise ValueError(f"available_tools[{i}] 不能为空")
        if len(s) > 100:
            raise ValueError(f"available_tools[{i}] 过长（上限 100 字符）")
        out.append(s)
    if len(out) > 50:
        raise ValueError("available_tools 上限 50 项")
    return out


def _coerce_task_id(tid) -> int:
    """task_id 严格矫正（轮2 P3-4）：int / 纯数字串；浮点/bool/脏串打回——
    4.9 不再静默截断成 4。ValueError 由调度器归 invalid_input。上限 2^63-1
    （轮2 对抗 P3：巨整数进 SQLite 绑定会抛 OverflowError 变 internal_error）。"""
    if isinstance(tid, bool) or not isinstance(tid, (int, str)):
        raise ValueError(f"task_id 需是任务号整数: {tid!r}")
    try:
        n = int(tid)
    except ValueError:
        raise ValueError(f"invalid task_id: {tid!r}") from None
    if str(n) != str(tid).strip() and not isinstance(tid, int):
        raise ValueError(f"invalid task_id: {tid!r}")
    if n < 0 or n > 2**63 - 1:
        raise ValueError(f"invalid task_id: {tid!r}（需在 0..2^63-1 内）")
    return n


_BRIEF_MAX = 2000


def _brief_guard(value: str) -> str | None:
    """brief 长度帽（对抗评审轮2 P2-5）：brief 进任务行并进 task_evaluate 素材包，
    无帽会让素材包体积失控。"""
    if len(value) > _BRIEF_MAX:
        return f"过长（上限 {_BRIEF_MAX} 字符）"
    return None


def _coerce_have_version(data: dict) -> int | None:
    """have_persona_version 矫正（#895）：int / 数字串，≥1；脏值打回。
    口径与 rollback version / _coerce_source_ids 一致。"""
    v = data.get("have_persona_version")
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, str)):
        raise ValueError("have_persona_version 需是版本号整数")
    try:
        n = int(v)
    except ValueError:
        n = None
    if n is None or n < 1 or (str(n) != str(v).strip() and not isinstance(v, int)):
        raise ValueError(f"invalid have_persona_version: {v!r}")
    return n


def _coerce_have_audience_versions(data: dict) -> dict | None:
    """have_audience_versions 形态门（v0.6.7 起取代 0.6.5 单值形态；v0.6.8 起
    只管形态：非 dict 打回，dict 原样透传——键分类与值校验下沉
    _normalize_have_audience_versions，需连库取自建受众码）。缺省 None=未申报。
    宿主带上会话已注入过的全部 {受众: 版本}，换受众回来也能安全短路。"""
    v = data.get("have_audience_versions")
    if v is None:
        return None
    if not isinstance(v, dict):
        raise ValueError(
            "have_audience_versions 必须是对象 {受众码: 版本号}（如 "
            '{\"leadership\": 9}）——单值 have_audience_version 已废弃（无受众'
            "身份绑定，换受众+版本撞号会静默错注入）")
    return v


def _normalize_have_audience_versions(conn, raw: dict) -> tuple[dict | None, list[str]]:
    """申报键分类+归一（v0.6.8，jingleAI #1/#2；R2 P1-2 收窄域）：只认精确
    裸码（内置 ∪ DB 自建，_is_known_audience 与归一门同判定）+ `aud-` 保留
    前缀剥壳（store.classify_code 同款双射，无漂移）；中文名/别名不用于申报
    （别名表随发版漂移→同字面跨版归到不同码→撞号假短路→画像静默缺席，与
    v0.6.7 P0 同类）。未识别键**不论值好坏**一律进 unknown 软忽略（先分类后
    校验——申报是省 token 优化，兜底=全文重发，宁重复不缺席；识别键的坏值
    仍硬拒）。同码多版 max 胜出（与键序无关，跨语言宿主安全）。"""
    unknown: list[str] = []
    out: dict[str, int] = {}
    for key, ver in raw.items():
        k = key.strip() if isinstance(key, str) else None
        if k and not store._is_known_audience(conn, k) and k.startswith("aud-"):
            k = k[4:]  # aud- 前缀剥壳归一（宿主从 get/自救指引抄 aud- 形态而来）
        if not k or not store._is_known_audience(conn, k):
            unknown.append(key if isinstance(key, str) else str(key))
            continue
        if isinstance(ver, bool) or not isinstance(ver, (int, str)):
            raise ValueError(f"have_audience_versions[{k}] 需是版本号整数: {ver!r}")
        try:
            n = int(ver)
        except ValueError:
            raise ValueError(f"invalid have_audience_versions[{k}]: {ver!r}") from None
        if n < 1 or (str(n) != str(ver).strip() and not isinstance(ver, int)):
            raise ValueError(f"invalid have_audience_versions[{k}]: {ver!r}")
        out[k] = max(n, out.get(k, 0))
    return (out or None), unknown


def _normalize_have_auds(raw: dict | None) -> tuple[dict | None, list[str]]:
    """_normalize_have_audience_versions 的连库包装：ValueError 由调用方转
    invalid_input；须在任何建档副作用之前调用（坏值打回不落半建任务）。"""
    if not raw:
        return None, []
    conn = db.connect()
    try:
        return _normalize_have_audience_versions(conn, raw)
    finally:
        conn.close()


_AUD_UNKNOWN_MAX = 10
_AUD_UNKNOWN_KEY_CHARS = 64
_AUD_UNKNOWN_NOTE_SEEN: set[str] = set()
_AUD_UNKNOWN_NOTE_CAP = 4096


def _aud_unknown_note_full() -> str:
    """全量教学 note（合法码 code（zh）实时清单）。独立函数便于「先构建后占位」
    ——DB 瞬断异常时不留已占位未送达的假指针态（实施后 R1/R2 P2-1）。"""
    conn = db.connect()
    try:
        codes = "、".join(f"{r['code']}（{r['zh']}）" if r.get("zh") else r["code"]
                          for r in normalize.all_values("audience", conn))
    finally:
        conn.close()
    return ("以上申报键不是合法受众码，已忽略（不影响本次任务）；"
            "申报键用受众裸码（aud-<合法裸码> 形态会被自动归一；"
            "中文名/别名不用于申报）——权威裸码见响应回显 "
            "audience_profile_code；合法受众码："
            + codes + "。结构见 help(topic=task_start)")


def _attach_aud_unknown_warning(out: dict, unknown: list[str],
                                data: dict | None = None) -> None:
    """未识别申报键警告（v0.6.8，jingleAI #1）：回显原样键+合法码清单，
    teach-until-fixed 直至改对。ignored/total 是事实数据逐调用保留；码表教学
    note 走 S6 频控（v0.6.9，owner 提：循环场景每次吐 ~300 字符码表不划算）——
    同 client 首次全量教学，第二次起换指针（独立 seen-set，租户前缀隔离；
    不复用 compile_actions 共用 set——task_start guidance 每次建档先占位会把
    首次码表错杀成指针，实施中实踩）。指针自带 taxonomy 实时重取指引（实施后
    R2 P1-1：上下文压缩场景此前响应不可见、help 不含码表）。
    频控豁免（实施后 R2 P1-2）：http 多宿主形态（tenant 已路由）而 client 缺失
    时不占槽——无头宿主共键互串假指针，宁重复不缺席；stdio 单进程单宿主无此
    问题，无 client 也占槽（循环省钱场景主战场）。占位在码表构建成功之后
    （R1/R2 P2-1：DB 瞬断不留已占位未送达态）。回显有体积帽（前 10 条/单键
    64 字符）。忽略键不影响本次任务（declared miss → 全文照注）。"""
    if not unknown:
        return
    # lone surrogate 消毒（实施后 R2 P1-1）：http 入口 json.loads 接受 \udXXX
    # 转义，原样回显会让 SDK 序列化层炸掉整个响应（任务已建档、警告永不可见，
    # 重试无限循环）——encode(replace) 把非法码点置换为单个 '?' 保证 JSON-safe
    # （surrogatepass+replace 会得到逐字节三连 U+FFFD，不如 '?' 可读；B8 回显
    # 同款兜底见 server.py）
    safe = [u.encode("utf-8", "replace").decode("utf-8")
            for u in unknown[:_AUD_UNKNOWN_MAX]]
    shown = [u if len(u) <= _AUD_UNKNOWN_KEY_CHARS
             else u[:_AUD_UNKNOWN_KEY_CHARS] + "…" for u in safe]
    from . import tenant as _tenant
    tenant_id = _tenant.current_tenant()
    client = identity.effective_client(data or {})
    # http 多宿主（tenant 已路由）而 client 缺失 → 不占槽不频控；stdio（无
    # tenant）进程即宿主，无 client 也占槽
    key = (f"{tenant_id}:{client}"
           if (client or tenant_id is None) else None)
    if key is not None and key in _AUD_UNKNOWN_NOTE_SEEN:
        note = ("以上申报键不是合法受众码，已忽略（不影响本次任务）；实时合法码"
                "清单可 twin(action=\"taxonomy\", kind=\"audience\") 重取"
                "（结构见 help(topic=task_start)）。")
    else:
        note = _aud_unknown_note_full()
        if key is not None:
            if len(_AUD_UNKNOWN_NOTE_SEEN) >= _AUD_UNKNOWN_NOTE_CAP:
                _AUD_UNKNOWN_NOTE_SEEN.clear()
            _AUD_UNKNOWN_NOTE_SEEN.add(key)
    out["have_audience_versions_unknown"] = {
        "ignored": shown, "total": len(unknown), "note": note,
    }


def _persona_stale_notice(code: str | None, version) -> dict:
    """注入面 stale 警示（v0.7.6 6e/N15）：该类型存在 void 待重编条款时附——
    全文与 unchanged 短路两分支都带（短路分支更需告知，否则 void 发生后
    申报短路的宿主永远不知情）；落版成功清 meta 后自然消失。"""
    if not code:
        return {}
    raw = flow.get_meta(f"persona_stale:{code}")
    if not raw:
        return {}
    try:
        rec = json.loads(raw)
    except (ValueError, TypeError):
        rec = {}
    voided = rec.get("voided") if isinstance(rec, dict) else None
    if not voided:
        return {}
    # mirror 降级等 version=None 场景不渲染 vNone（IR-4 COS-5）
    ver_txt = f"v{version} " if version is not None else ""
    return {"persona_stale_notice": (
        f"persona {ver_txt}尚含已作废条款（voided: {voided}）待重编——"
        "对应条款不得视为有效，以未编译增补与用户当前指示为准")}


def _persona_injection(persona: dict | None, have: int | None) -> dict:
    """task_start/task_resume 共用的注入分支（#895，agent 申报式短路）。

    服务端看不见会话，「已注入过」由 agent 申报（have_persona_version=上文
    注入返回的版本号）。失败模式全软：忘传/传错/mirror 降级（无版本身份）
    一律回落全文注入，绝不出现分身静默不在场。相等→短路省重复全文；
    不等（中途重编/回滚过）→全文重注入+中性变更说明（覆盖回滚场景）。"""
    if not persona:
        return {}
    cur = persona.get("version")
    stale = _persona_stale_notice(persona.get("work_type"), cur)
    declarable = not persona.get("from_mirror") and cur is not None and have is not None
    if declarable and have == cur:
        out = {
            "persona_version": cur,
            "persona_unchanged": True,
            "hint": (f"persona v{cur} 与本会话此前注入一致，沿用上文即可；"
                     "若上文不可见（已被压缩），twin(action=\"get\") 取全文；"
                     "个人偏好层（缺省底色，优先级最低）见 twin(action=\"get\", "
                     "data={\"work_type\": \"glb\"})"),
        }
        out.update(stale)
        return out
    out = {"persona_version": cur,
           "persona_prompt_md": store.strip_src_annotations(persona.get("prompt_md") or "")}
    if declarable and have != cur:
        out["note"] = f"persona 版本已从 v{have} 变更为 v{cur}，以本次注入为准"
    out.update(stale)
    return out


# ---- v0.8.0 个人偏好层注入（三入口无条件恒注；§1.3 让位声明全覆盖）----

# 未编译 glb 增补上限：总预算才 20 条，10 条未编译等于半层（R2-甲 X3）；
# 条数帽 5；字符帽 2000 与层预算同量（单条 ≤8000 时首条照附可超，属写入帽
# 8000 的既有语义，比 persona supplement 无字符帽更紧）
GLOBAL_RULES_SUPPLEMENT_MAX = 5
_GLOBAL_SUPP_CHARS_CAP = 2000


def _global_rules_stale_notice(code: str, version) -> dict:
    """个人偏好层 stale 警示——独立键（复用 persona_stale_notice 会与工种同名键
    互相覆盖，「persona vN」措辞对 glb 失真，R2-乙 8c）；两分支都带（6e 先例）。"""
    raw = flow.get_meta(f"persona_stale:{code}")
    if not raw:
        return {}
    try:
        rec = json.loads(raw)
    except (ValueError, TypeError):
        rec = {}
    voided = rec.get("voided") if isinstance(rec, dict) else None
    if not voided:
        return {}
    ver_txt = f"v{version} " if version is not None else ""
    return {"global_rules_stale_notice": (
        f"个人偏好 {ver_txt}尚含已作废条款（voided: {voided}）待重编——"
        "对应条款不得视为有效，以 owner 当前指示为准")}


def _global_rules_supplement_payload(rec: dict | None) -> dict:
    """未编译 glb 证据增补（v0.8.0）：恒附（有编译版后新写的未编译证据在夜编前
    也可见）、独立键（绝不混进 persona_supplement——否则双注）、帽 5 条/2000
    字符、三态 note 句尾接让位声明 + 「未经编译」提示（原文没经过编译规则约束）。"""
    conn = db.connect()
    try:
        rows = db.uncompiled_evidence(conn, store.GLOBAL_CODE)
    finally:
        conn.close()
    if not rows:
        return {}
    total = len(rows)
    rows = rows[-GLOBAL_RULES_SUPPLEMENT_MAX:]  # ORDER BY id：尾部即最新
    evidence, skipped = _read_evidence_rows(rows)
    if not evidence:
        return {"global_rules_supplement_skipped": skipped} if skipped else {}
    kept: list[dict] = []
    used = 0
    for e in evidence:
        n = len(e.get("content") or "")
        if kept and used + n > _GLOBAL_SUPP_CHARS_CAP:
            break
        kept.append(e)
        used += n
    evidence = kept
    if rec is not None and rec.get("version") is not None:
        note = (f"以下为尚未被个人偏好 v{rec['version']} 吸收的偏好（未经编译，"
                f"原文直注），与 v{rec['version']} 冲突时以增补为准；")
    elif rec is not None:  # 镜像降级无版本身份
        note = "以下为尚未被当前个人偏好吸收的偏好（未经编译，原文直注）；"
    else:
        note = "尚无编译版个人偏好，以下为已沉淀的个人偏好（未经编译，原文直注），按其执行；"
    if total > len(evidence):
        note += f"另有 {total - len(evidence)} 条更早的未编译个人偏好未带上，建议 compile(work_type=\"glb\") 整理；"
    note += "均为个人偏好层（缺省底色，优先级最低）：工种 persona / 受众画像 / owner 当场指示对同一点另有规定时以它们为准，不报冲突、不确认。"
    out = {"global_rules_supplement": evidence,
           "global_rules_supplement_note": note}
    if skipped:
        out["global_rules_supplement_skipped"] = skipped
    return out


def _global_rules_payload(rec: dict | None,
                          have_global_rules_version=None) -> dict:
    """个人偏好层注入（v0.8.0）：三入口无条件恒注，画像之后 persona 之前。
    全文/短路/变更三态（#895 have_persona_version 同款范式——脏值硬拒在入口
    coercion，这里只处理申报语义）；stale notice 两分支都带；note 让位声明是
    §1.3 的落地（覆盖时沉默让位，不报冲突不确认）。失败模式全软：忘传/传错/
    镜像降级一律回落全文，绝不静默缺席（宁重复不缺席）。"""
    conn = db.connect()
    try:
        rec_ = rec if rec is not None else store.get_active(conn, store.GLOBAL_CODE)
    finally:
        conn.close()
    if rec_ is None or not (rec_.get("prompt_md") or "").strip():
        # 无编译版：第三态增补仍附（R2 对抗 IR-12 A-1——owner 写完第一条到夜编
        # 前的个人偏好可见性载体就是它；桶全空时 helper 返回 {} 零键）
        return _global_rules_supplement_payload(None)
    cur = rec_.get("version")
    declarable = (not rec_.get("from_mirror") and cur is not None
                  and have_global_rules_version is not None)
    if declarable and have_global_rules_version == cur:
        out = {"global_rules_version": cur, "global_rules_unchanged": True,
               "global_rules_note": (
                   f"个人偏好 v{cur} 与此前注入一致，沿用上文即可；"
                   + templates.GLOBAL_RULES_NOTE
                   + "上文不可见时 twin(action=\"get\", data={\"work_type\": \"glb\"}) 取全文")}
        out.update(_global_rules_stale_notice(store.GLOBAL_CODE, cur))
        # supplement 照附（R2-甲 D10：短路分支照 persona 先例；R2 对抗 IR-12 A-1：
        # 未挂会让「写完到夜编前」的个人偏好对任务不可见，击穿首日预期③）
        out.update(_global_rules_supplement_payload(rec_))
        return out
    out = {"global_rules_version": cur,
           "global_rules_md": store.strip_src_annotations(rec_["prompt_md"] or ""),
           "global_rules_note": templates.GLOBAL_RULES_NOTE}
    if declarable and have_global_rules_version != cur:
        # 变更句并入 global_rules_note（R2-甲 W3：裸 note 会被后注入的 persona note 覆盖）
        out["global_rules_note"] = (
            f"个人偏好已从 v{have_global_rules_version} 变更为 v{cur}，以本次注入为准；"
            + templates.GLOBAL_RULES_NOTE)
    out.update(_global_rules_stale_notice(store.GLOBAL_CODE, cur))
    # supplement 恒附（方案 §3.4；R2 对抗 IR-12 A-1 同上）
    out.update(_global_rules_supplement_payload(rec_))
    return out


def _coerce_have_glb_version(data: dict):
    """have_global_rules_version 矫正：int / 数字串（照 _coerce_have_version
    先例 #895），缺省 None，脏值抛 ValueError 由调用方组 invalid_input 硬拒。"""
    v = data.get("have_global_rules_version")
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, str)):
        raise ValueError(f"invalid have_global_rules_version: {v!r}")
    try:
        n = int(v)
    except ValueError as e:
        raise ValueError(f"invalid have_global_rules_version: {v!r}") from e
    if n < 0 or n > 2**63 - 1:
        raise ValueError(f"invalid have_global_rules_version: {v!r}")
    return n


def _coerce_have_project_version(data: dict):
    """have_project_rules_version 矫正（v0.9，方案 §3.1）：口径照
    _coerce_have_glb_version 同款（bool/float/负数/小数字符串拒、0 放行、
    上界 2^63-1）。"""
    v = data.get("have_project_rules_version")
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, str)):
        raise ValueError(f"invalid have_project_rules_version: {v!r}")
    try:
        n = int(v)
    except ValueError as e:
        raise ValueError(f"invalid have_project_rules_version: {v!r}") from e
    if n < 0 or n > 2**63 - 1:
        raise ValueError(f"invalid have_project_rules_version: {v!r}")
    return n


# v0.9 项目规矩注入三件套（方案 §3.3）：supplement 帽 5 条/2000 字符
# （照 _global_rules_supplement_payload 同款；编译预算 2000 单帽——
# 注入面与编译面对齐，超帽截旧留新）
PROJECT_RULES_SUPPLEMENT_MAX = 5
_PROJECT_SUPP_CHARS_CAP = 2000

_PROJECT_RULES_NOTE = (
    "项目规矩：低于你当场的指示，高于 persona/受众/个人偏好；"
    "同一件事另有规定时按本序取")


def _project_stale_notice(bare_code: str, version) -> dict:
    """项目规矩 stale 警示（v0.9，`_notice` 后缀照 persona/glb 家族；
    meta 键经 pref_actions.stale_meta_key 单点映射 → project_stale:proj-{bare}
    ——IR1 线1 P2-5：读键也走单点 helper，防键族漂移）"""
    from .pref_actions import stale_meta_key
    raw = flow.get_meta(stale_meta_key(store.project_code(bare_code)))
    if not raw:
        return {}
    try:
        rec = json.loads(raw)
    except (ValueError, TypeError):
        rec = {}
    voided = rec.get("voided") if isinstance(rec, dict) else None
    if not voided:
        return {}
    ver_txt = f"v{version} " if version is not None else ""
    return {"project_rules_stale_notice": (
        f"项目「{bare_code}」规矩 {ver_txt}尚含已作废条款（voided: {voided}）"
        "待夜编重编——对应条款不得视为有效，以 owner 当前指示为准")}


def _project_supplement_payload(bare_code: str, rec: dict | None) -> dict:
    """未编译项目规矩原文增补（v0.9）：独立键（绝不混 persona_supplement）、
    帽 5 条/2000 字符、note 带「未经编译，原文直注」+优先级声明。
    （照 _global_rules_supplement_payload 同构；键族 project_rules_*）"""
    conn = db.connect()
    try:
        rows = db.uncompiled_evidence(conn, store.project_code(bare_code))
    finally:
        conn.close()
    if not rows:
        return {}
    total = len(rows)
    rows = rows[-PROJECT_RULES_SUPPLEMENT_MAX:]  # ORDER BY id：尾部即最新
    evidence, skipped = _read_evidence_rows(rows)
    if not evidence:
        return {"project_rules_supplement_skipped": skipped} if skipped else {}
    kept: list[dict] = []
    used = 0
    for e in evidence:
        n = len(e.get("content") or "")
        if kept and used + n > _PROJECT_SUPP_CHARS_CAP:
            break
        kept.append(e)
        used += n
    evidence = kept
    zh = _project_zh(bare_code)
    if rec is not None and rec.get("version") is not None:
        note = (f"以下为尚未被项目「{zh}」规矩 v{rec['version']} 吸收的条目"
                f"（未经编译，原文直注），与 v{rec['version']} 冲突时以增补为准；")
    else:
        note = (f"项目「{zh}」尚无编译版规矩，以下为已沉淀的项目规矩原文"
                "（未经编译，原文直注），按其执行；")
    if total > len(evidence):
        note += (f"另有 {total - len(evidence)} 条更早的未编译条目未带上，建议 "
                 f"compile(work_type=\"{store.project_code(bare_code)}\") 整理；")
    note += _PROJECT_RULES_NOTE
    out = {"project_rules_supplement": evidence,
           "project_rules_supplement_note": note}
    if skipped:
        out["project_rules_supplement_skipped"] = skipped
    return out


def _project_zh(bare_code: str) -> str:
    conn = db.connect()
    try:
        for r in db.type_rows(conn, "project"):
            if r["code"] == bare_code:
                return r["label_zh"]
    finally:
        conn.close()
    return bare_code


def _project_zh_from_rows(rows: list, bare_code: str) -> str:
    """预匹配用：从已取的清单行里拿 zh（免二次查库）。"""
    for r in rows:
        if str(r["code"]).strip() == bare_code:
            return str(r["label_zh"]).strip()
    return bare_code


def _project_rules_payload(bare_code: str,
                           have_project_rules_version=None) -> dict:
    """项目规矩注入（v0.9，方案 §3.3）：四态——编译版全文/申报短路/原文增补/
    两键缺席（该项目还没有规矩，不是出错）。三入口（start/resume/revise）
    同款；stale notice 有则附；优先级声明 note 见 _PROJECT_RULES_NOTE。"""
    conn = db.connect()
    try:
        rec = store.get_active(conn, store.project_code(bare_code))
    finally:
        conn.close()
    if rec is None or not (rec.get("prompt_md") or "").strip():
        # 无编译版：原文增补仍附（首日可见性载体）；全空返回 {} 零键=没规矩
        return _project_supplement_payload(bare_code, None)
    try:
        cur = int(rec["version"])
    except (TypeError, ValueError):
        cur = None
    declarable = (not rec.get("from_mirror") and cur is not None
                  and have_project_rules_version is not None)
    if declarable and have_project_rules_version == cur:
        out = {"project_rules_version": cur, "project_rules_unchanged": True,
               "project_rules_note": (
                   f"项目「{_project_zh(bare_code)}」规矩 v{cur} 与此前注入一致，"
                   "沿用上文即可；" + _PROJECT_RULES_NOTE
                   + "；上文不可见时 twin(action=\"get\", data={\"project\": \""
                     + bare_code + "\"}) 取全文")}
        out.update(_project_stale_notice(bare_code, cur))
        out.update(_project_supplement_payload(bare_code, rec))
        return out
    out = {"project_rules_version": cur,
           "project_rules_md": store.strip_src_annotations(rec["prompt_md"] or ""),
           "project_rules_note": _PROJECT_RULES_NOTE}
    if declarable and have_project_rules_version != cur:
        out["project_rules_note"] = (
            f"项目「{_project_zh(bare_code)}」规矩已从 v{have_project_rules_version} "
            f"变更为 v{cur}，以本次注入为准；" + _PROJECT_RULES_NOTE)
    out.update(_project_stale_notice(bare_code, cur))
    out.update(_project_supplement_payload(bare_code, rec))
    return out


# 未编译增补上限（#905-②拍板：10 条）：夜间任务收口后增补 ≤1 天写入量，
# 上限是用户没建夜间任务时的保险丝——截旧留新 + 提醒手动编译，不无限膨胀。
SUPPLEMENT_MAX = 10


def _supplement_payload(code: str, persona: dict | None) -> dict:
    """未编译增补（#905-②）：只走 twin_evidence 索引（v0.5.0 起正文本地自取，
    不再外呼）。返回可直接并进 task_start/task_resume 响应的键；无可用增补返回
    {}（旧指针行 content 空→skipped，如实上报不影响注入）。
    注意措辞不宣称"编译后新增"——source_memory_ids 漏列时旧证据也会以增补在场，
    优先级声明一律钉死版本号（轮2 P2-1/P2-2，#896 出生标签要经得起时间）。"""
    conn = db.connect()
    try:
        rows = db.uncompiled_evidence(conn, code)
    finally:
        conn.close()
    if not rows:
        return {}
    total = len(rows)
    if total > SUPPLEMENT_MAX:
        rows = rows[-SUPPLEMENT_MAX:]  # ORDER BY id：尾部即最新
    evidence, skipped = _read_evidence_rows(rows)
    if not evidence:
        # 轮2 P3-6：全部读失败也要如实报 skipped，与"没有未编译证据"可区分
        return {"persona_supplement_skipped": skipped} if skipped else {}
    v = (persona or {}).get("version")
    if persona is not None and v is not None:
        note = (f"以下为尚未被 persona v{v} 吸收的偏好（未编译增补），"
                f"与 v{v} 冲突时以增补为准；若本会话已注入更高版本，以注入版本为准")
    elif persona is not None:  # mirror 降级无版本身份
        note = ("以下为尚未被当前 persona 吸收的偏好（未编译增补），"
                "与 persona prompt 冲突时以增补为准")
    else:
        note = ("尚无编译版 persona，以下为该工作性质已沉淀的偏好，按其执行；"
                "积累后可 twin(action=\"compile\") 生成 v1")
    if total > len(rows):
        note += (f"；另有 {total - len(rows)} 条更早的未编译偏好未带上，"
                 "建议 twin(action=\"compile\") 手动整理")
    out = {"persona_supplement": evidence, "persona_supplement_note": note}
    if skipped:
        out["persona_supplement_skipped"] = skipped
    return out


# 受众画像雏形上限（#v0.3.6 拍板 A）：画像未编出时跨类型证据摘要垫底，≤5 条。
AUDIENCE_PROTO_MAX = 5


def _wt_domain(conn, code: str) -> str:
    """工种域归属双源（F4，方案评审 P2-5）：twin_types 行优先（含 custom 码），
    行缺失回落 taxonomy（老库版本新增内置码无行——is_known_work_type 同款口径）。
    返回值归一（strip+压平空白——轮2 对抗 P2-1：历史脏 domain 不因空格失联）。"""
    row = conn.execute(
        "SELECT domain FROM twin_types WHERE type_kind='work_type' AND code=?",
        (code,)).fetchone()
    if row is not None:
        return " ".join((row["domain"] or "").split())
    t = taxonomy.by_code("work_type", code)
    return (" ".join((t.domain or "").split())) if t else ""


def _wt_label_zh(conn, code: str) -> str:
    row = conn.execute(
        "SELECT label_zh FROM twin_types WHERE type_kind='work_type' AND code=?",
        (code,)).fetchone()
    if row is not None and (row["label_zh"] or "").strip():
        label = row["label_zh"]
    else:
        t = taxonomy.by_code("work_type", code)
        label = (t.zh or code) if t else code
    # 渲染侧 sanitize（轮2 P3-5）：note 契约是「各一行」——压平换行+截断，
    # 治理表 label 可含任意用户裁定文本
    flat = " ".join(label.split())
    return flat[:64] + "…" if len(flat) > 64 else flat


def _fallback_payload(code: str | None) -> dict:
    """F4 同域 fallback——v0.8.0 Q4（owner 拍板）后**只剩零证据指针档**：
    「没编译也不该拿域垫底模板，就把没编译成 persona 的那几条规则整体给出来」
    ——有证据档的垫底全文注入已删（donor 全文是 #956 为「格式偏好无跨工种落点」
    打的补丁，该洞现由个人偏好层填；它是 dom- 域画像的同构简化版，owner 删
    dom- 的理由同样适用）。现状两档：0 在世证据 → 指针（0.7.2 拍板不变，
    格式缺省先按个人偏好层，donor 只补未涉及处）；有证据 → {}（证据原文已由
    persona_supplement 注入 + 个人偏好层恒注）。本函数只在 persona 为 None 的
    分支被调用。自管连接（照 _supplement_payload 先例）。"""
    if not code:
        return {}
    conn = db.connect()
    try:
        my_domain = _wt_domain(conn, code)
        if not my_domain:
            return {}
        rows = conn.execute(
            "SELECT work_type, version, prompt_md FROM twin_prompt_versions"
            " WHERE status='active' AND work_type NOT LIKE 'aud-%'"
            " ORDER BY work_type, version").fetchall()
        best: dict[str, dict] = {}  # work_type -> 最高版本行（病态双 active 去重）
        for r in rows:
            if not store.is_real_work_type(r["work_type"]):
                continue
            if not (r["prompt_md"] or "").strip():
                continue  # 空正文 donor 无垫底价值（轮2 P3-2，仅库腐化可达）
            try:
                int(r["version"])  # 病态 TEXT 版本号跳过（轮2 P3-1，仅库腐化可达）
            except (TypeError, ValueError):
                continue
            best[r["work_type"]] = dict(r)
        cands = {w: r for w, r in best.items()
                 if w != code and _wt_domain(conn, w) == my_domain}
        if not cands:
            return {}
        wt_ph = ",".join("?" for _ in cands)
        counts = {r["work_type"]: int(r["n"]) for r in conn.execute(
            f"SELECT work_type, COUNT(*) AS n FROM twin_evidence"
            f" WHERE status IN ('uncompiled','compiled')"
            f" AND work_type IN ({wt_ph}) GROUP BY work_type",
            tuple(cands)).fetchall()}
        donor_w = max(cands,
                      key=lambda w: (counts.get(w, 0), int(cands[w]["version"]), w))
        donor = cands[donor_w]
        # v0.7.2 F3 + v0.8.0 Q4：两档合并为一档——0 在世证据 → 指针（donor 信息
        # 自足：上下文压缩后仍知 get 谁，照 v0.6.9 指针先例）；有证据 → {}（证据
        # 原文已由 persona_supplement 注入，donor 全文不再垫底）
        if db.alive_evidence(conn, code):
            return {}
        ptr_note = (
            f"本工种（{_wt_label_zh(conn, code)}）尚无 persona 与在世证据，未注入"
            f"同域工种「{_wt_label_zh(conn, donor_w)}（{donor_w}）」v{donor['version']}"
            f"的垫底模板——其口径可能不适用本工种；格式缺省先按个人偏好层"
            f"（global_rules，缺省底色）执行，donor 只补其未涉及处；确需格式参考可 "
            f'twin(action="get", data={{"work_type": "{donor_w}"}}) 取 active 正文（已剥溯源标注），'
            "业务口径以本任务为准。本工种攒够证据后会有专属 persona。"
            "首单建议先产出结构骨架（章节/要素清单）请用户确认，再展开全文"
            "——避免按臆测模板整篇写完返工。")
        return {"fallback_pointer": {"work_type": donor_w,
                                     "version": int(donor["version"]),
                                     "domain": my_domain},
                "fallback_persona_note": ptr_note}
    finally:
        conn.close()


def _audience_payload(audience: str | None, exclude_work_type: str | None,
                      have_audience_versions: dict[str, int] | None = None) -> dict:
    """受众画像注入（v0.3.6）：画像全文优先，未编出时雏形垫底；受众未归一或
    无素材返回 {}（软失败）。优先级链在 note 里显式声明：本类型增补 > 类型
    persona > 受众画像/雏形（类型 persona 编译素材含受众参考，分辨率更高）。

    v0.6.5（jingleAI 实测反馈）：have_audience_version 申报短路（#895
    have_persona_version 同款范式）——同会话已注入同版本画像时不再重复注入
    全文；不等（中途重编/回滚）→ 全文重注入附变更说明；雏形/镜像降级（无
    版本身份）不可申报，全文照旧；未申报 → 全文照旧（宁重复不缺席）。"""
    if not audience:
        return {}
    conn = db.connect()
    try:
        profile = store.get_active(conn, store.audience_profile_code(audience))
        if profile is not None and (profile.get("prompt_md") or "").strip():
            v = profile.get("version")
            # v0.6.7（R2 review P0 修复）：短路必须**受众身份+版本双匹配**——
            # 单比版本号在换受众+撞号时谎报 unchanged（生产 direct_manager v5
            # == self v5 现成撞号对）。宿主以 {受众码: 版本} 申报，当前受众码
            # 命中且版本一致才短路；响应回显受众码供宿主核对。
            declared = (have_audience_versions or {}).get(audience)
            declarable = (not profile.get("from_mirror") and v is not None
                          and declared is not None)
            if declarable and declared == v:
                return {"audience_profile_code": audience,
                        "audience_profile_version": v,
                        "audience_profile_unchanged": True}
            tag = f"画像 v{v}" if v is not None else "画像（镜像降级读取）"
            out = {"audience_profile_md": store.strip_src_annotations(profile["prompt_md"] or ""),
                   "audience_profile_version": v,
                   "audience_profile_note": (
                       f"以上为对当前受众的通用口径{tag}：口径/详略/禁忌类可参考，"
                       "格式与结构以本类型为准；冲突时优先级：本类型增补 > 类型 persona > "
                       "受众画像 > 个人偏好层（global_rules，最低）（若会话中后续注入"
                       "更高版本画像，以更新者为准）；"
                       "若上文不可见（已被上下文压缩），twin(action=\"get\", data="
                       f"{{\"work_type\": \"aud-{audience}\"}}) 取全文")}

            if declarable and declared != v:
                out["audience_profile_note"] = (
                    f"画像 {audience} 已从 v{declared} 变更为 v{v}，以本次注入为准；"
                    + out["audience_profile_note"])
            return out
        rows = db.audience_evidence(conn, audience,
                                    exclude_work_type=exclude_work_type)
    finally:
        conn.close()
    if not rows:
        return {}
    if len(rows) > AUDIENCE_PROTO_MAX:
        rows = rows[-AUDIENCE_PROTO_MAX:]  # 最新优先
    evidence, skipped = _read_evidence_rows(rows)
    if not evidence:
        return {"audience_profile_skipped": skipped} if skipped else {}
    out = {"audience_profile_proto": evidence,
           "audience_profile_note": (
               "尚无该受众画像，以下为对同一受众的其他产出沉淀（含受众级偏好，"
               "可能与增补内容重叠，重叠时以增补为准）：口径/详略/禁忌类可参考，"
               "格式与结构以本任务所属类型为准；冲突时该类型的增补/persona 优先。"
               "雏形不是本类型规则，格式不以雏形为准；本类型无规定时按个人偏好层"
               "（global_rules，缺省底色）")}
    if skipped:
        out["audience_profile_skipped"] = skipped
    return out


def _action_task_start(data: dict) -> dict:
    brief = str(data.get("brief") or "").strip()
    if not brief:
        return {"ok": False, "error": "invalid_input", "field": "brief", "reason": "required"}
    if brief_err := _brief_guard(brief):
        return {"ok": False, "error": "invalid_input", "field": "brief", "reason": brief_err}
    wt_raw = str(data.get("work_type") or "").strip()
    if not wt_raw:
        return {"ok": False, "error": "invalid_input", "field": "work_type", "reason": "required"}
    try:
        have = _coerce_have_version(data)
    except ValueError as e:
        return {"ok": False, "error": "invalid_input",
                "field": "have_persona_version", "reason": str(e)}
    try:
        have_glb = _coerce_have_glb_version(data)
    except ValueError as e:
        return {"ok": False, "error": "invalid_input",
                "field": "have_global_rules_version", "reason": str(e)}
    try:
        have_auds = _coerce_have_audience_versions(data)
    except ValueError as e:
        return {"ok": False, "error": "invalid_input",
                "field": "have_audience_versions", "reason": str(e)}
    try:
        have_auds, aud_unknown = _normalize_have_auds(have_auds)
    except ValueError as e:
        return {"ok": False, "error": "invalid_input",
                "field": "have_audience_versions", "reason": str(e)}
    try:
        have_proj = _coerce_have_project_version(data)
    except ValueError as e:
        return {"ok": False, "error": "invalid_input",
                "field": "have_project_rules_version", "reason": str(e)}
    flow.ensure_schema()
    conn = db.connect()
    try:
        # v0.6.2 D4（R2 炸-2）：client 提取前置到归一门之前——票据快照需要宿主
        # 归属；副作用（脏 client + 归一 miss 优先级变化）测试钉住
        client = identity.effective_client(data) or ""
        brief_for_ticket = brief
        dims: dict = {}
        misses: list[dict] = []
        for kind in taxonomy.KINDS:
            raw = str(data.get(kind) or "").strip()
            if not raw:
                if kind == "work_type":
                    return {"ok": False, "error": "invalid_input", "field": kind, "reason": "required"}
                # audience/purpose/project 可选（v0.9 project 由预匹配兜底）：
                # 未提供不归一、不注入
                dims[kind] = {"ok": False, "kind": kind, "raw": "", "code": None, "matched_by": None}
                continue
            if len(raw) > 200:
                # 轮2 P3-8：与 write 同款限长，超长 raw 不入库
                return {"ok": False, "error": "invalid_input", "field": kind,
                        "reason": "过长（上限 200 字符）"}
            # 归一门（v0.3.8）：未命中收集后整笔打回（建档之前，无半建任务）
            r = normalize.normalize_value(kind, raw, conn,
                                          content=brief_for_ticket, client=client,
                                          source_kind="task_start")
            if r.get("error"):
                return {"ok": False, "error": "invalid_input", "field": kind,
                        "reason": r.get("reason")}
            dims[kind] = r
            if not r.get("ok"):
                misses.append(r)
        if misses:
            gate = normalize.gate_reject(misses)
            if gate is not None:
                return gate
            # 全部被并发裁定：dims 已被 gate_reject 就地改写为命中，继续建档
        # v0.9 brief 词法预匹配（mema #1796 拍板①，方案 §3.2）：未传 project
        # 时对清单做确定性词法匹配——唯一命中自动采用（落任务行与显式传同权）；
        # 多命中附候选软提示不阻塞；零命中/清单外静默零动作。显式传了则完全跳过。
        project_match_note: str | None = None
        project_candidates = None
        if not dims["project"].get("ok"):
            proj_rows = db.type_rows(conn, "project")
            if proj_rows:
                m = project_match.match_project(brief, proj_rows)
                if m.code is not None:
                    zh = _project_zh_from_rows(proj_rows, m.code)
                    dims["project"] = {"ok": True, "kind": "project", "raw": m.matched_name,
                                       "code": m.code, "label_zh": zh,
                                       "matched_by": "brief_match"}
                    # IR1 对抗 P3-2：项目零规矩时两键缺席=实际什么都没注入，
                    # note 措辞随注入实况分叉，不与「两键缺席=没规矩」话术打架
                    project_match_note = (
                        f"本任务按 brief 字面命中 project={zh}，其规矩将随后注入"
                        "（尚无沉淀规矩时两键缺席=该项目还没有规矩，照常开工）；"
                        "若与本任务无关：task_resume(task_id, project_clear=true) 清除，"
                        "或显式重开传正确 project")
                elif m.candidates:
                    project_candidates = [dict(c) for c in m.candidates]
        code = dims["work_type"]["code"]
        persona = _task_persona(conn, code)
    finally:
        conn.close()
    try:
        _available_tools = _coerce_available_tools(data.get("available_tools"))
    except ValueError as e:
        # v0.7.6 6d：coerce 在 insert_task 实参求值中抛会被 server 兜底转成无
        # field 键的打回——原地紧前转结构化（不改变与归一门的报错先后）
        return {"ok": False, "error": "invalid_input", "field": "available_tools",
                "reason": str(e)}
    record = flow.insert_task(
        brief=brief, status="planning", dims=dims,
        interpreted_intent=str(data.get("interpreted_intent") or "") or None,
        persona_version=(persona or {}).get("version"),
        client=client,
        session_todos=flow.current_todos(data.get("session")),
        available_tools=_available_tools,
    )
    superseded = flow.supersede_open_tasks(record["id"])
    # 增补取数放在建档/让位之后（轮2 P3-7 先例：取数不拉长并发让位竞窗）
    supplement = _supplement_payload(code, persona) if code else {}
    out: dict = {
        "ok": True, "task_id": record["id"], "status": "planning",
        "superseded_open_tasks": superseded,
        "dimensions": dims,
    }
    # v0.6.5：同 client 第二次起省略 guidance（S6 同型）；v0.7.6 N2 通道化——
    # 不再与 compile/task_evaluate 共用 set（通道先行会吞首次建档指引）
    from . import compile_actions as _ca
    _guidance = _ca.suppress_static_note(
        identity.effective_client(data),
        "任务已建档。凡建档任务默认属于重复执行型工作：开工前先 "
        "twin(action=\"plan_set\") 列出步骤计划，再逐步执行（step_update 打卡，"
        "跳过打卡直接完成的属追认，服务端会标 backfilled，不影响收口）。"
        "仅无重复执行价值的一次性事务（问候、查即时信息、无产出物的一问一答）"
        "不需要建档，既已建档即默认走计划。拿不准要不要建计划时，建。"
        "计划中有没把握、或你确认不了的点，写进 plan_set 的 open_questions"
        "（要紧的标 blocking=true）先与用户澄清——答复经 plan_revise(answers=…)"
        " 写回。完成后 twin(action=\"task_submit\") 交付收口"
        "（未闭环步骤会被拦；执行中若既无 tool_log 留痕也无步骤反思，收口会被"
        "沉淀门打回一次——执行中随手 tool_log(task_id) 记一条非常规路径，或确无"
        "新经验时收口直接带 no_sediment=true）。",
        channel="task_start")
    if _guidance is not None:
        out["guidance"] = _guidance
    # v0.9（做件7）：project_context_check 常驻键退役——取项目规矩改原生注入
    #（见下 _project_rules_payload；两键缺席=该项目还没有规矩，SKILL 已写明）
    # v0.9 项目规矩注入（方案 §3.3）：预匹配命中说明置顶（IR1 线2 P2-5——
    # note 先插，project_rules_* 载荷按挂载序在受众/glb 之后）
    if project_match_note:
        out["project_match_note"] = project_match_note
    if project_candidates:
        out["project_match_candidates"] = project_candidates
        out["project_match_note"] = (
            "brief 字面命中多个项目，本次未注入项目规矩照常开工——按清单让用户选，"
            "勿自动猜；选定后下次显式传 project")
    # 受众画像注入：与 persona/增补独立，任何分支都随响应进场（audience 未归一则空）
    aud_dim = dims.get("audience") or {}
    aud_code = aud_dim.get("code") if aud_dim.get("ok") else None
    if aud_code:
        out.update(_audience_payload(aud_code, code, have_audience_versions=have_auds))
    # v0.8.0 个人偏好层：三入口无条件恒注（画像之后 persona 之前），任何分支都进场
    out.update(_global_rules_payload(None, have_glb))
    # v0.9 项目规矩（挂载序：受众→glb→project→persona→playbook，与 resume/revise
    # 一致——IR1 线2 P3-2；match_note 已在上方置顶）
    proj_dim = dims.get("project") or {}
    proj_bare = proj_dim.get("code") if proj_dim.get("ok") else None
    if proj_bare:
        out.update(_project_rules_payload(proj_bare, have_proj))
    if persona:
        out.update(_persona_injection(persona, have))
        out.update(supplement)
    elif supplement:
        # 空 persona 分支（#905-A 拍板：给）：原始证据当雏形注入，第一天就有分身效果。
        # v0.8.0 Q4（owner 拍板）：不再注同域 donor 全文——「没编译也不该拿域垫底
        # 模板，就把没编译成 persona 的那几条规则整体给出来」；格式缺省由个人偏好
        # 层承担，该档=上方雏形 + 个人偏好层
        out.update(supplement)
        out["hint"] = ("该工作性质尚无编译版 persona，本次按上方已沉淀偏好与个人偏好层"
                       "执行；积累后可 twin(action=\"compile\") 生成 v1")
    else:
        cond = "按个人偏好层与通用标准执行" if out.get("global_rules_md") else "本次按通用标准执行"
        out["hint"] = (f"该工作性质尚无 persona prompt；可先喂历史产出物或积累偏好后 "
                       f"twin(action=\"compile\") 生成，{cond}")
        # 零证据档维持 0.7.2 指针化（Q4 只砍有证据档的 donor 全文）
        out.update(_fallback_payload(code))
    # playbook 注入（v0.4 P3）：本类型 → global 两级回退，连续性分级
    pb_conn = db.connect()
    try:
        from . import playbook_actions
        playbook_actions.inject_playbook(pb_conn, out, code, data)
    finally:
        pb_conn.close()
    _attach_aud_unknown_warning(out, aud_unknown, data)
    return out


def _action_task_submit(data: dict) -> dict:
    tid = data.get("task_id")
    deliverable = str(data.get("deliverable_md") or "").strip()
    if tid is None or not deliverable:
        return {"ok": False, "error": "invalid_input",
                "reason": "需要 task_id 与 deliverable_md"}
    tid = _coerce_task_id(tid)
    flow.ensure_schema()
    record = flow.get_task(int(tid))
    if not record:
        return {"ok": False, "error": "not_found",
                "reason": f"task id {tid}（task_recent 可查进行中/最近任务）"}
    if record["status"] != "planning":
        return {"ok": False, "error": "invalid_input",
                "reason": f"task {tid} 状态为 {record['status']!r}，不可提交"
                          "（submitted 已是终态；交付后返工走 task_revise）"}
    if data.get("todos") is not None:
        flow.set_session_todos(data.get("session"), data.get("todos"))
    if err := _brief_guard(str(data.get("brief") or "").strip()):
        # brief 可选覆盖 update_deliverable，超长同样打回（对抗评审轮2 P2-5）
        return {"ok": False, "error": "invalid_input", "field": "brief", "reason": err}
    # 沉淀门声明参数（v0.8.1）：显式类型校验（0.7.2 compact 非布尔硬拒先例——
    # 字符串 "false" 经 bool() 会变 True，等于伪造声明，不能宽收）
    no_sediment_raw = data.get("no_sediment")
    if no_sediment_raw is not None and not isinstance(no_sediment_raw, bool):
        # 硬拒保留但回显实收值（宿主一次自纠，不猜自己错哪）
        return {"ok": False, "error": "invalid_input", "field": "no_sediment",
                "reason": f"必须是布尔字面量 true/false（收到 {no_sediment_raw!r}；"
                          "true=声明本轮无新经验——去掉引号/改用 JSON 布尔后重试）"}
    no_sediment = bool(no_sediment_raw)
    no_sediment_reason_raw = data.get("no_sediment_reason")
    if no_sediment_reason_raw is not None and not isinstance(no_sediment_reason_raw, str):
        # 与 no_sediment 同款严格类型校验：str() 会把 int/bool 静默转串
        return {"ok": False, "error": "invalid_input", "field": "no_sediment_reason",
                "reason": "必须是字符串"}
    no_sediment_reason = (no_sediment_reason_raw or "").strip() or None
    if no_sediment_reason is not None and len(no_sediment_reason) > 200:
        return {"ok": False, "error": "invalid_input", "field": "no_sediment_reason",
                "reason": "超长（上限 200 字符）"}
    if no_sediment_reason is not None and not no_sediment:
        return {"ok": False, "error": "invalid_input", "field": "no_sediment_reason",
                "reason": "只在 no_sediment=true 时有意义（本轮有沉淀，无需声明）"}
    # 附带补打卡（v0.4.7）：steps 在独立事务先落库——位于全部廉价校验之后、gate
    # 预检之前；与收口非同一事务（既有 task_submit 本就跨多连接）。steps 落库后
    # 的一切拒绝路径都带 steps_applied + 重试引导（打卡幂等，修正后直接重交）。
    steps_applied: int | None = None
    steps_noop_reflection = 0
    steps_in = data.get("steps")
    if steps_in is not None:
        parsed, serr = exec_actions.parse_step_entries(steps_in)
        if serr is not None:
            return serr
        flow.ensure_schema()
        sconn = db.connect()
        try:
            outcome, serr = exec_actions.apply_step_entries(
                sconn, parsed, expect_task_id=int(tid))
            if serr is not None:
                return serr  # 未落库：任务与步骤均不动，无漂移
            steps_applied = int(outcome[1])
            steps_noop_reflection = int(outcome[3])
            sconn.commit()
        finally:
            sconn.close()

    _dropped_note = (f"本次 steps 中 {steps_noop_reflection} 条为无变更打卡，所带 "
                     "reflection 未写入（步骤已是 done）——后补反思改走 "
                     "tool_log(task_id, note)。")

    def _with_steps(payload: dict) -> dict:
        if steps_applied is None:
            return payload
        payload = dict(payload)
        payload["steps_applied"] = steps_applied
        payload.setdefault("hint", "所附 steps 已落库（打卡幂等）——" + (
            "按 open_steps 清单补齐/修正后直接重试 task_submit，无需重新打卡"
            "（若计划已被重建，按新清单重新对账）" if "open_steps" in payload else
            "按 reason 处理后直接重试 task_submit（已落库的打卡无需重做）"))
        if steps_noop_reflection:
            # W2.1 同口径（轮2 A/B P1）：批量路径逐条 guidance 不上浮，幂等打卡
            # 所带 reflection 被静默丢弃——被拒路径在 hint、成功路径在 guidance
            # 显式计数并指路 tool_log。只对真带了 reflection 的 no_op 计数
            # （轮2 A P2-1：裸幂等打卡不该背「reflection 未写入」的话术）
            payload["hint"] += f"（{_dropped_note}）"
        return payload
    # 收口门预检（v0.4 P1）：建过计划且有未闭环步骤 → 拒绝（对账引导，把墙变对账
    # 机会）。此为快筛——真正的门在下方条件 UPDATE 的 NOT EXISTS 里原子复查
    # （对抗评审轮2 P2-1：门查后他宿主 plan_set 插入未闭环步骤的竞窗）
    gate_conn = db.connect()
    try:
        gate = exec_actions.submit_gate(gate_conn, int(tid))
        # 采纳率提醒（v0.4.4 W1）：无计划交付=执行经验静默流失——advisory 警告
        # 把流失变成可见信号；含 replanned 跳过行的任务算有计划（has_plan 行存在性）
        no_plan = not exec_actions.has_plan(gate_conn, int(tid))
        # 沉淀门快筛（v0.8.1）：steps 补打卡已在上方独立事务落库——提交时顺手
        # 带 reflection 的批量打卡能被谓词看到。单点判定即可：拒绝发生在收口
        # UPDATE 之前（任务行零漂移，重试是一等路径）；放行方向宁宽勿严（steps/
        # tool_usage 无删除通道，窗口内沉淀近似只增不减——唯一例外 plan_revise
        # 删 pending 步骤，方向落在误放行侧，无害）
        has_sed = exec_actions.has_sediment(gate_conn, int(tid))
        sediment_reject = exec_actions.sediment_gate(
            gate_conn, int(tid), no_sediment, no_sediment_reason)
    finally:
        gate_conn.close()
    if gate is not None:
        return _with_steps(gate)
    if sediment_reject is not None:
        return _with_steps(sediment_reject)
    # submit 即快照会话 todos 进任务行（plan-mode submit_plan 同款），resume 才有得恢复；
    # 空会话传 None 保留原快照（review#5：空列表会把 COALESCE 当真值清掉 todos）
    session_todos = flow.current_todos(data.get("session"))
    flow.update_deliverable(int(tid), deliverable,
                            brief=str(data.get("brief") or "") or None,
                            todos=session_todos or None)
    # 条件迁移 + outcome 同语句（对抗评审轮2 P2-1）：写入瞬间原子复查收口门，
    # rowcount=0 时区分「状态已被并发迁移」与「门在窗口内失守」
    conn = db.connect()
    try:
        cur = conn.execute(
            "UPDATE twin_tasks SET status='submitted', reason=COALESCE(?, reason),"
            " decided_at=?, outcome='success',"
            " no_sediment=?, no_sediment_reason=? WHERE id=? AND status='planning'"
            " AND NOT EXISTS(SELECT 1 FROM twin_plan_steps WHERE task_id=?"
            " AND status IN"
            f" ({','.join('?' * len(exec_actions.STEP_OPEN_STATUSES))}))",
            (str(data.get("note") or "").strip() or None, db.now_iso(),
             # 落列条件：真无沉淀才记声明（有沉淀时的声明属防御性冗余，落 0 且
             # reason 置 NULL——防 no_sediment=0 但 reason 非空的困惑形态，
             # 声明率口径保持纯）；未声明正常收口写 (0, None) 与列默认等值
             int(no_sediment and not has_sed),
             no_sediment_reason if (no_sediment and not has_sed) else None,
             int(tid), int(tid), *exec_actions.STEP_OPEN_STATUSES))
        if cur.rowcount == 0:
            row = conn.execute("SELECT status FROM twin_tasks WHERE id=?",
                               (int(tid),)).fetchone()
            if row is None:
                return _with_steps({"ok": False, "error": "not_found",
                                    "reason": f"task id {tid}（task_get 复核当前状态；"
                                              "task_recent 可查最近任务）"})
            if row["status"] != "planning":
                return _with_steps({"ok": False, "error": "invalid_input",
                                    "reason": f"task {tid} 状态为 {row['status']!r}，不可提交"
                                              "（submitted 已是终态；交付后返工走 task_revise）"})
            gate = exec_actions.submit_gate(conn, int(tid))
            return _with_steps(gate) if gate is not None else _with_steps({
                "ok": False, "error": "invalid_input",
                "reason": "收口门并发复查未过：存在未闭环计划步骤，请重读后逐条对账"})
        block_warnings = exec_actions.blocking_questions_warning(conn, int(tid))
        conn.commit()
    finally:
        conn.close()
    out: dict = {"ok": True, "task_id": int(tid), "status": "submitted",
                 "guidance": ("已交付收口（task_submit 即终点）。用户对交付稿的修改与意见"
                              "里，对写法的通用要求（换一个需求、或换一个项目仍适用、且非"
                              "项目特有约定）是偏好信号：twin.write 沉淀（注明来源交付物）；"
                              "本次需求的业务口径变更不沉淀；本次执行中没来得及记的路径与"
                              "踩坑走 tool_log(task_id, note)——此时步骤都已 done，补 "
                              "step_update(done) 带 reflection 不会写入；需要返工走 "
                              "task_revise 生成修订任务。")}
    if no_sediment and not has_sed and not no_plan:
        # v0.8.1 沉淀门：真无沉淀声明收口的留痕回执（免计划场景 no_plan warning
        # 已覆盖，不双报稀释信噪比）
        out["guidance"] += "本轮已按无沉淀声明收口并留痕（no_sediment），夜编比率可查。"
    if steps_noop_reflection:
        # W2.1 成功收口路径（轮2 A/B P1 双实锤）：全闭环任务的批量补打卡必然
        # 全 no_op，逐条 guidance 被 steps 路径吞掉——丢弃告知在此上浮，
        # 「交付时顺手补反思」恰是最自然的静默丢弃场景
        out["steps_reflection_not_written"] = steps_noop_reflection
        out["guidance"] += _dropped_note
    if steps_applied is not None:
        # 无 steps 时键缺席（缺位断言锁住，防「加键容易删键难」）
        out["steps_applied"] = steps_applied
    # 落盘在状态迁移之后（评审 P2-A5）：正文已在库，文件只是审计镜像；重读库内
    # 最新防并发写错版本（review#5 同款）；OSError/sqlite 失败降级 warning 不回滚
    fresh = flow.get_task(int(tid)) or {}
    try:
        out["deliverable_path"] = flow.write_deliverable_file(
            int(tid), fresh.get("deliverable_md") or "")
    except (OSError, sqlite3.Error) as e:
        out["warnings"] = [f"交付物文件写入失败（正文已在库）: {e}"]
    if block_warnings:
        # blocking 未解答疑问只警告不拒（v3.3 ⑥：防 owner 口头答复未写回的误伤）
        out.setdefault("warnings", []).extend(block_warnings)
    if no_plan:
        # v0.8.1：三分支跟状态走——免计划+未声明+成功收口的唯一可能是已有带
        # task_id 的 tool_log（无计划⇒无步骤⇒无反思），旧文案「未声明」会诱导
        # 交付后补记噪音；「不会进入 playbook 沉淀」的旧劝导语境也随门失效。
        # 声明侧谓词与 UPDATE 落列条件一致（no_sediment and not has_sed）——
        # 有沉淀时的防御性声明没落列，不能说「已留痕」
        detail = ("本次收口已按无沉淀声明放行（已留痕）"
                  if (no_sediment and not has_sed) else
                  "本次已凭带 task_id 的 tool_log 记录过沉淀门，会进夜间评估")
        out.setdefault("warnings", []).append(
            "[经验沉淀] 本任务未建执行计划，执行经验唯一通路是 tool_log(task_id)"
            f"（{detail}）。重复执行型工作：下次开工先 "
            "twin(action=\"plan_set\")；一次性事务：下次无需 task_start 建档。")
    return out


def _action_task_resume(data: dict) -> dict:
    tid = data.get("task_id")
    if tid is None:
        return {"ok": False, "error": "invalid_input", "reason": "需要 task_id"}
    tid = _coerce_task_id(tid)
    try:
        have = _coerce_have_version(data)
    except ValueError as e:
        return {"ok": False, "error": "invalid_input",
                "field": "have_persona_version", "reason": str(e)}
    try:
        have_glb = _coerce_have_glb_version(data)
    except ValueError as e:
        return {"ok": False, "error": "invalid_input",
                "field": "have_global_rules_version", "reason": str(e)}
    try:
        have_auds = _coerce_have_audience_versions(data)
    except ValueError as e:
        return {"ok": False, "error": "invalid_input",
                "field": "have_audience_versions", "reason": str(e)}
    try:
        have_auds, aud_unknown = _normalize_have_auds(have_auds)
    except ValueError as e:
        return {"ok": False, "error": "invalid_input",
                "field": "have_audience_versions", "reason": str(e)}
    try:
        have_proj = _coerce_have_project_version(data)
    except ValueError as e:
        return {"ok": False, "error": "invalid_input",
                "field": "have_project_rules_version", "reason": str(e)}
    # v0.9 D7（R2 对抗 P2-5）：project_clear 严格布尔（no_sediment 先例——
    # 字符串 "false" 经 bool() 变 True 等于伪造清除）
    proj_clear_raw = data.get("project_clear")
    if proj_clear_raw is not None and not isinstance(proj_clear_raw, bool):
        return {"ok": False, "error": "invalid_input", "field": "project_clear",
                "reason": f"必须是布尔字面量 true/false（收到 {proj_clear_raw!r}）"}
    proj_clear = bool(proj_clear_raw)
    proj_new = str(data.get("project") or "").strip()
    if proj_clear and proj_new:
        return {"ok": False, "error": "invalid_input", "field": "project",
                "reason": "project（覆盖）与 project_clear=true（清除）二选一"}
    if len(proj_new) > 200:
        return {"ok": False, "error": "invalid_input", "field": "project",
                "reason": "过长（上限 200 字符）"}
    flow.ensure_schema()
    record = flow.get_task(int(tid))
    if not record:
        return {"ok": False, "error": "not_found",
                "reason": f"task id {tid}（task_recent 可查进行中/最近任务）"}
    if record["status"] not in flow._RESUMABLE_STATUSES:
        if record["status"] == "submitted":
            hint = ("已交付（submitted）的返工走 task_revise——revise 不恢复 todos，"
                    "但会按 task_resume 同款注入 persona/未编译增补/受众画像/playbook；"
                    "需要恢复 todos 时以新任务视角重新 task_start")
        else:
            hint = "历史遗留状态（v0.3.8 前的评审环终态），无迁移入口；继续该工作请重新 task_start"
        return {"ok": False, "error": "invalid_input",
                "reason": f"task {tid} 状态为 {record['status']!r}，仅 planning 可续作；{hint}"}
    old_todos = record.get("todos") or []
    if old_todos:
        flow.set_session_todos(data.get("session"), old_todos)
    dims = {k: {"ok": bool(record.get(k)), "kind": k, "raw": record.get(f"{k}_raw") or "",
                "code": record.get(k), "matched_by": "db_alias" if record.get(k) else None}
            for k in taxonomy.KINDS}
    # v0.9 D7（方案 §3.3，R2 对抗 P1-2/P2-5）：project 覆盖/清空作用于**子行
    # dims**（insert 子行模型，不 UPDATE 旧行）——改写必须在 insert_task 前；
    # 注入一律读此处的最终 dims，禁止读旧 record.get("project")
    if proj_clear:
        dims["project"] = {"ok": False, "kind": "project", "raw": "", "code": None,
                           "matched_by": None}
    elif proj_new:
        conn = db.connect()
        try:
            r = normalize.normalize_value("project", proj_new, conn,
                                          content=record.get("brief") or "",
                                          client=identity.effective_client(data) or "",
                                          source_kind="task_start")
            if r.get("error"):
                return {"ok": False, "error": "invalid_input", "field": "project",
                        "reason": r.get("reason")}
            if not r.get("ok"):
                gate = normalize.gate_reject([r])
                if gate is not None:
                    return gate
                # 并发裁定命中：r 已被就地改写
            dims["project"] = r
        finally:
            conn.close()
    conn = db.connect()
    try:
        resume_code = record.get("work_type")
        persona = _task_persona(conn, resume_code)
    finally:
        conn.close()
    supplement = _supplement_payload(resume_code, persona) if resume_code else {}
    new_record = flow.insert_task(
        brief=record["brief"], status="planning",
        dims=dims, interpreted_intent=record.get("interpreted_intent"),
        deliverable_md=record.get("deliverable_md") or "",
        reason=f"resumed from task #{tid}",
        persona_version=(persona or {}).get("version"),
        parent_task_id=int(tid),
        client=identity.effective_client(data),
        session_todos=flow.current_todos(data.get("session")),
    )
    flow.supersede_open_tasks(new_record["id"])
    # 计划深拷贝（v3.3 ③）：未完结步骤/疑问带入新任务行，旧代冻结可审计
    copy_conn = db.connect()
    try:
        plan_copied = exec_actions.copy_plan_to_task(copy_conn, int(tid), new_record["id"])
        copy_conn.commit()
    finally:
        copy_conn.close()
    out: dict = {
        "ok": True, "resumed_task_id": int(tid), "new_task_id": new_record["id"],
        "brief": record["brief"],
        "prior_deliverable_md": record.get("deliverable_md") or "",
        "restored_todos": old_todos,
        "guidance": (f"已从任务 #{tid} 续作（新任务 #{new_record['id']}）。"
                     "先核对自上次以来的变化，再继续执行并 task_submit。"),
    }
    if plan_copied["steps"]:
        out["plan_copied"] = plan_copied
        out["guidance"] += (f"上一代计划已带入本代（步骤 {plan_copied['steps']} 个、"
                            f"open 疑问 {plan_copied['questions']} 个），"
                            "从首个未闭环步骤继续（step_update 推进）。")
        if plan_copied["deps_dropped"]:
            out.setdefault("warnings", []).append(
                f"{plan_copied['deps_dropped']} 个依赖指向上一代已终结步骤，已自动解除")
        if plan_copied.get("questions_dropped"):
            out.setdefault("warnings", []).append(
                f"{plan_copied['questions_dropped']} 个 open 疑问因关联步骤已全部闭环，"
                "未带入新代")
    if not old_todos:
        # 轮2 对抗 P3-4：与 deps_dropped/questions_dropped 警告追加式并存，
        # 不再直接赋值覆盖（此前会吞掉刚 append 的深拷贝降级警告）
        out.setdefault("warnings", []).append("原任务没有 todos——可能已全部完成")
    aud_code = record.get("audience")
    if aud_code:
        out.update(_audience_payload(aud_code, resume_code,
                                     have_audience_versions=have_auds))
    # v0.8.0 个人偏好层：三入口无条件恒注（画像之后 persona 之前）
    out.update(_global_rules_payload(None, have_glb))
    # v0.9 项目规矩注入：读**子行 dims 的最终 project**（覆盖/清空后的值），
    # 不是旧 record——照抄旧 record 会把覆盖吃掉（R2 对抗 P1-2）
    _proj_dim = dims.get("project") or {}
    _proj_bare = _proj_dim.get("code") if _proj_dim.get("ok") else None
    if _proj_bare:
        out.update(_project_rules_payload(_proj_bare, have_proj))
    if persona:
        out.update(_persona_injection(persona, have))
        out.update(supplement)
    elif supplement:
        out.update(supplement)
        out["hint"] = ("该工作性质尚无编译版 persona，按上方已沉淀偏好与个人偏好层执行；"
                       "可 compile 生成 v1（v0.8.0 Q4：不再注同域 donor 全文）")
    else:
        cond = "按个人偏好层与通用标准执行" if out.get("global_rules_md") else "按通用标准执行"
        out["hint"] = f"该工作性质尚无 persona prompt；可先 compile 生成或{cond}"
        out.update(_fallback_payload(resume_code))
    # playbook 注入（v0.4 P3）：available_tools 缺省沿用建档时的自报（任务行）
    pb_data = dict(data)
    if pb_data.get("available_tools") is None:
        try:
            stored = json.loads(record.get("available_tools") or "null")
        except (ValueError, TypeError):
            stored = None
        if isinstance(stored, list):
            pb_data["available_tools"] = stored
    pb_conn = db.connect()
    try:
        from . import playbook_actions
        playbook_actions.inject_playbook(pb_conn, out, resume_code, pb_data)
    finally:
        pb_conn.close()
    _attach_aud_unknown_warning(out, aud_unknown, data)
    return out


def _action_task_revise(data: dict) -> dict:
    tid = data.get("task_id")
    if tid is None:
        return {"ok": False, "error": "invalid_input", "reason": "需要 task_id"}
    tid = _coerce_task_id(tid)
    new_brief = str(data.get("brief") or "").strip()
    revision_reason = str(data.get("revision_reason") or "").strip()
    deliverable = str(data.get("deliverable_md") or "").strip()
    if not (new_brief or deliverable or revision_reason):
        return {"ok": False, "error": "invalid_input",
                "reason": "至少给 brief / deliverable_md / revision_reason 之一"}
    # v0.4.8（评审轮1 P2-2）：revise 的 brief 与 task_start 同款限长——
    # 子任务 brief 直接进素材包，超长值在一切状态变更之前打回
    if new_brief and (brief_err := _brief_guard(new_brief)):
        return {"ok": False, "error": "invalid_input", "field": "brief",
                "reason": brief_err}
    # v0.4.8：have 校验前置（无副作用拒绝；口径同 task_start/task_resume）
    try:
        have = _coerce_have_version(data)
    except ValueError as e:
        return {"ok": False, "error": "invalid_input",
                "field": "have_persona_version", "reason": str(e)}
    try:
        have_glb = _coerce_have_glb_version(data)
    except ValueError as e:
        return {"ok": False, "error": "invalid_input",
                "field": "have_global_rules_version", "reason": str(e)}
    try:
        have_auds = _coerce_have_audience_versions(data)
    except ValueError as e:
        return {"ok": False, "error": "invalid_input",
                "field": "have_audience_versions", "reason": str(e)}
    try:
        have_auds, aud_unknown = _normalize_have_auds(have_auds)
    except ValueError as e:
        return {"ok": False, "error": "invalid_input",
                "field": "have_audience_versions", "reason": str(e)}
    try:
        have_proj = _coerce_have_project_version(data)
    except ValueError as e:
        return {"ok": False, "error": "invalid_input",
                "field": "have_project_rules_version", "reason": str(e)}
    proj_clear_raw = data.get("project_clear")
    if proj_clear_raw is not None and not isinstance(proj_clear_raw, bool):
        return {"ok": False, "error": "invalid_input", "field": "project_clear",
                "reason": f"必须是布尔字面量 true/false（收到 {proj_clear_raw!r}）"}
    proj_clear = bool(proj_clear_raw)
    proj_new = str(data.get("project") or "").strip()
    if proj_clear and proj_new:
        return {"ok": False, "error": "invalid_input", "field": "project",
                "reason": "project（覆盖）与 project_clear=true（清除）二选一"}
    if len(proj_new) > 200:
        return {"ok": False, "error": "invalid_input", "field": "project",
                "reason": "过长（上限 200 字符）"}
    flow.ensure_schema()
    record = flow.get_task(int(tid))
    if not record:
        return {"ok": False, "error": "not_found",
                "reason": f"task id {tid}（task_recent 可查进行中/最近任务）"}
    if record["status"] not in flow._REVISABLE_STATUSES:
        if record["status"] == "planning":
            hint = "进行中（planning）直接继续执行或 task_resume"
        elif record["status"] == "superseded":
            # 施工对抗轮 P2-1：superseded 多为 revise/让位换代（含 revise 尾段
            # 异常后的重试），「历史遗留」是错误归因——指路最新代而非重新 start
            hint = ("该任务已被后续任务取代——twin(action=\"task_recent\") 取最新代继续："
                    "planning 可 task_resume 续作，已交付（submitted）可对其 task_revise")
        else:
            hint = "历史遗留状态（v0.3.8 前的评审环终态），无迁移入口；继续该工作请重新 task_start"
        return {"ok": False, "error": "invalid_input",
                "reason": f"task {tid} 状态为 {record['status']!r}，仅已交付（submitted）"
                          f"可修订返工；{hint}"}
    dims = {k: {"ok": bool(record.get(k)), "kind": k, "raw": record.get(f"{k}_raw") or "",
                "code": record.get(k), "matched_by": "db_alias" if record.get(k) else None}
            for k in taxonomy.KINDS}
    # v0.9 D7：project 覆盖/清空作用于子行 dims（同 resume；注入读最终 dims）
    if proj_clear:
        dims["project"] = {"ok": False, "kind": "project", "raw": "", "code": None,
                           "matched_by": None}
    elif proj_new:
        conn = db.connect()
        try:
            r = normalize.normalize_value("project", proj_new, conn,
                                          content=new_brief or record.get("brief") or "",
                                          client=identity.effective_client(data) or "",
                                          source_kind="task_start")
            if r.get("error"):
                return {"ok": False, "error": "invalid_input", "field": "project",
                        "reason": r.get("reason")}
            if not r.get("ok"):
                gate = normalize.gate_reject([r])
                if gate is not None:
                    return gate
            dims["project"] = r
        finally:
            conn.close()
    # v0.4.8 A2'：建档前读 active persona（子任务行记实际注入版本，不再抄
    # 父行——父行是建档时的版本号，中途 compile/rollback 后已失真）
    conn = db.connect()
    try:
        code = record.get("work_type")
        persona = _task_persona(conn, code)
    finally:
        conn.close()
    # 对抗 review#8：修订=返工，子任务一律 planning 重走执行→提交，
    # 不继承终态（否则出现"从未被交付确认的收口"审计伪造）
    child = flow.insert_task(
        brief=new_brief or record["brief"],
        status="planning", dims=dims,
        interpreted_intent=record.get("interpreted_intent"),
        deliverable_md=deliverable or record.get("deliverable_md") or "",
        reason=revision_reason or None,
        persona_version=(persona or {}).get("version"),
        parent_task_id=int(tid), iteration=int(record.get("iteration") or 0) + 1,
        revision_reason=revision_reason or None,
        client=identity.effective_client(data),
        session_todos=flow.current_todos(data.get("session")),
        deliverable_copied=0 if deliverable else 1,
    )
    flow.set_status(int(tid), "superseded", reason=f"revised by task #{child['id']}",
                    allowed_from=(record["status"],))
    flow.supersede_open_tasks(child["id"])
    # v0.7.6 WS2：copied 时落盘审计件（头注+父稿正文）——此前沿袭稿在行记与
    # 文件面都与真稿不可分；planning 行带 deliverable_path 是显式接受的副作用
    # （task_submit 后被正常交付稿覆盖），task_submit 行为不变。
    # 落盘失败降级警告不击穿（IR-2 BUG-2 + IR-4 BUG-2：照 task_submit 同函数
    # 先例接 (OSError, sqlite3.Error)——write_deliverable_file 尾部
    # set_deliverable_path 是 DB 写，锁错误抛 sqlite3.Error；正文已在库，
    # 文件只是审计镜像；此前无捕获会让 revise 在半成品态炸出 internal_error）
    _file_warn: str | None = None
    if not deliverable:
        _reason_head = (revision_reason or "")[:80]
        try:
            flow.write_deliverable_file(
                int(child["id"]),
                f"<!-- deliverable_copied: true（沿袭父稿 task #{tid}；"
                f"reason: {_reason_head}） -->\n\n{record.get('deliverable_md') or ''}")
        except (OSError, sqlite3.Error) as e:
            _file_warn = f"沿袭稿落盘失败（审计件缺，正文已在库）: {e}"
    # 计划深拷贝（v3.3 ③）：修订=返工重走，未完结步骤带入子任务
    copy_conn = db.connect()
    try:
        plan_copied = exec_actions.copy_plan_to_task(copy_conn, int(tid), child["id"])
        copy_conn.commit()
    finally:
        copy_conn.close()
    out: dict = {"ok": True, "parent_task_id": int(tid), "task_id": child["id"],
                 "iteration": child["iteration"], "status": child["status"],
                 "deliverable_copied": not bool(deliverable),
                 "guidance": (f"已生成修订版任务 #{child['id']}（第 {child['iteration']} 次修订，"
                              "回到 planning 重走执行）。persona/未编译增补/受众画像"
                              "已按 task_resume 同款注入。继续执行后 task_submit。")}
    if not deliverable:
        # v0.7.6 WS2：沿袭回执（「声称修订」与「正文未改」当场可分）
        out["guidance"] += ("本代正文沿袭父稿未变更（deliverable_copied=true）；"
                            "要改稿请传 deliverable_md 全文。")
    if _file_warn:
        out.setdefault("warnings", []).append(_file_warn)
    if plan_copied["steps"]:
        out["plan_copied"] = plan_copied
        if plan_copied["deps_dropped"]:
            out.setdefault("warnings", []).append(
                f"{plan_copied['deps_dropped']} 个依赖指向上一代已终结步骤，已自动解除")
        if plan_copied.get("questions_dropped"):
            out.setdefault("warnings", []).append(
                f"{plan_copied['questions_dropped']} 个 open 疑问因关联步骤已全部闭环，"
                "未带入新代")
    # v0.4.8 A3：注入面同 task_resume（11-09 jingleAI 事故：revise 链路
    # persona 缺席，跨会话返工时上下文已压缩，偏好白纸黑字却不在场）。
    # supplement 取数放建档/让位之后（P3-7 先例：取数不拉长让位竞窗）
    supplement = _supplement_payload(code, persona) if code else {}
    aud_code = record.get("audience")
    if aud_code:
        out.update(_audience_payload(aud_code, code,
                                     have_audience_versions=have_auds))
    # v0.8.0 个人偏好层：三入口无条件恒注（画像之后 persona 之前）
    out.update(_global_rules_payload(None, have_glb))
    # v0.9 项目规矩注入：读子行 dims 最终 project（同 resume，R2 对抗 P1-2）
    _proj_dim = dims.get("project") or {}
    _proj_bare = _proj_dim.get("code") if _proj_dim.get("ok") else None
    if _proj_bare:
        out.update(_project_rules_payload(_proj_bare, have_proj))
    if persona:
        out.update(_persona_injection(persona, have))
        out.update(supplement)
    elif supplement:
        out.update(supplement)
        out["hint"] = ("该工作性质尚无编译版 persona，按上方已沉淀偏好与个人偏好层执行；"
                       "可 compile 生成 v1（v0.8.0 Q4：不再注同域 donor 全文）")
    else:
        cond = "按个人偏好层与通用标准执行" if out.get("global_rules_md") else "按通用标准执行"
        out["hint"] = (f"该工作性质尚无 persona prompt；可先 compile 生成或{cond}")
        out.update(_fallback_payload(code))
    # playbook 注入（v0.4 P3）：available_tools 缺省沿用父任务行自报（容错同 resume）
    pb_data = dict(data)
    if pb_data.get("available_tools") is None:
        try:
            stored = json.loads(record.get("available_tools") or "null")
        except (ValueError, TypeError):
            stored = None
        if isinstance(stored, list):
            pb_data["available_tools"] = stored
    pb_conn = db.connect()
    try:
        from . import playbook_actions
        playbook_actions.inject_playbook(pb_conn, out, code, pb_data)
    finally:
        pb_conn.close()
    _attach_aud_unknown_warning(out, aud_unknown, data)
    return out


def _action_task_close(data: dict) -> dict:
    tid = data.get("task_id")
    if tid is None:
        return {"ok": False, "error": "invalid_input", "reason": "需要 task_id"}
    tid = _coerce_task_id(tid)
    outcome = data.get("outcome")
    if outcome is not None and outcome not in ("failed", "superseded"):
        return {"ok": False, "error": "invalid_input", "field": "outcome",
                "reason": "outcome 仅接受 failed | superseded（缺省 superseded）"}
    flow.ensure_schema()
    record = flow.get_task(int(tid))
    if not record:
        return {"ok": False, "error": "not_found",
                "reason": f"task id {tid}（task_recent 可查进行中/最近任务）"}
    if record["status"] not in flow._OPEN_STATUSES:
        return {"ok": False, "error": "invalid_input",
                "reason": f"task {tid} 状态为 {record['status']!r}，仅进行中（planning）可关闭"}
    conn = db.connect()
    try:
        # 单事务（对抗评审轮2 P2-2）：先条件迁移任务状态（并发失败=整体无副作用，
        # 不会留下已强跳的步骤），成功后再批量跳步骤，一次 commit——原先三段
        # 分离事务在竞争失败后会让调用方误以为 close 未生效，WIP 现场不可逆丢失
        cur = conn.execute(
            "UPDATE twin_tasks SET status='superseded', reason=COALESCE(?, reason),"
            " decided_at=?, outcome=? WHERE id=? AND status IN"
            f" ({','.join('?' * len(flow._OPEN_STATUSES))})",
            ((str(data.get("reason") or "closed").strip() or None), db.now_iso(),
             outcome or "superseded", int(tid), *flow._OPEN_STATUSES))
        if cur.rowcount == 0:
            row = conn.execute("SELECT status FROM twin_tasks WHERE id=?",
                               (int(tid),)).fetchone()
            if row is None:
                return {"ok": False, "error": "not_found",
                        "reason": f"task id {tid}（task_recent 可查最近任务）"}
            return {"ok": False, "error": "invalid_input",
                    "reason": f"task {tid} 状态为 {row['status']!r}，仅进行中（planning）可关闭"}
        closed_steps = exec_actions.close_task_steps(conn, int(tid))
        conn.commit()
    finally:
        conn.close()
    out: dict = {"ok": True, "task_id": int(tid), "status": "superseded",
                 "guidance": "任务已显式关闭（历史保留可审计）。"}
    if closed_steps:
        out["warnings"] = [f"{closed_steps} 个未闭环步骤已按 closed 跳过"]
    return out


def _action_task_recent(data: dict) -> dict:
    """最近任务列表。v0.7.6 6b 指针化（owner 拍板）：不再回吐 deliverable_md
    全文——定位调用曾被单条 20KB+ 交付稿绑架响应（实测 81.6KB 稿→82.3KB），
    行内代以 deliverable_chars；取稿走 task_get 专口，指引自足（照 0.7.2
    fallback_pointer 先例）。task_get 不动（全文专口）。"""
    flow.ensure_schema()
    try:
        limit = int(data.get("limit") or 10)
    except (TypeError, ValueError):
        return {"ok": False, "error": "invalid_input", "field": "limit",
                "reason": "limit 需是整数"}  # 评审轮2 P3-1：脏类型不再落 internal_error
    rows = flow.recent_tasks(limit)
    tasks = []
    has_draft = False
    for t in rows:
        body = t.pop("deliverable_md", None) or ""
        t["deliverable_chars"] = len(body)
        if body:
            has_draft = True
        tasks.append(t)
    out: dict = {"ok": True, "count": len(tasks), "tasks": tasks}
    if has_draft:
        out["deliverable_note"] = (
            "task_recent 不回交付稿正文（0.7.6 指针化）；取稿全文 "
            "twin(action=\"task_get\", data={\"task_id\": <id>}）")
    return out


def _action_task_get(data: dict) -> dict:
    tid = data.get("task_id")
    if tid is None:
        return {"ok": False, "error": "invalid_input", "reason": "需要 task_id"}
    tid = _coerce_task_id(tid)
    flow.ensure_schema()
    record = flow.get_task(int(tid))
    if not record:
        return {"ok": False, "error": "not_found",
                "reason": f"task id {tid}（task_recent 可查进行中/最近任务）"}
    return {"ok": True, "task": record}


def _action_todo(data: dict) -> dict:
    if data.get("todos") is None:
        return {"ok": True, "todos": flow.current_todos(data.get("session"))}
    return flow.set_session_todos(data.get("session"), data.get("todos"))
