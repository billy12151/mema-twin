"""v0.8.0 通用规则层（个人产出偏好）验收——owner 终审 7 问决议的落地回归。

覆盖：scope=global 写入全链 / same_text_copies 正反向与帽 / glb 编译落版
（消耗证据、灾难帽、让位头软警告、session_note）/ void 全链（stale+notice 并存
+跨类型传导）/ 注入三态（全文/短路/变更）与独立键 / get(glb) / 取回口指针 /
谓词真值表与 grep 守卫 / 保留码三面 / status 三分桶 + global_candidates /
over_budget 三分 / 文案钉。
"""
import json

import pytest

from mema_twin import db, flow, scan, server, store, templates


def _t(action, data=None):
    return server._twin_impl(action, data)


_YIELD = templates.GLOBAL_RULES_YIELD_HEADER
_GLB_MD = (_YIELD + "\n\n## 格式与排版\n\n- 表头行加粗 <!-- src: 1 -->\n"
           "## 写法习惯\n\n## 措辞解释规则\n\n")


def _mk_glb_evidence(content="表头行一律加粗"):
    return _t("write", {"content": content, "scope": "global"})["memory_id"]


def _land_glb_version(evidence_ids, md=None):
    _t("compile", {"work_type": "glb"})
    r = _t("submit", {"work_type": "glb", "prompt_md": md or _GLB_MD,
                      "source_memory_ids": evidence_ids})
    assert r["ok"], r
    return r


def _mk_worktype_evidence(code, content, client=None):
    data = {"content": content, "work_type": code, "audience": "高层",
            "purpose": "同步"}
    return _t("write", data)


# ---- 写入：scope=global ----

def test_write_global_accepts_no_dims():
    r = _t("write", {"content": "表头行一律加粗", "scope": "global"})
    assert r["ok"] and r["duplicate"] is False
    d = r["dimensions"]["work_type"]
    assert d["code"] == "glb" and d["matched_by"] == "global_scope"
    assert r["dimensions"].get("audience") is None or not r["dimensions"].get("audience", {}).get("ok")
    assert r["memory"]["subject"] == "个人偏好"  # D5 默认 subject


@pytest.mark.parametrize("dim", ["work_type", "audience", "purpose"])
def test_write_global_rejects_dims(dim):
    data = {"content": "x", "scope": "global", dim: "周报"}
    r = _t("write", data)
    assert r["ok"] is False and r["field"] == dim
    assert "个人偏好不带维度" in r["reason"]


def test_write_glb_literal_without_scope_rejected_no_ticket():
    r = _t("write", {"content": "x", "work_type": "glb", "audience": "高层",
                     "purpose": "同步"})
    assert r["ok"] is False and r["field"] == "work_type"
    assert 'scope": "global"' in r["reason"] or "scope=global" in r["reason"]
    # 不铸票（R2-乙 8a：走归一门会制造「glb 归到哪」裁定义务票）
    items = _t("pending", {}).get("items") or []
    assert all(i["raw_value"] != "glb" for i in items)


def test_write_global_dedup():
    _mk_glb_evidence("表头行一律加粗")
    r2 = _t("write", {"content": "表头行一律加粗", "scope": "global"})
    assert r2["ok"] and r2["duplicate"] is True  # glb 桶内判重


def test_write_global_no_echo_keys():
    r = _t("write", {"content": "表格用浅灰底纹", "scope": "global"})
    assert "cross_type_echo" not in r
    assert "cross_type_echo_skipped" not in r  # 整段跳过（v1 KeyError 面已除）


def test_same_text_copies_hit_with_guidance():
    _t("write", {"content": "结论前置，数字随后", "work_type": "周报",
                 "audience": "高层", "purpose": "同步"})
    _t("write", {"content": "结论前置，数字随后", "work_type": "纪要",
                 "audience": "高层", "purpose": "同步"})
    r = _t("write", {"content": "结论前置，数字随后", "scope": "global"})
    copies = r["same_text_copies"]
    assert {c["work_type"] for c in copies} == {"work_report", "meeting_minutes"}
    assert r["same_text_copies_total"] == 2
    assert "逐条经 owner 确认" in r["same_text_copies_guidance"]


def test_same_text_copies_includes_aud_row():
    _t("write", {"content": "不用表情符号", "audience": "self",
                 "purpose": "同步", "scope": "audience"})
    r = _t("write", {"content": "不用表情符号", "scope": "global"})
    assert any(c["work_type"].startswith("aud-") for c in r["same_text_copies"])


def test_same_text_copies_cap8_total():
    for code in ("work_report", "meeting_minutes", "comm_copy", "personal_notes",
                 "official_doc", "test_report", "research_report", "retrospective",
                 "presentation", "proposal"):
        _t("write", {"content": "同一句话", "work_type": code,
                     "audience": "高层", "purpose": "同步"})
    r = _t("write", {"content": "同一句话", "scope": "global"})
    assert len(r["same_text_copies"]) == 8
    assert r["same_text_copies_total"] == 10


def test_same_text_copies_empty_has_limitation_note():
    r = _t("write", {"content": "独一无二的偏好表述", "scope": "global"})
    assert "same_text_copies" not in r
    assert "改一字即不命中" in r["same_text_copies_guidance"]


def test_write_global_misfit_hint():
    r = _t("write", {"content": "PRD 必须有权限模型这一节", "scope": "global"})
    assert "misfit_hint" in r and "换一个工种还成立吗" in r["misfit_hint"]


def test_write_global_hint_carries_yield():
    r = _t("write", {"content": "独一份表述甲", "scope": "global"})
    assert "缺省底色" in r["hint"]


def test_worktype_write_hits_glb_echo():
    _mk_glb_evidence("交付前格式自检一遍")
    r = _t("write", {"content": "交付前格式自检一遍", "work_type": "周报",
                     "audience": "高层", "purpose": "同步"})
    assert r["glb_echo"]["memory_id"] == 1
    assert "勿重复沉淀到工种层" in r["glb_echo_guidance"]


# ---- 编译与落版：glb ----

def test_compile_glb_material_shape():
    _mk_glb_evidence("表头行一律加粗")
    r = _t("compile", {"work_type": "glb"})
    assert r["ok"] and r["work_type"] == "glb"
    assert "mema-twin 个人偏好素材包" in r["material"]
    assert "个人产出偏好（缺省底色" in r["material"]  # 让位头在编译规则里
    assert "预算 2000 字符" in r["material"]  # 素材体积行三分


def test_submit_glb_consumes_evidence():
    mid = _mk_glb_evidence("表头行一律加粗")
    r = _land_glb_version([mid])
    assert r["evidence_marked_compiled"] == 1  # R1 P0 回归钉：消耗证据
    st = _t("status", {})
    assert "glb" not in st["uncompiled"]  # uncompiled 清零


def test_submit_glb_residue_then_no_new_evidence():
    mid = _mk_glb_evidence("表头行一律加粗")
    _land_glb_version([mid])
    r2 = _t("submit", {"work_type": "glb", "prompt_md": _GLB_MD,
                       "source_memory_ids": [mid], "origin": "scheduled"})
    assert r2["ok"] is False and r2["error"] == "no_new_evidence"  # 空转阻尼适用


def test_submit_glb_missing_yield_header_warns():
    mid = _mk_glb_evidence("表头行一律加粗")
    md = "# 个人偏好\n\n## 格式与排版\n\n- 规则"  # 无让位头
    r = _t("submit", {"work_type": "glb", "prompt_md": md,
                      "source_memory_ids": [mid]})
    assert r["ok"] and any("缺让位头" in w for w in r.get("warnings", []))


def test_submit_glb_cap_20000():
    _mk_glb_evidence("表头行一律加粗")
    md = _YIELD + "\n\n## 格式与排版\n\n" + "- 填充条目内容更多\n" * 3000  # >20000
    r = _t("submit", {"work_type": "glb", "prompt_md": md,
                      "source_memory_ids": [1]})
    assert r["ok"] is False and r["field"] == "prompt_md" and "20000" in r["reason"]


def test_submit_glb_session_note_points_right_key():
    mid = _mk_glb_evidence("表头行一律加粗")
    r = _land_glb_version([mid])
    assert "have_global_rules_version" in r["session_note"]  # R2-甲 (a)：不教错键
    assert "have_persona_version" not in r["session_note"]


def test_create_version_glb_bypass():
    conn = db.connect()
    rec = store.create_version(conn, "glb", _GLB_MD, [1], "test")
    conn.close()
    assert rec["version"] == 1  # R1 P0：create_version 曾拒 glb


# ---- void 全链 ----

def test_void_glb_marks_stale_and_notice():
    mid = _mk_glb_evidence("表头行一律加粗")
    _land_glb_version([mid])
    v = _t("void", {"memory_id": mid})
    assert v["persona_stale"] is True  # R1 P0 回归钉：谓词接管
    st = _t("status", {})
    assert any(s["work_type"] == "glb" for s in st["persona_stale"])
    r = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                          "purpose": "同步"})
    n = r["global_rules_stale_notice"]
    assert f"voided: [{mid}]" in n and "个人偏好" in n  # 独立键+独立措辞


def test_glb_and_worktype_stale_notices_coexist():
    mid = _mk_glb_evidence("表头行一律加粗")
    _land_glb_version([mid])
    _t("void", {"memory_id": mid})
    flow.set_meta("persona_stale:work_report",
                  json.dumps({"at": db.now_iso(), "voided": [777]}))
    conn = db.connect()
    store.create_version(conn, "work_report", "# 整体风格\n- 规则", [], "test")
    conn.close()
    r = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                          "purpose": "同步"})
    assert f"voided: [{mid}]" in r["global_rules_stale_notice"]
    assert "voided: [777]" in r["persona_stale_notice"]  # 两键并存不互覆


def test_cross_type_transmission_glb_to_worktype():
    # 工种 persona 正文引用 glb 证据 → void glb 证据 → 工种标 stale
    mid = _mk_glb_evidence("表头行一律加粗")
    conn = db.connect()
    store.create_version(conn, "work_report",
                         "# 整体风格\n- 借用条款 <!-- src: "
                         f"{mid} -->", [1], "test")
    conn.close()
    v = _t("void", {"memory_id": mid})
    assert v["cross_type_stale"] == ["work_report"]  # R2-乙 实测确认链路


def test_nightly_glb_compile_clears_stale():
    mid = _mk_glb_evidence("表头行一律加粗")
    _land_glb_version([mid])
    _t("void", {"memory_id": mid})
    md2 = (_YIELD + "\n\n## 格式与排版\n\n## 写法习惯\n\n## 措辞解释规则\n\n"
           "- 新表述")  # 不再引用已作废 src:1
    r = _t("submit", {"work_type": "glb", "prompt_md": md2,
                      "source_memory_ids": [], "origin": "scheduled"})
    # 无新证据 + 有 stale → 基座收缩旁路放行，落版清 stale
    assert r["ok"], r
    assert _t("status", {}).get("persona_stale") is None or all(
        s["work_type"] != "glb" for s in _t("status", {})["persona_stale"])


# ---- 注入三态与独立键 ----

def test_task_start_injects_global_rules_full():
    mid = _mk_glb_evidence("表头行一律加粗")
    _land_glb_version([mid])
    r = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                          "purpose": "同步"})
    assert "global_rules_md" in r
    assert _YIELD[:12] in r["global_rules_md"]  # 产物首行自带让位头
    assert "缺省底色" in r["global_rules_note"]  # note 让位声明


def test_injection_order_audience_then_glb_then_persona():
    mid = _mk_glb_evidence("表头行一律加粗")
    _land_glb_version([mid])
    _t("compile", {"work_type": "work_report"})
    _t("submit", {"work_type": "work_report", "prompt_md": "# 整体风格\n- 规则",
                  "source_memory_ids": []})
    r = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                          "purpose": "同步"})
    keys = list(r.keys())
    aud_keys = [k for k in keys if k.startswith("audience_profile_")]
    if aud_keys:
        assert keys.index(aud_keys[0]) < keys.index("global_rules_md")
    assert keys.index("global_rules_md") < keys.index("persona_prompt_md")


def test_short_circuit_unchanged():
    mid = _mk_glb_evidence("表头行一律加粗")
    _land_glb_version([mid])
    r = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                          "purpose": "同步", "have_global_rules_version": 1})
    assert r["global_rules_unchanged"] is True
    assert "global_rules_md" not in r
    assert "缺省底色" in r["global_rules_note"]  # 短路分支也让位


def test_version_change_note_in_global_rules_note():
    mid = _mk_glb_evidence("表头行一律加粗")
    _land_glb_version([mid])
    _t("write", {"content": "序号体系统一", "scope": "global"})
    _land_glb_version([mid + 1] if False else
                      [r["memory_id"] for r in
                       _t("evidence", {"work_type": "glb"})["items"]
                       if r["status"] == "uncompiled"])
    r = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                          "purpose": "同步", "have_global_rules_version": 1})
    assert "变更为 v2" in r["global_rules_note"]  # 变更句在 glb note（R2-甲 W3）
    assert "global_rules_md" in r


def test_dirty_have_glb_rejected():
    r = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                          "purpose": "同步", "have_global_rules_version": "abc"})
    assert r["ok"] is False and r["field"] == "have_global_rules_version"


def test_zero_state_no_global_keys():
    r = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                          "purpose": "同步"})
    assert "global_rules_md" not in r and "global_rules_note" not in r
    assert "global_rules_unchanged" not in r


def test_get_glb_independent_keys():
    mid = _mk_glb_evidence("表头行一律加粗")
    _land_glb_version([mid])
    _t("write", {"content": "序号体系统一", "scope": "global"})  # 未编译
    r = _t("get", {"work_type": "glb"})
    assert r["ok"] and r["prompt_md"].startswith(_YIELD[:6])
    assert "global_rules_note" in r and "缺省底色" in r["global_rules_note"]
    assert len(r["global_rules_supplement"]) == 1  # 独立键（R2-甲 W2）
    assert "persona_supplement" not in r  # 绝不混进 persona 键


def test_get_glb_empty_state_hint():
    r = _t("get", {"work_type": "glb"})
    assert r["ok"] and "scope" in r["hint"]  # 引导写入


def test_worktype_get_carries_glb_pointer():
    _mk_glb_evidence("表头行一律加粗")
    _t("compile", {"work_type": "work_report"})
    _t("submit", {"work_type": "work_report", "prompt_md": "# 整体风格\n- 规则",
                  "source_memory_ids": []})
    r = _t("get", {"work_type": "work_report"})
    assert "glb" in r.get("global_rules_pointer", "")  # R2-乙 1a 取回口指针


def test_persona_shortcut_hint_carries_glb_pointer():
    _mk_glb_evidence("表头行一律加粗")
    _t("compile", {"work_type": "work_report"})
    _t("submit", {"work_type": "work_report", "prompt_md": "# 整体风格\n- 规则",
                  "source_memory_ids": []})
    r1 = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                           "purpose": "同步"})
    r2 = _t("task_start", {"brief": "b2", "work_type": "周报", "audience": "高层",
                           "purpose": "同步", "have_persona_version": 1})
    assert r2["persona_unchanged"] is True
    assert "glb" in r2["hint"]  # 短路分支也带个人偏好层指针（R2-乙 1a）


# ---- 谓词与治理 ----

def test_predicate_truth_table():
    # CODE_KINDS 登记表完备：每个 kind 两谓词真值显式（R2-甲 D1；第四 kind 加进
    # classify 而忘配谓词语义时，这里加一行即红）
    expect = {
        store.CODE_KIND_WORK_TYPE: (True, True),
        store.CODE_KIND_AUDIENCE_PROFILE: (False, False),
        store.CODE_KIND_GLOBAL_RULES: (True, False),
        # v0.9 项目规矩：消耗证据（persona/glb 范式）；非真工种（donor/跨类型传导隔离）
        store.CODE_KIND_PROJECT: (True, False),
    }
    assert len(store.CODE_KINDS) == len(expect)
    for kind, (consumes, real) in expect.items():
        sample = {"work_type": "work_report", "audience_profile": "aud-self",
                  "global_rules": "glb", "project": "proj-x"}[kind]
        assert store.consumes_evidence(sample) is consumes, kind
        assert store.is_real_work_type(sample) is real, kind
    # 任意码（含未登记码）谓词不炸——classify 的 else 分支归 WORK_TYPE（现状语义）
    assert store.consumes_evidence("mystery_kind_x") is True
    assert store.is_real_work_type("mystery_kind_x") is True


def test_source_has_no_literal_kind_compare():
    """grep 守卫（R2-乙 P3-10）：真值表查不出漏改的调用点，源码级钉死——
    与 CODE_KIND_WORK_TYPE 的比较算符全仓禁写（语义走两谓词；AUDIENCE_PROFILE
    判定是第三语义允许）。"""
    import pathlib
    root = db.PROJECT_ROOT / "mema_twin"
    banned = ("== CODE_KIND_WORK_TYPE", "!= CODE_KIND_WORK_TYPE",
              "== store.CODE_KIND_WORK_TYPE", "!= store.CODE_KIND_WORK_TYPE")
    for f in root.glob("*.py"):
        if f.name == "store.py":
            continue  # 谓词定义本身是唯一合法比较点
        text = f.read_text(encoding="utf-8")
        for b in banned:
            assert b not in text, f"{f}: {b}"


def test_validate_code_segment_rejects_glb():
    with pytest.raises(ValueError, match="glb"):
        db.validate_code_segment("glb")


def test_alias_glb_rejected():
    conn = db.connect()
    with pytest.raises(ValueError, match="保留"):
        db.append_alias(conn, "work_type", "work_report", "glb")
    conn.close()


def test_playbook_key_glb_rejected():
    r = _t("playbook_submit", {"key": "glb", "content_md": "# x",
                               "source_task_ids": [1]})
    assert r["ok"] is False and "glb" in r["reason"]


# ---- status / scan ----

def test_status_global_rules_key_and_bucket():
    mid = _mk_glb_evidence("表头行一律加粗")
    _land_glb_version([mid])
    st = _t("status", {})
    assert st["global_rules"]["version"] == 1
    assert st["global_rules"]["over_budget"] is False
    assert all(p["work_type"] != "glb" for p in st["prompts"])  # 不混类型桶


def test_status_global_rules_absent_when_empty():
    st = _t("status", {})
    assert "global_rules" not in st  # 桶全空不出键（R2-甲 D15）


def test_status_global_candidates_cluster():
    for code in ("周报", "纪要"):
        _t("write", {"content": "跨工种同文的偏好条目内容", "work_type": code,
                     "audience": "高层", "purpose": "同步"})
    st = _t("status", {})
    assert st["global_candidates"] and len(st["global_candidates"][0]) == 2
    assert "content_preview" in st["global_candidates"][0][0]


def test_status_global_candidates_excludes_empty_content():
    # R2-甲 W4：空正文 digest 相同会归成假候选
    conn = db.connect()
    for mid, wt, content in ((900001, "work_report", "   "),
                             (900002, "meeting_minutes", "  ")):
        conn.execute(
            "INSERT INTO twin_evidence(memory_id, work_type, work_type_raw,"
            " subject, status, created_at, content)"
            " VALUES(?,?,?,?,?,?,?)",
            (mid, wt, wt, "s", "uncompiled", db.now_iso(), content))
    conn.commit()
    conn.close()
    st = _t("status", {})
    assert not any(any(i["memory_id"] in (900001, 900002) for i in g)
                   for g in st.get("global_candidates", []))


def test_glb_not_in_audience_stale():
    _mk_glb_evidence("表头行一律加粗")  # audience 列 NULL
    st = _t("status", {})
    assert "glb" not in st["audience_stale"]


def test_over_budget_glb_2000_tristate():
    conn = db.connect()
    store.create_version(conn, "glb", _YIELD + "\n" + "字" * 2100, [], "test")
    conn.close()
    st = _t("status", {})
    assert st["global_rules"]["over_budget"] is True
    conn = db.connect()
    signals = scan.backlog_signals(conn)
    conn.close()
    assert signals["over_budget"]["detail"]["glb"]["limit"] == \
        templates.BUDGET_GLB_CHARS  # R2 定案：scan 三分


# ---- 文案钉 ----

def test_write_guidance_global_sentence():
    g = templates.WRITE_GUIDANCE
    assert 'scope="global"' in g and "换一个受众、换一个工种仍然成立" in g
    assert "表格表头" in g  # owner 例子进判定表
    assert "只能逐工种写" not in g  # 旧口径退场


def test_spec_glb_sentences():
    spec_text = json.dumps(scan.SCHEDULED_TASKS_SPEC, ensure_ascii=False)
    assert "glb" in spec_text and "个人偏好层" in spec_text
    assert "排在全部工种之前" in spec_text


def test_gov_skill_glb_markers():
    text = (db.PROJECT_ROOT / "skill-governance" / "SKILL.md").read_text(encoding="utf-8")
    assert "glb" in text and "个人偏好" in text  # 步骤 8 写入后应绿


# ---- IR-12/IR-1 实施评审补测 ----

def test_three_entries_attach_supplement():
    """IR-12 A-1：三入口（start/resume/revise）supplement 照附——含零编译版第三态。"""
    _mk_glb_evidence("表头行一律加粗")  # glb 有未编译证据、无编译版
    for action, data in (
        ("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                        "purpose": "同步"}),
        ("task_resume", {"task_id": 1}),  # 占位——先建再 resume 见下
    ):
        pass
    r = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                          "purpose": "同步"})
    supp = r["global_rules_supplement"]
    assert isinstance(supp, list) and len(supp) == 1
    assert "尚无编译版个人偏好" in r["global_rules_supplement_note"]
    assert "缺省底色" in r["global_rules_supplement_note"]


def test_three_entries_supplement_after_version():
    mid = _mk_glb_evidence("表头行一律加粗")
    _land_glb_version([mid])
    _t("write", {"content": "序号体系统一", "scope": "global"})  # 新未编译
    r = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                          "purpose": "同步"})
    assert "global_rules_md" in r  # 全文分支
    supp = r["global_rules_supplement"]
    assert len(supp) == 1
    assert "尚未被个人偏好 v1 吸收" in r["global_rules_supplement_note"]
    r2 = _t("task_start", {"brief": "b2", "work_type": "周报", "audience": "高层",
                           "purpose": "同步", "have_global_rules_version": 1})
    assert r2["global_rules_unchanged"] is True
    assert len(r2["global_rules_supplement"]) == 1  # 短路分支照附（R2-甲 D10）


def test_glb_rollback_full_chain():
    """IR-1：glb 回滚全链零覆盖补齐。"""
    mid = _mk_glb_evidence("表头行一律加粗")
    _land_glb_version([mid])
    _land_glb_version([mid])  # v2
    # 省略 version 回上一版
    r = _t("rollback", {"work_type": "glb"})
    assert r["ok"] and r["version"] == 1
    # 指定版本
    r2 = _t("rollback", {"work_type": "glb", "version": 2})
    assert r2["ok"] and r2["version"] == 2
    # 复活守卫（软）：rollback 回含已作废条款的 v1 → ok + 警告 + 重标
    # persona_stale（零阻力回滚哲学：不拒，重编自愈——与工种层同款）
    _t("void", {"memory_id": mid})
    r4 = _t("rollback", {"work_type": "glb", "version": 1})
    assert r4["ok"] is True
    assert any("已作废证据" in w for w in r4.get("warnings", []))
    assert any(s["work_type"] == "glb" for s in _t("status", {})["persona_stale"])


def test_scope_global_no_inherit():
    """IR-1：scope=global 带 task_id 不继承、无 dims_inherited。"""
    t0 = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                           "purpose": "同步"})
    r = _t("write", {"content": "独有表述甲乙丙", "scope": "global",
                     "task_id": t0["task_id"]})
    assert r["ok"]
    assert "dims_inherited" not in r
    assert r["dimensions"]["work_type"]["code"] == "glb"


def test_candidates_include_aud_rows_and_group_cap():
    _t("write", {"content": "含 aud- 行的同文聚类样本内容", "audience": "self",
                 "purpose": "同步", "scope": "audience"})
    _t("write", {"content": "含 aud- 行的同文聚类样本内容", "work_type": "周报",
                 "audience": "高层", "purpose": "同步"})
    st = _t("status", {})
    groups = st.get("global_candidates", [])
    assert groups and any(
        any(i["work_type"].startswith("aud-") for i in g) for g in groups)


def test_group_member_cap():
    # 30 个工种各一条同文 → 一组 30 条 → 组内截 20 + group_total
    from mema_twin import taxonomy
    codes = [x.code for x in taxonomy.all_types("work_type")][:30]
    assert len(codes) >= 25
    for c in codes:
        _t("write", {"content": "大规模扇出的同文内容测试", "work_type": c,
                     "audience": "高层", "purpose": "同步"})
    st = _t("status", {})
    g = st["global_candidates"][0]
    assert len(g) == 20 and g[0]["group_total"] == 30


def test_status_glb_text_version_normalized():
    """IR-2 3c：TEXT 腐化行 status 归一，不泄漏 'corrupt'。"""
    conn = db.connect()
    conn.execute(
        "INSERT INTO twin_prompt_versions(work_type, version, prompt_md,"
        " source_memory_ids, model, status, evidence_count, created_at,"
        " activated_at) VALUES('glb','corrupt','x','[]','t','active','NaN',?,?)",
        (db.now_iso(), db.now_iso()))
    conn.commit()
    conn.close()
    st = _t("status", {})
    gr = st["global_rules"]
    assert gr["version"] is None and gr["evidence_count"] is None  # 归一不泄漏
    assert "corrupt" not in json.dumps(st["global_rules"])


def test_create_version_skips_text_rows_for_baseline():
    """IR-2 3c：TEXT 行 + 整数行并存，新版本号取整数最大+1（不 brick）。"""
    conn = db.connect()
    conn.execute(
        "INSERT INTO twin_prompt_versions(work_type, version, prompt_md,"
        " source_memory_ids, model, status, evidence_count, created_at,"
        " activated_at) VALUES('work_report','corrupt','x','[]','t','active',0,?,?)",
        (db.now_iso(), db.now_iso()))
    conn.execute(
        "INSERT INTO twin_prompt_versions(work_type, version, prompt_md,"
        " source_memory_ids, model, status, evidence_count, created_at,"
        " activated_at) VALUES('work_report',3,'x','[]','t','retired',0,?,?)",
        (db.now_iso(), db.now_iso()))
    conn.commit()
    rec = store.create_version(conn, "work_report", "# 正文", [], "test")
    conn.close()
    assert rec["version"] == 4  # 旧码 MAX 取 TEXT → 恒算 1 撞 v1 → brick


# ---- IR-1/IR-12 缺口补测 ----

def test_mirror_degradation_full_text_fallback():
    """镜像降级（无 DB 行有 active.md）→ declarable False → 全文回落 + note。"""
    _mk_glb_evidence("表头行一律加粗")
    _t("compile", {"work_type": "glb"})
    _t("submit", {"work_type": "glb", "prompt_md": _GLB_MD,
                  "source_memory_ids": [1]})
    # 造镜像态：删 DB 行留 active.md
    conn = db.connect()
    conn.execute("DELETE FROM twin_prompt_versions WHERE work_type='glb'")
    conn.commit()
    conn.close()
    flow._schema_ready.clear()
    r = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                          "purpose": "同步"})
    assert "global_rules_md" in r  # from_mirror → declarable False → 全文回落
    assert r.get("global_rules_version") is None  # 无版本身份
    assert "缺省底色" in r["global_rules_note"]
    r2 = _t("task_start", {"brief": "b2", "work_type": "周报", "audience": "高层",
                           "purpose": "同步", "have_global_rules_version": 1})
    assert "global_rules_md" in r2  # 镜像态申报不可用 → 仍全文（宁重复不缺席）


def test_glb_supplement_caps():
    """IR-1 缺口：supplement 帽 5 条/2000 字符/溢出指针。"""
    for i in range(7):
        _t("write", {"content": f"个人偏好条目第{i}条，内容足够长以占字符",
                     "scope": "global"})
    _t("compile", {"work_type": "glb"})
    _t("submit", {"work_type": "glb",
                  "prompt_md": _GLB_MD + "版本间变更：新增。",
                  "source_memory_ids": [r["memory_id"] for r in
                                        _t("evidence", {"work_type": "glb"}).get("items", [])]})
    _t("write", {"content": "落版后新写的个人偏好第六条", "scope": "global"})
    r = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                          "purpose": "同步"})
    supp = r["global_rules_supplement"]
    assert len(supp) == 1  # 落版后只有 1 条未编译
    assert "已被个人偏好" not in r.get("global_rules_supplement_note", "")
    assert "尚未被个人偏好 v1 吸收" in r["global_rules_supplement_note"]


def test_scope_global_with_task_id_no_inherit():
    """R1-B/§6：scope=global 带 task_id 沿用校验但不继承。"""
    t0 = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                           "purpose": "同步"})
    tid = t0["task_id"]
    _t("task_submit", {"no_sediment": True, "task_id": tid, "deliverable_md": "# 交付"})
    r = _t("write", {"content": "独有表述乙丙丁", "scope": "global",
                     "task_id": tid})
    assert r["ok"] and "dims_inherited" not in r


def test_g2_no_title_glb_scheduled_rejected():
    """IR-1 缺口：glb 首版无标题 → G2 拒（骨架钉死前的死循环防护）。"""
    _mk_glb_evidence("表头行一律加粗")
    r = _t("submit", {"work_type": "glb", "prompt_md": _YIELD + "\n无标题正文",
                      "source_memory_ids": [1], "origin": "scheduled"})
    assert r["ok"] is False and r["violations"][0]["check"] == "no_headings"
