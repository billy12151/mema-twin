"""v0.9 项目规矩体系验收（mema #1796：owner 拍板四条+补拍八条）。

覆盖：project kind 清单/canonicalize 强制说明与大小写撞门 / write scope=project
全链（哨兵落行、互斥四态打回、条件化确认、继承）/ brief 词法预匹配（唯一/多/
零命中、包含消解、零相似度反例、后缀剥离、撞名保护、casefold、退出口）/
task_start 注入三态与 have 短路 / resume/revise 覆盖清除 / get(project) /
compile+submit+rollback 项目路 / void→project_stale 链 / status projects 节 /
夜编 spec 项目支线 / glb 去 20 条帽 / project_context_check 退役三断言 /
fresh 库首连冒烟。
"""
import json

import pytest

from mema_twin import db, scan, server, store, templates
from mema_twin.project_match import match_project


def _t(action, data=None):
    return server._twin_impl(action, data)


def _mk_project(code="mini_clash", zh="mini-clash判官", desc="mini-clash 冲突判官"
                "模型的训练/出题/评审项目", aliases=("判官", "mini-clash")):
    """走完整授权流建档一个项目（先写一条工种证据制造票据）。"""
    _t("write", {"content": "占位正文用于制造票据 " + code,
                 "work_type": "work_report", "audience": "高层", "purpose": "同步",
                 "client": "zcode"})
    # 直接用 raw 值触发归一门 miss → 票据 → canonicalize
    raw = zh + "项目"
    r = _t("write", {"content": "临时", "scope": "project", "project": raw,
                     "client": "zcode"})
    assert not r["ok"] and r["error"] == "unmatched_value", r
    pid = r["fields"]["project"]["pending_id"]
    r2 = _t("resolve", {"pending_id": pid, "decision": "canonicalize",
                        "new_type": {"code": code, "zh": zh, "description": desc,
                                     "aliases": list(aliases)}})
    assert r2["ok"], r2
    return r2


def _proj_evidence(content, project="mini_clash"):
    return _t("write", {"content": content, "scope": "project", "project": project,
                        "client": "zcode"})


# ---------- 清单与建档 ----------

def test_fresh_db_project_taxonomy_and_write_smoke():
    """R1 P0-3 防线：全新库首连 _seed_types/all_types("project") 不炸。"""
    r = _t("taxonomy", {"kind": "project"})
    assert r["ok"] and r["count"] == 0  # 起步清单为空
    w = _t("write", {"content": "c", "work_type": "周报", "audience": "高层",
                     "purpose": "同步"})
    assert w["ok"], w  # KINDS 扩容后普通 write 回归（D1）


def test_canonicalize_project_requires_description():
    _mk_project()
    _t("write", {"content": "临时2", "work_type": "work_report", "audience": "高层",
                 "purpose": "同步"})
    r = _t("write", {"content": "临时", "scope": "project", "project": "新项目名",
                     "client": "zcode"})
    assert not r["ok"]
    pid = r["fields"]["project"]["pending_id"]
    bad = _t("resolve", {"pending_id": pid, "decision": "canonicalize",
                         "new_type": {"code": "no_desc", "zh": "无说明项目"}})
    assert not bad["ok"] and "description" in bad.get("reason", "")


def test_casefold_alias_collision_blocked_on_map():
    """D6：map 路径别名与既有值仅大小写差异 → 拒（normalize 全 casefold 使
    canonicalize 侧撞票被前置归一命中吞掉——真正缺口在 append_alias，
    R2 对抗 P1-6 修法落点实测）。normalize 前置面：大小写变体传参直接归一命中
    既有行，不造票；append_alias 面：与既有 code/zh/alias casefold 等价的新别名
    拒挂。"""
    _mk_project(code="mini_clash")
    # normalize 前置：大小写变体直接命中既有行（dimensions 回 mini_clash）
    r = _proj_evidence("规矩", project="Mini_Clash")
    assert r["ok"] and r["dimensions"]["project"]["code"] == "mini_clash"
    # append_alias 面：与既有 alias「mini-clash」casefold 等价的新别名拒挂
    conn = db.connect()
    try:
        with pytest.raises(ValueError, match="大小写|差异"):
            db.append_alias(conn, "project", "mini_clash", "MINI-CLASH", commit=False)
    finally:
        conn.close()


# ---------- write scope=project ----------

def test_write_project_lands_sentinel_and_mutual_exclusion():
    _mk_project()
    r = _proj_evidence("出题必须多生成 10% 审后退役不确定项")
    assert r["ok"], r
    assert r["dimensions"]["work_type"]["code"] == "proj-mini_clash"
    assert r["dimensions"]["project"]["code"] == "mini_clash"
    # 三字段混入打回
    bad = _t("write", {"content": "x", "scope": "project", "project": "mini_clash",
                       "work_type": "周报"})
    assert not bad["ok"]
    # 普通路径传 project 打回（R2 对抗 P1-1）
    bad2 = _t("write", {"content": "x", "work_type": "周报", "audience": "高层",
                        "purpose": "同步", "project": "mini_clash"})
    assert not bad2["ok"]
    # audience scope 传 project 打回
    bad3 = _t("write", {"content": "x", "scope": "audience", "audience": "高层",
                        "purpose": "同步", "project": "mini_clash"})
    assert not bad3["ok"]
    conn = db.connect()
    try:
        row = conn.execute("SELECT work_type, audience, purpose FROM twin_evidence"
                           " WHERE work_type='proj-mini_clash'").fetchone()
        assert row is not None and row["audience"] is None and row["purpose"] is None
    finally:
        conn.close()


def test_write_project_unknown_rejected_with_all_values():
    r = _proj_evidence("x", project="不存在的项目")
    assert not r["ok"] and r["error"] == "unmatched_value"
    av = r["fields"]["project"]["all_values"]
    assert isinstance(av, list)  # 清单（当前为空）


def test_write_project_conditional_confirm_note():
    """拍板5：别名/模糊命中附 project_similar_note；精确 code 命中不附。"""
    _mk_project(aliases=("判官",))
    a = _proj_evidence("规矩甲", project="判官")  # 别名命中
    assert a["ok"]
    assert "project_similar_note" in a
    b = _proj_evidence("规矩乙", project="mini_clash")  # 精确正名
    assert b["ok"]
    assert "project_similar_note" not in b


def test_write_project_hint_not_persona_wording():
    """R2 对抗 P3-1：project hint 不称 persona。"""
    _mk_project()
    r = _proj_evidence("规矩丙")
    assert r["ok"] and "hint" in r
    assert "persona prompt" not in r["hint"]


# ---------- 预匹配纯函数 ----------

def _rows_for_match():
    return [
        {"code": "jy", "label_zh": "金营项目", "aliases": ["金营"]},
        {"code": "jy2", "label_zh": "金营二期", "aliases": ["二期"]},
        {"code": "jk", "label_zh": "金科营销运营", "aliases": []},
    ]


def test_match_unique_and_inclusion_resolution():
    m = match_project("处理金营二期的验收", _rows_for_match())
    assert m.code == "jy2" and m.candidates == ()  # 金营 ⊂ 金营二期 → 取长
    m2 = match_project("帮金营写周报", _rows_for_match())
    assert m2.code == "jy"  # 剥后缀变体「金营」命中金营项目


def test_match_zero_similarity_counterexample():
    """铁律反例：「金营」不误中「金科营销运营」（伪交集非连续子串）。"""
    m = match_project("金营的事", _rows_for_match())
    assert m.code == "jy"
    m2 = match_project("金科营销运营的会", _rows_for_match())
    assert m2.code == "jk" and m2.candidates == ()


def test_match_multi_and_none_and_casefold():
    m = match_project("金营和金科营销运营的联动", _rows_for_match())
    assert m.code is None and {c["code"] for c in m.candidates} == {"jy", "jk"}
    m2 = match_project("整理一下这个表", _rows_for_match())
    assert m2.code is None and m2.candidates == ()  # 零命中静默
    m3 = match_project("MINI-CLASH判官 的出题", [{"code": "mini_clash",
                                                  "label_zh": "mini-clash判官",
                                                  "aliases": []}])
    assert m3.code == "mini_clash"  # casefold（名字全集⊆brief，大小写不敏感）


def test_match_distinguishing_suffix_not_stripped():
    """「金营二期」剥「二期」会被撞名保护弃用——区分性后缀绝不剥。"""
    rows = [{"code": "jy", "label_zh": "金营项目", "aliases": []},
            {"code": "jy2", "label_zh": "金营二期", "aliases": []}]
    m = match_project("金营二期的活", rows)
    assert m.code == "jy2"


# ---------- task_start 注入 ----------

def _start(**kw):
    data = {"brief": kw.pop("brief", "b"), "work_type": "周报",
            "audience": "高层", "purpose": "同步", "client": "zcode"}
    data.update(kw)
    return _t("task_start", data)


def test_task_start_explicit_project_rejects_unknown_no_half_task():
    _mk_project()
    flow_conn = db.connect()
    try:
        before = flow_conn.execute("SELECT COUNT(*) c FROM twin_tasks").fetchone()["c"]
    finally:
        flow_conn.close()
    r = _start(brief="金营周报", project="不存在的项目")
    assert not r["ok"] and r["error"] == "unmatched_value"
    conn = db.connect()
    try:
        after = conn.execute("SELECT COUNT(*) c FROM twin_tasks").fetchone()["c"]
    finally:
        conn.close()
    assert before == after  # 无半建任务


def test_task_start_injection_and_have_shortcut():
    _mk_project()
    _proj_evidence("规矩一")
    r = _start(brief="金营周报", project="mini_clash")
    assert r["ok"]
    assert r["dimensions"]["project"]["code"] == "mini_clash"
    assert r["dimensions"]["project"]["matched_by"] == "db_alias"
    assert "project_rules_supplement" in r  # 无编译版→原文增补
    assert "project_rules_md" not in r
    # 同会话第二次传 have：仍是增补（无编译版时 have 无效，照常增补——glb 先例）
    r2 = _start(brief="金营周报2", project="mini_clash",
                have_project_rules_version=1)
    assert r2["ok"] and "project_rules_supplement" in r2
    # 落编译版后再验四态
    _proj_evidence("规矩二")
    md = ("项目规矩：低于 owner 当场指示，高于 persona/受众画像/个人偏好层。\n\n"
          "## 做事流程\n\n- 出题多生成10%% <!-- src: %d -->\n"
          "## 质量红线\n\n## 口径与约定\n\n## 前置确认清单\n\n"
          % _proj_evidence("规矩三")["memory_id"])
    _t("compile", {"work_type": "proj-mini_clash"})
    sub = _t("submit", {"work_type": "proj-mini_clash", "prompt_md": md,
                        "source_memory_ids": [1, 2, 3]})
    assert sub["ok"], sub
    r3 = _start(brief="金营周报3", project="mini_clash")
    assert "project_rules_md" in r3 and r3["project_rules_version"] == 1
    r4 = _start(brief="金营周报4", project="mini_clash",
                have_project_rules_version=1)
    assert r4.get("project_rules_unchanged") is True
    assert "project_rules_md" not in r4


def test_task_start_brief_match_auto_inject_and_fallouts():
    _mk_project()
    _proj_evidence("规矩丁")
    r = _start(brief="按判官项目的规矩出 20 道题")
    assert r["ok"]
    assert r["dimensions"]["project"]["code"] == "mini_clash"
    assert r["dimensions"]["project"]["matched_by"] == "brief_match"
    assert "project_match_note" in r  # 置顶说明+退出口（D7）
    # 多命中：附候选不阻塞
    _mk_project(code="second", zh="second项目", desc="第二个项目说明", aliases=())
    r2 = _start(brief="mini-clash判官 与 second项目 的联动")
    assert r2["ok"]
    assert "project_match_candidates" in r2
    assert "project_rules_md" not in r2 and "project_rules_supplement" not in r2
    # 清单外零动作
    conn = db.connect()
    try:
        pend = conn.execute("SELECT COUNT(*) c FROM twin_pending_values"
                            " WHERE type_kind='project' AND status='pending'").fetchone()["c"]
    finally:
        conn.close()
    r3 = _start(brief="给不存在的项目写点东西")
    assert r3["ok"]
    conn = db.connect()
    try:
        pend2 = conn.execute("SELECT COUNT(*) c FROM twin_pending_values"
                             " WHERE type_kind='project' AND status='pending'").fetchone()["c"]
    finally:
        conn.close()
    assert pend == pend2  # 不铸票（清单外零动作）


def test_task_start_project_context_check_retired():
    """做件7：退役键三断言（①翻转②help 无键名）。"""
    r = _start()
    assert r["ok"]
    assert "project_context_check" not in r
    h = _t("help", {"topic": "task_start"})
    assert h["ok"] and "project_context_check" not in h["help"]


def test_task_start_same_client_second_time_guidance_freq_control_kept():
    _start()
    r2 = _start(brief="b2")
    assert "guidance" not in r2  # 频控保留（退役不影响 S6/N2）


# ---------- resume/revise 覆盖与清除 ----------

def test_resume_project_inherit_and_clear():
    _mk_project()
    _proj_evidence("规矩戊")
    s = _start(brief="按判官项目的规矩出题")
    tid = s["task_id"]
    r = _t("task_resume", {"task_id": tid, "client": "zcode"})
    assert r["ok"] and "project_rules_supplement" in r  # 继承注入
    tid2 = r["new_task_id"]  # resume 是 insert 子行模型，旧任务已 superseded
    r2 = _t("task_resume", {"task_id": tid2, "project_clear": True, "client": "zcode"})
    assert r2["ok"]
    assert "project_rules_supplement" not in r2  # 清除后两键缺席
    tid3 = r2["new_task_id"]
    r4 = _t("task_resume", {"task_id": tid3, "project": "mini_clash",
                            "client": "zcode"})
    assert r4["ok"] and "project_rules_supplement" in r4  # 覆盖=同值注入照常
    bad = _t("task_resume", {"task_id": tid, "project": "x", "project_clear": True,
                             "client": "zcode"})
    assert not bad["ok"]  # 二选一
    dirty = _t("task_resume", {"task_id": tid, "project_clear": "false",
                               "client": "zcode"})
    assert not dirty["ok"]  # 严格布尔


# ---------- get(project) ----------

def test_get_project_read_channel():
    _mk_project()
    r = _t("get", {"project": "判官"})  # 别名归一
    assert r["ok"] and r["project"] == "mini_clash"
    assert "hint" in r  # 无证据：说明两键缺席语义
    _proj_evidence("规矩己")
    r2 = _t("get", {"project": "mini_clash"})
    assert r2["ok"] and "project_rules_supplement" in r2
    bad = _t("get", {"project": "不存在"})
    assert not bad["ok"] and "all_values" in bad  # 打回附清单
    conn = db.connect()
    try:
        n = conn.execute("SELECT COUNT(*) c FROM twin_pending_values"
                         " WHERE status='pending'").fetchone()["c"]
    finally:
        conn.close()
    assert n == 0  # 只读打回不落票（get 不铸裁定义务）
    both = _t("get", {"work_type": "周报", "project": "mini_clash"})
    assert not both["ok"]  # 二选一


# ---------- 编译面 ----------

def _land_project_version():
    _mk_project()
    ids = [_proj_evidence("出题纪律甲")["memory_id"],
           _proj_evidence("出题纪律乙")["memory_id"]]
    _t("compile", {"work_type": "proj-mini_clash"})
    md = ("项目规矩：低于 owner 当场指示，高于 persona/受众画像/个人偏好层。\n\n"
          "## 做事流程\n\n- 甲 <!-- src: %d -->\n- 乙 <!-- src: %d -->\n"
          "## 质量红线\n\n## 口径与约定\n\n## 前置确认清单\n\n" % tuple(ids))
    r = _t("submit", {"work_type": "proj-mini_clash", "prompt_md": md,
                      "source_memory_ids": ids})
    assert r["ok"], r
    return ids, r


def test_project_compile_material_and_submit():
    ids, r = _land_project_version()
    c = _t("compile", {"work_type": "proj-mini_clash"})
    assert c["ok"]
    assert "项目规矩素材包" in c["material"]
    assert "2000 字符" in c["material"]  # 预算头单帽
    assert "同受众跨类型偏好参考" not in c["material"]  # R1 P2-3 门掉
    assert r["session_note"] and "have_project_rules_version" in r["session_note"]
    # 证据消耗
    conn = db.connect()
    try:
        n = conn.execute("SELECT COUNT(*) c FROM twin_evidence WHERE status='uncompiled'"
                         " AND work_type='proj-mini_clash'").fetchone()["c"]
    finally:
        conn.close()
    assert n == 0


def test_submit_unknown_project_rejected():
    bad = _t("submit", {"work_type": "proj-none", "prompt_md": "## x\n内容",
                        "source_memory_ids": []})
    assert not bad["ok"]  # create_version project 清单校验（R1 P0-2）


def test_submit_over_soft_budget_warning_cap_hard_reject():
    _mk_project()
    body = "规" * 3000
    md = ("项目规矩：低于 owner 当场指示，高于 persona/受众画像/个人偏好层。\n\n"
          "## 做事流程\n\n" + body + " <!-- src: 1 -->\n")
    _proj_evidence("唯一证据")
    r = _t("submit", {"work_type": "proj-mini_clash", "prompt_md": md,
                      "source_memory_ids": [1]})
    assert r["ok"]  # 灾难帽 20000 内放行
    assert any("[预算超限]" in w for w in r.get("warnings", []))  # 软帽 warning
    huge = "字" * 25000
    md2 = ("项目规矩：低于 owner 当场指示，高于 persona/受众画像/个人偏好层。\n\n"
           "## 做事流程\n\n" + huge)
    r2 = _t("submit", {"work_type": "proj-mini_clash", "prompt_md": md2,
                       "source_memory_ids": [1]})
    assert not r2["ok"]  # 灾难帽硬拒


def test_void_project_stale_chain():
    ids, _ = _land_project_version()
    v = _t("void", {"memory_id": ids[0]})
    assert v["ok"] and v.get("project_stale") == ["mini_clash"]
    st = _t("status", {})
    assert st["ok"]
    assert any(p["project"] == "mini_clash" for p in st.get("project_stale", []))
    # submit 吸收剔除 → stale 清键
    c = _t("compile", {"work_type": "proj-mini_clash"})
    md = ("项目规矩：低于 owner 当场指示，高于 persona/受众画像/个人偏好层。\n\n"
          "## 做事流程\n\n- 乙 <!-- src: %d -->\n## 质量红线\n\n## 口径与约定\n\n"
          "## 前置确认清单\n\n" % ids[1])
    s = _t("submit", {"work_type": "proj-mini_clash", "prompt_md": md,
                      "source_memory_ids": [ids[1]], "origin": "scheduled"})
    assert s["ok"], s
    st2 = _t("status", {})
    assert not st2.get("project_stale")  # 清键


def test_project_rollback_and_status_projects_section():
    _land_project_version()
    st = _t("status", {})
    assert st["ok"] and "mini_clash" in st.get("projects", {})
    pj = st["projects"]["mini_clash"]
    assert pj["version"] == 1 and "size_chars" in pj and "over_budget" in pj
    # 造 v2 再回 v1（单版本时省略 version 无上一版可回，不测）
    _proj_evidence("新证据条")
    _t("compile", {"work_type": "proj-mini_clash"})
    md = ("项目规矩：低于 owner 当场指示，高于 persona/受众画像/个人偏好层。\n\n"
          "## 做事流程\n\n- 新 <!-- src: 3 -->\n## 质量红线\n\n## 口径与约定\n\n"
          "## 前置确认清单\n\n")
    s2 = _t("submit", {"work_type": "proj-mini_clash", "prompt_md": md,
                       "source_memory_ids": [3]})
    assert s2["ok"] and s2["version"] == 2
    rb2 = _t("rollback", {"work_type": "proj-mini_clash"})
    assert rb2["ok"] and rb2["version"] == 1


# ---------- 夜编 spec / backlog ----------

def test_scan_spec_project_branch():
    calls = scan.SCHEDULED_TASKS_SPEC["tasks"][0]["calls"]
    actions = [c["action"] for c in calls]
    assert actions == ["status", "task_evaluate", "playbook_submit", "pending",
                       "compile", "submit", "compile", "submit", "compile", "submit"]
    proj_call = calls[6]
    assert "proj-" in json.dumps(proj_call["data"])
    assert "项目支线" in proj_call["instruction"]
    si = calls[0]["instruction"]
    assert "proj-" in si and "project_stale" in si


def test_backlog_project_stale_signal():
    from mema_twin import flow
    flow.ensure_schema()
    flow.set_meta("project_stale:proj-mini_clash",
                  json.dumps({"at": db.now_iso(), "voided": [1]}))
    sig = scan.backlog_signals(db.connect())
    assert "project_stale" in sig
    assert "proj-mini_clash" in sig["project_stale"]["detail"]


# ---------- glb 去 20 条帽 / taxonomy compact ----------

def test_glb_rules_cap_removed():
    assert not hasattr(templates, "BUDGET_GLB_RULES")
    glb_rules_src = None
    rules = templates._GLOBAL_RULES
    joined = "".join(rules)
    assert "≤20 条" not in joined and f"≤{templates.BUDGET_GLB_CHARS} 字符" in joined


def test_taxonomy_compact_carries_description():
    _mk_project()
    r = _t("taxonomy", {"kind": "project", "compact": True})
    assert r["ok"]
    it = next(x for x in r["types"] if x["code"] == "mini_clash")
    assert it.get("description")  # 前 60 截断在场


def test_store_truth_table_project_kind():
    assert store.classify_code("proj-mini_clash") == store.CODE_KIND_PROJECT
    assert store.consumes_evidence("proj-mini_clash") is True
    assert store.is_real_work_type("proj-mini_clash") is False
    assert store.split_project("proj-mini_clash") == "mini_clash"
    assert store.project_code("mini_clash") == "proj-mini_clash"


# ---------- IR1 线1 测试缺口补齐（防线级） ----------

def test_casefold_gate_blocks_even_with_confirm():
    """§7 缺口2：canonicalize 门 casefold 块在 confirm 旁路之前生效——
    绕过 normalize 前置（直调 gate helper）验证 confirm=true 也打回。"""
    from mema_twin import pref_actions
    _mk_project(code="mini_clash")
    conn = db.connect()
    try:
        gate = pref_actions._canonicalize_similar_gate(
            conn, "project", "MINI_CLASH2", "Mini-Clash判官",
            confirm=True, new_aliases=["MINI-CLASH"], casefold_block=True)
        assert gate is not None and "不可 confirm" in gate["reason"]
        # 非撞票值放行
        ok_gate = pref_actions._canonicalize_similar_gate(
            conn, "project", "totally_other", "完全不同项目",
            confirm=True, casefold_block=True)
        assert ok_gate is None
    finally:
        conn.close()


def test_d3_global_candidates_and_same_text_exclude_proj():
    """§7 缺口3：D3 防线——项目规矩不被建议升格 global/工种。"""
    _land_project_version()
    st = _t("status", {})
    # proj 行不进候选（可出键，但组内不得含 proj-% 落点——拍板1 防线）
    for g in (st.get("global_candidates") or []):
        assert "proj-" not in json.dumps(g, ensure_ascii=False)
    # 写一条与项目证据同文的工种证据：same_text_copies 不得列 proj 行
    conn = db.connect()
    try:
        row = conn.execute("SELECT content FROM twin_evidence"
                           " WHERE work_type='proj-mini_clash' LIMIT 1").fetchone()
    finally:
        conn.close()
    w = _t("write", {"content": row["content"], "work_type": "周报",
                     "audience": "高层", "purpose": "同步"})
    assert w["ok"]
    copies = w.get("same_text_copies") or []
    assert not any(str(c.get("work_type", "")).startswith("proj-") for c in copies)


def test_brief_match_lands_bare_code_and_raw():
    """§7 缺口5：预匹配落行——project=裸码、project_raw=命中名原文（防双拼）。"""
    _mk_project()
    r = _start(brief="按判官项目的规矩出题")
    assert r["ok"]
    conn = db.connect()
    try:
        row = conn.execute("SELECT project, project_raw FROM twin_tasks"
                           " WHERE id=?", (r["task_id"],)).fetchone()
    finally:
        conn.close()
    assert row["project"] == "mini_clash"  # 裸码
    assert row["project_raw"] == "判官"  # 命中名原文


def test_task_revise_project_override_and_clear():
    """§7 缺口6：revise 覆盖/清除+跨项目覆盖注入新项目（R2 P1-2 防照抄）。"""
    _mk_project()
    _mk_project(code="other_p", zh="另一项目", desc="另一项目的说明", aliases=())
    _proj_evidence("甲项目规矩条", project="mini_clash")
    _proj_evidence("乙项目规矩条", project="other_p")
    s = _start(brief="按判官项目的规矩出题")
    tid = s["task_id"]
    rev = _t("task_submit", {"task_id": tid, "deliverable_md": "稿",
                             "no_sediment": True, "client": "zcode"})
    assert rev["ok"], rev
    # 覆盖成另一项目 → 注入另一项目的增补（不是旧 mini_clash）
    rv = _t("task_revise", {"task_id": tid, "revision_reason": "改",
                            "project": "other_p", "client": "zcode"})
    assert rv["ok"]
    supp = rv.get("project_rules_supplement") or []
    assert supp and "乙项目规矩条" in supp[0]["content"]
    assert "甲项目规矩条" not in json.dumps(supp, ensure_ascii=False)
    # 清除（revise 仅 submitted 可修订——先收口子任务）
    sub2 = _t("task_submit", {"task_id": rv["task_id"], "deliverable_md": "稿2",
                              "no_sediment": True, "client": "zcode"})
    assert sub2["ok"], sub2
    rv2 = _t("task_revise", {"task_id": rv["task_id"], "revision_reason": "改2",
                             "project_clear": True, "client": "zcode"})
    assert rv2["ok"]
    assert "project_rules_supplement" not in rv2


def test_have_project_version_coercion():
    """§7 缺口9：have_project_rules_version 矫正（bool/float/负数/小数串拒）。"""
    _mk_project()
    for bad in (True, 1.5, -1, "1.5"):
        r = _start(project="mini_clash", have_project_rules_version=bad)
        assert not r["ok"] and r.get("field") == "have_project_rules_version", bad
    r = _start(project="mini_clash", have_project_rules_version=0)
    assert r["ok"]  # 0 放行


def test_scheduled_submit_voided_src_residue_gate():
    """§7 缺口10：submit 残留门——scheduled 新稿仍引已作废 id → validation_failed。"""
    ids, _ = _land_project_version()
    _t("void", {"memory_id": ids[0]})
    # source_ids 用在世 id（否则 foreign_ids 先拒），正文 src 却引已作废 id
    md = ("项目规矩：低于 owner 当场指示，高于 persona/受众画像/个人偏好层。\n\n"
          "## 做事流程\n\n- 甲 <!-- src: %d -->\n## 质量红线\n\n## 口径与约定\n\n"
          "## 前置确认清单\n\n" % ids[0])
    r = _t("submit", {"work_type": "proj-mini_clash", "prompt_md": md,
                      "source_memory_ids": [ids[1]], "origin": "scheduled"})
    assert not r["ok"] and r["error"] == "validation_failed"
    assert any(v["check"] == "voided_src_residue" for v in r["violations"])


def test_void_worktype_does_not_mark_project_stale():
    """§7 缺口12/D8：void 工种证据不传导标 proj 版本（跨类型不传导）。"""
    _land_project_version()
    w = _t("write", {"content": "工种证据正文", "work_type": "周报",
                     "audience": "高层", "purpose": "同步"})
    v = _t("void", {"memory_id": w["memory_id"]})
    assert v["ok"]
    assert "project_stale" not in v
    st = _t("status", {})
    assert not st.get("project_stale")


def test_supplement_cap_and_independent_key():
    """§7 缺口11：supplement 帽 5 条/2000 截旧留新、独立键不混 persona_supplement。"""
    _mk_project()
    for i in range(7):
        _proj_evidence(f"项目规矩第{i}条：出题纪律正文内容")
    c = _t("compile", {"work_type": "proj-mini_clash"})
    assert c["ok"]
    r = _start(project="mini_clash")
    supp = r.get("project_rules_supplement") or []
    assert 0 < len(supp) <= 5
    joined = json.dumps(supp, ensure_ascii=False)
    assert "项目规矩第1条" not in joined  # 截旧留新（尾部 5 条=第2..6）
    # 独立键不混：persona_supplement（工种维度占位证据）不含项目规矩条目
    ps = json.dumps(r.get("persona_supplement") or [], ensure_ascii=False)
    assert "项目规矩第" not in ps
    g = _t("get", {"project": "mini_clash"})
    assert "project_rules_supplement" in g  # IR1 线2 P1-2：active 分支附增补


def test_batch_prescan_raw_alias_blindspot():
    """IR2 对抗 P2-1：批量预扫 new_sides 含 pending raw——raw 侧撞票在预扫
    摘出/绝对拒，不落步②整批回滚殃及同批无辜票。"""
    _mk_project(code="jy", zh="金营", desc="金营项目说明", aliases=())
    # 造两张票：t1 正常新项目、t2 raw 撞既有值（写时不存在的写法→合法 miss）
    _t("write", {"content": "占位2", "work_type": "work_report", "audience": "高层",
                 "purpose": "同步"})
    t2 = _t("write", {"content": "临时", "scope": "project", "project": "金 营",
                      "client": "zcode"})
    assert not t2["ok"]
    pid2 = t2["fields"]["project"]["pending_id"]
    r = _t("resolve", {"tickets": [
        {"pending_id": pid2, "decision": "canonicalize",
         "new_type": {"code": "jy_sep", "zh": "金营二期", "description": "另一项目说明"}},
    ]})
    # raw「金 营」压空格 casefold=金营 撞既有 → 预扫摘出（不再整批回滚炸无辜票）
    assert r["ok"], r
    cr = r.get("confirm_required") or []
    assert cr and "不可 confirm" in cr[0].get("reason", "")
    assert "require_confirm" not in cr[0]  # IR2 对抗 P3-2：绝对拒不盖 require_confirm
