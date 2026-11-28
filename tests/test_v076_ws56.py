"""v0.7.6 WS5 + WS6（6a/6b/6c/6d/6e/6f/6g）验收。

- WS5：plan_stats.notes 口径子键（六句，字段名零改动）
- 6a：plan_revise depends_on 全局 id 提示（plan_set 序号口径不变）
- 6b：task_recent 指针化（无 deliverable_md、chars、自足指引；task_get 全文不动）
- 6c：task_evaluate 显式 ids 的 skipped_task_ids 回执
- 6d：task_start available_tools 脏值带 field 键
- 6e：注入面 persona_stale_notice（task_start/get）+ donor 警示句
- 6f：playbooks 体积可见性（size_chars/over_budget/rule_count）
- 6g：global 回退注入称谓与 playbook_key
"""
import json

from mema_twin import db, flow, server, store, templates, task_actions


def _t(action, data=None):
    return server._twin_impl(action, data)


# ---- WS5 ----

def test_plan_stats_notes_present():
    r = _t("status", {})
    notes = r["plan_stats"]["notes"]
    for key in ("submitted_with_plan", "tool_usage_fail", "open_blocking_questions",
                "tasks_unevaluated", "steps_backfilled", "audit"):
        assert key in notes and notes[key], key
    assert r["plan_stats"]["submitted_with_plan"] == 0  # 字段名零改动


# ---- 6b 指针化 ----

def test_task_recent_pointerized_and_task_get_full():
    t = flow.insert_task(brief="b", status="planning", dims={})
    big = "正文" * 20000  # 40KB 稿
    _t("task_submit", {"task_id": t["id"], "deliverable_md": big})
    r = _t("task_recent", {"limit": 5})
    row = next(x for x in r["tasks"] if x["id"] == t["id"])
    assert "deliverable_md" not in row
    assert row["deliverable_chars"] == len(big)
    assert "task_get" in r["deliverable_note"]  # 指引自足
    full = _t("task_get", {"task_id": t["id"]})
    assert full["task"]["deliverable_md"] == big  # 专口不动


def test_task_recent_no_note_when_no_draft():
    flow.insert_task(brief="b", status="planning", dims={})
    r = _t("task_recent", {"limit": 5})
    assert "deliverable_note" not in r  # 无交付稿时不加指引噪音


# ---- 6a depends_on 提示 ----

def test_plan_revise_dep_hint_and_plan_set_unchanged():
    t = flow.insert_task(brief="b", status="planning", dims={})
    plan = _t("plan_set", {"task_id": t["id"], "steps": [{"title": "s1"}, {"title": "s2"}]})
    s1 = plan["steps"][0]["id"]
    r = _t("plan_revise", {"task_id": t["id"], "steps_update": [
        {"id": s1, "depends_on": [999999]}]})
    assert r["ok"] is False
    assert "全局步骤 id" in r["reason"] and "不存在的步骤 id" in r["reason"]
    t2 = flow.insert_task(brief="b", status="planning", dims={})
    r2 = _t("plan_set", {"task_id": t2["id"], "steps": [{"title": "x"}]})
    assert r2["ok"] is True  # plan_set 序号口径不受影响


# ---- 6c skip 回执 / 6d field 键 ----

def test_task_evaluate_skipped_receipt():
    t = flow.insert_task(brief="b", status="planning", dims={})
    _t("task_submit", {"task_id": t["id"], "deliverable_md": "稿"})
    t2 = flow.insert_task(brief="b", status="planning", dims={})
    r = _t("task_evaluate", {"task_ids": [t["id"], 99999999, t2["id"]]})
    assert r["task_count"] == 1
    skipped = {s["task_id"]: s["reason"] for s in r["skipped_task_ids"]}
    assert skipped[99999999] == "not_found"
    assert skipped[t2["id"]] == f"not_closed(planning)"


def test_task_start_available_tools_dirty_has_field():
    r = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                          "purpose": "同步", "available_tools": "abc"})
    assert r["ok"] is False and r["field"] == "available_tools"


# ---- 6e 注入面 stale 警示 ----

def _make_persona_with_evidence(client=None):
    data = {"content": "偏好一", "work_type": "周报", "audience": "高层",
            "purpose": "同步"}
    if client:
        data["client"] = client
    ev = _t("write", data)
    mid = ev["memory_id"]
    _t("compile", {"work_type": "work_report"})
    sub = _t("submit", {"work_type": "work_report",
                        "prompt_md": f"# 整体风格\n- 规则 <!-- src: {mid} -->",
                        "source_memory_ids": [mid]})
    assert sub["ok"], sub
    return mid


def test_persona_stale_notice_on_start_and_get():
    mid = _make_persona_with_evidence()
    v = _t("void", {"memory_id": mid})
    assert v.get("persona_stale") is True
    r = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                          "purpose": "同步"})
    assert f"voided: [{mid}]" in r["persona_stale_notice"]
    g = _t("get", {"work_type": "work_report"})
    assert f"voided: [{mid}]" in g["persona_stale_notice"]
    # 重编落版后警示消失（落版清 meta）
    _t("compile", {"work_type": "work_report"})
    _t("submit", {"work_type": "work_report", "prompt_md": "# 整体风格\n- 新规则",
                  "source_memory_ids": []})
    g2 = _t("get", {"work_type": "work_report"})
    assert "persona_stale_notice" not in g2


def test_donor_fallback_note_carries_stale_warning():
    # 同域对：meeting_minutes（donor，有 persona+stale）→ work_report（收注方，
    # 须有在世证据才走全文垫底档——零证据档是指针分支不注全文）
    conn = db.connect()
    store.create_version(conn, "meeting_minutes",
                         "# 整体风格\n- donor 规则", [1], "test")
    conn.close()
    flow.set_meta("persona_stale:meeting_minutes",
                  json.dumps({"at": db.now_iso(), "voided": [321]}))
    _t("write", {"content": "收注方证据一", "work_type": "周报",
                 "audience": "高层", "purpose": "同步"})
    r = _t("task_start", {"brief": "b", "work_type": "work_report",
                          "audience": "高层", "purpose": "同步"})
    assert "fallback_persona_note" in r
    assert "donor" in r["fallback_persona_note"] and "321" in r["fallback_persona_note"]


# ---- 6f / 6g ----

def test_playbooks_size_visibility():
    conn = db.connect()
    from mema_twin import playbook_actions
    conn.execute(
        "INSERT INTO twin_playbooks (key, version, content_md, status, created_at)"
        " VALUES ('work_report', 1, '- 路径一\n- 路径二', 'active', ?)",
        (db.now_iso(),))
    conn.commit()
    conn.close()
    r = _t("status", {})
    pb = r["plan_stats"]["playbooks"]["work_report"]
    assert pb["size_chars"] == len("- 路径一\n- 路径二")
    assert pb["over_budget"] is False and pb["rule_count"] == 2


def test_global_fallback_playbook_key_and_note():
    conn = db.connect()
    from mema_twin import playbook_actions
    conn.execute(
        "INSERT INTO twin_playbooks (key, version, content_md, status, created_at)"
        " VALUES ('global', 1, '## 工具面板\n- 工具甲：先试再降级', 'active', ?)",
        (db.now_iso(),))
    conn.commit()
    conn.close()
    r = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                          "purpose": "同步"})
    assert r["playbook_key"] == "global"
    assert "global 通用 playbook" in r["playbook_note"]
    assert "暂无专属 playbook" in r["playbook_note"]
