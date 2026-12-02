"""v0.8.1 沉淀门 + playbook 遵照话术重写验收（方案 docs/mema-twin-0.8.1-sediment-gate-plan-20261202.md §3/§4.5）。

- 沉淀门：task_submit 前置校验——无带 task_id 的 tool_log 且无步骤反思且未声明 → 拒一次（gate=sediment_gate）
- 声明通道：no_sediment=true（严格布尔硬拒 + reason ≤200 + 只随声明有意义）放行并留痕 twin_tasks 两列
- 落列条件：有沉淀时的防御性声明落 0（声明率口径纯化）
- plan_stats 三键：sediment_declared / sediment_declared_empty / sediment_silent（按部署水位 twin_meta.sediment_gate_since_id）
- 注入面：话术三件套（「advisory 不是命令」退役）/ 同 client 轻注入锚定句 / tool_panel 摘要 / 无 playbook 沉淀提示（频控）
"""
import json
import sqlite3
from pathlib import Path

import pytest

from mema_twin import db, exec_actions, flow, playbook_actions, server, templates


def _t(action, data=None):
    return server._twin_impl(action, data)


def _task(**kw):
    return flow.insert_task(brief="b", status="planning", dims={}, **kw)


def _plan(task_id, n=2):
    plan = _t("plan_set", {"task_id": task_id,
                           "steps": [{"title": f"s{i}"} for i in range(1, n + 1)]})
    return plan["steps"]


# ---- C1：沉淀门 ----

def test_t1_silent_submit_rejected():
    t = _task()
    r = _t("task_submit", {"task_id": t["id"], "deliverable_md": "d"})
    assert r["ok"] is False and r["error"] == "invalid_input"
    assert r["gate"] == "sediment_gate"
    assert "no_sediment" in r["reason"] and "tool_log" in r["reason"]
    # 任务行零漂移
    row = flow.get_task(t["id"])
    assert row["status"] == "planning"


def test_t2_declared_submit_passes_and_marks_row():
    t = _task()
    r = _t("task_submit", {"task_id": t["id"], "deliverable_md": "d",
                           "no_sediment": True, "no_sediment_reason": "一次性查询"})
    assert r["ok"] is True
    conn = db.connect()
    row = conn.execute("SELECT status, no_sediment, no_sediment_reason FROM twin_tasks"
                       " WHERE id=?", (t["id"],)).fetchone()
    conn.close()
    assert row["status"] == "submitted"
    assert row["no_sediment"] == 1
    assert row["no_sediment_reason"] == "一次性查询"


def test_t3_step_reflection_counts_as_sediment():
    t = _task()
    steps = _plan(t["id"], n=1)
    _t("step_update", {"step_id": steps[0]["id"], "status": "done",
                       "reflection": "先带 token 再调，401 即消失"})
    r = _t("task_submit", {"task_id": t["id"], "deliverable_md": "d"})
    assert r["ok"] is True


def test_t4_tool_log_with_task_id_counts():
    t = _task()
    _t("tool_log", {"task_id": t["id"], "entries": [
        {"tool": "x", "outcome": "degraded", "purpose": "p", "note": "n"}]})
    r = _t("task_submit", {"task_id": t["id"], "deliverable_md": "d"})
    assert r["ok"] is True
    # no_plan 三分支之二：tool_log 已过门的 warning 文案（未声明路径）
    warnings = " ".join(r.get("warnings", []))
    assert "tool_log 记录过沉淀门" in warnings


def test_t13b_declared_warning_falsifies_on_defensive_declaration():
    # 免计划 + 已有 tool_log + 防御性声明 → 落列 (0,NULL)，warning 不得说「已留痕」
    t = _task()
    _t("tool_log", {"task_id": t["id"], "entries": [
        {"tool": "x", "outcome": "success", "purpose": "p"}]})
    r = _t("task_submit", {"task_id": t["id"], "deliverable_md": "d",
                           "no_sediment": True})
    assert r["ok"] is True
    warnings = " ".join(r.get("warnings", []))
    assert "已留痕" not in warnings
    assert "tool_log 记录过沉淀门" in warnings


def test_t5_tool_log_without_task_id_does_not_count():
    t = _task()
    _t("tool_log", {"entries": [{"tool": "x", "outcome": "fail", "purpose": "p"}]})
    r = _t("task_submit", {"task_id": t["id"], "deliverable_md": "d"})
    assert r["ok"] is False and r.get("gate") == "sediment_gate"


def test_t6_blank_reflection_does_not_count():
    t = _task()
    steps = _plan(t["id"], n=1)
    _t("step_update", {"step_id": steps[0]["id"], "status": "done",
                       "reflection": "   "})
    r = _t("task_submit", {"task_id": t["id"], "deliverable_md": "d"})
    assert r["ok"] is False and r.get("gate") == "sediment_gate"


def test_t7_one_roundtrip_with_steps_reflection_passes():
    t = _task()
    steps = _plan(t["id"], n=1)
    # 补打卡与收口一次往返：steps 落库（独立事务）先于门判定，reflection 可见
    r = _t("task_submit", {"task_id": t["id"], "deliverable_md": "d",
                           "steps": [{"step_id": steps[0]["id"], "status": "done",
                                      "reflection": "r"}]})
    assert r["ok"] is True


def test_t8_non_bool_no_sediment_hard_rejected():
    t = _task()
    for bad in ("true", 1, "false"):
        r = _t("task_submit", {"task_id": t["id"], "deliverable_md": "d",
                               "no_sediment": bad})
        assert r["ok"] is False and r.get("field") == "no_sediment", bad
        assert "布尔" in r["reason"]


def test_t9_reason_overlong_rejected():
    t = _task()
    r = _t("task_submit", {"task_id": t["id"], "deliverable_md": "d",
                           "no_sediment": True, "no_sediment_reason": "x" * 201})
    assert r["ok"] is False and r.get("field") == "no_sediment_reason"


def test_t10_reason_without_declaration_rejected():
    t = _task()
    r = _t("task_submit", {"task_id": t["id"], "deliverable_md": "d",
                           "no_sediment_reason": "孤立理由"})
    assert r["ok"] is False and r.get("field") == "no_sediment_reason"


def test_t11_legacy_db_migration_adds_columns(tmp_path, monkeypatch):
    # 绕过 conftest autouse 的 ensure_schema（后设者胜出），手工建旧结构库
    monkeypatch.setenv("MEMA_TWIN_DB_PATH", str(tmp_path / "legacy.sqlite3"))
    conn = sqlite3.connect(tmp_path / "legacy.sqlite3")
    conn.execute(
        "CREATE TABLE twin_tasks(id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " brief TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL)")
    conn.execute("INSERT INTO twin_tasks(brief, status, created_at) VALUES('b','planning','now')")
    conn.execute("CREATE TABLE twin_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.commit()
    conn.close()
    flow._schema_ready.clear()
    flow.ensure_schema()  # 迁移：两列 + 水位
    conn = db.connect()
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(twin_tasks)")}
    row = conn.execute("SELECT no_sediment, no_sediment_reason FROM twin_tasks").fetchone()
    since = conn.execute("SELECT value FROM twin_meta WHERE key="
                         "'sediment_gate_since_id'").fetchone()
    conn.close()
    assert {"no_sediment", "no_sediment_reason"} <= cols
    assert row["no_sediment"] == 0 and row["no_sediment_reason"] is None
    assert since is not None and int(since["value"]) >= 1  # 存量行 id=1 即水位


def test_t12_typo_key_gets_did_you_mean():
    t = _task()
    r = _t("task_submit", {"task_id": t["id"], "deliverable_md": "d",
                           "no_sedment": True})
    assert r["ok"] is False
    assert "no_sediment" in str(r.get("did_you_mean"))


def test_t13_no_plan_declared_warning_mentions_replay():
    t = _task()  # 免计划任务
    r = _t("task_submit", {"task_id": t["id"], "deliverable_md": "d",
                           "no_sediment": True})
    assert r["ok"] is True
    warnings = " ".join(r.get("warnings", []))
    assert "已留痕" in warnings and "plan_set" in warnings


def test_t14_plan_stats_sediment_keys():
    t = _task()
    _t("task_submit", {"task_id": t["id"], "deliverable_md": "d", "no_sediment": True})
    t2 = _task()
    _t("task_submit", {"task_id": t2["id"], "deliverable_md": "d", "no_sediment": True})
    r = _t("status", {})
    ps = r["plan_stats"]
    assert ps["sediment_declared"] == 2
    assert ps["sediment_declared_empty"] == 2  # 两笔都无 reason
    assert ps["sediment_silent"] == 0  # 水位后全部声明，无沉默
    for key in ("sediment_declared", "sediment_declared_empty", "sediment_silent"):
        assert ps["notes"].get(key), key


def test_t16_close_gate_takes_priority_over_sediment_gate():
    t = _task()
    _plan(t["id"], n=2)  # 两步全 pending：未闭环 + 无沉淀
    r = _t("task_submit", {"task_id": t["id"], "deliverable_md": "d"})
    assert r["ok"] is False
    assert "open_steps" in r  # 收口门优先
    assert r.get("gate") is None


def test_t17_task_close_unaffected():
    t = _task()
    r = _t("task_close", {"task_id": t["id"], "outcome": "failed", "reason": "x"})
    assert r["ok"] is True


def test_t18_retry_after_tool_log_passes():
    t = _task()
    r1 = _t("task_submit", {"task_id": t["id"], "deliverable_md": "d"})
    assert r1["ok"] is False
    _t("tool_log", {"task_id": t["id"], "entries": [
        {"tool": "x", "outcome": "fail", "purpose": "p", "note": "首撞后补"}]})
    r2 = _t("task_submit", {"task_id": t["id"], "deliverable_md": "d"})
    assert r2["ok"] is True


def test_t18b_defensive_declaration_does_not_pollute_rate():
    t = _task()
    steps = _plan(t["id"], n=1)
    _t("step_update", {"step_id": steps[0]["id"], "status": "done",
                       "reflection": "r"})
    r = _t("task_submit", {"task_id": t["id"], "deliverable_md": "d",
                           "no_sediment": True, "no_sediment_reason": "防御性"})
    assert r["ok"] is True
    conn = db.connect()
    row = conn.execute("SELECT no_sediment, no_sediment_reason FROM twin_tasks"
                       " WHERE id=?", (t["id"],)).fetchone()
    conn.close()
    # 有沉淀时的声明属防御性冗余：落 0 且 reason 置 NULL（声明率口径纯化）
    assert row["no_sediment"] == 0 and row["no_sediment_reason"] is None
    ps = _t("status", {})["plan_stats"]
    assert ps["sediment_declared"] == 0


def test_t18c_revise_child_judged_on_own_id():
    # 父任务声明收口（过门）→ revise 出子任务 → 子任务无自产沉淀 → 拒且 reason 说明判定范围
    parent = _task()
    _t("task_submit", {"task_id": parent["id"], "deliverable_md": "d",
                       "no_sediment": True})
    r = _t("task_revise", {"task_id": parent["id"], "revision_reason": "改错字"})
    assert r["ok"] is True
    child_id = r["task_id"]
    r2 = _t("task_submit", {"task_id": child_id, "deliverable_md": "d2"})
    assert r2["ok"] is False and r2.get("gate") == "sediment_gate"
    assert "判定范围仅本任务 id" in r2["reason"]


def test_t18d_silent_predicate_matches_has_sediment():
    # 同一判据两处手写（_plan_stats.silent SQL 与 has_sediment）漂移防线：
    # 逐任务谓词对拍 + 聚合口径只计 t_silent 一行
    t_reflect = _task()
    steps = _plan(t_reflect["id"])
    _t("step_update", {"step_id": steps[0]["id"], "status": "done", "reflection": "r"})
    t_tool = _task()
    _t("tool_log", {"task_id": t_tool["id"], "entries": [
        {"tool": "x", "outcome": "success", "purpose": "p"}]})
    t_silent = _task()
    for t in (t_reflect, t_tool, t_silent):
        conn = db.connect()
        conn.execute("UPDATE twin_tasks SET status='submitted' WHERE id=?", (t["id"],))
        conn.commit()
        conn.close()
        assert exec_actions.has_sediment(db.connect(), t["id"]) == (t is not t_silent)
    # 聚合面：三笔均 submitted 且 no_sediment=0、水位缺省 0——silent 只应计 t_silent
    assert _t("status", {})["plan_stats"]["sediment_silent"] == 1


def test_t15_help_carries_sediment_gate_doc():
    r = _t("help", {"topic": "task_submit"})
    text = json.dumps(r, ensure_ascii=False)
    assert "no_sediment" in text
    assert "sediment_gate" in text


def test_t18e_watermark_excludes_legacy_rows():
    t_legacy = _task()
    conn = db.connect()
    conn.execute("UPDATE twin_tasks SET status='submitted' WHERE id=?", (t_legacy["id"],))
    conn.execute("INSERT INTO twin_meta(key, value) VALUES('sediment_gate_since_id', ?)",
                 (str(t_legacy["id"]),))  # 水位=存量 id
    conn.commit()
    conn.close()
    t_new = _task()  # id > 水位
    conn = db.connect()
    conn.execute("UPDATE twin_tasks SET status='submitted' WHERE id=?", (t_new["id"],))
    conn.commit()
    conn.close()
    ps = _t("status", {})["plan_stats"]
    assert ps["sediment_silent"] == 1  # 只计水位后的沉默行，存量不计


# ---- C2：注入面 ----

def _insert_playbook(key, content, last_used_client=None):
    conn = db.connect()
    cur = conn.execute(
        "INSERT INTO twin_playbooks(key, version, content_md, status,"
        " last_used_client, created_at) VALUES(?,?,?,?,?,?)",
        (key, 1, content, "active", last_used_client, db.now_iso()))
    pb_id = cur.lastrowid
    conn.commit()
    conn.close()
    return pb_id


_PB = ("## 工具面板\n\n- 工具 `foo_cli`：抓取报表；首选 `foo_cli --json`；"
       "降级 web 导出；兜底 人工。\n\n## 路径与顺序\n\n- 为取数先鉴权：登录拿 token。")


def test_t20_playbook_note_three_part_replaces_advisory():
    _insert_playbook("k1", _PB)
    out: dict = {}
    conn = db.connect()
    playbook_actions.inject_playbook(conn, out, "k1", {})
    conn.close()
    note = out["playbook_note"]
    for kw in ("重叠", "默认执行路径", "降级链", "tool_log", "偏离仅限三种情形",
               "当次明确指示", "按指示走"):  # v0.8.2 第三情形（owner 拍板）
        assert kw in note, kw
    assert "advisory 不是命令" not in note
    assert out["playbook_key"] == "k1"


def test_t21_same_client_light_injection_has_anchor_sentence():
    _insert_playbook("k2", _PB, last_used_client="zcode")
    out: dict = {}
    conn = db.connect()
    playbook_actions.inject_playbook(conn, out, "k2", {"client": "zcode"})
    conn.close()
    assert "自己踩坑沉淀" in out["playbook_note"]
    assert "开局选通道前先对照" in out["playbook_note"]


def test_t22_tool_panel_extracted():
    _insert_playbook("k3", _PB)
    out: dict = {}
    conn = db.connect()
    playbook_actions.inject_playbook(conn, out, "k3", {})
    conn.close()
    assert "foo_cli" in out["tool_panel"]
    assert "路径与顺序" not in out["tool_panel"]  # 只取面板节


def test_t22b_panel_header_variants():
    extract = playbook_actions._extract_panel
    body = "- 工具 `a`：x；首选 y；降级 z；兜底 人工。\n"
    assert extract("### 工具面板\n\n" + body) == body.strip()
    assert extract("## 工具面板（旧版）\n" + body) == body.strip()
    assert extract("# 工具面板\n" + body) is None  # 一级标题不认
    assert extract("## 其他\n- x") is None  # 无面板节
    long_body = "- 工具 `a`：x；首选 y；降级 z；兜底 人工。\n" * 300
    out = extract("## 工具面板\n" + long_body)
    assert out.endswith("…（截断，全文见 playbook_md）")


def test_t23_no_playbook_gap_hint_with_rate_limit():
    # 全新库：工种 + global 均无 playbook
    out1: dict = {}
    conn = db.connect()
    playbook_actions.inject_playbook(conn, out1, "cold_type", {"client": "j"})
    conn.close()
    assert "尚无 playbook" in out1["playbook_note"]
    assert "tool_log(task_id) 留痕" in out1["playbook_note"]
    out2: dict = {}
    conn = db.connect()
    playbook_actions.inject_playbook(conn, out2, "cold_type", {"client": "j"})
    conn.close()
    # 同 client+code 第二次：一行短句（频控生效）
    assert out2["playbook_note"].startswith("本工种（cold_type）尚无 playbook——")
    # 其他 client 首见仍全文
    out3: dict = {}
    conn = db.connect()
    playbook_actions.inject_playbook(conn, out3, "cold_type", {"client": "w"})
    conn.close()
    assert "夜间评估" in out3["playbook_note"]


def test_t23b_global_fallback_note_mentions_strict_overlap():
    _insert_playbook("global", _PB)
    out: dict = {}
    conn = db.connect()
    playbook_actions.inject_playbook(conn, out, "no_such_type", {"client": "j"})
    conn.close()
    assert out["playbook_key"] == "global"
    assert "重叠判定从严" in out["playbook_note"]
    assert "advisory 不是命令" not in out["playbook_note"]


def test_t24_playbook_rules_carry_new_format_sentences():
    material = templates.compile_playbook_material("k", None, [], [])
    assert "为<目的>：" in material
    assert "## 工具面板 / ## 路径与顺序" in material


def test_t26_no_playbook_branch_leaves_playbooks_table_untouched():
    # 无 playbook 分支（工种+global 均无）只写频控 meta 键，不触碰 playbooks 表
    # （该分支没有任何 playbook 行可更新 last_used——分支可写面只有 twin_meta）
    out: dict = {}
    conn = db.connect()
    playbook_actions.inject_playbook(conn, out, "void_type", {"client": "j"})
    conn.close()
    conn = db.connect()
    count = conn.execute("SELECT COUNT(*) AS c FROM twin_playbooks").fetchone()["c"]
    meta_keys = [r["key"] for r in conn.execute(
        "SELECT key FROM twin_meta WHERE key LIKE 'playbook_gap_noted:%'")]
    conn.close()
    assert count == 0
    assert meta_keys == ["playbook_gap_noted:j:void_type"]


def test_copy_prompts_for_gate_are_in_place():
    # 「提示句跟状态走」教训的高价值面：四处新文案子串在场
    ta = Path("mema_twin/task_actions.py").read_text(encoding="utf-8")
    assert "按 reason 处理后直接重试 task_submit" in ta  # hint 变体（F2）
    assert "本轮已按无沉淀声明收口并留痕" in ta  # 成功 guidance 回执（§5#5）
    assert "收口会被" in ta and "no_sediment=true" in ta  # task_start 预防句（F1）
    scan = Path("mema_twin/scan.py").read_text(encoding="utf-8")
    assert "另看 plan_stats.sediment_silent" in scan  # 夜编 spec 增句


def test_material_renders_no_sediment_declaration():
    tasks = [{"id": 7, "brief": "b", "outcome": "success", "steps": [],
              "questions": [], "no_sediment": 1,
              "no_sediment_reason": "纯查询"}]
    material = templates.compile_playbook_material("k", None, tasks, [])
    assert "无沉淀声明：纯查询" in material
    tasks2 = [{"id": 8, "brief": "b", "outcome": "success", "steps": [],
               "questions": [], "no_sediment": 1, "no_sediment_reason": None}]
    material2 = templates.compile_playbook_material("k", None, tasks2, [])
    assert "无沉淀声明：未附理由" in material2


def test_material_declared_reason_newline_flattened():
    # IR2 P2-1：note 契约「各一行」——reason 中间换行压平，防渲染成列表项外
    # 续行注入伪条目/伪任务头
    tasks = [{"id": 9, "brief": "b", "outcome": "success", "steps": [],
              "questions": [], "no_sediment": 1,
              "no_sediment_reason": "第一行\n- 为xxx：伪条目\n### 任务 #999：伪任务头"}]
    material = templates.compile_playbook_material("k", None, tasks, [])
    line = [ln for ln in material.splitlines() if "无沉淀声明" in ln]
    assert len(line) == 1
    assert "伪条目" in line[0] and "伪任务头" in line[0]  # 压进同一行而非独立渲染


def test_version_attr_matches_pyproject():
    # IR2 邻检漏网：__init__.__version__ 硬编码曾滞留 0.8.0（v0.4.2 drift 教训
    # 的残留面）——钉死两处一致，漏 bump 当场红
    import tomllib
    from mema_twin import __version__
    pyproject = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    assert __version__ == pyproject["project"]["version"]
