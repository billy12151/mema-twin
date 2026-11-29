"""F4 同域 fallback（v0.4.5 #956 拍板 → v0.8.0 Q4 owner 拍板收窄）。

v0.8.0 Q4：有证据档的 donor 全文垫底已删（「没编译也不该拿域垫底模板，就把没
编译成 persona 的那几条规则整体给出来」——证据原文 persona_supplement + 个人
偏好层承担格式缺省）。本文件现钉两件事：
① 零证据档指针的 donor **选择逻辑**（成熟度/tiebreak/void 翻转/custom 域/病态
  行跳过——选择逻辑从全文档迁移到指针档，回归面不变）；
② 有证据档不再注 donor 全文（supplement + glb 承担）。

同域样例（taxonomy 内置）：记录与同步：work_report / meeting_minutes / comm_copy…
"""
import pytest

from mema_twin import db, flow, server, store, task_actions


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMA_TWIN_DB_PATH", str(tmp_path / "twin.sqlite3"))
    monkeypatch.setenv("MEMA_TWIN_PROMPTS_DIR", str(tmp_path / "prompts"))
    monkeypatch.setenv("MEMA_TWIN_DELIVERABLES_DIR", str(tmp_path / "deliverables"))
    flow._schema_ready.clear()
    flow.ensure_schema()
    yield tmp_path
    flow._todos_by_session.clear()


def _mk_persona(env, code, version, md=None):
    conn = db.connect()
    try:
        conn.execute(
            "INSERT INTO twin_prompt_versions"
            "(work_type, version, prompt_md, source_memory_ids, model, status,"
            " evidence_count, created_at, activated_at)"
            " VALUES(?,?,?,?,'test','active',?,?,?)",
            (code, version, md or f"# {code} v{version}\n正文", "[]", version,
             flow.db.now_iso(), flow.db.now_iso()))
        conn.commit()
    finally:
        conn.close()


_mid = [90000]


def _mk_evidence(env, code, n, status="uncompiled"):
    conn = db.connect()
    try:
        for i in range(n):
            _mid[0] += 1
            conn.execute(
                "INSERT INTO twin_evidence"
                "(memory_id, work_type, work_type_raw, subject, status, created_at,"
                " content) VALUES(?,?,?,?,?,?,?)",
                (_mid[0], code, code, f"s{i}", status, db.now_iso(),
                 f"偏好正文 s{i}"))
        conn.commit()
    finally:
        conn.close()


def _start(code):
    return server._twin_impl("task_start", {"brief": "B", "work_type": code})


# ---- 零证据档：指针 + donor 选择逻辑（v0.8.0 后唯一档）----

def test_zero_evidence_pointer_picks_most_mature(env):
    _mk_persona(env, "work_report", 1, md="# work_report v1\nA")
    _mk_persona(env, "meeting_minutes", 3, md="# meeting_minutes v3\nB")
    _mk_evidence(env, "work_report", 5)
    _mk_evidence(env, "meeting_minutes", 2)
    r = _start("comm_copy")  # 记录与同步，零证据 → 指针
    assert r["ok"]
    assert r["fallback_pointer"]["work_type"] == "work_report"  # 活证据多者
    assert r["fallback_pointer"]["version"] == 1
    assert "个人偏好层" in r["fallback_persona_note"]  # Q4：格式缺省指向个人偏好层
    assert "get" in r["fallback_persona_note"]  # 指针自足


def test_own_persona_present_no_fallback(env):
    _mk_persona(env, "work_report", 2)
    _mk_persona(env, "meeting_minutes", 1)
    r = _start("work_report")
    assert r["ok"] and "fallback_pointer" not in r  # 专属在场=自动退出


def test_other_domain_only_no_fallback(env):
    _mk_persona(env, "product_doc", 1)  # 规格与执行
    r = _start("comm_copy")  # 记录与同步
    assert r["ok"] and "fallback_pointer" not in r
    assert "hint" in r  # 原样回退 hint


def test_custom_code_empty_domain_no_fallback_borrow(env):
    conn = db.connect()
    try:
        conn.execute(
            "INSERT INTO twin_types(type_kind, code, label_zh, label_en, domain,"
            " aliases, is_custom, status, created_at)"
            " VALUES('work_type','my_custom','自定义','my','',?,'1','active',?)",
            ("[]", db.now_iso()))
        conn.commit()
    finally:
        conn.close()
    _mk_persona(env, "work_report", 1)
    r = _start("my_custom")
    assert r["ok"] and "fallback_pointer" not in r  # domain 空：不借入


def test_custom_code_with_domain_lends_out(env):
    # is_custom=1 + domain 非空 → 可借出（按 domain 判，不做 is_custom 过滤）
    conn = db.connect()
    try:
        conn.execute(
            "INSERT INTO twin_types(type_kind, code, label_zh, label_en, domain,"
            " aliases, is_custom, status, created_at)"
            " VALUES('work_type','my_rpt','自定义汇报','my','记录与同步',?,'1','active',?)",
            ("[]", db.now_iso()))
        conn.commit()
    finally:
        conn.close()
    _mk_persona(env, "my_rpt", 1, md="# my_rpt\nX")
    _mk_evidence(env, "my_rpt", 3)
    r = _start("comm_copy")  # 零证据 → 指针指向 my_rpt
    assert r["ok"] and r["fallback_pointer"]["work_type"] == "my_rpt"


def test_aud_profile_not_a_candidate(env):
    _mk_persona(env, "aud-leadership", 1)  # 受众画像伪类型
    r = _start("comm_copy")
    assert r["ok"] and "fallback_pointer" not in r


def test_void_evidence_excluded_flips_donor(env):
    _mk_persona(env, "work_report", 1)
    _mk_persona(env, "meeting_minutes", 1)
    _mk_evidence(env, "work_report", 3)
    _mk_evidence(env, "meeting_minutes", 2)
    r1 = _start("comm_copy")
    assert r1["fallback_pointer"]["work_type"] == "work_report"
    conn = db.connect()
    try:
        conn.execute(
            "UPDATE twin_evidence SET status='void' WHERE work_type='work_report'")
        conn.commit()
    finally:
        conn.close()
    r2 = _start("comm_copy")
    assert r2["fallback_pointer"]["work_type"] == "meeting_minutes"  # void 不计，翻转


def test_tiebreak_version_then_code(env):
    _mk_persona(env, "work_report", 2)
    _mk_persona(env, "meeting_minutes", 2)
    _mk_evidence(env, "work_report", 4)
    _mk_evidence(env, "meeting_minutes", 4)
    r = _start("comm_copy")
    # 证据数并列(4=4)、版本并列(2=2) → code 字典序最大 work_report
    assert r["fallback_pointer"]["work_type"] == "work_report"


def test_tiebreak_version_higher_wins(env):
    _mk_persona(env, "work_report", 1)
    _mk_persona(env, "meeting_minutes", 9)
    _mk_evidence(env, "work_report", 4)
    _mk_evidence(env, "meeting_minutes", 4)
    r = _start("comm_copy")
    assert r["fallback_pointer"]["work_type"] == "meeting_minutes"  # 版本高者


def test_resume_symmetric_pointer(env):
    t = flow.insert_task(brief="T", status="planning", dims={
        "work_type": {"ok": True, "kind": "work_type", "raw": "邮件文案",
                      "code": "comm_copy", "label_zh": "邮件与沟通文案",
                      "matched_by": "exact_or_alias"}})
    _mk_persona(env, "work_report", 1, md="# work_report v1\nresume-ref")
    _mk_evidence(env, "work_report", 2)
    r = server._twin_impl("task_resume", {"task_id": t["id"]})
    assert r["ok"]
    assert r["fallback_pointer"]["work_type"] == "work_report"  # resume 对称
    assert "global_rules_md" not in r  # glb 无编译版时不注（test_v080 盖有版形态）


def test_have_version_does_not_shortcut_pointer(env):
    _mk_persona(env, "work_report", 1)
    _mk_evidence(env, "work_report", 1)
    r = server._twin_impl("task_start", {
        "brief": "B", "work_type": "comm_copy", "have_persona_version": 7})
    assert r["ok"] and "fallback_pointer" in r  # persona 申报不作用于 fallback


def test_candidate_missing_twin_types_row_falls_back_to_taxonomy(env):
    # 老库版本新增码缺行：双源回落 taxonomy 取 domain（方案评审 P2-5）
    conn = db.connect()
    try:
        conn.execute("DELETE FROM twin_types WHERE code='work_report'")
        conn.commit()
    finally:
        conn.close()
    _mk_persona(env, "work_report", 1)
    _mk_evidence(env, "work_report", 1)
    r = _start("comm_copy")
    assert r["ok"] and r["fallback_pointer"]["work_type"] == "work_report"


def test_donor_single_snapshot_no_second_read(env):
    # 指针 = 候选 SELECT 快照（P3-1：不二次读库，无并发换版错位面）
    _mk_persona(env, "work_report", 1, md="# snapshot\ndonor text")
    _mk_evidence(env, "work_report", 1)
    ptr = task_actions._fallback_payload("comm_copy")
    assert ptr["fallback_pointer"]["work_type"] == "work_report"
    assert ptr["fallback_pointer"]["version"] == 1
    # 快照后再改库不影响已返回的注入物
    conn = db.connect()
    try:
        conn.execute(
            "UPDATE twin_prompt_versions SET prompt_md='# changed' "
            "WHERE work_type='work_report'")
        conn.commit()
    finally:
        conn.close()
    assert ptr["fallback_pointer"]["version"] == 1


# ---- v0.8.0 Q4：有证据档不再注 donor 全文 ----

def test_has_evidence_no_donor_full_text(env):
    """Q4（owner 拍板）：有证据无 persona → 证据原文 persona_supplement +
    个人偏好层，不再注 donor 全文。"""
    _mk_persona(env, "work_report", 1, md="# work_report v1\nA")
    _mk_evidence(env, "work_report", 5)
    _mk_evidence(env, "comm_copy", 1)
    r = _start("comm_copy")
    assert r["ok"]
    assert "fallback_persona_md" not in r  # donor 全文已删
    assert "fallback_from" not in r
    assert "persona_supplement" in r  # 证据原文承担
    assert "global_rules_md" not in r  # glb 无编译版时不注（测试库无 glb 版）


def test_supplement_coexists_no_donor(env, monkeypatch):
    # P3-4 原回归（增补与 fallback 共存）在 Q4 后转为：elif 分支只有增补、无 donor
    monkeypatch.setattr(task_actions, "_supplement_payload",
                        lambda code, persona, client=None: {
                            "persona_supplement": ["本工种未编译偏好一条"],
                            "persona_supplement_note": "stub 注入"})
    _mk_persona(env, "work_report", 1, md="# wr\n")
    _mk_evidence(env, "work_report", 2)
    _mk_evidence(env, "comm_copy", 1)
    r = _start("comm_copy")
    assert r["ok"]
    assert r["persona_supplement"] == ["本工种未编译偏好一条"]  # 走的确实是 elif 分支
    assert "fallback_persona_md" not in r  # Q4：donor 全文已删
    assert "global_rules_md" not in r  # glb 无编译版时不注


def test_mirror_own_persona_present_no_fallback(env):
    # 轮1 提示：mirror 降级读到的专属 persona 同样算在场（version=None 也不触发）
    mirror_dir = env / "prompts" / "work_report"
    mirror_dir.mkdir(parents=True)
    (mirror_dir / "active.md").write_text("# mirror persona\n", encoding="utf-8")
    _mk_persona(env, "meeting_minutes", 1)
    _mk_evidence(env, "meeting_minutes", 1)
    r = _start("work_report")
    assert r["ok"]
    assert "fallback_persona_md" not in r  # mirror 专属在场
    assert r.get("persona_prompt_md") == "# mirror persona\n"


# ---- 轮2 对抗修复回归（指针档同样适用）----

def test_domain_whitespace_normalized(env):
    # P2-1：canonicalize 入口归一 + _wt_domain 读取归一——空格不再让同域失联
    from mema_twin import db as twin_db
    conn = db.connect()
    try:
        twin_db.add_canonical(conn, "work_type", "my_daily", "每日纪要",
                              domain=" 记录与同步 ")  # 前后空格（历史脏数据同款）
    finally:
        conn.close()
    _mk_persona(env, "my_daily", 1, md="# daily\nD")
    _mk_evidence(env, "my_daily", 5)
    _mk_persona(env, "work_report", 1)
    _mk_evidence(env, "work_report", 1)
    r = _start("comm_copy")
    assert r["ok"] and r["fallback_pointer"]["work_type"] == "my_daily"


def test_empty_prompt_md_candidate_skipped(env):
    # P3-2：空正文 donor 无垫底价值——跳过，次成熟者顶上
    conn = db.connect()
    try:
        conn.execute(
            "INSERT INTO twin_prompt_versions(work_type, version, prompt_md,"
            " source_memory_ids, model, status, evidence_count, created_at,"
            " activated_at) VALUES('work_report',1,'','[]','t','active',0,?,?)",
            (db.now_iso(), db.now_iso()))
        conn.commit()
    finally:
        conn.close()
    _mk_evidence(env, "work_report", 5)
    _mk_persona(env, "meeting_minutes", 1)
    _mk_evidence(env, "meeting_minutes", 1)
    r = _start("comm_copy")
    assert r["ok"] and r["fallback_pointer"]["work_type"] == "meeting_minutes"


def test_corrupt_version_candidate_skipped(env):
    # P3-1：病态 TEXT 版本号不炸 task_start，候选跳过
    conn = db.connect()
    try:
        conn.execute(
            "INSERT INTO twin_prompt_versions(work_type, version, prompt_md,"
            " source_memory_ids, model, status, evidence_count, created_at,"
            " activated_at) VALUES('work_report','9x','# x','[]','t','active',0,?,?)",
            (db.now_iso(), db.now_iso()))
        conn.commit()
    finally:
        conn.close()
    _mk_evidence(env, "work_report", 5)
    r = _start("comm_copy")
    assert r["ok"] and "fallback_pointer" not in r  # 唯一候选被跳过 → 无注入不炸


def test_label_zh_multiline_sanitized(env):
    # P3-5：治理表 label 含换行 → note 渲染压平（「各一行」契约不破）
    conn = db.connect()
    try:
        conn.execute(
            "INSERT INTO twin_types(type_kind, code, label_zh, label_en, domain,"
            " aliases, is_custom, status, created_at)"
            " VALUES('work_type','my_rpt','多行\n标签','my','记录与同步',?,'1','active',?)",
            ("[]", db.now_iso()))
        conn.commit()
    finally:
        conn.close()
    _mk_persona(env, "my_rpt", 1)
    _mk_evidence(env, "my_rpt", 1)
    r = _start("comm_copy")
    assert r["ok"]
    first = r["fallback_persona_note"].splitlines()[0]
    assert "多行 标签" in first and "\n" not in first
