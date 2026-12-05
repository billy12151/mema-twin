"""prompt 版本存储（D2/D5）：DB 为准，文件镜像做降级读取与用户可视化。"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path

from . import db, taxonomy, tenant

# 受众画像伪类型前缀（v0.3.6）：aud-{audience_code} 存于 twin_prompt_versions，
# 复用版本/rollback/镜像全套；画像派生自该受众的全部证据，不消耗证据。
AUD_PREFIX = "aud-"
# v0.9 项目规矩哨兵键空间（mema #1796）：proj-<裸码>；twin_tasks.project 存裸码
PROJECT_PREFIX = "proj-"

# 键空间分派（v0.4 R0；v0.8.0 加第三 kind；v0.9 加第四 kind）：twin_prompt_versions
# 里有真类型、受众画像伪类型、个人偏好层、项目规矩四种；playbook 不在本键空间
# （独立表 twin_playbooks）。pb-/proj- 前缀已在 validate_code_segment 保留。
CODE_KIND_WORK_TYPE = "work_type"
CODE_KIND_AUDIENCE_PROFILE = "audience_profile"
# v0.8.0 通用规则层（owner 定义：个人对产出物的偏好，与受众正交，优先级最低）。
# 单例保留码，不是 aud- 那种 N 实例前缀形态。
CODE_KIND_GLOBAL_RULES = "global_rules"
GLOBAL_CODE = "glb"
# v0.9 项目规矩：每项目独立编译产物（proj-<code> 哨兵，project kind 清单授权）。
CODE_KIND_PROJECT = "project"
# kind 登记表——classify_code 的真源；守卫测试遍历它断言语义谓词真值表，
# 第四 kind 加进来若忘了配谓词会在测试里炸（R2-甲 D1），而非静默走错分支。
CODE_KINDS = (CODE_KIND_WORK_TYPE, CODE_KIND_AUDIENCE_PROFILE, CODE_KIND_GLOBAL_RULES,
              CODE_KIND_PROJECT)


def audience_profile_code(audience_code: str) -> str:
    return f"{AUD_PREFIX}{audience_code}"


def project_code(project_bare: str) -> str:
    """裸码 → 哨兵键（mini_clash → proj-mini_clash）。twin_tasks.project 存裸码
    （D4 防双拼），落证据/编译/版本键时经此拼哨兵。"""
    return f"{PROJECT_PREFIX}{project_bare}"


def split_project(work_type: str) -> str | None:
    """proj-mini_clash → mini_clash；非项目哨兵码返回 None。"""
    wt = str(work_type or "")
    if wt.startswith(PROJECT_PREFIX) and len(wt) > len(PROJECT_PREFIX):
        return wt[len(PROJECT_PREFIX):]
    return None


def split_audience_profile(work_type: str) -> str | None:
    """aud-leadership → leadership；非画像码返回 None。"""
    wt = str(work_type or "")
    if wt.startswith(AUD_PREFIX) and len(wt) > len(AUD_PREFIX):
        return wt[len(AUD_PREFIX):]
    return None


def classify_code(code: str) -> str:
    """伪类型分派单点：新增伪类型时在此扩展，替换散落的字符串特判（R0 收敛）。
    v0.9：四值。调用方**禁止**写 `classify_code(x) == CODE_KIND_WORK_TYPE`
    字面比较——按语义用下方两个谓词（R1 实证：glb 当第三 kind 后，散落的
    `==WORK_TYPE` 门会把它当外人——submit 永不消耗证据、void 不标 stale）。"""
    if code == GLOBAL_CODE:
        return CODE_KIND_GLOBAL_RULES
    if split_project(code) is not None:
        return CODE_KIND_PROJECT
    return (CODE_KIND_AUDIENCE_PROFILE
            if split_audience_profile(code) is not None
            else CODE_KIND_WORK_TYPE)


def _kind_of(code: str) -> str:
    kind = classify_code(code)
    if kind not in CODE_KINDS:
        raise ValueError(f"unknown code kind {kind!r} for {code!r}——请在 CODE_KINDS 登记")
    return kind


def consumes_evidence(code: str) -> bool:
    """submit 落版后 mark_compiled、void 时标 stale 的对象：
    真类型 + 个人偏好层 + 项目规矩（三者都消耗证据，靠 uncompiled 信号驱动夜编）。
    受众画像是派生不消耗（AR-2）。未知 kind 抛错，不静默返回 False。"""
    return _kind_of(code) in (CODE_KIND_WORK_TYPE, CODE_KIND_GLOBAL_RULES, CODE_KIND_PROJECT)


def is_real_work_type(code: str) -> bool:
    """仅真类型：fallback donor 候选、跨类型 src 传导的扫描对象。
    画像、个人偏好层、项目规矩都不是「工种」（项目规矩不参与跨类型 src 传导
    ——素材包隔离下 proj 版本只引用 proj 行，方案 §4.2 D8）。未知 kind 抛错。"""
    return _kind_of(code) == CODE_KIND_WORK_TYPE


def _is_known_audience(conn: sqlite3.Connection, audience_code: str) -> bool:
    if taxonomy.by_code("audience", audience_code):
        return True
    return any(r["code"] == audience_code for r in db.custom_types(conn, "audience"))


def _is_known_project(conn: sqlite3.Connection, project_bare: str) -> bool:
    """v0.9：项目清单全部经 canonicalize 建立（is_custom=1，无内置码），
    project kind 无 by_code 兜底——只查 DB 自建行。"""
    return any(r["code"] == project_bare for r in db.custom_types(conn, "project"))


def prompts_dir() -> Path:
    if tenant.users_dir_mode():
        return tenant.mirror_root() / "prompts"
    return Path(os.environ.get("MEMA_TWIN_PROMPTS_DIR") or db.PROJECT_ROOT / "prompts")


def _mirror_dir(work_type: str) -> Path:
    return prompts_dir() / work_type


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def is_known_work_type(conn: sqlite3.Connection, code: str) -> bool:
    if taxonomy.by_code("work_type", code):
        return True
    return any(r["code"] == code for r in db.custom_types(conn, "work_type"))


def resolve_work_type_code(conn: sqlite3.Connection, value: str) -> str | None:
    """把任意输入解析为 canonical code；解析不到返回 None（不落 pending，由调用方决定）。"""
    v = (value or "").strip()
    if not v:
        return None
    hit = taxonomy.match_exact("work_type", v)
    if hit:
        return hit.code
    for row in db.type_rows(conn, "work_type"):
        cands = {c.strip().casefold() for c in
                 (row["code"], row["label_zh"], row["label_en"], *row["aliases"]) if c}
        if v.casefold() in cands:
            return row["code"]
    return None


def _version_int(v) -> int | None:
    """病态 TEXT version 行守卫（WS-A，_fallback_payload 同款口径）：仅库腐化
    可达；转换失败返回 None，调用方降级跳过，不炸整个动作。"""
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


_SRC_TAG_RE = re.compile(r"<!--\s*src:\s*([\d\s,;，、]+)\s*-->")
_FENCE_LINE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def _fence_mask(text: str) -> list[bool]:
    """逐行围栏掩码（v0.9.3 单源化）：True=栏内（含开/闭栏行），False=栏外。
    CommonMark 口径与 _strip_fenced_blocks 原状态机一致：行首 ≤3 空格后
    ≥3 个同字符反引号或波浪线为围栏标记，闭栏长度须 ≥ 开栏，开栏整行
    （含 info string）算栏内。strip_src_annotations 与 _strip_fenced_blocks
    共同消费本函数——围栏判定禁两份（extract_src_ids「禁两份」同款纪律），
    两处集合分叉会让剥除面与机器统计面不一致。"""
    mask: list[bool] = []
    fence_len = 0
    fence_char = ""
    for ln in (text or "").splitlines():
        m = _FENCE_LINE_RE.match(ln)
        if m:
            marker = m.group(1)
            if fence_len == 0:
                fence_len, fence_char = len(marker), marker[0]
                mask.append(True)  # 开栏行
                continue
            if marker[0] == fence_char and len(marker) >= fence_len:
                fence_len, fence_char = 0, ""
                mask.append(True)  # 闭栏行
                continue
            mask.append(True)  # 栏内伪围栏行
            continue
        mask.append(fence_len > 0)
    return mask


def _strip_fenced_blocks(text: str) -> str:
    """按行剥离 fenced code block（IR-4 GAP-4：嵌套围栏/波浪栏 regex 会漏剥）。
    围栏判定单源自 _fence_mask（v0.9.3 重构：状态机原样搬运，行为由
    IR-4 GAP-4 测试钉死）。"""
    mask = _fence_mask(text)
    kept = [ln for ln, inside in zip((text or "").splitlines(), mask) if not inside]
    return "\n".join(kept)


def strip_src_annotations(text: str) -> str:
    """剥除注入面的溯源标注（v0.9.3）：执行态只留规则正文；存储与机器
    检测面（G5/voided 回查/跨类型传导/toolcheck）不受影响——继续扫存储
    全文。与 extract_src_ids 同族正则（_SRC_TAG_RE 本体）；围栏感知
    （栏内不剥，栏内 src 示例属示例内容）。

    性质钉（tests）：剥后栏外 _SRC_TAG_RE 与 toolcheck 宽正则均零命中；
    不新增 id（extract(剥后) ⊆ extract(原文)）；未标注文本原样返回
    （同一对象，零拷贝）；幂等（strip(strip(x))==strip(x)，迭代至不动点）。

    实现口径：栏外行拼接后 _SRC_TAG_RE.finditer 取 span → 前缀和映射回
    (栏外行号, 列) → 逐行只删行内命中 span、span 外文本保留（跨行标注的
    首行留前缀、末行留后缀、中间行置空——行数恒不变；整文 sub 会行数
    坍缩静默丢行，轮 2 A2）；仅被剥行 rstrip（未标注行一字节不动，保护
    行尾双空格硬换行）；原文尾随换行补回；等号变体/src: 等不匹配
    _SRC_TAG_RE 的形态一律不剥（与 extract 统计严格同集，变体由 submit
    验证门变体警告兜底）。与方案 §4.1(3)「延续行=空串」的措辞偏差系实现
    优于契约（保留 span 外正文，防丢内容），偏差已记档。"""
    text = text or ""
    # fast-path：原文与剥栏文本都无命中才零惊动（跨栏片段只在剥栏后成形为
    # 标注，仅查原文会与 extract 统计分叉——实施轮 1 线 1 P2-3）
    if not (_SRC_TAG_RE.search(text) or _SRC_TAG_RE.search(_strip_fenced_blocks(text))):
        return text
    lines = text.splitlines()
    mask = _fence_mask(text)
    outer_idx = [i for i, inside in enumerate(mask) if not inside]
    # 迭代剥除至不动点：纯删除单调收缩必终止（残片拼形可级联——单遍不幂等
    # `<!-- <!-- src: 1 --> src: 2 -->` 实锤；封顶 16 遍防御，≥4 层嵌套才可达，
    # 终验 P2-2 实测 3 遍不收敛于深度 4）
    for _pass in range(16):
        outer_text = "\n".join(lines[i] for i in outer_idx)
        if not _SRC_TAG_RE.search(outer_text):
            break
        offsets = []
        acc = 0
        for i in outer_idx:
            offsets.append(acc)
            acc += len(lines[i]) + 1  # +1 为拼接用的 \n
        line_edits: dict[int, list[tuple[int, int]]] = {}
        for m in _SRC_TAG_RE.finditer(outer_text):
            start, end = m.span()
            for k, i in enumerate(outer_idx):
                lo = offsets[k]
                hi = lo + len(lines[i])
                if hi <= start or lo >= end:
                    continue
                local_start = max(start - lo, 0)
                local_end = min(end - lo, len(lines[i]))
                if local_end > local_start:
                    line_edits.setdefault(i, []).append((local_start, local_end))
        if not line_edits:
            break
        for i, spans in line_edits.items():
            new = lines[i]
            for s, e in sorted(spans, reverse=True):  # 行内多标注从右往左应用
                new = new[:s] + new[e:]
            lines[i] = new.rstrip()
    out = "\n".join(lines)
    if text.endswith("\n"):
        out += "\n"
    return out


_CHANGELOG_HEADING_RE = re.compile(
    r"^[ \t]{0,3}#{1,6}[ \t]*版本间变更(?:[ \t]*[:：].*)?$")
_ATX_ANY_RE = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]*\S")


def split_changelog(text: str) -> tuple[str, str | None, bool, bool]:
    """切文末「版本间变更」节（v0.9.2：变更记录出正文，changelog_md 独立列）。

    单遍原文行 + 围栏状态机定位，按**原文行号**切——不复用 _strip_fenced_blocks
    的返回值定位（它丢弃围栏行后 re-join，行号漂移，按下标切会切错位置静默腐化
    body/tail，轮 2 评审 P1）。标题正则：裸标题/全角半角冒号副题皆命中，「版本间
    变更与说明」类复合标题不误配（可选组要求冒号领起）；行首缩进 ≤3（4+ 空格是
    代码块）；裸行/加粗形态不切（防误吃正文散文）。

    返回 (body, changelog | None, tail_has_atx, body_residual_heading)：
    - changelog：最后一个非围栏命中标题行到文末（strip；为空回落标题行本身，
      防二次迁移条件重开）；无命中 → (原文 rstrip, None, False, False)。
    - tail_has_atx：切出的 tail 内仍含行首 ATX 行（含围栏内示例）——迁移据此
      跳过写库记人工清单（防吞 mid-body 正文）。
    - body_residual_heading：剥节后正文仍含非围栏命中标题行（更早一节）——
      submit 据此 warning 人工核对，机器不拦（防误吃正文）。"""
    lines = (text or "").splitlines()
    kept_hits: list[tuple[int, bool]] = []  # (原文行号, 是否命中标题)，仅保留行
    fence_len = 0
    fence_char = ""
    for idx, ln in enumerate(lines):
        m = _FENCE_LINE_RE.match(ln)
        if m:
            marker = m.group(1)
            if fence_len == 0:
                fence_len, fence_char = len(marker), marker[0]
            elif marker[0] == fence_char and len(marker) >= fence_len:
                fence_len, fence_char = 0, ""
            continue  # 开/闭栏行与栏内伪围栏行都不参与标题匹配
        if fence_len > 0:
            continue  # 栏内行
        kept_hits.append((idx, bool(_CHANGELOG_HEADING_RE.match(ln))))
    last_hit = None
    for idx, hit in kept_hits:
        if hit:
            last_hit = idx
    if last_hit is None:
        # 无节文本原样返回（不 rstrip——submit 把返回值整体当 prompt_md 落库，
        # 无节产物一个字符都不能动）
        return text or "", None, False, False
    tail_has_atx = any(_ATX_ANY_RE.match(ln) for ln in lines[last_hit + 1:])
    body_residual = any(hit for idx, hit in kept_hits if idx < last_hit)
    changelog = "\n".join(lines[last_hit:]).strip()
    if not changelog:
        changelog = lines[last_hit].strip()
    body = "\n".join(lines[:last_hit]).rstrip()
    return body, changelog, tail_has_atx, body_residual


def extract_src_ids(text: str) -> set[int]:
    """抽正文 `<!-- src: N -->` 溯源标注 id 集（v0.7.6 WS3a 单点：G5 警告、
    void 跨类型传导、submit 落版回查三处共用此实现，禁两份）。多 id 逗号形态
    （生产 5/19 active 行在用，如 `<!-- src: 870, 879 -->`）按分隔符切分。
    代码围栏（```/~~~，含未闭合尾段与嵌套）内属示例/历史稿引用，不参与抽取
    （IR-2 BUG-1 + IR-4 GAP-4：围栏内示例曾使三面同时误报——scheduled 每晚
    被拒死循环 / stale 永不清除 / 跨类型误传导）。"""
    body = _strip_fenced_blocks(text or "")
    out: set[int] = set()
    for chunk in _SRC_TAG_RE.findall(body):
        for part in re.split(r"[\s,;，、]+", chunk):
            if part.isdigit():
                out.add(int(part))
    return out


def create_version(conn: sqlite3.Connection, work_type: str,
                   prompt_md: str, source_memory_ids: list, model: str = "",
                   changelog_md: str = "") -> dict:
    if not (prompt_md or "").strip():
        raise ValueError("prompt_md must not be empty")
    aud_code = split_audience_profile(work_type)
    proj_code = split_project(work_type)
    if aud_code is not None:
        # 受众画像伪类型（AR-1）：code 段必须是已知受众码，不走 work_type 枚举
        if not _is_known_audience(conn, aud_code):
            raise ValueError(f"unknown audience code: {aud_code!r}；画像码形如 aud-{aud_code}")
    elif work_type == GLOBAL_CODE:
        pass  # 个人偏好层单例：无后缀可校验（v0.8.0）
    elif proj_code is not None:
        # v0.9 项目规矩哨兵（mema #1796）：裸码必须命中 project 清单——
        # 不加此分支则 is_known_work_type("proj-x")=False 必 ValueError，
        # project submit 100% 落不了版（R1 P0-2）；仿 _is_known_audience 门
        if not _is_known_project(conn, proj_code):
            raise ValueError(f"unknown project code: {work_type!r}；"
                             "先 twin(action=\"taxonomy\", data={\"kind\": \"project\"}) 查清单")
    elif not is_known_work_type(conn, work_type):
        raise ValueError(f"unknown work_type code: {work_type!r}；先 twin(action=\"taxonomy\") 查码或治理 pending")
    ids = [str(i) for i in (source_memory_ids or [])]
    ts = db.now_iso()
    warnings: list[str] = []
    for _attempt in range(3):  # review#12：并发 submit 撞版本号时重试
        # v0.8.0（IR-2 3c）：版本基线在 Python 侧对全部行做 int 归一取最大——
        # 不再用 SQL MAX：SQLite 类型序 TEXT>INTEGER，混入一条 TEXT 腐化行会让
        # MAX 恒取 TEXT、基线恒算 1 → 撞 UNIQUE 三次重试全失败 → glb submit
        # 永久 internal_error brick（R2-乙 3c 实证）
        base = 0
        for vr in conn.execute(
                "SELECT version FROM twin_prompt_versions WHERE work_type=?",
                (work_type,)).fetchall():
            iv = _version_int(vr["version"])
            if iv is not None and iv > base:
                base = iv
        version = base + 1
        prev = conn.execute(
            "SELECT version FROM twin_prompt_versions"
            " WHERE work_type=? AND status='active' ORDER BY version DESC LIMIT 1",
            (work_type,),
        ).fetchone()
        superseded_version = _version_int(prev["version"]) if prev else None
        conn.execute(
            "UPDATE twin_prompt_versions SET status='retired'"
            " WHERE work_type=? AND status='active'",
            (work_type,),
        )
        try:
            conn.execute(
                "INSERT INTO twin_prompt_versions"
                "(work_type, version, prompt_md, changelog_md, source_memory_ids, model, status, evidence_count, created_at, activated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (work_type, version, prompt_md, changelog_md or "",
                 json.dumps(ids), model or "",
                 "active", len(ids), ts, ts),
            )
            break
        except sqlite3.IntegrityError:
            conn.rollback()
            if _attempt == 2:
                raise
            continue
    conn.commit()
    d = _mirror_dir(work_type)
    for f in (f"v{version}.md", "active.md"):
        # 镜像是降级/可视化渠道（D2），写失败降级为警告，不击穿已落库的版本（review#3）
        try:
            _atomic_write(d / f, prompt_md)
        except OSError as e:
            warnings.append(f"镜像写入失败（{d / f}）: {e}")
    out = {"work_type": work_type, "version": version,
           "model": model or "", "source_count": len(ids),
           "superseded_version": superseded_version,
           "mirror": str(d / f"v{version}.md")}
    if warnings:
        out["warnings"] = warnings
    return out


def activate_version(conn: sqlite3.Connection, work_type: str,
                     version: int | None = None) -> dict:
    """回滚（零阻力，2026-09-05 定案）：version 省略 → 上一版本（active 之外
    version 号最大的行）；显式传 n → 指定版本。事务内切换 active 指针并刷新
    activated_at、重写 active.md 镜像（v{n}.md 不动）。不删历史（retired 可再
    激活）；版本号永不回收（create_version 仍 MAX+1）。目标已是 active → 幂等
    成功不写库。ValueError：无版本可回滚 / 目标版本不存在（附可用列表）。"""
    active_row = conn.execute(
        "SELECT version FROM twin_prompt_versions"
        " WHERE work_type=? AND status='active' ORDER BY version DESC LIMIT 1",
        (work_type,),
    ).fetchone()
    active_ver = _version_int(active_row["version"]) if active_row is not None else None
    if version is None:
        if active_row is None:
            raise ValueError(f"{work_type} 尚无任何 prompt 版本")
        # 病态 TEXT version 行在 DESC 排序中居前（SQLite 类型序 TEXT>INTEGER），
        # 跳过取第一个可转换行（WS-A）
        rows = conn.execute(
            "SELECT * FROM twin_prompt_versions"
            " WHERE work_type=? AND version != ? ORDER BY version DESC",
            (work_type, active_row["version"]),
        ).fetchall()
        row = next((r for r in rows if _version_int(r["version"]) is not None), None)
        if row is None:
            raise ValueError(
                f"{work_type} 当前 v{active_row['version']} 已是唯一版本，"
                "没有可回滚的历史版本；twin(action=\"status\") 查看版本概况")
    else:
        row = conn.execute(
            "SELECT * FROM twin_prompt_versions WHERE work_type=? AND version=?",
            (work_type, int(version)),
        ).fetchone()
        if row is None:
            # 病态 TEXT version 行跳过（WS-A）：不进可用列表、不炸回滚
            avail = [iv for r in conn.execute(
                "SELECT version FROM twin_prompt_versions"
                " WHERE work_type=? ORDER BY version", (work_type,))
                if (iv := _version_int(r["version"])) is not None]
            raise ValueError(f"{work_type} 不存在版本 v{version}；可用版本：{avail}")
    target = int(row["version"])
    if active_row is not None and target == active_ver:
        return {"work_type": work_type, "version": target, "already_active": True}
    ts = db.now_iso()
    conn.execute(
        "UPDATE twin_prompt_versions SET status='retired'"
        " WHERE work_type=? AND status='active'", (work_type,))
    conn.execute(
        "UPDATE twin_prompt_versions SET status='active', activated_at=?"
        " WHERE work_type=? AND version=?", (ts, work_type, target))
    conn.commit()
    warnings: list[str] = []
    try:
        _atomic_write(_mirror_dir(work_type) / "active.md", row["prompt_md"] or "")
    except OSError as e:
        # 镜像是降级渠道，写失败不击穿已切换的 active（create_version 同款）
        warnings.append(f"镜像写入失败（{_mirror_dir(work_type) / 'active.md'}）: {e}")
    out = {"work_type": work_type, "version": target,
           "superseded_version": active_ver,
           "activated_at": ts, "mirror": str(_mirror_dir(work_type) / "active.md"),
           "source_memory_ids": json.loads(row["source_memory_ids"] or "[]")}
    if warnings:
        out["warnings"] = warnings
    return out


def get_active(conn: sqlite3.Connection, work_type: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM twin_prompt_versions"
        " WHERE work_type=? AND status='active'"
        " ORDER BY version DESC LIMIT 1",
        (work_type,),
    ).fetchone()
    if row:
        d = dict(row)
        d["source_memory_ids"] = json.loads(d["source_memory_ids"])
        d["from_mirror"] = False
        return d
    mirror = _mirror_dir(work_type) / "active.md"
    if mirror.exists():
        return {"work_type": work_type, "version": None,
                "prompt_md": mirror.read_text(encoding="utf-8"),
                "source_memory_ids": [], "model": "", "status": "mirror",
                "from_mirror": True}
    return None


def get_version(conn: sqlite3.Connection, work_type: str, version: int) -> dict | None:
    """按版本号取历史版本（双跑对比取旧版用，#905-④）。DB 为准；镜像降级
    无版本身份，不走镜像。"""
    row = conn.execute(
        "SELECT * FROM twin_prompt_versions WHERE work_type=? AND version=?",
        (work_type, int(version)),
    ).fetchone()
    if not row:
        return None
    d = dict(row)
    d["source_memory_ids"] = json.loads(d["source_memory_ids"])
    d["from_mirror"] = False
    return d


def list_versions(conn: sqlite3.Connection, work_type: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM twin_prompt_versions WHERE work_type=? ORDER BY version DESC",
        (work_type,),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["source_memory_ids"] = json.loads(d["source_memory_ids"])
        out.append(d)
    return out
