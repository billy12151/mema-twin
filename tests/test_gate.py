"""v0.3.7 验证门（瘦身版）：G1/G2 拦 scheduled、G3/G4 只警告、空转阻尼、
nightly_reject 计数生命周期、零副作用。"""
import datetime as _dt
import json

import pytest

from mema_twin import db, flow, server, templates


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMA_TWIN_DB_PATH", str(tmp_path / "twin.sqlite3"))
    monkeypatch.setenv("MEMA_TWIN_PROMPTS_DIR", str(tmp_path / "prompts"))
    monkeypatch.setenv("MEMA_TWIN_DELIVERABLES_DIR", str(tmp_path / "deliverables"))
    flow._schema_ready.clear()
    flow.ensure_schema()
    yield
    flow._todos_by_session.clear()


GOOD_MD = "# 整体风格\n\n- 规则一\n\n## 前置确认清单\n\n- 问题一\n"


def _mk_uncompiled(mids, code="work_report", audience="leadership"):
    conn = db.connect()
    dims = {"work_type": {"ok": True, "code": code, "raw": "周报"},
            "audience": {"ok": True, "code": audience, "raw": "高层"},
            "purpose": {"ok": True, "code": "sync_info", "raw": "同步"}}
    for mid in mids:
        db.record_evidence(conn, mid, dims)
    conn.close()


# ---- G1/G2：scheduled 拦截（唯一 blocking 通道）----

def test_scheduled_material_echo_blocked():
    bad = "# 标题\n\n## 编译规则\n- 复述素材包\n"
    r = server._twin_impl("submit", {"work_type": "周报", "prompt_md": bad,
                               "origin": "scheduled", "source_memory_ids": []})
    assert r["ok"] is False and r["error"] == "validation_failed"
    assert any(v["check"] == "material_echo" for v in r["violations"])
    assert "nightly_rejected" in r["hint"]  # 计数通道在提示里
    # 未落版 + nightly_reject 已记
    assert server._twin_impl("status", {})["prompts"] == []
    s = server._twin_impl("status", {})
    assert s["nightly_rejected"][0]["work_type"] == "work_report"
    assert s["nightly_rejected"][0]["count"] == 1
    assert s["nightly_rejected"][0]["last_check"] == "material_echo"


def test_scheduled_no_headings_blocked():
    r = server._twin_impl("submit", {"work_type": "周报", "prompt_md": "没有标题的纯文本稿",
                               "origin": "scheduled", "source_memory_ids": []})
    assert r["ok"] is False and r["error"] == "validation_failed"
    assert any(v["check"] == "no_headings" for v in r["violations"])


def test_rejected_submit_no_side_effects():
    """submit 被拒零副作用：active 未变、证据未消耗；v0.6.1 起提醒判据与提交
    无关（积压驱动），被拒不改变提醒状态。"""
    from mema_twin import scan, db as _db
    # 造超窗积压（老 uncompiled 证据）
    conn = _db.connect()
    old = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=4)
           ).replace(microsecond=0).isoformat()
    conn.execute(
        "INSERT INTO twin_evidence(memory_id, work_type, work_type_raw, content,"
        " created_at) VALUES(900001, 'work_report', '周报', '待编译正文', ?)", (old,))
    conn.commit()
    conn.close()
    assert scan.scan_notice() is not None
    r = server._twin_impl("submit", {"work_type": "周报", "prompt_md": "无标题稿",
                               "origin": "scheduled", "source_memory_ids": []})
    assert r["ok"] is False
    flow.delete_meta(scan.SCAN_NOTICE_SHOWN_KEY)  # 重置 v0.4.3 抑制盖章，模拟 3 天后
    assert scan.scan_notice() is not None  # 积压仍在（被拒不消化）→ 持续提醒
    assert flow.get_meta("persona_origin:work_report:1") is None
    conn = _db.connect()
    conn.execute("DELETE FROM twin_evidence WHERE memory_id=900001")
    conn.commit()
    conn.close()


def test_g1_selflock_downgrades_when_active_carries_marker():
    _mk_uncompiled([611])
    v1 = "# 风格\n\n## 编译规则（反面示例，勿照抄分区）\n\n- 命名规则\n"
    r1 = server._twin_impl("submit", {"work_type": "周报", "prompt_md": v1, "model": "m"})
    # 交互式首版：echo 是违规但只警告（用户治理优先），落版成功
    assert r1["ok"] and any("素材回声" in w for w in r1["warnings"])
    v2 = "# 风格\n\n## 编译规则（反面示例，勿照抄分区）\n\n- 命名规则（沿袭 v1）\n"
    r2 = server._twin_impl("submit", {"work_type": "周报", "prompt_md": v2,
                                "origin": "scheduled", "source_memory_ids": [611]})
    # active 已含同标记：新稿沿袭降级为警告，scheduled 不再被拦（自锁守卫）
    assert r2["ok"] and any("沿袭旧版" in w for w in r2.get("warnings", []))
    # active 干净 + 新稿带标记 → 照拦
    _mk_uncompiled([612])
    server._twin_impl("submit", {"work_type": "PPT", "prompt_md": "# 干净版\n\n- 规则\n",
                           "model": "m"})
    r3 = server._twin_impl("submit", {"work_type": "PPT",
                                "prompt_md": "# 干净版\n\n## 编译规则\n- 复述\n",
                                "origin": "scheduled", "source_memory_ids": [612]})
    assert r3["ok"] is False and r3["error"] == "validation_failed"


def test_g1_level_rewrite_detected():
    r = server._twin_impl("submit", {"work_type": "周报",
                               "prompt_md": "# 标题\n\n# 编译规则\n- 复述\n",
                               "origin": "scheduled", "source_memory_ids": []})
    assert r["ok"] is False
    assert any(v["check"] == "material_echo" for v in r["violations"])


# ---- G3/G4：只警告不拦（期望集 = 在世证据全量）----

def test_g3_warning_alive_semantics():
    # v1 吸收 601；新增 603 后夜间只报 [603]（漏 601）：过阻尼（603 是新证据），
    # 落版 + G3 全量口径警告（601 在世但未进本版）
    _mk_uncompiled([601])
    server._twin_impl("submit", {"work_type": "周报", "prompt_md": GOOD_MD,
                           "model": "m", "source_memory_ids": [601]})
    _mk_uncompiled([603])
    r = server._twin_impl("submit", {"work_type": "周报", "prompt_md": GOOD_MD,
                               "origin": "scheduled", "source_memory_ids": [603]})
    assert r["ok"]  # 不拦
    assert any("1 条在世证据未被本版吸收" in w and "601" in w
               for w in r.get("warnings", []))
    w = next(w for w in r["warnings"] if "在世证据" in w)
    assert "漏列" in w and "新写入" in w


def test_g4_warning_not_blocking():
    _mk_uncompiled([701, 702])
    r = server._twin_impl("submit", {"work_type": "aud-leadership",
                               "prompt_md": "# 画像\n\n口径\n",
                               "origin": "scheduled", "source_memory_ids": [701]})
    assert r["ok"] and r["derived"] is True
    assert any("共 2 条证据" in w for w in r.get("warnings", []))


def test_manual_violations_warn_not_block():
    bad = "# 标题\n\n## 编译规则\n- 复述\n"
    r = server._twin_impl("submit", {"work_type": "周报", "prompt_md": bad,
                               "source_memory_ids": []})
    assert r["ok"] is True
    assert any("验证门" in w and "素材" in w for w in r["warnings"])
    assert all(isinstance(w, str) for w in r["warnings"])


# ---- 空转阻尼 ----

def test_damping_rejects_no_new_evidence():
    _mk_uncompiled([711])
    server._twin_impl("submit", {"work_type": "周报", "prompt_md": GOOD_MD,
                           "model": "m", "source_memory_ids": [711]})
    # 夜间重提同样的 id 集合：无新证据 → 拒绝空转落版
    r = server._twin_impl("submit", {"work_type": "周报", "prompt_md": GOOD_MD,
                               "origin": "scheduled", "source_memory_ids": [711]})
    assert r["ok"] is False and r["error"] == "no_new_evidence"
    s = server._twin_impl("status", {})
    assert s["nightly_rejected"][0]["last_check"] == "no_new_evidence"
    assert s["prompts"][0]["active"] == 1  # 版本号没空转


def test_damping_allows_new_evidence_and_stale():
    _mk_uncompiled([721])
    server._twin_impl("submit", {"work_type": "周报", "prompt_md": GOOD_MD,
                           "model": "m", "source_memory_ids": [721]})
    # 新证据进集合 → 放行
    _mk_uncompiled([722])
    r = server._twin_impl("submit", {"work_type": "周报", "prompt_md": GOOD_MD,
                               "origin": "scheduled", "source_memory_ids": [721, 722]})
    assert r["ok"] and r["version"] == 2
    # 空 source_ids ⊆ 旧集合 → 阻尼拒绝
    r3 = server._twin_impl("submit", {"work_type": "周报", "prompt_md": GOOD_MD,
                                "origin": "scheduled", "source_memory_ids": []})
    assert r3["ok"] is False and r3["error"] == "no_new_evidence"
    # 同集合但 persona_stale 在场（条款作废待重编）→ 放行
    flow.set_meta("persona_stale:work_report", json.dumps({"at": "t", "voided": [721]}))
    r2 = server._twin_impl("submit", {"work_type": "周报", "prompt_md": GOOD_MD,
                                "origin": "scheduled", "source_memory_ids": [721, 722]})
    assert r2["ok"] and r2["version"] == 3


# ---- nightly_reject 生命周期 ----

def test_nightly_reject_clears_on_success():
    server._twin_impl("submit", {"work_type": "周报", "prompt_md": "无标题稿",
                           "origin": "scheduled", "source_memory_ids": []})
    server._twin_impl("submit", {"work_type": "周报", "prompt_md": "仍是无标题稿",
                           "origin": "scheduled", "source_memory_ids": []})
    s = server._twin_impl("status", {})
    assert s["nightly_rejected"][0]["count"] == 2
    # 人工重出成功 → 计数清
    r = server._twin_impl("submit", {"work_type": "周报", "prompt_md": GOOD_MD, "model": "m"})
    assert r["ok"]
    assert flow.get_meta("nightly_reject:work_report") is None
    assert "nightly_rejected" not in server._twin_impl("status", {})


def test_nightly_reject_dirty_meta_tolerated():
    flow.set_meta("nightly_reject:work_report", "not-json")
    server._twin_impl("submit", {"work_type": "周报", "prompt_md": "无标题稿",
                           "origin": "scheduled", "source_memory_ids": []})
    s = server._twin_impl("status", {})
    assert s["nightly_rejected"][0]["count"] == 1  # 脏值按 0 起数，不打穿


# ---- 素材标记守卫 ----

def test_material_markers_drift_guard():
    """G1 标记漂移守卫：类型 + 受众 + 项目三种素材包合起来覆盖全部标记——
    模板改字而 MATERIAL_MARKERS 不同步会直接红，防止门静默失效。
    （v0.5.0 起取材本地化，无 mema find 需 stub。）
    v0.8.0：glb 个人偏好素材包只含标题/编译规则/旧版本/全部偏好证据/已作废条款
    五类标记（无受众两节），单独断言其子集。
    v0.9（IR1 对抗 P1-1）：项目素材包纳入守卫——项目标题/「该项目全部证据」两
    标记曾被第二份旧 marker 定义块遮蔽，G1 对项目素材回声部分失明。"""
    m1 = server._twin_impl("compile", {"work_type": "周报"})
    m2 = server._twin_impl("compile", {"work_type": "aud-leadership"})
    m3 = server._twin_impl("compile", {"work_type": "glb"})
    assert m1["ok"] and m2["ok"] and m3["ok"]
    combined = m1["material"] + m2["material"] + m3["material"]
    # v0.9：项目两标记由 test_material_markers_drift_guard_project 单独钉
    #（项目素材包需先建档，不混进本守卫的 combined）
    project_markers = ("mema-twin 项目规矩素材包", "## 该项目全部证据")
    for marker in templates.MATERIAL_MARKERS:
        if marker in project_markers:
            continue
        assert marker in combined, marker
    for marker in ("mema-twin 个人偏好素材包", "## 编译规则", "## 旧版本 prompt",
                   "## 全部偏好证据", "## 已作废条款"):
        assert marker in m3["material"], marker
    assert "个人产出偏好（缺省底色" in m3["material"]  # 让位头进了编译规则


def test_material_markers_drift_guard_project():
    """v0.9 项目素材包单独守卫（IR1 对抗 P1-1：两个项目标记曾被旧定义块
    遮蔽出生效集——本测试直接钉「生效集含项目标记且出现在项目素材包」）。"""
    assert "mema-twin 项目规矩素材包" in templates.MATERIAL_TITLE_MARKERS
    assert "该项目全部证据" in templates.MATERIAL_SECTION_MARKERS
    # 建项目+写一条证据 → compile → 素材包含两个项目标记
    from mema_twin import db
    r = server._twin_impl("write", {"content": "占位", "work_type": "work_report",
                                    "audience": "高层", "purpose": "同步"})
    ticket = server._twin_impl(
        "write", {"content": "临时", "scope": "project", "project": "守卫项目"})
    assert not ticket["ok"]
    pid = ticket["fields"]["project"]["pending_id"]
    c = server._twin_impl("resolve", {"pending_id": pid, "decision": "canonicalize",
                                      "new_type": {"code": "guard_p", "zh": "守卫项目",
                                                   "description": "漂移守卫用项目"}})
    assert c["ok"], c
    server._twin_impl("write", {"content": "规矩条目", "scope": "project",
                                "project": "guard_p"})
    m = server._twin_impl("compile", {"work_type": "proj-guard_p"})
    assert m["ok"], m
    assert "mema-twin 项目规矩素材包" in m["material"]
    assert "## 该项目全部证据" in m["material"]
    assert "## 编译规则" in m["material"]


# ---- 对账与去重（评审轮2 P1-1）----

def test_foreign_ids_rejected_for_scheduled():
    _mk_uncompiled([631])
    server._twin_impl("submit", {"work_type": "周报", "prompt_md": GOOD_MD,
                                 "model": "m", "source_memory_ids": [631]})
    _mk_uncompiled([632])
    r = server._twin_impl("submit", {"work_type": "周报", "prompt_md": GOOD_MD,
                                     "origin": "scheduled",
                                     "source_memory_ids": [631, 632, 999]})
    assert r["ok"] is False and r["error"] == "validation_failed"
    assert r["violations"][0]["check"] == "foreign_ids" and "999" in r["violations"][0]["detail"]
    assert server._twin_impl("status", {})["prompts"][0]["active"] == 1  # 未落版


def test_foreign_ids_stripped_for_interactive():
    _mk_uncompiled([641])
    r = server._twin_impl("submit", {"work_type": "周报", "prompt_md": GOOD_MD,
                                     "model": "m", "source_memory_ids": [641, 888, 641]})
    assert r["ok"] and r["source_count"] == 1  # 多余剔除 + 去重
    assert any("已剔除" in w and "888" in w for w in r["warnings"])
    assert any("去重剔除 1 个重复" in w for w in r["warnings"])


def test_g2_accepts_no_space_chinese_heading():
    """评审轮2 P2-3：中文输出「##标题」无空格也认（与 G1 行首口径对齐），不再误拦。"""
    r = server._twin_impl("submit", {"work_type": "周报",
                                     "prompt_md": "#整体风格\n\n- 规则\n",
                                     "origin": "scheduled", "source_memory_ids": []})
    assert r["ok"] is True  # 首版无 active，空转阻尼不适用；标题被认出 → 落版
    assert "no_headings" not in json.dumps(r.get("violations", []))
