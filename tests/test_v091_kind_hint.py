"""v0.9.1 taxonomy 发现面：成功响应恒附顶层 kind_hint。

丝滑度测试发现：空参 taxonomy 只回 work_type 清单，纯工具面 Agent（未装
skill，三层兜底——skill 文案/help/route directive——都在 skill 侧）对 kind
还有 project/audience/purpose 失明，0.9 项目规矩的「先取项目清单」一步会被
跳过。修法=两条成功路径恒附 kind_hint；报错响应不附。

方案：~/ZCodeProject/docs/2026-12-04-mema-twin-v091-taxonomy-kind-hint-方案.md
（R1 三线评审 GO/GO/修后 GO：P1 键集全等+字面量枚举串钉法、P2 文案删
「人工」/docstring 同步均已吸收）。
"""
from mema_twin import pref_actions, server


def test_empty_params_single_kind_key_set_and_literal_enum():
    """T1 空参：顶层键集全等 + kind_hint 含字面量全枚举串与 project 指引。"""
    r = pref_actions._action_taxonomy({})
    assert r["ok"]
    assert set(r) == {"ok", "kind", "count", "types", "kind_hint"}
    assert r["kind"] == "work_type"
    # 字面量断言（非动态对拍）：KINDS 未来扩容时此处合法地红——发现面提示
    # 必须跟着枚举走（同步压力，与仓库「逐键全等」钉法哲学一致）
    assert "work_type|audience|purpose|project" in r["kind_hint"]
    assert "kind=project 列项目清单" in r["kind_hint"]
    assert "canonicalize" in r["kind_hint"]  # 空清单的唯一恢复路径要可行动
    # 整串全等（IR3 P2-1：字面子串只钉承重段，分号宽度/引号形等次要段漂移
    # 不红——全等把整串钉死，文案改动必须过测试）
    assert r["kind_hint"] == pref_actions._KIND_HINT
    # help 同文钉死（0.7.2 六处同文教训的测试化；IR3 P2-2：在场断言升格为
    # 语义子串——「报错响应不附」改丢即红）
    help_text = server._twin_impl("help", {"topic": "taxonomy"})["help"]
    assert "kind_hint" in help_text and "报错响应不附" in help_text


def test_project_kind_still_has_hint():
    """T2 kind=project：kind_hint 在场（v090 既有 project 断言零破坏回归）。"""
    r = pref_actions._action_taxonomy({"kind": "project"})
    assert r["ok"] and r["kind"] == "project" and r["kind_hint"]


def test_multi_kind_key_set():
    """T3 多类形状：顶层键集全等（kind_hint 恒附不分支）。"""
    r = pref_actions._action_taxonomy({"kind": ["work_type", "audience"]})
    assert r["ok"]
    assert set(r) == {"ok", "kinds", "count_total", "kind_hint"}


def test_compact_keeps_hint():
    """T4 compact：只精简条目投影，顶层提示不砍、不进条目。"""
    r = pref_actions._action_taxonomy({"kind": "work_type", "compact": True})
    assert r["ok"] and r["kind_hint"]
    assert all("kind_hint" not in it for it in r["types"])


def test_error_paths_have_no_hint():
    """T5 报错路径不附（invalid kind / invalid compact）——零冗余，
    reason 本就含全枚举与指路（0.7.2 F2）。"""
    r = pref_actions._action_taxonomy({"kind": "bogus"})
    assert not r["ok"] and "kind_hint" not in r
    r2 = pref_actions._action_taxonomy({"kind": "work_type", "compact": "true"})
    assert not r2["ok"] and "kind_hint" not in r2
