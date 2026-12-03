"""v0.9（mema #1796 做件7）：project_context_check 常驻键退役断言。

0.8.3 的三用例处置（方案 §3.5）：①恒注断言翻转为键缺席（guidance 频控断言
保留——它钉的是 suppress_static_note 在位）；②文案断言删除（无可翻转对象）；
③ help 断言翻转为不再出现该键名。取项目规矩改 twin 原生注入（见
test_v090_project_rules.py）。
"""
from mema_twin import server


def _t(action, data=None):
    return server._twin_impl(action, data)


def _start(brief="b"):
    return _t("task_start", {"brief": brief, "work_type": "周报",
                             "audience": "高层", "purpose": "同步",
                             "client": "zcode"})


def test_task_start_project_context_check_retired():
    r1 = _start()
    assert r1["ok"], r1
    r2 = _start(brief="b2")
    assert r2["ok"], r2
    assert "guidance" not in r2  # 频控在位（S6/N2 不受退役影响）
    assert "project_context_check" not in r1
    assert "project_context_check" not in r2


def test_help_documents_no_project_context_check():
    h = _t("help", {"topic": "task_start"})
    assert h["ok"], h
    assert "project_context_check" not in h["help"]
