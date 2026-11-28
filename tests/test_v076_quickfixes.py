"""v0.7.6 WS1 快赢修复包 + WS-A 顺带加固（实施方案 §WS1/§WS-A 验收）。

覆盖：1a 工具 description 键名 / 1b 频控三通道独立 / 1d 清章措辞 / 1e SKILL
版本戳防回归 / 1f void not_found 指路 / 1g aud- 未知码 taxonomy 指路（四处）/
WS-A 病态 TEXT version 行降级（status/create_version/rollback）与 twin_tasks
迁移环 duplicate-column 守卫（守卫体与既有两环逐字同款，竞窗路径不易单测，
以代码评审 + 同款先例佐证）。
"""
import re
from pathlib import Path

from mema_twin import db, server, store, templates


def _t(action, data=None):
    return server._twin_impl(action, data)


# ---- 1a 工具 description 键名 ----

def test_tool_description_points_to_source_ids_suggested():
    src = Path(db.PROJECT_ROOT / "mema_twin" / "server.py").read_text(encoding="utf-8")
    assert "evidence_ids 供 submit 复制" not in src  # 误导句式全仓唯一，已除
    assert "source_ids_suggested 供 submit 复制" in src


# ---- 1b 频控三通道独立 ----

def _write_and_start(client):
    _t("write", {"content": "偏好一", "work_type": "周报", "audience": "高层",
                 "purpose": "同步", "client": client})
    return _t("task_start", {"brief": "b", "work_type": "周报", "audience": "高层",
                             "purpose": "同步", "client": client})


def test_channel_isolated_task_start_after_compile():
    """compile 先行不吞 task_start 首次建档 guidance（N2 运行时复现的 bug）。"""
    c = "ch-n2a"
    _t("compile", {"work_type": "work_report", "client": c})
    r = _write_and_start(c)
    assert r["ok"] and "guidance" in r
    r2 = _t("task_start", {"brief": "b2", "work_type": "周报", "audience": "高层",
                           "purpose": "同步", "client": c})
    assert "guidance" not in r2  # 同通道第二次起省略（键缺席即否）


def test_channel_isolated_compile_note_after_task_start():
    """task_start 先行不吞 compile 素材包首次 note。"""
    c = "ch-n2b"
    _write_and_start(c)
    r = _t("compile", {"work_type": "work_report", "client": c})
    assert r["note"] == templates.STRONG_MODEL_NOTE
    r2 = _t("compile", {"work_type": "work_report", "client": c})
    assert "note" not in r2


# ---- 1d 清章措辞（五处） + 1e 版本戳防回归 ----

def test_notice_wording_and_skill_stamps():
    root = db.PROJECT_ROOT
    assert "积压全部消化" in (root / "mema_twin" / "scan.py").read_text(encoding="utf-8")
    assert "积压全部消化" in (root / "mema_twin" / "server.py").read_text(encoding="utf-8")
    version = re.search(r'(?m)^version\s*=\s*"([^"]+)"',
                        (root / "pyproject.toml").read_text()).group(1)
    for rel in ("skill/SKILL.md", "skill-governance/SKILL.md"):
        text = (root / rel).read_text(encoding="utf-8")
        assert f"对齐服务端 **v{version}**" in text, rel  # 戳随 bump 强制跟随
        assert "积压全部消化" in text, rel


# ---- 1f / 1g 报错自救指路 ----

def test_void_not_found_carries_evidence_hint():
    r = _t("void", {"memory_id": 99999999})
    assert r["ok"] is False
    assert "evidence" in r["reason"]  # help 承诺的自救通道断在报错里（N4）


def test_aud_unknown_carries_taxonomy_hint_all_four():
    cases = (
        ("compile", {"work_type": "aud-nonexist"}),
        ("submit", {"work_type": "aud-nonexist", "prompt_md": "x",
                    "source_memory_ids": []}),
        ("rollback", {"work_type": "aud-nonexist", "version": 1}),
        ("get", {"work_type": "aud-nonexist"}),
    )
    for action, data in cases:
        r = _t(action, dict(data))
        assert r["ok"] is False, action
        assert "taxonomy" in r["reason"] and "audience" in r["reason"], action


# ---- WS-A 病态 TEXT version 行降级 ----

def _insert_version_row(conn, code, version, status):
    ts = db.now_iso()
    conn.execute(
        "INSERT INTO twin_prompt_versions"
        "(work_type, version, prompt_md, source_memory_ids, model, status,"
        " evidence_count, created_at, activated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (code, version, "正文", "[]", "", status, 0, ts, ts))
    conn.commit()


def test_status_survives_pathological_text_version():
    """单行腐化（TEXT version）不得瘫痪整库 status（WS-A，R2-乙已实证旧码炸）。"""
    conn = db.connect()
    _insert_version_row(conn, "buggy_code", "abc", "retired")
    _insert_version_row(conn, "buggy_code", 1, "retired")
    conn.close()
    r = _t("status", {})
    assert r["ok"]  # 旧行号 pref_actions.py:487 在此 TypeError
    row = next(p for p in r["prompts"] if p["work_type"] == "buggy_code")
    assert row["versions"][0]["version"] == 1  # 病态行不参与比较


def test_create_version_ignores_pathological_version():
    conn = db.connect()
    _insert_version_row(conn, "work_report", "abc", "retired")
    rec = store.create_version(conn, "work_report", "# 正文", [1], "test")
    conn.close()
    assert rec["version"] == 1  # 病态行不计入基线（撞号由重试环兜底）


def test_rollback_avail_and_prev_skip_pathological_version():
    conn = db.connect()
    _insert_version_row(conn, "work_report", "abc", "retired")
    _insert_version_row(conn, "work_report", 1, "retired")
    _insert_version_row(conn, "work_report", 2, "active")
    conn.close()
    r = _t("rollback", {"work_type": "work_report"})  # 回上一版
    assert r["ok"] and r["version"] == 1  # TEXT 行在 DESC 序居前，须被跳过
    r2 = _t("rollback", {"work_type": "work_report", "version": 9})
    assert r2["ok"] is False and "1" in r2["reason"]  # 可用列表不含病态行且不炸
