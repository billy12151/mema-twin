"""v0.7.6 WS2（revise 回执+持久化）/ WS3（自维护闭环三洞）/ WS4（压缩判据+素材
体积行）/ WS9（结构草案）验收。

- WS2：deliverable_copied 三面（响应键/行列/落盘头注）
- 3a：extract_src_ids 多 id 形态、G5 软警告、void 跨类型传导、submit 清 stale
  前回查（scheduled 拒 / 交互式保留 / 无残留清除）
- 3b：cull_suggestions 回路（落库显显、缺席=保留、显式替换、void 剔除、越界打回）
- 3c：over_budget 积压信号（backlog/overdue）
- WS4：素材包体积行（含镜像降级不渲染 vNone）+ 四步压缩判据两处同文
- WS9：零证据档结构草案句
"""
import json

from mema_twin import db, flow, scan, server, store, templates


def _t(action, data=None):
    return server._twin_impl(action, data)


def _make_persona_with_evidence(client=None):
    """落一版含 src 标注的 active persona，返回证据 id（6e/3a 测试共用）。"""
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


def _submitted_task(deliverable="父稿正文"):
    t = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                          "purpose": "同步"})
    tid = t["task_id"]
    _t("task_submit", {"no_sediment": True, "task_id": tid, "deliverable_md": deliverable})
    return tid


# ---- WS2 ----

def test_revise_copied_receipt_row_and_file():
    tid = _submitted_task("父稿正文")
    r = _t("task_revise", {"task_id": tid, "revision_reason": "方向错了，要重写"})
    assert r["ok"] and r["deliverable_copied"] is True
    assert "沿袭父稿" in r["guidance"]
    row = flow.get_task(r["task_id"])
    assert row["deliverable_copied"] == 1
    assert row["deliverable_md"] == "父稿正文"  # 库内正文不掺头注
    f = Path_str = row["deliverable_path"]
    text = open(f, encoding="utf-8").read()
    assert text.startswith("<!-- deliverable_copied: true")
    assert f"沿袭父稿 task #{tid}" in text and "方向错了" in text


def test_revise_new_draft_not_copied():
    tid = _submitted_task("父稿正文")
    r = _t("task_revise", {"task_id": tid, "deliverable_md": "全新稿"})
    assert r["ok"] and r["deliverable_copied"] is False
    row = flow.get_task(r["task_id"])
    assert row["deliverable_copied"] == 0
    assert row["deliverable_md"] == "全新稿"


# ---- 3a ----

def test_extract_src_ids_multi_id_forms():
    assert store.extract_src_ids("a <!-- src: 870, 879 --> b") == {870, 879}
    assert store.extract_src_ids("<!-- src: 1018 -->") == {1018}
    assert store.extract_src_ids("<!-- src:1;2、3 -->") == {1, 2, 3}
    assert store.extract_src_ids("no tags") == set()


def _land_persona_with_foreign_src() -> int:
    """comm_copy 证据被 meeting_minutes persona 正文引用（跨类型，生产 v25 同型）。"""
    ev = _t("write", {"content": "口语化但不失专业", "work_type": "沟通文案",
                      "audience": "高层", "purpose": "同步"})
    mid = ev["memory_id"]
    sub = _t("submit", {"work_type": "meeting_minutes",
                        "prompt_md": f"# 整体风格\n- 结论前置 <!-- src: {mid} -->",
                        "source_memory_ids": []})
    assert sub["ok"], sub
    assert any("src标注未申报" in w for w in sub.get("warnings", []))  # G5 在场
    return mid


def test_void_cross_type_propagation():
    mid = _land_persona_with_foreign_src()
    v = _t("void", {"memory_id": mid})
    assert v["ok"] is True
    assert v.get("cross_type_stale") == ["meeting_minutes"]  # 跨类型重编触发
    assert v.get("persona_stale") is not True  # 自身类型无 persona，不误标


def test_submit_scheduled_rejects_voided_src_residue():
    for content in ("证据甲", "证据乙"):
        _t("write", {"content": content, "work_type": "周报", "audience": "高层",
                     "purpose": "同步"})
    evs = _t("evidence", {"work_type": "work_report"})
    ids = [i["memory_id"] for i in evs["items"]]
    _t("submit", {"work_type": "work_report",
                  "prompt_md": f"# 整体风格\n- 规则 <!-- src: {ids[0]} -->",
                  "source_memory_ids": ids})
    flow.set_meta("persona_stale:work_report",
                  json.dumps({"at": db.now_iso(), "voided": [777]}))
    r = _t("submit", {"work_type": "work_report",
                      "prompt_md": f"# 整体风格\n- 规则 <!-- src: {ids[0]} --> "
                                   "<!-- src: 777 -->",
                      "source_memory_ids": ids, "origin": "scheduled"})
    assert r["ok"] is False and r["error"] == "validation_failed"
    assert r["violations"][0]["check"] == "voided_src_residue"
    # 交互式：不拦、保留 stale + 警告
    r2 = _t("submit", {"work_type": "work_report",
                       "prompt_md": f"# 整体风格\n- 规则 <!-- src: {ids[0]} --> "
                                    "<!-- src: 777 -->",
                       "source_memory_ids": ids})
    assert r2["ok"] is True
    assert any("src标注已作废" in w for w in r2.get("warnings", []))
    assert flow.get_meta("persona_stale:work_report") is not None
    # 无残留 → 落版即清 stale
    r3 = _t("submit", {"work_type": "work_report",
                       "prompt_md": "# 整体风格\n- 新规则",
                       "source_memory_ids": ids})
    assert r3["ok"] is True
    assert flow.get_meta("persona_stale:work_report") is None


# ---- 3b ----

def _cull_fixtures():
    evs = []
    for content in ("证据甲", "证据乙", "证据丙"):
        evs.append(_t("write", {"content": content, "work_type": "周报",
                                "audience": "高层", "purpose": "同步"})["memory_id"])
    sub = _t("submit", {"work_type": "work_report",
                        "prompt_md": f"# 整体风格\n- 规则 <!-- src: {evs[0]} -->",
                        "source_memory_ids": evs})
    assert sub["ok"], sub
    return evs


def test_cull_suggestions_lifecycle():
    evs = _cull_fixtures()
    r = _t("submit", {"work_type": "work_report",
                      "prompt_md": f"# 整体风格\n- 规则 <!-- src: {evs[0]} -->",
                      "source_memory_ids": evs,
                      "cull_suggestions": [{"memory_id": evs[1], "reason": "被覆盖"},
                                           {"memory_id": evs[2], "reason": "纯业务口径"}]})
    assert r["ok"], r
    st = _t("status", {})
    cull = next(c for c in st["cull_suggestions"] if c["work_type"] == "work_report")
    assert {i["memory_id"] for i in cull["items"]} == {evs[1], evs[2]}
    assert cull["version"]  # 供 owner 对照 active 版本
    # 缺席=保留
    r2 = _t("submit", {"work_type": "work_report",
                       "prompt_md": "# 整体风格\n- 规则",
                       "source_memory_ids": evs})
    assert r2["ok"]
    st2 = _t("status", {})
    assert any(c["work_type"] == "work_report" for c in st2["cull_suggestions"])
    # 显式空数组=替换（清空）
    r3 = _t("submit", {"work_type": "work_report",
                       "prompt_md": "# 整体风格\n- 规则",
                       "source_memory_ids": evs, "cull_suggestions": []})
    assert r3["ok"]
    st3 = _t("status", {})
    assert not any(c["work_type"] == "work_report" for c in st3.get("cull_suggestions", []))
    # 越界 id 打回
    r4 = _t("submit", {"work_type": "work_report",
                       "prompt_md": "# 整体风格\n- 规则",
                       "source_memory_ids": evs,
                       "cull_suggestions": [{"memory_id": 99999999, "reason": "x"}]})
    assert r4["ok"] is False and r4["field"] == "cull_suggestions"


def test_cull_item_removed_on_void():
    evs = _cull_fixtures()
    _t("submit", {"work_type": "work_report",
                  "prompt_md": f"# 整体风格\n- 规则 <!-- src: {evs[0]} -->",
                  "source_memory_ids": evs,
                  "cull_suggestions": [{"memory_id": evs[1], "reason": "被覆盖"}]})
    _t("void", {"memory_id": evs[1]})
    st = _t("status", {})
    assert not any(c["work_type"] == "work_report"
                   for c in st.get("cull_suggestions", []))  # 条目空删键


# ---- 3c ----

def test_over_budget_backlog_signal():
    big = "字" * 10001
    conn = db.connect()
    store.create_version(conn, "work_report", big, [], "test")
    conn.close()
    conn = db.connect()
    signals = scan.backlog_signals(conn)
    conn.close()
    ob = signals["over_budget"]
    assert ob["detail"]["work_report"]["size_chars"] == len(big)
    assert ob["detail"]["work_report"]["limit"] == templates.BUDGET_TYPE_CHARS
    overdue = scan.overdue_signals(signals)  # 锚=now，未超窗 → 不在列（保守）
    assert "over_budget" not in overdue
    # 锚拨老 → 超窗进列
    conn = db.connect()
    conn.execute("UPDATE twin_prompt_versions SET created_at=? WHERE work_type=?",
                 ("2026-01-01T00:00:00+00:00", "work_report"))
    conn.commit()
    signals2 = scan.backlog_signals(conn)
    conn.close()
    assert "over_budget" in scan.overdue_signals(signals2)


# ---- WS4 ----

def test_material_volume_line_and_rules_sync():
    old_md = "# 旧版\n- 旧规则"
    conn = db.connect()
    store.create_version(conn, "work_report", old_md, [], "test")
    conn.close()
    _t("write", {"content": "证据甲", "work_type": "周报", "audience": "高层",
                 "purpose": "同步"})
    mat = _t("compile", {"work_type": "work_report"})
    text = mat["material"] if isinstance(mat, dict) else str(mat)
    assert "当前 v1，正文 " in text  # IR-1#2：版本号须在场（取代基线可见）
    assert f"正文 {len(old_md)} 字符 / 预算 10000 字符" in text  # X=实际值
    assert "vNone" not in text  # 镜像降级分支不渲染空版本号
    joined_t = "\n".join(templates._TYPE_RULES)
    joined_a = "\n".join(templates._AUDIENCE_RULES)
    for joined in (joined_t, joined_a):
        assert "①同源合并" in joined and "③示例与具体值外置" in joined
        assert "cull_suggestions" in joined
        assert "简练优先" in joined and "禁止为省字符牺牲可执行性" in joined  # 既有断言子串


def test_extract_src_ids_ignores_fenced_examples():
    """IR-2 BUG-1：代码围栏内的示例标注不参与溯源抽取（三面共用）。"""
    text = ("规则 <!-- src: 101 -->\n```markdown\n示例 <!-- src: 777 -->\n```")
    assert store.extract_src_ids(text) == {101}
    # 未闭合围栏（打开后直到文末都算围栏内）
    assert store.extract_src_ids("前文 <!-- src: 101 -->\n```\n<!-- src: 999 -->") == {101}
    assert store.extract_src_ids("```\n<!-- src: 999 -->\n```") == set()


def test_cull_outdated_flag_when_version_mismatch():
    evs = _cull_fixtures()
    _t("submit", {"work_type": "work_report",
                  "prompt_md": f"# 整体风格\n- 规则 <!-- src: {evs[0]} -->",
                  "source_memory_ids": evs,
                  "cull_suggestions": [{"memory_id": evs[1], "reason": "被覆盖"}]})
    # 并发错位模拟：清单落库后又落了一版 → version≠active → outdated=true
    _t("submit", {"work_type": "work_report",
                  "prompt_md": "# 整体风格\n- 再规则", "source_memory_ids": evs})
    st = _t("status", {})
    cull = next(c for c in st["cull_suggestions"] if c["work_type"] == "work_report")
    assert cull["outdated"] is True
    # 新清单落版 → outdated=false
    _t("submit", {"work_type": "work_report",
                  "prompt_md": "# 整体风格\n- 三规则", "source_memory_ids": evs,
                  "cull_suggestions": [{"memory_id": evs[1], "reason": "被覆盖"}]})
    st2 = _t("status", {})
    cull2 = next(c for c in st2["cull_suggestions"] if c["work_type"] == "work_report")
    assert cull2["outdated"] is False


def test_playbook_over_budget_true_and_type_branch_key():
    big = "- 条目\n" * 1300  # 6500 字符 > 6000
    conn = db.connect()
    conn.execute(
        "INSERT INTO twin_playbooks (key, version, content_md, status, created_at)"
        " VALUES ('work_report', 1, ?, 'active', ?)", (big, db.now_iso()))
    conn.commit()
    conn.close()
    st = _t("status", {})
    assert st["plan_stats"]["playbooks"]["work_report"]["over_budget"] is True
    # 本类型命中分支：playbook_key=code，note 不含 global 称谓
    r = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                          "purpose": "同步"})
    assert r["playbook_key"] == "work_report"
    assert "global 通用" not in r["playbook_note"]


def test_governance_skill_and_notice_wording_markers():
    """IR-3 T2/T3/T4：治理 SKILL marker + 消化路文案防回退。"""
    from pathlib import Path
    root = db.PROJECT_ROOT
    gov = (root / "skill-governance" / "SKILL.md").read_text(encoding="utf-8")
    assert "cull_suggestions" in gov          # WS3b-5 marker
    assert "同源合并" in gov                  # WS4-3 marker
    assert "夜编无法自愈" in gov              # WS3c 消化路
    assert "夜编无法自愈" in scan.SCAN_NOTICE_NOTE
    assert "夜编无法自愈" in scan.AGENT_INSTRUCTION
    spec_text = json.dumps(scan.SCHEDULED_TASKS_SPEC, ensure_ascii=False)
    assert "夜编无法自愈" in spec_text and "cull_suggestions" in spec_text


def test_persona_stale_notice_on_unchanged_shortcut():
    """IR-3 T6：unchanged 申报短路分支同样带 stale 警示（void 后申报宿主不知情面）。"""
    mid = _make_persona_with_evidence()
    cur = store.get_active(db.connect(), "work_report")["version"]
    _t("void", {"memory_id": mid})
    r = _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                          "purpose": "同步", "have_persona_version": cur})
    assert r.get("persona_unchanged") is True
    assert f"voided: [{mid}]" in r["persona_stale_notice"]  # 短路分支不吞警示


# ---- IR-4 回归 ----

def test_extract_src_ids_nested_and_tilde_fences():
    """IR-4 GAP-4：嵌套围栏（4 反引号包 3 反引号）与波浪围栏同样剥除。"""
    text = ("规则 <!-- src: 101 -->\n````markdown\n外层\n```md\n内层 <!-- src: 777 -->\n```\n"
            "外层尾 <!-- src: 778 -->\n````\n收尾 <!-- src: 102 -->")
    assert store.extract_src_ids(text) == {101, 102}
    assert store.extract_src_ids("~~~\n<!-- src: 888 -->\n~~~") == set()
    assert store.extract_src_ids("~~~md\n<!-- src: 888 -->") == set()  # 未闭合波浪栏


def test_submit_on_fresh_db_without_meta_table():
    """IR-4 BUG-1 回归：twin_meta 表不存在（fresh 库真实态）时交互式 submit
    不得炸 no such table——conftest 预建表掩盖过此回归，这里显式拆表复现。"""
    ev = _t("write", {"content": "偏好甲", "work_type": "周报", "audience": "高层",
                      "purpose": "同步"})
    conn = db.connect()
    conn.execute("DROP TABLE IF EXISTS twin_meta")
    conn.commit()
    conn.close()
    flow._schema_ready.clear()  # 让下一次 ensure_schema 真正重建
    r = _t("submit", {"work_type": "work_report",
                      "prompt_md": f"# 整体风格\n- 规则 <!-- src: {ev['memory_id']} -->",
                      "source_memory_ids": [ev["memory_id"]]})
    assert r["ok"], r  # 旧行号 compile_actions.py:533 在此 OperationalError


def test_revise_copied_file_db_error_degrades(monkeypatch):
    """IR-4 BUG-2 回归：set_deliverable_path 的 DB 错误（sqlite3.Error）同样
    降级警告不击穿——只接 OSError 曾让锁错误仍炸 internal_error。"""
    ev = _make_persona_with_evidence()  # noqa: F841（占位稳定库态）
    tid = _submitted_task("父稿正文")

    def boom(*args, **kwargs):
        import sqlite3 as _s
        raise _s.OperationalError("database is locked")

    monkeypatch.setattr(flow, "write_deliverable_file", boom)
    r = _t("task_revise", {"task_id": tid, "revision_reason": "说明要改"})
    assert r["ok"] is True
    assert any("落盘失败" in w for w in r.get("warnings", []))
    assert r["deliverable_copied"] is True


def test_corrupt_stale_meta_conservative():
    """IR-4 BUG-3 回归：persona_stale meta 脏 JSON 时——scheduled 拒（无法验证）、
    交互式保留 stale + 警告，都不静默清除。"""
    evs = _cull_fixtures()
    flow.set_meta("persona_stale:work_report", "{corrupt json!!")
    r = _t("submit", {"work_type": "work_report",
                      "prompt_md": f"# 整体风格\n- 规则 <!-- src: {evs[0]} --> "
                                   "<!-- src: 777 -->",
                      "source_memory_ids": evs, "origin": "scheduled"})
    assert r["ok"] is False and r["violations"][0]["check"] == "stale_meta_corrupt"
    assert flow.get_meta("persona_stale:work_report") == "{corrupt json!!"  # 未被清
    r2 = _t("submit", {"work_type": "work_report",
                       "prompt_md": f"# 整体风格\n- 规则 <!-- src: {evs[0]} --> "
                                    "<!-- src: 777 -->",
                       "source_memory_ids": evs})
    assert r2["ok"] is True
    assert any("stale记录损坏" in w for w in r2.get("warnings", []))
    assert flow.get_meta("persona_stale:work_report") is not None  # 保守保留
    # 干净稿同样不清脏 meta（解析失败≠验证通过）
    r3 = _t("submit", {"work_type": "work_report",
                       "prompt_md": "# 整体风格\n- 干净规则",
                       "source_memory_ids": evs})
    assert r3["ok"] is True
    assert flow.get_meta("persona_stale:work_report") is not None


# ---- WS9 ----

def test_zero_evidence_pointer_carries_structure_draft():
    # 指针分支需要同域 donor 在场（0.7.2 语义：指针标注"未注入哪个 donor"）
    conn = db.connect()
    store.create_version(conn, "user_manual", "# 整体风格\n- donor 规则", [1], "test")
    conn.close()
    r = _t("task_start", {"brief": "b", "work_type": "课件",
                          "audience": "高层", "purpose": "同步"})
    assert "fallback_pointer" in r
    assert "结构骨架" in r["fallback_persona_note"]
    # 有在世证据档（v0.8.0 Q4）：不再有 fallback_persona_note（donor 全文已删，
    # 草案句只住在零证据指针档），证据原文走 persona_supplement
    conn = db.connect()
    store.create_version(conn, "meeting_minutes", "# 整体风格\n- donor2 规则",
                         [1], "test")
    conn.close()
    _t("write", {"content": "偏好一", "work_type": "周报", "audience": "高层",
                 "purpose": "同步"})
    r2 = _t("task_start", {"brief": "b", "work_type": "work_report",
                           "audience": "高层", "purpose": "同步"})
    assert "fallback_persona_note" not in r2  # Q4：donor 全文档已删
    assert "persona_supplement" in r2
