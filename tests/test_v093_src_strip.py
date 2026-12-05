"""v0.9.3 溯源标注出注入面（mema #1819，方案 docs/mema-twin-v0.9.3-src-out-of-
injection-方案.md §6）：strip_src_annotations 单元与不变量 / 注入 6 出口剥除 /
预算口径剥后计 / 验证门变体+堆砌警告 / 灾难帽与 playbook 不变量。"""
import sqlite3

import pytest

from mema_twin import db, scan, server, store, templates, toolcheck


def _t(action, data=None):
    return server._twin_impl(action, data)


BODY = "# 整体风格\n\n- 表头加粗 <!-- src: 1671 -->\n- 结论如下。<!-- src: 933, 854 -->（单次观察）\n"


# ---------- A. strip 单元 ----------

def test_strip_single_and_multi_id():
    r = store.strip_src_annotations(BODY)
    assert r == "# 整体风格\n\n- 表头加粗\n- 结论如下。（单次观察）\n"
    assert "1671" not in r and "933" not in r


def test_strip_fullwidth_separators():
    r = store.strip_src_annotations("- 甲 <!-- src: 933、854, 852 -->\n")
    assert r == "- 甲\n" and store.extract_src_ids(r) == set()
    # 全角分号不在标准字符类：与 extract 严格同集——不剥（变体，验证门出警告）
    t = "- 甲 <!-- src: 933、854；852 -->\n"
    assert store.strip_src_annotations(t) == t
    assert store.extract_src_ids(t) == set()


def test_strip_multi_line_annotation_line_count_invariant():
    """轮 2 A2：跨行标注剥后行数恒不变（整文 sub 会行数坍缩静默丢行）。"""
    t = "规则A <!-- src: 1\n2 --> 规则B\n"
    r = store.strip_src_annotations(t)
    assert r.count("\n") == t.count("\n")
    assert "规则A" in r and "规则B" in r and "src" not in r
    assert store.extract_src_ids(r) == set()


def test_strip_cross_fence_example_preserved():
    """轮 2 线 A：跨栏形态——栏内示例不剥不吞，extract 前后同集（栏内不抽）。"""
    t = "规则A <!-- src: 1\n```\n示例 <!-- src: 99 -->\n```\n2 --> 规则B\n"
    r = store.strip_src_annotations(t)
    assert "示例 <!-- src: 99 -->" in r and "规则A" in r and "规则B" in r
    assert store.extract_src_ids(r) <= store.extract_src_ids(t)
    assert store.extract_src_ids(r) == set()


def test_strip_cross_fence_no_interior_fastpath_second_arm():
    """终验 P3-7：跨栏片段且栏内无标注——fast-path 第二臂（剥栏后成形）直测，
    行数恒不变、栏内行原样。"""
    t = "规则A <!-- src: 1\n```\ncode\n```\n2 --> 规则B\n"
    assert not store._SRC_TAG_RE.search(t)  # 原文零命中（第二臂才可达）
    r = store.strip_src_annotations(t)
    assert "src" not in r and "规则A" in r and "规则B" in r
    assert r.count("\n") == t.count("\n")
    assert "code" in r  # 栏内行原样


def test_strip_deep_nested_idempotent():
    """终验 P2-2：≥4 层嵌套残片拼形——迭代至不动点（16 遍封顶内收敛）、幂等、
    无残留标准形。"""
    t = "<!-- <!-- <!-- <!-- src: 1 --> src: 2 --> src: 3 --> src: 4 -->\n"
    r1 = store.strip_src_annotations(t)
    r2 = store.strip_src_annotations(r1)
    assert r1 == r2
    assert store.extract_src_ids(r1) == set() <= store.extract_src_ids(t)
    assert "<!--" not in r1


def test_strip_identity_and_no_annotation_untouched():
    t = "# 规则\n\n- 甲行  \n- 乙行\n"
    assert store.strip_src_annotations(t) is t  # 无标注原对象返回
    assert store.strip_src_annotations(None) == ""
    # 尾随空白一字节不动（无标注文档）
    t2 = "- 甲  \n"
    assert store.strip_src_annotations(t2) == "- 甲  \n"


def test_strip_rstrip_only_stripped_lines():
    """轮 1 线 1：仅被剥行 rstrip；未标注行行尾双空格（硬换行）一字节不动。"""
    t = "- 甲行  \n- 乙行 <!-- src: 5 -->  \n- 丙行  \n"
    r = store.strip_src_annotations(t)
    assert "- 甲行  \n" in r and "- 丙行  \n" in r
    assert r.split("\n")[1] == "- 乙行"


def test_strip_standalone_line_and_mid_line():
    assert store.strip_src_annotations("# 标题\n<!-- src: 3 -->\n- 规则\n") == "# 标题\n\n- 规则\n"
    r = store.strip_src_annotations("- 结论如下。<!-- src: 42 -->（单次观察）\n")
    assert r == "- 结论如下。（单次观察）\n" or r == "- 结论如下。 （单次观察）\n"


def test_strip_variants_not_stripped():
    """等号/`src :` 变体与 extract 严格同集：extract 不收则不剥；非 src 注释不剥。"""
    t = "- 甲 <!-- src=1476 -->\n- 乙 <!-- src : 5 -->\n- 丙 <!-- 口径迁移自 aud-self 画像 v4 -->\n"
    r = store.strip_src_annotations(t)
    assert r == t  # 一字不动
    assert store.extract_src_ids(r) == set()


def test_strip_crlf_accepted_and_trailing_newline_restored():
    t = "- 甲 <!-- src: 1 -->\r\n- 乙 <!-- src: 2 -->\n"
    r = store.strip_src_annotations(t)
    assert "src" not in r and r.endswith("\n")  # CRLF 归一属接受面


def test_invariant_no_new_ids_and_stripped_clean():
    """不变量（轮 2 A1 修正版）：标准形态 fixture 剥后栏外窄/宽正则均零命中；
    不新增 id。变体 fixture 行为另行双向钉（见 test_gate_variant_warning）。"""
    fixtures = [
        BODY,
        "规则A <!-- src: 1\n2 --> 规则B\n",
        "规则A <!-- src: 1\n```\n示例 <!-- src: 99 -->\n```\n2 --> 规则B\n",
    ]
    for t in fixtures:
        r = store.strip_src_annotations(t)
        assert store.extract_src_ids(r) <= store.extract_src_ids(t)  # 不新增
        mask = store._fence_mask(r)
        for ln_no, ln in enumerate(r.splitlines(), 1):
            if mask[ln_no - 1]:
                continue
            assert not store._SRC_TAG_RE.search(ln), (ln_no, ln)  # 窄正则剥净
            assert not toolcheck._SRC_COMMENT_RE.search(ln), (ln_no, ln)  # 宽正则残留钉


# ---------- B. 注入面剥除 ----------

def _submit_annotated(work_type="周报", body=None, **extra):
    data = {"work_type": work_type, "prompt_md": body or BODY,
            "source_memory_ids": [], "client": "t"}
    data.update(extra)
    return _t("submit", data)


def test_task_start_persona_stripped():
    _submit_annotated()
    r = _t("task_start", {"work_type": "周报", "brief": "写周报", "client": "t"})
    assert r["ok"]
    md = r.get("persona_prompt_md", "")
    assert "src" not in md and "表头加粗" in md  # 标注剥除、规则文本完整
    assert "<!--" not in md


def test_get_active_stripped_versioned_full():
    _submit_annotated()
    g_active = _t("get", {"work_type": "周报"})
    assert "<!--" not in g_active.get("prompt_md", "")
    assert "changelog_md" not in g_active
    g_v1 = _t("get", {"work_type": "周报", "version": 1})
    assert "<!-- src: 1671 -->" in g_v1["prompt_md"]  # 审计态保留全文


def test_get_active_mirror_degradation_stripped():
    _submit_annotated()
    conn = db.connect()
    conn.execute("DELETE FROM twin_prompt_versions")
    conn.commit()
    conn.close()
    g = _t("get", {"work_type": "周报"})  # mirror 降级（镜像文件带标注）
    assert g["ok"] and "<!--" not in g.get("prompt_md", "")


def test_get_glb_branch_stripped():
    from mema_twin import templates
    body = (templates.GLOBAL_RULES_YIELD_HEADER
            + "\n\n## 格式与排版\n\n- 表格铺满栏宽 <!-- src: 1676 -->")
    r = _t("submit", {"work_type": "glb", "prompt_md": body,
                      "source_memory_ids": [], "client": "t"})
    assert r["ok"], r
    g_active = _t("get", {"work_type": "glb"})
    assert "changelog_md" not in g_active and "<!--" not in g_active.get("prompt_md", "")
    g_v1 = _t("get", {"work_type": "glb", "version": 1})
    assert g_v1["changelog_md"] == "" and "<!-- src: 1676 -->" in g_v1["prompt_md"]


def test_get_project_active_stripped_versioned_full():
    from test_v090_project_rules import _mk_project
    _mk_project()
    r = _t("submit", {"work_type": "proj-mini_clash",
                      "prompt_md": "# 做事流程\n\n- 先对齐 <!-- src: 2004 -->",
                      "changelog_md": "- v1：建档", "source_memory_ids": [],
                      "client": "t"})
    assert r["ok"], r
    g_active = _t("get", {"project": "mini_clash"})
    assert "<!--" not in g_active.get("prompt_md", "")
    g_v = _t("get", {"project": "mini_clash", "version": 1})
    assert g_v.get("changelog_md") == "- v1：建档"
    assert "<!-- src: 2004 -->" in g_v["prompt_md"]


def test_task_resume_and_revise_reuse_stripped():
    _submit_annotated()
    r = _t("task_start", {"work_type": "周报", "brief": "写周报", "client": "t"})
    tid = r["task_id"]
    rr = _t("task_resume", {"task_id": tid, "client": "t"})
    assert "<!--" not in str(rr.get("persona_prompt_md", ""))


# ---------- C. 预算口径剥后计 ----------

def test_status_size_chars_stripped_and_over_budget_rejudged():
    """src 撑破原文、剥后达标 → size_chars 剥后、over_budget=False。"""
    rule = "- 规则行 <!-- src: 1 -->\n"
    body = "# 整体风格\n\n" + rule * 950  # 原文 ~11.4k 含标注，剥后 ~8.6k
    r = _t("submit", {"work_type": "周报", "prompt_md": body,
                      "source_memory_ids": [], "client": "t"})
    assert r["ok"]
    st = _t("status", {"client": "t"})
    p = next(x for x in st["prompts"] if x["work_type"] == "work_report")
    assert p["size_chars"] < 10000 and p["over_budget"] is False
    assert all("changelog_md" not in v for v in p["versions"])


def test_scan_over_budget_stripped():
    rule = "- 规则行 <!-- src: 1 -->\n"
    body = "# 整体风格\n\n" + rule * 950
    _t("submit", {"work_type": "周报", "prompt_md": body,
                  "source_memory_ids": [], "client": "t"})
    conn = db.connect()
    sig = scan.backlog_signals(conn)
    conn.close()
    assert "over_budget" not in sig  # 剥后达标（原文口径会误报）


def test_material_head_stripped_and_fence_keeps_annotations():
    _submit_annotated()
    r = _t("compile", {"work_type": "周报"})
    assert r["ok"]
    import re
    stripped_len = len(store.strip_src_annotations(
        _t("get", {"work_type": "周报"})["prompt_md"]))
    m = re.search(rf"正文 {stripped_len} 字符 / 预算 10000 字符"
                  r"（不含变更记录与溯源标注）", r["material"])
    assert m, r["material"][:300]
    assert "<!-- src: 1671 -->" in r["material"]  # 旧版围栏保留标注全文


def test_disaster_cap_still_raw_length():
    """灾难帽保持原文长度（失控闸从严）：src 撑破 20000 的 glb 仍拒。"""
    from mema_twin import templates
    pad = "<!-- src: 1 -->" * 1400  # 标注部分 ~22k，规则正文很短
    body = (templates.GLOBAL_RULES_YIELD_HEADER + "\n\n## 格式与排版\n\n- 规则 " + pad)
    assert len(body) > 20000 and len(store.strip_src_annotations(body)) < 20000
    r = _t("submit", {"work_type": "glb", "prompt_md": body,
                      "source_memory_ids": [], "client": "t"})
    assert not r["ok"] and r["error"] == "invalid_input"


def test_playbook_size_not_stripped():
    """playbook 通道不受影响：task: 标注按原文计（防实现顺手全剥）。"""
    from mema_twin import flow
    t = flow.insert_task(brief="写周报", status="planning",
                         dims={"work_type": {"ok": True, "code": "work_report",
                                             "raw": "周报"},
                               "audience": {"ok": True, "code": "leadership",
                                            "raw": "高层"},
                               "purpose": {"ok": True, "code": "sync_info",
                                           "raw": "同步"}})
    plan = _t("plan_set", {"task_id": t["id"], "steps": [{"title": "取数"}]})
    sid = plan["steps"][0]["id"]
    _t("step_update", {"step_id": sid, "status": "done"})
    _t("task_submit", {"task_id": t["id"], "no_sediment": True,
                       "deliverable_md": "# 周报", "client": "t"})
    content = "# playbook\n\n- 步骤 <!-- task: %d -->" % t["id"]  # 无尾换行（存储前尾空白归一）
    r = _t("playbook_submit", {"key": "work_report", "content_md": content,
                               "source_task_ids": [t["id"]], "client": "t"})
    assert r["ok"], r
    st = _t("status", {"client": "t"})
    pb = st["plan_stats"]["playbooks"]["work_report"]
    assert pb["size_chars"] == len(content)  # 原文计（task: 标注保留，无剥除）


# ---------- D. 验证门新检查 ----------

def test_gate_variant_warning_fires_and_fence_exempt():
    """等号变体（栏外）触发；栏内示例与口径迁移注释不触发。"""
    body = ("# 整体风格\n\n- 甲 <!-- src=1476 -->\n- 乙 <!-- src: 5 -->\n"
            "```\n示例 <!-- src=99 -->\n```\n- 丙 <!-- 口径迁移自 aud-self 画像 v4 -->\n")
    r = _submit_annotated_body(body)
    assert r["ok"]
    warns = [w for w in r.get("warnings", []) if "src标注变体" in w]
    assert warns and "1476" in warns[0]
    assert "口径迁移" not in warns[0]


def test_gate_variant_line_positions_no_offbyone():
    """轮 1 线 1 P1-1：变体在首行/末行/围栏下方均须触发（0/1 基错位会系统性漏报）。"""
    cases = [
        "- 甲 <!-- src=1 -->\n```\ncode\n```",            # 首行（紧邻围栏上方）
        "```\ncode\n```\n- 甲 <!-- src=1 -->",            # 围栏下方末行
        "# 标题\n- 甲 <!-- src=1 -->\n```\ncode\n```\n- 乙\n",  # 中部+围栏下方
    ]
    for body in cases:
        r = _submit_annotated_body(body)
        assert r["ok"], r
        warns = [w for w in r.get("warnings", []) if "src标注变体" in w]
        assert warns, (f"末段/首段变体漏报", body)


def test_strip_nested_annotation_idempotent():
    """轮 1 线 1 P2-4：相邻残片拼形单遍不幂等——迭代至不动点。"""
    t = "<!-- <!-- src: 1 --> src: 2 -->\n"
    r1 = store.strip_src_annotations(t)
    r2 = store.strip_src_annotations(r1)
    assert r1 == r2, (r1, r2)  # 幂等
    assert "src" not in r1 or store.extract_src_ids(r1) <= store.extract_src_ids(t)


def test_gate_stuffing_warning_numeric_message():
    """轮 1 线 1 P1-2：堆砌警告消息不得倾泻正文全文，数字用剥后长度。"""
    many = ", ".join(str(i) for i in range(1, 10))
    body = "# 整体风格\n\n- 规则行 <!-- src: " + many + " -->\n"
    r = _submit_annotated_body(body)
    warns = [w for w in r.get("warnings", []) if "src标注堆砌" in w]
    assert warns
    w = warns[0]
    assert "剥后正文" in w and "字符）" in w
    assert "规则行" not in w  # 正文全文不得入消息


def test_task_start_three_payload_keys_stripped():
    """轮 1 线 2：glb/project/audience 三个独立剥除点各钉一断言。"""
    from mema_twin import templates
    from test_v090_project_rules import _mk_project
    _mk_project()
    # glb
    _t("submit", {"work_type": "glb", "prompt_md":
                  templates.GLOBAL_RULES_YIELD_HEADER + "\n\n## 格式与排版\n\n- 表格铺满 <!-- src: 1676 -->",
                  "source_memory_ids": [], "client": "t"})
    # project
    _t("submit", {"work_type": "proj-mini_clash",
                  "prompt_md": "# 做事流程\n\n- 先对齐 <!-- src: 2004 -->",
                  "changelog_md": "- v1", "source_memory_ids": [], "client": "t"})
    # 受众画像（work_type=aud-self 行）
    _t("submit", {"work_type": "aud-self",
                  "prompt_md": "# 个人自用受众画像\n\n## 总体口径\n\n- 简短 <!-- src: 1867 -->",
                  "source_memory_ids": [], "client": "t"})
    r = _t("task_start", {"brief": "出题", "work_type": "周报",
                          "audience": "高层", "purpose": "同步",
                          "project": "mini_clash", "client": "t"})
    assert r["ok"], r
    assert "<!--" not in str(r.get("global_rules_md", ""))
    assert "<!--" not in str(r.get("project_rules_md", ""))
    assert "<!--" not in str(r.get("audience_profile_md", ""))


def test_gate_stuffing_warning_dual_condition():
    """单条 >8 id 触发；合规形态（实测 28.8% 占比）不触发。"""
    many = ", ".join(str(i) for i in range(1, 10))  # 9 id 单条
    body = "# 整体风格\n\n- 规则行 <!-- src: " + many + " -->\n"
    r = _submit_annotated_body(body)
    assert any("src标注堆砌" in w for w in r.get("warnings", []))
    # 合规形态：标注总量占剥后正文 28.8%（<30% 且 <400 字符）不触发
    ok_body = "# 整体风格\n\n- " + "规" * 280 + " <!-- src: 1 -->\n"
    r2 = _submit_annotated_body(ok_body)
    assert not any("src标注堆砌" in w for w in r2.get("warnings", []))


def _submit_annotated_body(body):
    return _t("submit", {"work_type": "周报", "prompt_md": body,
                         "source_memory_ids": [], "client": "t"})


# ---------- E. 同文面 ----------

def test_skill_and_material_carry_stripped_check_command():
    import pathlib
    skill = pathlib.Path("skill-governance/SKILL.md").read_text(encoding="utf-8")
    assert templates.STRIPPED_LEN_CHECK_CMD in skill
    assert "`wc -m` 数字符" not in skill  # 裸 wc -m 口径已改写
    assert "v0.9.3" in skill
    _submit_annotated_body(BODY)  # 先落一版，包头行才出现（首版形态无包头）
    r = _t("compile", {"work_type": "周报"})
    assert templates.STRIPPED_LEN_CHECK_CMD in r["material"]
    assert "不含变更记录与溯源标注" in r["material"]
    assert "不堆砌" in r["material"]
