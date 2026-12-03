"""v0.8.3 task_start 常驻键 project_context_check 验收。

- 恒注：同 client 第二次 task_start 也带（这是本键存在的理由——静态 guidance
  走 suppress_static_note 同 client 只回首次，常驻提醒不能跟着被省略）
- 文案口径：指向 memory.find(workspace=项目桶, tags_filter 含 project_rule)，
  查空=该项目还没有规矩、照常开工
- help 同文：help(topic=task_start) 能查到该键说明
"""
from mema_twin import server


def _t(action, data=None):
    return server._twin_impl(action, data)


def _start(brief="b"):
    return _t("task_start", {"brief": brief, "work_type": "周报",
                             "audience": "高层", "purpose": "同步",
                             "client": "zcode"})


def test_task_start_carries_project_context_check_every_time():
    r1 = _start()
    assert r1["ok"], r1
    r2 = _start(brief="b2")  # 同 client 第二次：guidance 会被省略，本键不许
    assert r2["ok"], r2
    assert "guidance" not in r2  # 频控在位，证明第二次确实走到了省略分支
    assert r1["project_context_check"] == r2["project_context_check"]


def test_project_context_check_copy_names_the_mema_query():
    note = _start()["project_context_check"]
    assert "memory.find" in note
    assert "project_rule" in note
    assert "结果为空" in note and "照常开工" in note


def test_help_documents_project_context_check():
    h = _t("help", {"topic": "task_start"})
    assert h["ok"], h
    assert "project_context_check" in h["help"]
