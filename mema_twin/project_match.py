"""brief 词法预匹配（v0.9，mema #1796 拍板①）：task_start 未传 project 时，
服务端拿 brief 对 project 清单做确定性词法匹配，唯一命中自动注入项目规矩。

铁律（方案 §3.2）：
- 只认连续全串子串，casefold 后比较；零相似度、零编辑距离、零部分匹配
  （difflib 只允许出现在打回提示与多命中候选展示，绝不参与本模块判定）。
- 类别后缀剥离生成变体（项目/系统/工程/公司/平台）；区分性后缀（一期/二期/
  三期/北/南/新/老）绝不在剥离集——它们是独立项目的分界线。
- 剥离变体撞其他 canonical 名 → 弃用（撞名保护）；<2 字符名字不参与自动注入。
- 包含消解：互为包含的命中取最长（「金营」⊂「金营二期」→ 只剩金营二期）；
  伪交集（「金营」vs「金科营销运营」）由"连续子串"定义天然排除。
- 消歧前移写入时（归一门撞票），查询端零判断：本模块只对清单内名字做
  无歧义字面命中；清单外名字零动作（不猜、不建票、不提示）。
"""
from __future__ import annotations

from dataclasses import dataclass

# 纯类别后缀：剥掉不改变项目身份。区分性后缀（一期/二期/三期/北/南/新/老）
# 永不入列——「金营二期」剥成「金营」就是把两个项目混成一个。
STRIP_SUFFIXES: tuple[str, ...] = ("项目", "系统", "工程", "公司", "平台")
# <2 字符的别名/变体不参与自动注入（防御：误命中面）
MIN_NAME_LEN = 2


@dataclass(frozen=True)
class ProjectMatch:
    """唯一命中（code=裸码）或多命中（candidates 非空）；零命中两者皆空。"""
    code: str | None
    zh: str | None
    matched_name: str | None
    candidates: tuple[dict, ...]  # 多命中：[{"code","zh"}…] 互不包含的真多项目


def build_match_names(rows: list) -> dict[str, list[str]]:
    """twin_types project 行 → {裸码: [可匹配名字…]}（code/zh/aliases+剥离变体）。

    rows：db.type_rows(conn, "project") 返回的行（dict，含 code/label_zh/aliases）。
    剥离变体撞其他行的 code/zh/**aliases**（casefold 比对）则弃用（撞名保护；
    canon 必须含他行别名——IR1 对抗 P2-1：只收正名会让「B 的剥离变体= A 的别名」
    的同名双命中按行序静默消解，预匹配注入错项目）。
    """
    canon = set()
    for r in rows:
        canon.add(str(r["code"]).strip().casefold())
        canon.add(str(r["label_zh"]).strip().casefold())
        for a in (r.get("aliases") or []):
            canon.add(str(a).strip().casefold())
    out: dict[str, list[str]] = {}
    for r in rows:
        code = str(r["code"]).strip()
        names = [code, str(r["label_zh"]).strip()]
        for a in (r.get("aliases") or []):
            a = str(a).strip()
            if a:
                names.append(a)
        stripped: list[str] = []
        for n in names:
            for suf in STRIP_SUFFIXES:
                if n.endswith(suf) and len(n) > len(suf):
                    v = n[: -len(suf)].strip()
                    if (len(v) >= MIN_NAME_LEN
                            and v.casefold() not in canon):
                        stripped.append(v)
                    break  # 每个名字只按最长匹配剥一层
        out[code] = [n for n in names if len(n) >= MIN_NAME_LEN] + stripped
    return out


def match_project(brief: str, rows: list) -> ProjectMatch:
    """brief 对清单做 casefold 全串子串匹配 → 唯一命中/多命中/零命中。"""
    text = (brief or "").casefold()
    if not text.strip():
        return ProjectMatch(None, None, None, ())
    match_names = build_match_names(rows)
    hits: list[tuple[str, str, str]] = []  # (name_cf, name, code)
    for code, names in match_names.items():
        for n in names:
            n_cf = n.casefold()
            if n_cf and n_cf in text:
                hits.append((n_cf, n, code))
    if not hits:
        return ProjectMatch(None, None, None, ())
    # 包含消解：互为包含的命中名取最长（按 casefold 名长度）
    hits.sort(key=lambda h: len(h[0]), reverse=True)
    kept: list[tuple[str, str, str]] = []
    for h in hits:
        if any(h[0] in k[0] for k in kept):
            continue  # 被更长命中包含 → 消解掉
        kept.append(h)
    codes = []
    seen = set()
    for _, _, c in kept:
        if c not in seen:
            seen.add(c)
            codes.append(c)
    if len(codes) == 1:
        code = codes[0]
        zh = next(str(r["label_zh"]).strip() for r in rows
                  if str(r["code"]).strip() == code)
        return ProjectMatch(code, zh, kept[0][1], ())
    rows_by_code = {str(r["code"]).strip(): r for r in rows}
    cands = tuple({"code": c, "zh": str(rows_by_code[c]["label_zh"]).strip()}
                  for c in codes if c in rows_by_code)
    return ProjectMatch(None, None, None, cands)
