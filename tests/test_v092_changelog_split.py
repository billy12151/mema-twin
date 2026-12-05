"""v0.9.2 变更记录出正文（mema #1816，方案 docs/mem-twin-changelog 方案 §6）：
split_changelog 单元 / 存量迁移与镜像重写 / submit 自动并轨与参数通道 / 读取面
（get/status/task_start/console/rollback）。"""
import sqlite3

import pytest

from mema_twin import db, flow, server, store, templates


def _t(action, data=None):
    return server._twin_impl(action, data)


BODY = "# 整体风格\n\n- 规则一 <!-- src: 1 -->\n\n## 前置确认清单\n\n- 问题一"
CHANGELOG = "## 版本间变更\n\n- v2：取代 1（新证据否定）"
OLD_STYLE = BODY + "\n\n" + CHANGELOG + "\n"

_OLD_SCHEMA = (
    "CREATE TABLE twin_prompt_versions("
    " id INTEGER PRIMARY KEY AUTOINCREMENT, work_type TEXT NOT NULL,"
    " version INTEGER NOT NULL, prompt_md TEXT NOT NULL,"
    " source_memory_ids TEXT NOT NULL DEFAULT '[]', model TEXT NOT NULL DEFAULT '',"
    " status TEXT NOT NULL DEFAULT 'active', evidence_count INTEGER NOT NULL DEFAULT 0,"
    " created_at TEXT NOT NULL, activated_at TEXT, UNIQUE(work_type, version))")


def _mk_old_db(tmp_path, monkeypatch, rows, mirrors=None):
    """裸 sqlite3 预建旧 schema（无 changelog_md 列）+ 旧式行 + 可选镜像，
    真实模拟升级路径（test_v062 D1 先例）。"""
    oldp = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(oldp)
    conn.execute(_OLD_SCHEMA)
    for wt, ver, md, status in rows:
        conn.execute(
            "INSERT INTO twin_prompt_versions(work_type, version, prompt_md, status,"
            " created_at) VALUES(?,?,?,?, '2026-01-01')", (wt, ver, md, status))
    conn.commit()
    conn.close()
    pdir = tmp_path / "prompts"
    for wt, files in (mirrors or {}).items():
        d = pdir / wt
        d.mkdir(parents=True, exist_ok=True)
        for name, content in files.items():
            (d / name).write_text(content, encoding="utf-8")
    monkeypatch.setenv("MEMA_TWIN_DB_PATH", str(oldp))
    monkeypatch.setenv("MEMA_TWIN_PROMPTS_DIR", str(pdir))
    flow._schema_ready.clear()
    return oldp, pdir


# ---------- A. split_changelog 单元 ----------

def test_split_bare_heading():
    body, tail, t_atx, resid = store.split_changelog(OLD_STYLE)
    assert body == BODY
    assert tail is not None and tail.startswith("## 版本间变更")
    assert "取代 1" in tail
    assert t_atx is False and resid is False


def test_split_no_space_heading():
    body, tail, _, _ = store.split_changelog(BODY + "\n\n##版本间变更\n- x")
    assert body == BODY
    assert tail is not None and "x" in tail


def test_split_fullwidth_and_ascii_colon_subtitle():
    for sub in ("：新增。", ": fixed"):
        body, tail, _, _ = store.split_changelog(BODY + f"\n\n## 版本间变更{sub}")
        assert body == BODY and tail is not None and sub.strip("：:") in tail


def test_split_compound_heading_not_matched():
    text = BODY + "\n\n## 版本间变更与说明\n正文散文"
    body, tail, _, _ = store.split_changelog(text)
    assert tail is None and body == text  # 无节原样返回


def test_split_no_section_returns_original_untouched():
    text = BODY + "\n"  # 尾换行必须保留（submit 原样落库，size 口径不动无节产物）
    assert store.split_changelog(text) == (text, None, False, False)


def test_split_real_heading_after_closed_fence_index_drift():
    """轮 2A P1：围栏行数多于标题前内容时朴素下标会漂移——按原文行号切。"""
    text = ("# 规则\n\n```markdown\n" + "围栏行\n" * 5 + "```\n\n"
            + BODY + "\n\n## 版本间变更\n\n- v2：取代 1")
    body, tail, _, _ = store.split_changelog(text)
    assert body.endswith("- 问题一")
    assert tail is not None and "取代 1" in tail
    assert "围栏行" in body  # 围栏属于正文不得切走


def test_split_heading_inside_fence_not_cut():
    text = BODY + "\n\n```markdown\n## 版本间变更\n- 示例\n```\n"
    body, tail, _, _ = store.split_changelog(text)
    assert tail is None and body == text


def test_split_unclosed_fence_heading_before_it():
    text = BODY + "\n\n## 版本间变更\n\n- v2\n\n```\n未闭合栏内容\n"
    body, tail, t_atx, _ = store.split_changelog(text)
    assert tail is not None and tail.startswith("## 版本间变更")
    assert "未闭合栏内容" in tail
    assert t_atx is False  # 栏内无 ATX 行


def test_split_indented_heading_not_matched():
    text = BODY + "\n\n    ## 版本间变更\n- 代码块内"
    body, tail, _, _ = store.split_changelog(text)
    assert tail is None and body == text


def test_split_bare_line_not_matched():
    text = BODY + "\n\n版本间变更：新增。\n"
    body, tail, _, _ = store.split_changelog(text)
    assert tail is None and body == text


def test_split_two_sections_takes_last_and_flags_residual():
    text = (BODY + "\n\n## 版本间变更\n\n- v1\n\n## 整体风格二\n\n- 规则二\n\n"
            "## 版本间变更\n\n- v2")
    body, tail, _, resid = store.split_changelog(text)
    assert tail is not None and tail.endswith("- v2")
    assert resid is True
    assert "规则二" in body


def test_split_tail_with_atx_flags():
    _, tail, t_atx, _ = store.split_changelog(
        BODY + "\n\n## 版本间变更\n\n- v2\n\n### 子节")
    assert t_atx is True and "子节" in tail


def test_split_empty_tail_falls_back_to_heading_line():
    _, tail, _, _ = store.split_changelog(BODY + "\n\n## 版本间变更\n   \n")
    assert tail == "## 版本间变更"  # 防二次迁移条件重开


def test_split_body_empty_when_only_section():
    body, tail, _, _ = store.split_changelog("## 版本间变更\n\n- v1")
    assert body == "" and tail is not None


def test_split_tilde_fence_interior_not_cut():
    text = BODY + "\n\n~~~markdown\n## 版本间变更\n- 示例\n~~~\n"
    body, tail, _, _ = store.split_changelog(text)
    assert tail is None and body == text  # 波浪栏同口径（轮 1 线 3 P3-6）


def test_split_nested_fence_interior_not_cut():
    text = (BODY + "\n\n````markdown\n外层栏\n```markdown\n## 版本间变更\n- 示例\n```\n"
            "外层栏续\n````\n")
    body, tail, _, _ = store.split_changelog(text)
    assert tail is None and body == text  # 嵌围栏：内层含标题整段属栏内


# ---------- B. 存量迁移 ----------

def test_migration_backfills_and_strips(tmp_path, monkeypatch):
    oldp, pdir = _mk_old_db(
        tmp_path, monkeypatch, [("work_report", 1, OLD_STYLE, "active")],
        mirrors={"work_report": {"active.md": OLD_STYLE, "v1.md": OLD_STYLE}})
    d = pdir / "work_report"
    conn = db.connect()  # 首连迁移
    row = conn.execute(
        "SELECT prompt_md, changelog_md FROM twin_prompt_versions").fetchone()
    assert row["prompt_md"] == BODY
    assert "取代 1" in row["changelog_md"]
    conn.close()
    assert (d / "active.md").read_text(encoding="utf-8") == BODY + "\n"
    assert (d / "v1.md").read_text(encoding="utf-8") == BODY + "\n"
    # 二次 connect 幂等
    conn = db.connect()
    row2 = conn.execute(
        "SELECT prompt_md, changelog_md FROM twin_prompt_versions").fetchone()
    assert row2["prompt_md"] == BODY and row2["changelog_md"] == row["changelog_md"]
    conn.close()


def test_migration_no_section_row_untouched(tmp_path, monkeypatch):
    _mk_old_db(tmp_path, monkeypatch, [("周报", 1, BODY + "\n", "active")])
    conn = db.connect()
    row = conn.execute(
        "SELECT prompt_md, changelog_md FROM twin_prompt_versions").fetchone()
    assert row["prompt_md"] == BODY + "\n" and row["changelog_md"] == ""
    conn.close()


def test_migration_tail_has_atx_skipped(tmp_path, monkeypatch):
    tricky = BODY + "\n\n## 版本间变更\n\n- v2\n\n### 子节\n正文"
    _mk_old_db(tmp_path, monkeypatch, [("周报", 1, tricky, "active")])
    conn = db.connect()
    row = conn.execute(
        "SELECT prompt_md, changelog_md FROM twin_prompt_versions").fetchone()
    assert row["prompt_md"] == tricky and row["changelog_md"] == ""  # 人工核对跳过
    conn.close()


def test_migration_body_empty_row_skipped(tmp_path, monkeypatch):
    """轮 1 线 3 P3-1：整篇只有节的行迁移跳过（防「无 persona」病态行）。"""
    _mk_old_db(tmp_path, monkeypatch, [("周报", 1, "## 版本间变更\n\n- v1", "active")])
    conn = db.connect()
    row = conn.execute(
        "SELECT prompt_md, changelog_md FROM twin_prompt_versions").fetchone()
    assert row["prompt_md"] == "## 版本间变更\n\n- v1" and row["changelog_md"] == ""
    conn.close()


def test_migration_residual_row_skipped(tmp_path, monkeypatch):
    """轮 2 P2：双节行（切末节会留游离节在注入面）迁移跳过+人工清单。"""
    tricky = (BODY + "\n\n## 版本间变更\n\n- v1\n\n## 另一节\n\n- 内容\n\n"
              "## 版本间变更\n\n- v2")
    _mk_old_db(tmp_path, monkeypatch, [("周报", 1, tricky, "active")])
    conn = db.connect()
    row = conn.execute(
        "SELECT prompt_md, changelog_md FROM twin_prompt_versions").fetchone()
    assert row["prompt_md"] == tricky and row["changelog_md"] == ""
    conn.close()


def test_migration_crash_reentry_rewrites_mirrors_by_content(tmp_path, monkeypatch):
    """轮 2A P1：commit 后镜像写前崩溃 → 重跑（新进程语义）按内容命中补写，
    不依赖回填 delta。"""
    oldp, pdir = _mk_old_db(
        tmp_path, monkeypatch, [("work_report", 1, OLD_STYLE, "active")],
        mirrors={"work_report": {"active.md": OLD_STYLE}})
    d = pdir / "work_report"
    # 模拟「commit 后、镜像写前崩溃」：首轮迁移吞掉镜像重写（手动存还原件——
    # monkeypatch 会活到测试结束，把第二轮也挡掉）
    orig = db._rewrite_migration_mirrors
    db._rewrite_migration_mirrors = lambda: None
    try:
        conn = db.connect()
        conn.close()
    finally:
        db._rewrite_migration_mirrors = orig
    assert (d / "active.md").read_text(encoding="utf-8") == OLD_STYLE  # 未重写
    db._migrated.discard(str(oldp))  # 新进程语义：清进程内记账重连
    conn = db.connect()
    conn.close()
    assert (d / "active.md").read_text(encoding="utf-8") == BODY + "\n"


def test_migration_orphan_active_md_sidecar(tmp_path, monkeypatch):
    """孤儿 active.md（已知码但无 DB 行，恢复路径场景）：tail 落 sidecar 保
    归因史，再瘦身。"""
    pdir = tmp_path / "prompts"
    d = pdir / "work_report"
    d.mkdir(parents=True)
    (d / "active.md").write_text(OLD_STYLE, encoding="utf-8")
    monkeypatch.setenv("MEMA_TWIN_PROMPTS_DIR", str(pdir))
    db._rewrite_migration_mirrors()
    assert (d / "active.md").read_text(encoding="utf-8") == BODY + "\n"
    assert "取代 1" in (d / "changelog.md").read_text(encoding="utf-8")


def test_migration_orphan_sidecar_write_fail_skips(tmp_path, monkeypatch):
    """sidecar 写失败（路径是目录）→ 跳过镜像重写：宁可不纯不丢史。"""
    pdir = tmp_path / "prompts"
    d = pdir / "work_report"
    d.mkdir(parents=True)
    (d / "active.md").write_text(OLD_STYLE, encoding="utf-8")
    (d / "changelog.md").mkdir()  # 占位成目录 → 写入必 OSError
    monkeypatch.setenv("MEMA_TWIN_PROMPTS_DIR", str(pdir))
    db._rewrite_migration_mirrors()
    assert "## 版本间变更" in (d / "active.md").read_text(encoding="utf-8")


def test_migration_orphan_dir_versioned_mirrors_skipped(tmp_path, monkeypatch):
    """轮 2 P2：孤儿目录的 v{n}.md 整体跳过（tail 无处落不硬切）——只有
    active.md 走 sidecar 保史。"""
    pdir = tmp_path / "prompts"
    d = pdir / "work_report"
    d.mkdir(parents=True)
    (d / "active.md").write_text(OLD_STYLE, encoding="utf-8")
    (d / "v3.md").write_text(OLD_STYLE, encoding="utf-8")
    monkeypatch.setenv("MEMA_TWIN_PROMPTS_DIR", str(pdir))
    db._rewrite_migration_mirrors()
    assert (d / "active.md").read_text(encoding="utf-8") == BODY + "\n"
    assert "## 版本间变更" in (d / "v3.md").read_text(encoding="utf-8")  # 未动


def test_migration_unknown_code_dir_untouched(tmp_path, monkeypatch):
    """轮 2 P2：_CODE_RE 挡不住 ASCII 人工备份目录——已知码门兜住：
    backup_2026 类目录整体不碰。"""
    pdir = tmp_path / "prompts"
    d = pdir / "backup_2026"
    d.mkdir(parents=True)
    (d / "active.md").write_text(OLD_STYLE, encoding="utf-8")
    monkeypatch.setenv("MEMA_TWIN_PROMPTS_DIR", str(pdir))
    db._rewrite_migration_mirrors()
    assert (d / "active.md").read_text(encoding="utf-8") == OLD_STYLE
    assert not (d / "changelog.md").exists()


def test_migration_corrupt_mirror_skipped(tmp_path, monkeypatch):
    pdir = tmp_path / "prompts"
    d = pdir / "work_report"
    d.mkdir(parents=True)
    (d / "active.md").write_bytes(b"\xff\xfe not utf8")
    monkeypatch.setenv("MEMA_TWIN_PROMPTS_DIR", str(pdir))
    db._rewrite_migration_mirrors()  # 不抛（UnicodeDecodeError 吞）


# ---------- C. submit 通道 ----------

def _submit(prompt_md, **extra):
    data = {"work_type": "周报", "prompt_md": prompt_md,
            "source_memory_ids": [], "client": "t"}
    data.update(extra)
    return _t("submit", data)


def test_submit_explicit_changelog_stored():
    r = _submit(BODY, changelog_md="- v1：首版归因 1")
    assert r["ok"] and r["changelog_chars"] == len("- v1：首版归因 1")
    g1 = _t("get", {"work_type": "周报", "version": 1})
    assert g1["changelog_md"] == "- v1：首版归因 1"
    g2 = _t("get", {"work_type": "周报"})
    assert "changelog_md" not in g2  # active 读=执行态纯正文


def test_submit_legacy_body_auto_merged():
    r = _submit(OLD_STYLE)
    assert r["ok"]
    assert "版本间变更" not in _t("get", {"work_type": "周报"})["prompt_md"]
    v = _t("get", {"work_type": "周报", "version": 1})
    assert "取代 1" in v["changelog_md"]
    assert any("已自动并入" in w for w in r.get("warnings", []))


def test_submit_placeholder_treated_as_not_passed():
    r = _submit(OLD_STYLE, changelog_md="<分级变更记录，归因到证据 id>")
    assert r["ok"]
    v = _t("get", {"work_type": "周报", "version": 1})
    assert "取代 1" in v["changelog_md"]  # 并轨接住，占位符未吞真归因


def test_submit_multiline_angle_bracket_real_record_not_placeholder():
    real = "<新增：X（证据 1）；\n修改：Y（证据 2）>"
    r = _submit(BODY, changelog_md=real)
    assert r["ok"]
    v = _t("get", {"work_type": "周报", "version": 1})
    assert v["changelog_md"] == real  # 多行真记录不被占位符启发式吞（轮 2B P1）


def test_submit_single_line_angle_record_not_swallowed():
    """轮 2 P3：通用尖括号正则已废——单行真记录原样落库。"""
    real = "<新增规则X，取代 123>"
    r = _submit(BODY, changelog_md=real)
    assert r["ok"]
    v = _t("get", {"work_type": "周报", "version": 1})
    assert v["changelog_md"] == real


def test_submit_tail_atx_hint_in_merge_warning():
    """轮 2 P3：节内含其他 ATX 标题（## 附录 级真内容）→ 并轨 warning 提示
    人工核对。"""
    tricky = BODY + "\n\n## 版本间变更\n\n- v2\n\n## 附录\n\n- 真规则Z"
    r = _submit(tricky)
    assert r["ok"]
    warns = [w for w in r.get("warnings", []) if "可能有正文被一并并入" in w]
    assert warns


def test_submit_fenced_changelog_heading_warns():
    """轮 2 P3：节写进代码围栏（split 不切）→ 残留探测出唯一信号。"""
    text = BODY + "\n\n```markdown\n## 版本间变更\n- 示例\n```\n"
    r = _submit(text)
    assert r["ok"]
    assert any("代码围栏内含" in w for w in r.get("warnings", []))


def test_submit_dual_carry_param_wins_with_discard_warning():
    r = _submit(OLD_STYLE, changelog_md="- 短记录")
    assert r["ok"]
    v = _t("get", {"work_type": "周报", "version": 1})
    assert v["changelog_md"] == "- 短记录"
    warns = [w for w in r.get("warnings", []) if "[变更记录]" in w and "已丢弃" in w]
    assert warns and "以 changelog_md 参数" in warns[0]


def test_submit_dual_carry_long_tail_adds_manual_check_hint():
    """轮 1 线 3 P3-3：N>2M 且 N>500 的 hint 分支。"""
    long_tail = "- 归因\n" + "y" * 520
    r = _submit(BODY + "\n\n## 版本间变更\n\n" + long_tail, changelog_md="短")
    assert r["ok"]
    warns = [w for w in r.get("warnings", []) if "人工核对归因" in w]
    assert warns


def test_submit_over_cap_warns_but_releases():
    big = "- 归因\n" + "x" * 20010
    r = _submit(BODY, changelog_md=big)
    assert r["ok"]
    assert any("超" in w and "照常落版" in w for w in r.get("warnings", []))


def test_submit_non_string_changelog_rejected():
    r = _submit(BODY, changelog_md=123)
    assert not r["ok"] and r["error"] == "invalid_input" and r["field"] == "changelog_md"


def test_submit_body_empty_after_strip_rejected():
    r = _submit("## 版本间变更\n\n- v1")
    assert not r["ok"] and r["error"] == "invalid_input"


def test_submit_residual_mid_body_heading_warns():
    text = BODY + "\n\n## 版本间变更\n- v1\n\n## 版本间变更\n- v2"
    r = _submit(text)
    assert r["ok"]
    assert any("正文中间仍有行首" in w for w in r.get("warnings", []))


def test_submit_loose_bare_line_residue_warns():
    r = _submit(BODY + "\n\n版本间变更：新增。\n")
    assert r["ok"]
    assert any("非标题形态" in w for w in r.get("warnings", []))


def test_submit_soft_reminder_second_version_without_changelog():
    r1 = _submit(BODY)  # v1：首版无链可断不提醒
    assert r1["ok"] and r1["supersedes"] is None
    assert not any("归因链在本版将断" in w or "[变更记录]" in w
                   for w in r1.get("warnings", []))  # 轮 1 线 3 P3-4 钉空
    r = _submit(BODY + "\n\n- 规则二")  # v2：交互重编未附
    assert r["ok"] and r["supersedes"] == 1
    assert any("归因链在本版将断" in w for w in r.get("warnings", []))


def test_submit_scheduled_no_soft_reminder():
    r = _submit(BODY, origin="scheduled")  # v1
    assert r["ok"], r
    conn = db.connect()
    db.record_evidence(
        conn, 901,
        {"work_type": {"ok": True, "code": "work_report", "raw": "周报"},
         "audience": {"ok": True, "code": "leadership", "raw": "高层"},
         "purpose": {"ok": True, "code": "sync_info", "raw": "同步"}},
        subject="偏好901", content="表格表头要加粗")
    conn.commit()
    conn.close()
    r2 = _submit(BODY + "\n\n- 规则二", origin="scheduled", source_memory_ids=[901])
    assert r2["ok"], r2  # 新证据进 source_ids，不触发空转阻尼
    assert not any("归因链在本版将断" in w for w in r2.get("warnings", []))


def test_submit_unknown_key_still_rejected():
    r = _submit(BODY, bogus_key=1)
    assert not r["ok"] and r["error"] == "invalid_input"


def test_compile_material_renders_prev_changelog():
    _submit(BODY, changelog_md="- v1：归因 1")
    r = _t("compile", {"work_type": "周报"})
    assert r["ok"]
    assert "### 上一版变更记录（changelog_md，编译参考）" in r["material"]
    assert "- v1：归因 1" in r["material"]
    assert "不含变更记录" in r["material"]  # 头行澄清


def test_compile_material_no_changelog_section_when_empty():
    _submit(BODY)
    r = _t("compile", {"work_type": "周报"})
    assert r["ok"]
    # 子节只在上一版 changelog_md 非空时渲染（编译规则正文里的提法不算）
    assert "### 上一版变更记录（changelog_md，编译参考）" not in r["material"]


# ---------- D. 读取面 ----------

def test_status_size_is_pure_body_and_versions_no_key():
    body9500 = "# 整体风格\n\n- " + "x" * 9490
    ch500 = "- 归因 " + "y" * 493
    r = _t("submit", {"work_type": "周报", "prompt_md": body9500,
                      "changelog_md": ch500, "source_memory_ids": [], "client": "t"})
    assert r["ok"]
    st = _t("status", {"client": "t"})
    p = next(x for x in st["prompts"] if x["work_type"] == "work_report")
    assert p["size_chars"] == len(body9500)  # 纯注入面（不含 changelog）
    assert p["over_budget"] is False         # 9500 < 10000
    assert all("changelog_md" not in v for v in p["versions"])  # 显式列不泄漏


def test_get_active_mirror_degradation_no_keyerror():
    _submit(BODY)
    conn = db.connect()
    conn.execute("DELETE FROM twin_prompt_versions")  # 制造降级态：仅 active.md 在
    conn.commit()
    conn.close()
    g = _t("get", {"work_type": "周报"})
    assert g["ok"] and "changelog_md" not in g  # 手搓 dict 无键 → pop 默认值不炸


def test_project_get_versioned_has_changelog():
    from test_v090_project_rules import _mk_project
    _mk_project()
    _t("submit", {"work_type": "proj-mini_clash",
                  "prompt_md": "# 做事流程\n\n- 先对齐",
                  "changelog_md": "- v1：建档首版", "source_memory_ids": [],
                  "client": "t"})
    g1 = _t("get", {"project": "mini_clash", "version": 1})
    assert g1.get("changelog_md") == "- v1：建档首版"
    g2 = _t("get", {"project": "mini_clash"})
    assert "changelog_md" not in g2


def test_task_start_injection_has_no_changelog_key():
    _submit(BODY)
    r = _t("task_start", {"work_type": "周报", "brief": "写周报", "client": "t"})
    assert r["ok"]
    assert "版本间变更" not in str(r.get("persona_prompt_md", ""))
    assert "changelog_md" not in r
    g = _t("get", {"work_type": "glb"})
    assert "changelog_md" not in g  # glb 执行态读同口径（未编译态 hint 路径）


def test_glb_get_active_pop_and_versioned_keeps():
    """轮 1 线 3 P2-1：glb 分支 :1062 的 pop 行必须被 in-place 钉住（未编译
    hint 路径不走 pop，单独走编译后路径）。"""
    _GLB_BODY = (templates.GLOBAL_RULES_YIELD_HEADER
                 + "\n\n## 格式与排版\n\n- 表格表头加粗")
    r = _t("submit", {"work_type": "glb", "prompt_md": _GLB_BODY,
                      "changelog_md": "- v1：建档", "source_memory_ids": [],
                      "client": "t"})
    assert r["ok"], r
    g_active = _t("get", {"work_type": "glb"})
    assert g_active["ok"] and "changelog_md" not in g_active
    g_v1 = _t("get", {"work_type": "glb", "version": 1})
    assert g_v1["changelog_md"] == "- v1：建档"


def test_task_start_project_channel_no_changelog_key():
    """轮 1 线 3 P3-5：project 注入通道回归保护（显式字段防将来改 **rec）。"""
    from test_v090_project_rules import _mk_project
    _mk_project()
    r = _t("submit", {"work_type": "proj-mini_clash",
                      "prompt_md": "# 做事流程\n\n- 先对齐",
                      "changelog_md": "- v1：建档首版", "source_memory_ids": [],
                      "client": "t"})
    assert r["ok"], r
    ts = _t("task_start", {"brief": "出题", "work_type": "周报",
                           "audience": "高层", "purpose": "同步",
                           "project": "mini_clash", "client": "t"})
    assert ts["ok"], ts
    assert "changelog_md" not in ts
    assert "版本间变更" not in str(ts.get("project_rules_md", ""))


def test_rollback_migrated_version_mirror_pure(tmp_path):
    _submit(OLD_STYLE)              # v1：旧契约并轨落库（正文纯、changelog 入列）
    _submit(BODY + "\n\n- 规则二")  # v2
    r = _t("rollback", {"work_type": "周报"})
    assert r["ok"] and r["version"] == 1
    mirror = (tmp_path / "prompts" / "work_report" / "active.md").read_text(encoding="utf-8")
    assert "版本间变更" not in mirror and "规则一" in mirror


def test_console_persona_select_carries_changelog(tmp_path):
    _submit(BODY, changelog_md="- v1：归因")
    from mema_twin.console_view import TwinStore
    view = TwinStore(str(tmp_path / "twin.sqlite3"))
    out = view.persona("work_report")
    assert out.get("ok") and out.get("changelog_md") == "- v1：归因"
