"""twin 自有 sqlite：canonical 枚举表、pending 治理表、prompt 版本表、偏好证据表。

v0.5.0 拆分（#1604）：偏好本体**自持**——twin_evidence.content 即偏好正文
（2026-11-12 从「mema 存正文、此处只存指针」迁移而来；历史指针行经
`python -m mema_twin.import_mema` 从 mema 桶导出件回填）。twin 不再外呼
mema 数据面，本库是偏好唯一载体；twin 只管类型归一、待裁长尾、编译产物
和证据索引。

多租户（2026-10-25，C 同目录同居形态）：USERS_DIR 形态下账本按租户落在
网关 users/<uid>/twin.sqlite3（与该用户 memory.sqlite3 同目录；目录归网关，
twin 不代建）；路径解析单点在 tenant 模块，本文件只经 ``tenant.db_path()``
取路径。authorizer 把「twin 只碰 twin_* 表」钉成引擎强制（含封死 ATTACH
旁路），default 自有库形态同样生效。
"""
from __future__ import annotations

import contextvars
import datetime as _dt
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

from . import taxonomy, tenant

_CODE_RE = re.compile(r"^[A-Za-z0-9_-]+$")

PROJECT_ROOT = Path(__file__).resolve().parent.parent

_SCHEMA = """
CREATE TABLE IF NOT EXISTS twin_types(
  type_kind TEXT NOT NULL,
  code TEXT NOT NULL,
  label_zh TEXT NOT NULL,
  label_en TEXT NOT NULL DEFAULT '',
  domain TEXT NOT NULL DEFAULT '',
  aliases TEXT NOT NULL DEFAULT '[]',
  is_custom INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'active',
  created_at TEXT NOT NULL,
  PRIMARY KEY(type_kind, code)
);
CREATE TABLE IF NOT EXISTS twin_pending_values(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  type_kind TEXT NOT NULL,
  raw_value TEXT NOT NULL,
  hit_count INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT 'pending',
  resolved_code TEXT,
  created_at TEXT NOT NULL,
  UNIQUE(type_kind, raw_value)
);
CREATE TABLE IF NOT EXISTS twin_prompt_versions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  work_type TEXT NOT NULL,
  version INTEGER NOT NULL,
  prompt_md TEXT NOT NULL,
  changelog_md TEXT NOT NULL DEFAULT '',
  source_memory_ids TEXT NOT NULL DEFAULT '[]',
  model TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'active',
  evidence_count INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  activated_at TEXT,
  UNIQUE(work_type, version)
);
CREATE TABLE IF NOT EXISTS twin_evidence(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  memory_id INTEGER NOT NULL,
  work_type TEXT,
  audience TEXT,
  purpose TEXT,
  work_type_raw TEXT NOT NULL DEFAULT '',
  audience_raw TEXT NOT NULL DEFAULT '',
  purpose_raw TEXT NOT NULL DEFAULT '',
  subject TEXT NOT NULL DEFAULT '',
  content TEXT NOT NULL DEFAULT '',
  tags TEXT NOT NULL DEFAULT '[]',
  source_ref TEXT NOT NULL DEFAULT '',
  client TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'uncompiled',
  compiled_version INTEGER,
  created_at TEXT NOT NULL,
  UNIQUE(memory_id)
);
CREATE INDEX IF NOT EXISTS idx_twin_evidence_lookup
  ON twin_evidence(work_type, status);
"""


def db_path() -> Path:
    """账本路径单点（多租户双态）：USERS_DIR 形态 → tenant.db_path()
    （fail-closed：租户未解析/目录不存在即抛错，绝不代建）；default 形态 →
    MEMA_TWIN_DB_PATH 或项目根 twin.sqlite3（历史行为）。"""
    if tenant.users_dir_mode():
        return tenant.db_path()
    return Path(os.environ.get("MEMA_TWIN_DB_PATH") or PROJECT_ROOT / "twin.sqlite3")


def now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


def validate_code_segment(value: str) -> str:
    """canonical code 会进文件路径（prompts/<code>/）、meta 键与 hint 内嵌的
    调用示例：白名单字符集（轮2 P3-1/P3-2）。aud- 前缀保留给受众画像伪类型
    （v0.3.6 AR-1）；pb- 前缀保留给 playbook 键空间（v0.4）：真类型不许伪装。
    v0.8.0：glb 保留码给个人偏好层（单例，scope=global 写入）。
    v0.9：proj- 前缀保留给项目规矩哨兵键空间（scope=project 写入）。"""
    v = (value or "").strip()
    if not v or len(v) > 64 or not _CODE_RE.match(v):
        raise ValueError(f"unsafe code segment: {value!r}（仅允许字母/数字/下划线/连字符）")
    if v.startswith("aud-"):
        raise ValueError(f"保留前缀：{value!r}（aud- 专属受众画像伪类型，不可作普通 code）")
    if v.startswith("pb-"):
        raise ValueError(f"保留前缀：{value!r}（pb- 专属 playbook 键空间，不可作普通 code）")
    if v.startswith("proj-"):
        raise ValueError(f"保留前缀：{value!r}（proj- 专属项目规矩哨兵键空间，不可作普通 code；"
                         "项目规矩用 twin(action=\"write\", data={\"scope\": \"project\","
                         " \"project\": \"<清单内项目名>\"}) 写入）")
    if v == "glb":
        raise ValueError("保留码：glb（专属个人偏好层，不可作普通工种 code；"
                         "个人偏好用 twin(action=\"write\", data={\"scope\": \"global\"}) 写入）")
    return v


# WAL 是库文件级持久属性，每个路径设一次即可；每次连接都 PRAGMA journal_mode
# 会与并发写事务抢锁直接 BUSY（对抗 review#6），不走 busy_timeout。
_wal_ready: set[str] = set()


# ---- authorizer：twin_* 命名空间引擎强制（2026-10-25 多租户 P1）----
#
# 白名单之外一律 DENY，重点封死 ATTACH/DETACH（经 twin 连接挂载网关
# users/ 下邻居文件——如别人的 memory.sqlite3——的旁路）。表名判定：
# 多数动作 arg1=表名；ALTER_TABLE / 建删索引触发器是 arg2=表名
# （arg1 是索引/触发器/库名）。sqlite_ 内部表只读放行（AUTOINCREMENT
# 的 sqlite_sequence 也要用）。
_AUTH_ARG1_TABLE = frozenset({
    sqlite3.SQLITE_READ, sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE,
    sqlite3.SQLITE_DELETE, sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_DROP_TABLE,
    sqlite3.SQLITE_ANALYZE, sqlite3.SQLITE_CREATE_VIEW, sqlite3.SQLITE_DROP_VIEW,
})
_AUTH_ARG2_TABLE = frozenset({
    sqlite3.SQLITE_ALTER_TABLE, sqlite3.SQLITE_CREATE_INDEX,
    sqlite3.SQLITE_DROP_INDEX, sqlite3.SQLITE_CREATE_TRIGGER,
    sqlite3.SQLITE_DROP_TRIGGER,
})


def _authorize(action: int, arg1, arg2, _db_name, _trigger) -> int:
    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_PRAGMA and str(arg1 or "").lower() == "writable_schema":
        # 直写 sqlite_master 的唯一使能开关，引擎层封死（对抗轮2 P2）。
        # 注：CREATE TABLE 本身会对 sqlite_master 发 SQLITE_INSERT（探针
        # 实测），所以「sqlite_ 表只写读」在 authorizer 层不可实现——封
        # PRAGMA 是等价且不砖化建表的收口。
        return sqlite3.SQLITE_DENY
    if action in _AUTH_ARG1_TABLE:
        name = str(arg1 or "")
    elif action in _AUTH_ARG2_TABLE:
        name = str(arg2 or "")
    else:
        return sqlite3.SQLITE_OK  # 事务/函数/PRAGMA 等无表语义动作
    if name.startswith("twin_") or name.startswith("sqlite_"):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def connect() -> sqlite3.Connection:
    path = db_path()
    if not tenant.users_dir_mode():
        # mkdir 仅限 default 自有库形态——USERS_DIR 形态的目录归属网关，
        # tenant_root() 已验存在；此处再 mkdir 会在竞窗内代建 users/<uid>/
        #（轮1 P3：违背「不代建」不变量）。
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.set_authorizer(_authorize)
    conn.execute("PRAGMA busy_timeout=5000")
    key = str(path)
    if key not in _wal_ready:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            _wal_ready.add(key)  # 成功才记账（原实现无条件 add：首连 BUSY 后本进程永不重试）
        except sqlite3.OperationalError:
            pass  # 与并发写锁冲突：WAL 多数情况已就位，下次连接再补
    conn.executescript(_SCHEMA)
    _seed_types(conn)
    _migrate(conn, key)
    return conn


# 每路径只跑一次（同 _wal_ready 模式；测试切 MEMA_TWIN_DB_PATH 各自独立生效）
_migrated: set[str] = set()


def _migrate(conn: sqlite3.Connection, key: str) -> None:
    """幂等迁移（v0.3.8 P1-1 起的先例：播种是 INSERT-only，只改内置枚举不动库
    则生产库静默失效）：
    ① v0.3.8 删 3 行内置 other 种子（仅 is_custom=0——防误删用户同名自建码）；
    ② v0.3.8 audience/self 行摘除别名「私人」（仅移除该项，不整行覆写——保留治理追加）；
    ③ v0.3.8 twin_pending_values 删旧列 first_seen_memory_id（归一门打回发生在写入之前）；
    ④ v0.3.9 work_type 域重划（#958 按产出物目标六域）：内置 33 码 domain 对齐
      taxonomy 播种源（UPDATE 仅 is_custom=0 行——custom 码的 domain 不动）；
    ⑤ v0.4 twin_tasks 加 outcome / available_tools 两列（旧库 ALTER 补列；新库
      DDL 已含——flow.ensure_schema 建表可能晚于本迁移，探列前先探表存在）；
    ⑥ v0.5.0 twin_evidence 加 content 列（偏好本体自持，#1604）：旧指针行
      content 为空串，由 import 回填（missing_content 跳过语义见 compile）。
    """
    if key in _migrated:
        return
    conn.execute("DELETE FROM twin_types WHERE code='other' AND is_custom=0")
    row = conn.execute(
        "SELECT aliases FROM twin_types WHERE type_kind='audience' AND code='self'"
    ).fetchone()
    if row is not None:
        try:
            aliases = json.loads(row["aliases"] or "[]")
        except (ValueError, TypeError):
            aliases = []
        if isinstance(aliases, list) and "私人" in aliases:
            aliases = [a for a in aliases if a != "私人"]
            conn.execute(
                "UPDATE twin_types SET aliases=? WHERE type_kind='audience' AND code='self'",
                (json.dumps(aliases, ensure_ascii=False),),
            )
    cols = [r["name"] for r in conn.execute(
        "PRAGMA table_info(twin_pending_values)")]
    if "first_seen_memory_id" in cols:
        try:
            conn.execute("ALTER TABLE twin_pending_values DROP COLUMN first_seen_memory_id")
        except sqlite3.Error:
            pass  # sqlite <3.35 不支持 DROP COLUMN：列留空无碍（仅写入侧已收窄）
    for t in taxonomy.all_types("work_type"):
        conn.execute(
            "UPDATE twin_types SET domain=? WHERE type_kind='work_type' AND code=? AND is_custom=0",
            (t.domain, t.code),
        )
    # v0.6.2 D1：维度说明字段（3 个新列，R2 炸-3：ADD COLUMN 不幂等——复用
    # twin_evidence 列的 duplicate-column 吞异常先例，防首连竞窗两线程同跑 500）
    tt_cols = {r["name"] for r in conn.execute("PRAGMA table_info(twin_types)")}
    if "description" not in tt_cols:
        try:
            conn.execute(
                "ALTER TABLE twin_types ADD COLUMN description TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError as e:
            if "duplicate column" not in str(e).lower():
                raise
    pv_cols = {r["name"] for r in conn.execute("PRAGMA table_info(twin_pending_values)")}
    for col in ("content_snapshot", "client", "source_kind"):
        if col not in pv_cols:
            try:
                conn.execute(
                    f"ALTER TABLE twin_pending_values ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise
    # D1 存量回填（R1 P0-1）：只补空值不覆写治理侧（v0.3.9 domain 回填先例）；
    # 没有回填则既有部署库内置行 desc 永远空串、D1/D2 整体空转
    for kind in ("work_type", "audience", "purpose"):
        for t in taxonomy.all_types(kind):
            conn.execute(
                "UPDATE twin_types SET description=? WHERE type_kind=?"
                " AND code=? AND is_custom=0 AND (description='' OR description IS NULL)",
                (taxonomy.description_for(t.code), kind, t.code))
    has_tasks = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='twin_tasks'"
    ).fetchone() is not None
    if has_tasks:
        task_cols = {r["name"] for r in conn.execute("PRAGMA table_info(twin_tasks)")}
        for col in ("outcome", "available_tools"):
            if col not in task_cols:
                try:
                    conn.execute(f"ALTER TABLE twin_tasks ADD COLUMN {col} TEXT")
                except sqlite3.OperationalError as e:
                    # 首连竞窗（WS-A 补历史漏网：twin_evidence/pending_values 两环
                    # 有 duplicate-column 吞异常，此环此前没有——两进程并发首连
                    # 迁移，后到者撞列已在，吞掉即可）
                    if "duplicate column" not in str(e).lower():
                        raise
        # v0.7.6 WS2：revise 沿袭标记列（沿用上方 duplicate-column 守卫）
        if "deliverable_copied" not in task_cols:
            try:
                conn.execute("ALTER TABLE twin_tasks ADD COLUMN deliverable_copied"
                             " INTEGER NOT NULL DEFAULT 0")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise
        # v0.8.1 沉淀门留痕列（沿用 duplicate-column 守卫）
        if "no_sediment" not in task_cols:
            try:
                conn.execute("ALTER TABLE twin_tasks ADD COLUMN no_sediment"
                             " INTEGER NOT NULL DEFAULT 0")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise
        if "no_sediment_reason" not in task_cols:
            try:
                conn.execute("ALTER TABLE twin_tasks ADD COLUMN no_sediment_reason TEXT")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise
        # v0.9 项目规矩维度（mema #1796）：project 列存裸码（mini_clash），
        # project_raw 存用户/预匹配命中名原文——注入时拼 proj-{code} 哨兵，
        # 存裸码防 proj-proj- 双拼（方案 §1.3 D4）
        for col in ("project", "project_raw"):
            if col not in task_cols:
                try:
                    conn.execute(f"ALTER TABLE twin_tasks ADD COLUMN {col} TEXT")
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e).lower():
                        raise
        # 沉淀门部署水位：sediment_silent 统计只看门后增量——历史存量从未过门、
        # 绝大多数两源皆空，无水位则夜报首晚起夜夜误报。一次性写入，已存在则不动
        # （重复迁移不前移水位）。【放置约束】必须在 if has_tasks: 块内——合法性
        # 依赖「twin_tasks 存在 ⇒ twin_meta 存在」（两表同在 _SCHEMA 一个
        # executescript 原子建）；提到 _migrate 顶层会让全新库首连 OperationalError
        # 打穿 connect。新装库合法地永不写水位（get_meta 读 0=生而受门，行为正确）。
        conn.execute(
            "INSERT INTO twin_meta(key, value) VALUES('sediment_gate_since_id',"
            " (SELECT COALESCE(MAX(id), 0) FROM twin_tasks))"
            " ON CONFLICT(key) DO NOTHING")  # twin_meta.key 是 PRIMARY KEY，幂等
    ev_cols = {r["name"] for r in conn.execute("PRAGMA table_info(twin_evidence)")}
    for col, ddl in (("content", "TEXT NOT NULL DEFAULT ''"),
                     ("tags", "TEXT NOT NULL DEFAULT '[]'"),
                     ("source_ref", "TEXT NOT NULL DEFAULT ''"),
                     ("client", "TEXT NOT NULL DEFAULT ''")):
        if ev_cols and col not in ev_cols:
            try:
                conn.execute(f"ALTER TABLE twin_evidence ADD COLUMN {col} {ddl}")
            except sqlite3.OperationalError as e:
                # 首连竞窗（两进程同对旧库迁移，R2 P2-7）：后到者撞 duplicate
                # column——列已在（先到者已提交），吞掉即可
                if "duplicate column" not in str(e).lower():
                    raise
    # v0.5.1 历史归因回填：偏好条目落库时没记调用方，用同库审计的 write 记录补。
    # created_at 是插入时刻、审计 ts 是请求结束时刻，实测有 0-1s 偏移（uid1 精确 29、
    # ±1s 30；uid2 68 / 70），故用 ±1s 窗口。
    # 歧义判定用**同一个 ±1s 窗口**：窗口内若出现多个 client 就跳过。早先只校验
    # b.ts=a.ts（同一审计秒），但窗口跨秒时（如 10:00:00 的 A 与 10:00:01 的 B）
    # 守卫看不见，LIMIT 1 无 ORDER BY 会任取一个 → 把行归给错的人。归因错误比
    # 「未记录」更糟（用户无法分辨），故宁可少填。实测两租户窗口歧义 0 行，
    # 收紧口径后回填量不变（30 / 70）。
    # 只填空值（幂等）；LIMIT 5000 是锁上界，按 created_at 从新到旧取——审计表是
    # 约 20k 行环形表，越老的行越可能已找不到对应审计，优先处理新行。
    # 注意：若最新 5000 行全部匹配不上，本进程之后的启动会重复扫描同一批（不推进）；
    # 这是已知上限，不是「余量自动续跑」。
    if "client" in {r["name"] for r in conn.execute("PRAGMA table_info(twin_evidence)")}:
        try:
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='twin_audit'"
            ).fetchone() is not None:
                conn.execute(
                    "UPDATE twin_evidence SET client = COALESCE(("
                    " SELECT a.client FROM twin_audit a"
                    "  WHERE a.action='write' AND a.ok=1"
                    "    AND a.ts >= strftime('%Y-%m-%dT%H:%M:%S+00:00', twin_evidence.created_at, '-1 second')"
                    "    AND a.ts <= strftime('%Y-%m-%dT%H:%M:%S+00:00', twin_evidence.created_at, '+1 second')"
                    "    AND (SELECT COUNT(DISTINCT b.client) FROM twin_audit b"
                    "          WHERE b.action='write' AND b.ok=1"
                    "            AND b.ts >= strftime('%Y-%m-%dT%H:%M:%S+00:00', twin_evidence.created_at, '-1 second')"
                    "            AND b.ts <= strftime('%Y-%m-%dT%H:%M:%S+00:00', twin_evidence.created_at, '+1 second'))=1"
                    "  LIMIT 1), '')"
                    # 上界用 id 子查询而不是 UPDATE...LIMIT：标准构建未开
                    # SQLITE_ENABLE_UPDATE_DELETE_LIMIT，后者直接语法错。
                    " WHERE id IN (SELECT id FROM twin_evidence"
                    "               WHERE COALESCE(client,'')=''"
                    "               ORDER BY created_at DESC LIMIT 5000)"
                )
        except sqlite3.OperationalError as e:
            # 只读库/锁超时：回填不是迁移的必要条件，记日志后下个进程再试
            print(f"twin_evidence client backfill skipped: {e}", file=sys.stderr)
    # v0.9.2 变更记录出正文（mema #1816）：twin_prompt_versions 加 changelog_md
    # 列，存量行文末「版本间变更」节切出回填——prompt_md 从此是纯注入面（预算
    # 口径、task_start/get 注入自动变纯）。方案 docs/mema-twin-v0.9.2-changelog-
    # out-of-body-方案.md（轮 1 三线 + 轮 2 两线对抗评审定稿）。
    pv_cols = {r["name"] for r in conn.execute(
        "PRAGMA table_info(twin_prompt_versions)")}
    if "changelog_md" not in pv_cols:
        try:
            conn.execute(
                "ALTER TABLE twin_prompt_versions ADD COLUMN changelog_md TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError as e:
            # 首连竞窗（同上方 ev_cols 先例）：后到者吞 duplicate column
            if "duplicate column" not in str(e).lower():
                raise
    if "changelog_md" in {r["name"] for r in conn.execute(
            "PRAGMA table_info(twin_prompt_versions)")}:
        _backfill_changelog(conn)
    conn.commit()
    _migrated.add(key)
    # 镜像重写在 commit + 记账之后：孤儿检查里 db.connect() 的内层 _migrate
    # 被上方 _migrated 记账短路，不会递归。
    _rewrite_migration_mirrors()


def _backfill_changelog(conn: sqlite3.Connection) -> None:
    """存量「版本间变更」节回填（v0.9.2）：切分幂等（changelog_md='' 且 split
    出非 None tail 才动）。tail 含其他 ATX 标题（tail_has_atx，防吞 mid-body
    正文）、正文剥空、正文残留更早一节（residual——切走末节会留游离节在注入
    面，实施轮 2 P2）的行一律跳过 + stderr 记人工核对清单——每次进程启动重跑
    会重复记账，属预期（迁移段进程内记账，幂等且便宜）。镜像重写在 commit 后
    由 _rewrite_migration_mirrors 按内容命中派生（不依赖本次 delta——崩溃重入
    后 delta 为空仍能补写镜像）。"""
    from . import store  # 延迟导入防环（store 顶层 import db）
    changed = 0
    for row in conn.execute(
            "SELECT id, prompt_md, changelog_md FROM twin_prompt_versions").fetchall():
        if (row["changelog_md"] or "").strip():
            continue
        try:
            body, tail, tail_atx, residual = store.split_changelog(row["prompt_md"] or "")
        except Exception as e:  # 单行脏数据不 brick 首连，下个进程自愈
            print(f"changelog backfill split failed id={row['id']}: {e}", file=sys.stderr)
            continue
        if tail is None or not body.strip() or tail_atx or residual:
            if tail is not None and (tail_atx or not body.strip() or residual):
                print(f"changelog backfill skipped id={row['id']} "
                      f"(tail_has_atx={tail_atx}, body_empty={not body.strip()}, "
                      f"residual={residual})——请人工核对",
                      file=sys.stderr)
            continue
        try:
            conn.execute(
                "UPDATE twin_prompt_versions SET prompt_md=?, changelog_md=? WHERE id=?",
                (body, tail, row["id"]))
            changed += 1
        except sqlite3.OperationalError as e:
            print(f"changelog backfill update skipped id={row['id']}: {e}", file=sys.stderr)
    if changed:
        print(f"changelog backfill: {changed} rows split into changelog_md", file=sys.stderr)


def _mirror_dir_known_and_has_row(conn: sqlite3.Connection, wt: str) -> tuple[bool, bool]:
    """镜像目录处理前提（实施轮 2）：wt 是已知码（glb / aud- 命中受众清单 /
    proj- 命中项目清单 / 已知工种）且该码在版本表有行。未知码目录（人工备份
    backup_2026 类、白名单前历史遗留 CJK 码）一律不碰——备份文件不是镜像，
    削了 tail 无 sidecar 即丢史。"""
    from . import store  # 延迟导入防环
    aud = store.split_audience_profile(wt)
    proj = store.split_project(wt)
    if wt == store.GLOBAL_CODE:
        known = True
    elif aud is not None:
        known = store._is_known_audience(conn, aud)
    elif proj is not None:
        known = store._is_known_project(conn, proj)
    else:
        known = store.is_known_work_type(conn, wt)
    if not known:
        return False, False
    has_row = conn.execute(
        "SELECT 1 FROM twin_prompt_versions WHERE work_type=? LIMIT 1",
        (wt,)).fetchone() is not None
    return True, has_row


def _rewrite_migration_mirrors() -> None:
    """迁移镜像重写（v0.9.2，commit 成功后调用——先例 store.create_version
    先提交后写镜像，防 commit 失败 DB 回滚而镜像已瘦身的口径分裂）。

    重写集按**内容命中**派生，不依赖本次回填 delta（轮 2 P1：commit 后写镜像
    前崩溃 → 重跑 delta 为空 → 含节镜像永不补写）。处理前提：已知码目录
    （_mirror_dir_known_and_has_row——backup 类 ASCII 人工备份目录不碰）。孤儿
    目录（无 DB 行，恢复路径下镜像是归因史唯一载体）只处理 active.md：tail 落
    sidecar changelog.md（同 tail 幂等）后瘦身，v{n}.md 历史镜像整体跳过——
    tail 无处可落不硬切（宁可不纯不丢史，实施轮 2 P2）。有行目录全部 *.md 按
    内容重写；residual（正文含更早一节）与 tail_atx/body 空一样跳过+stderr，
    防渐进侵蚀（每启动再切一刀，实施轮 2 P1）。sidecar 读失败/写失败跳过该
    镜像。读侧与遍历 (OSError, UnicodeDecodeError) 跳过——不得 brick 首连。"""
    from . import store  # 延迟导入防环
    root = store.prompts_dir()
    try:
        entries = list(root.iterdir()) if root.exists() else []
    except OSError as e:
        print(f"changelog mirror rewrite skipped (root unreadable): {e}", file=sys.stderr)
        return
    for d in entries:
        # 廉价预过滤：隐藏/杂散项与非法 code 形态直接不碰（is_dir 也可能因坏
        # 符号链接抛 OSError，同口径吞——实施轮 2 P3）
        try:
            if (not d.is_dir() or d.name.startswith(".")
                    or not _CODE_RE.match(d.name)):
                continue
            md_files = sorted(d.glob("*.md"))
        except OSError as e:
            print(f"changelog mirror rewrite skipped {d}: {e}", file=sys.stderr)
            continue
        wt = d.name
        active_md = d / "active.md"
        try:
            conn = connect()
            try:
                known, has_row = _mirror_dir_known_and_has_row(conn, wt)
            finally:
                conn.close()
        except sqlite3.Error as e:
            print(f"changelog mirror rewrite skipped {wt}: {e}", file=sys.stderr)
            continue
        if not known:
            print(f"changelog mirror rewrite skipped {d}"
                  "（非已知码目录——人工备份/遗留目录不碰）", file=sys.stderr)
            continue
        if not has_row:
            # 孤儿目录：仅 active.md 走 sidecar 保史；v{n}.md 整体跳过
            others = [f for f in md_files
                      if f.name not in ("active.md", "changelog.md")]
            if others:
                print(f"changelog mirror rewrite skipped {d} 的 {len(others)} 个"
                      "历史版镜像（孤儿目录 tail 无处落，宁可不纯不丢史）",
                      file=sys.stderr)
            md_files = [f for f in md_files if f == active_md]
        for f in md_files:
            if f.name == "changelog.md":
                continue  # 孤儿 tail 的 sidecar 自身不参与重写
            try:
                content = f.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as e:
                print(f"changelog mirror rewrite read skipped {f}: {e}", file=sys.stderr)
                continue
            body, tail, tail_atx, residual = store.split_changelog(content)
            if tail is None or not body.strip() or tail_atx or residual:
                if tail is not None and (tail_atx or not body.strip() or residual):
                    print(f"changelog mirror rewrite skipped {f} "
                          f"(tail_has_atx={tail_atx}, body_empty={not body.strip()}, "
                          f"residual={residual})——请人工核对",
                          file=sys.stderr)
                continue
            if f == active_md and not has_row:
                sidecar = d / "changelog.md"
                try:
                    existing = sidecar.read_text(encoding="utf-8") if sidecar.exists() else ""
                except (OSError, UnicodeDecodeError) as e:
                    # 读失败与写失败同口径：跳过重写，不置空覆写丢史
                    print(f"changelog sidecar read failed {sidecar}: {e}"
                          "——镜像暂不重写（宁可不纯不丢史）", file=sys.stderr)
                    continue
                if tail in existing:
                    pass  # 幂等：上次已保过同段 tail（active.md 上次重写失败的重扫）
                else:
                    try:
                        store._atomic_write(
                            sidecar, (existing + ("\n" if existing else "")) + tail)
                    except OSError as e:
                        print(f"changelog sidecar write failed {sidecar}: {e}"
                              "——镜像暂不重写（宁可不纯不丢史）", file=sys.stderr)
                        continue
            try:
                store._atomic_write(f, body + "\n")
            except OSError as e:
                print(f"changelog mirror rewrite write failed {f}: {e}", file=sys.stderr)


def _seed_types(conn: sqlite3.Connection) -> None:
    # 空表才播种（对抗 review#6：53 条 INSERT+commit 每连接执行放大写锁竞争）；
    # INSERT OR IGNORE 而非 upsert：治理追加的别名/自建 canonical 不能被内置数据覆盖
    n = conn.execute("SELECT COUNT(*) AS c FROM twin_types").fetchone()["c"]
    if n:
        return
    ts = now_iso()
    for kind in taxonomy.KINDS:
        for t in taxonomy.all_types(kind):
            conn.execute(
                "INSERT OR IGNORE INTO twin_types"
                "(type_kind, code, label_zh, label_en, domain, aliases, is_custom, status, created_at)"
                " VALUES(?,?,?,?,?,?,0,'active',?)",
                (kind, t.code, t.zh, t.en, t.domain,
                 json.dumps(list(t.aliases), ensure_ascii=False), ts),
            )
    conn.commit()


def _rows_with_aliases(conn: sqlite3.Connection, kind: str, where: str) -> list[dict]:
    rows = conn.execute(
        f"SELECT * FROM twin_types WHERE type_kind=? AND {where}", (kind,)
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["aliases"] = json.loads(d.get("aliases") or "[]")
        out.append(d)
    return out


def type_rows(conn: sqlite3.Connection, kind: str) -> list[dict]:
    """全部 active 类型行（含内置行——治理 map 会往内置行追别名）。"""
    return _rows_with_aliases(conn, kind, "status='active'")


def custom_types(conn: sqlite3.Connection, kind: str) -> list[dict]:
    return _rows_with_aliases(conn, kind, "is_custom=1 AND status='active'")


def _ensure_type_row(conn: sqlite3.Connection, kind: str, code: str) -> sqlite3.Row:
    """取类型行；行缺失但属内置枚举时补播该行（轮2 P2-3：播种是表非空即跳过，
    后续版本给 taxonomy.py 加新内置码后，既有库不会有它的行——治理 map 到
    该码会炸 unknown canonical，且动态清单/匹配面口径分裂）。"""
    row = conn.execute(
        "SELECT * FROM twin_types WHERE type_kind=? AND code=?", (kind, code)
    ).fetchone()
    if row is not None:
        return row
    t = taxonomy.by_code(kind, code)
    if t is None:
        raise ValueError(f"unknown canonical: {kind}/{code}")
    conn.execute(
        "INSERT OR IGNORE INTO twin_types"
        "(type_kind, code, label_zh, label_en, domain, aliases, is_custom, status, created_at)"
        " VALUES(?,?,?,?,?,?,0,'active',?)",
        (kind, t.code, t.zh, t.en, t.domain,
         json.dumps(list(t.aliases), ensure_ascii=False), now_iso()),
    )
    conn.commit()
    return conn.execute(
        "SELECT * FROM twin_types WHERE type_kind=? AND code=?", (kind, code)
    ).fetchone()


def append_alias(conn: sqlite3.Connection, kind: str, code: str, alias: str,
                 commit: bool = True) -> list[str]:
    a = alias.strip()
    if not a:
        return json.loads((_ensure_type_row(conn, kind, code))["aliases"] or "[]")
    if "/" in a or "\\" in a or ".." in a:
        # 路径字符别名会经 playbook 镜像路径拼接外逃（对抗轮2 P0-1）——
        # 这类 raw 值不该被归一进体系，resolve 应走 reject 而非 map
        raise ValueError(f"别名含路径字符，拒绝归一：{a!r}（请改用 reject）")
    # v0.8.0：保留码/前缀不得作别名挂到真工种——否则 task_start/write 传
    # "glb"/"aud-x" 会被归一劫走到别处，绕过五入口对 glb 的字面短路
    # （#1748 WS8 评审 ④ 先例：append_alias 不经 validate_code_segment）
    # v0.9：proj- 同款守卫（项目规矩哨兵键空间，防别名劫走）
    if a == "glb" or a.startswith(("aud-", "pb-", "proj-")):
        raise ValueError(f"别名 {a!r} 是保留码/前缀（个人偏好层/受众画像/playbook/项目规矩），"
                         "不可映射到普通工种")
    if kind == "project":
        # v0.9（D6/R2 对抗 P1-6）：project 别名与全部既有 code/zh/aliases 做
        # casefold 等价撞检——normalize 全 casefold 匹配，双行候选会让解析按
        # 行序漂移注错项目（map 路径是 canonicalize 之外唯一进别名的口，
        # append_alias 精确比对拦不住大小写变体）。本 code 行也查：与自身既有
        # alias 仅大小写差异的重复变体同样拒（防别名表脏重复）。
        acf = "".join(a.casefold().split())
        for row in conn.execute(
                "SELECT code, label_zh, aliases FROM twin_types"
                " WHERE type_kind=? AND status='active'", (kind,)).fetchall():
            same = row["code"] == code
            sides = {"".join(str(row["code"]).strip().casefold().split()),
                     "".join(str(row["label_zh"]).strip().casefold().split())}
            for ex in json.loads(row["aliases"] or "[]"):
                sides.add("".join(str(ex).strip().casefold().split()))
            if acf in sides:
                if same:
                    raise ValueError(
                        f"别名 {a!r} 与 {kind}/{row['code']} 已有别名仅大小写/空格差异"
                        "——归一按 casefold 等价，挂了也是脏重复，拒")
                raise ValueError(
                    f"别名 {a!r} 与 {kind}/{row['code']} 的正名/别名仅大小写/空格差异"
                    "——归一按 casefold 匹配会双行漂移，不可挂；请换可区分的写法或改用"
                    " resolve(map) 归到该已有值")
    # 对抗 review#7：同一别名不允许挂到第二个 canonical——否则归一结果由行序决定，
    # 用户后一次治理会静默推翻前一次
    for row in conn.execute(
            "SELECT code, aliases FROM twin_types WHERE type_kind=? AND status='active'", (kind,)
    ).fetchall():
        if row["code"] != code and a in json.loads(row["aliases"] or "[]"):
            raise ValueError(f"别名 {a!r} 已属于 {kind}/{row['code']}，不能同时映射到 {kind}/{code}")
    row = _ensure_type_row(conn, kind, code)
    aliases = json.loads(row["aliases"] or "[]")
    if a not in aliases:
        aliases.append(a)
        conn.execute(
            "UPDATE twin_types SET aliases=? WHERE type_kind=? AND code=?",
            (json.dumps(aliases, ensure_ascii=False), kind, code),
        )
        if commit:
            # commit=False（v0.6 B4）：resolve 批量模式外层单事务，禁中途提交
            conn.commit()
    return aliases


def add_canonical(conn: sqlite3.Connection, kind: str, code: str, zh: str,
                  en: str = "", domain: str = "", aliases: list[str] | None = None,
                  commit: bool = True) -> None:
    code = validate_code_segment(code)
    zh = (zh or "").strip()
    if not zh:
        raise ValueError("canonicalize 需要 code 与 zh")
    # v0.9（R1 P1-7）：别名逐条过 append_alias 同款守卫（路径字符+保留前缀）——
    # canonicalize 的 aliases（含自动首别名 raw）此前零校验，"glb"/"proj-x" 挂进
    # 别名表会被 normalize 归一劫走到别处（#1748 WS8 同款洞的扩宽面）
    for a in (aliases or []):
        a = str(a).strip()
        if not a:
            continue
        if "/" in a or "\\" in a or ".." in a:
            raise ValueError(f"别名含路径字符，拒绝建档：{a!r}（请改用 reject）")
        if a == "glb" or a.startswith(("aud-", "pb-", "proj-")):
            raise ValueError(f"别名 {a!r} 是保留码/前缀（个人偏好层/受众画像/playbook/"
                             "项目规矩），不可作新值的别名")
    # domain 归一（轮2 对抗 P2-1）：strip+压平内部空白——F4 同域匹配按精确相等，
    # 前导空格/换行会让该工种与其域静默失联（借入借出双双失明），无任何告警
    domain = " ".join((domain or "").split())
    if taxonomy.by_code(kind, code) or any(r["code"] == code for r in custom_types(conn, kind)):
        raise ValueError(f"code 已存在: {kind}/{code}")
    conn.execute(
        "INSERT INTO twin_types(type_kind, code, label_zh, label_en, domain, aliases, is_custom, status, created_at)"
        " VALUES(?,?,?,?,?,?,1,'active',?)",
        (kind, code, zh, en, domain, json.dumps(aliases or [], ensure_ascii=False), now_iso()),
    )
    if commit:
        conn.commit()


def upsert_pending(conn: sqlite3.Connection, kind: str, raw_value: str,
                   content_snapshot: str = "", client: str = "",
                   source_kind: str = "") -> int:
    """归一门裁定义务票据（v0.3.8）：打回时创建/续接。UNIQUE(type_kind, raw_value)
    覆盖全部状态：reject 后同值再现必须复活为 pending（hit_count 续增），否则
    INSERT 撞约束让 IntegrityError 逸出工具边界。hit_count 口径 = 打回次数。
    返回值回查而非 lastrowid：冲突走 DO UPDATE 路径时 lastrowid 不可靠（新连接
    上是 0），同值重试会拿到脏票据 id。

    v0.6.2 D4：content_snapshot（打回时偏好正文全量——跨会话裁定的补写底稿）
    与 client（宿主归属）。DO UPDATE 用 COALESCE(NULLIF(?, ''), 列)——调用方
    缺省传空串不抹已有快照（R1 P2-5）。

    v0.6.3：source_kind（快照来源 write|task_start——R2 险-1 二义性结构化修复：
    task_start 的快照是建档 brief 非偏好正文，resolve 响应按来源区别引导）。"""
    conn.execute(
        "INSERT INTO twin_pending_values(type_kind, raw_value, created_at,"
        " content_snapshot, client, source_kind)"
        " VALUES(?,?,?,?,?,?)"
        " ON CONFLICT(type_kind, raw_value) DO UPDATE SET"
        " status='pending', resolved_code=NULL, hit_count=hit_count+1,"
        " content_snapshot=COALESCE(NULLIF(?, ''), content_snapshot),"
        " client=COALESCE(NULLIF(?, ''), client),"
        " source_kind=COALESCE(NULLIF(?, ''), source_kind)",
        (kind, raw_value, now_iso(), content_snapshot, client, source_kind,
         content_snapshot, client, source_kind),
    )
    row = conn.execute(
        "SELECT id FROM twin_pending_values WHERE type_kind=? AND raw_value=?",
        (kind, raw_value),
    ).fetchone()
    conn.commit()
    return int(row["id"])


def list_pending(conn: sqlite3.Connection, status: str = "pending") -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM twin_pending_values WHERE status=? ORDER BY hit_count DESC, id", (status,)
    ).fetchall()
    return [dict(r) for r in rows]


def set_pending(conn: sqlite3.Connection, pending_id: int, status: str,
                resolved_code: str | None, commit: bool = True) -> None:
    conn.execute(
        "UPDATE twin_pending_values SET status=?, resolved_code=? WHERE id=?",
        (status, resolved_code, pending_id),
    )
    if commit:
        conn.commit()


# ---- twin_evidence：偏好证据（v0.5.0 起本体自持，content 即正文）----


def _evidence_values(dims: dict, subject: str, content: str,
                     tags_json: str = "", source_ref: str = "",
                     client: str = "") -> tuple:
    """行值组（write 本地化与 import 共用）：dims 为 normalize 三维结果 dict，
    pending 维度 code 列存 NULL、raw 列存原始值。client = 调用方宿主标识
    （v0.5.1 起落库；空串表示无头/未记录，与历史行同义）。"""
    def _code(kind: str):
        d = dims.get(kind) or {}
        return d.get("code") if d.get("ok") else None

    return (_code("work_type"), _code("audience"), _code("purpose"),
            str((dims.get("work_type") or {}).get("raw") or ""),
            str((dims.get("audience") or {}).get("raw") or ""),
            str((dims.get("purpose") or {}).get("raw") or ""),
            subject or "", content or "", tags_json or "[]", source_ref or "",
            client or "", now_iso())


_EVIDENCE_INSERT = (
    "INSERT INTO twin_evidence"
    "(memory_id, work_type, audience, purpose,"
    " work_type_raw, audience_raw, purpose_raw, subject, content, tags,"
    " source_ref, client, created_at)"
    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)"
)


def _dedup_digest(text: str) -> str:
    """去重键（v0.6.1 S7 规范化升级）：NFKC 归一（全角→半角等）→ 连续空白压一
    → strip 后 sha256。落库 content 仍原样存——只影响比对键，判重面变宽
    （全角/多空白变体命中 duplicate），措辞改写仍不判重（语义检测缺位拍板不变）。"""
    import hashlib
    import unicodedata
    normalized = " ".join(unicodedata.normalize("NFKC", text or "").split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def add_local_evidence(conn: sqlite3.Connection, dims: dict, subject: str,
                       content: str, tags_json: str = "[]",
                       source_ref: str = "", client: str = "") -> dict:
    """write 本地化入口（v0.5.0）：词法去重 + 本地发号 + 插入，单 BEGIN IMMEDIATE
    事务覆盖（R2 P2-3：去重 SELECT 与发号/插入同事务，双宿主同文并发不双插）。

    发号弃 INSERT OR IGNORE（R1 实测：OR IGNORE 吞 UNIQUE 冲突，并发发号静默
    丢写且重试永不触发）——裸 INSERT + 撞号回退重试。返回
    {"duplicate": bool, "memory_id": int, "evidence_id": int}；duplicate=True 时
    memory_id/evidence_id 为既有行 id。"""
    code = (dims.get("work_type") or {}).get("code") if dims.get("work_type", {}).get("ok") else None
    digest = _dedup_digest(content)
    values = _evidence_values(dims, subject, content, tags_json, source_ref, client)
    for _attempt in range(3):
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            conn.rollback()  # legacy 隐式事务在场（罕见）：回退后重开
            conn.execute("BEGIN IMMEDIATE")
        try:
            if code:
                for row in conn.execute(
                        "SELECT memory_id, id, content FROM twin_evidence"
                        " WHERE work_type=? AND status IN ('uncompiled','compiled')",
                        (code,)).fetchall():
                    other = _dedup_digest(row["content"] or "")
                    if other == digest:
                        conn.rollback()
                        # evidence_id 沿历史契约 = memory_id（对外稳定标识；行自增
                        # id 是内部实现细节，不外露——R1 P2-11 统一口径）
                        return {"duplicate": True,
                                "memory_id": int(row["memory_id"]),
                                "evidence_id": int(row["memory_id"])}
            mid = int(conn.execute(
                "SELECT COALESCE(MAX(memory_id),0)+1 AS n FROM twin_evidence"
            ).fetchone()["n"])
            conn.execute(_EVIDENCE_INSERT, (mid, *values))
            conn.commit()
            # evidence_id 沿历史契约 = memory_id（与 duplicate 分支同义，R1 P2-11）
            return {"duplicate": False, "memory_id": mid, "evidence_id": mid}
        except sqlite3.IntegrityError:
            # 并发窗口内他事务先插了同号：回退重取 MAX（内容级去重已在他事务提交
            # 后的下次调用命中，这里只处理撞号）
            conn.rollback()
    raise sqlite3.OperationalError("twin_evidence 本地发号重试耗尽（并发冲突）")


def record_evidence(conn: sqlite3.Connection, memory_id: int,
                    dims: dict, subject: str = "", content: str = "",
                    tags_json: str = "[]", source_ref: str = "",
                    client: str = "") -> None:
    """显式 id 直插（import 专用，v0.5.0）：迁移保原 memory_id 不断
    `<!-- src -->` 溯源。裸 INSERT，撞 UNIQUE(memory_id) 抛 IntegrityError
    由导入器计数（回填行走 UPDATE 路径，不到这里）。"""
    values = _evidence_values(dims, subject, content, tags_json, source_ref, client)
    conn.execute(_EVIDENCE_INSERT, (int(memory_id), *values))
    conn.commit()


def backfill_evidence_content(conn: sqlite3.Connection, memory_id: int,
                              content: str, subject: str = "") -> str:
    """import 回填（v0.5.0）：既有指针行补正文 + subject 覆盖为 mema 现值；
    不动 status/compiled_version/dims（twin 侧生命周期保留）。返回处置结果：
    "missing"（行不存在，导入器走插新行）/ "same"（content 已一致，幂等跳过）/
    "backfilled"（发生回填）/ "conflict"（行已有**不同**非空正文——不覆盖，交
    导入器计冲突：该 id 在窗口期被本地写入占用的信号，人工核对）。"""
    row = conn.execute(
        "SELECT content, subject FROM twin_evidence WHERE memory_id=?",
        (int(memory_id),)).fetchone()
    if row is None:
        return "missing"
    old = row["content"] or ""
    if old == (content or ""):
        return "same"
    if old.strip():
        return "conflict"
    conn.execute(
        "UPDATE twin_evidence SET content=?,"
        " subject=CASE WHEN ?!='' THEN ? ELSE subject END"
        " WHERE memory_id=?",
        (content or "", subject or "", subject or "", int(memory_id)))
    conn.commit()
    return "backfilled"


def uncompiled_evidence(conn: sqlite3.Connection, work_type: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM twin_evidence"
        " WHERE work_type=? AND status='uncompiled'"
        " ORDER BY id",
        (work_type,),
    ).fetchall()
    return [dict(r) for r in rows]


def alive_evidence(conn: sqlite3.Connection, work_type: str) -> list[dict]:
    """该 work_type 的全部在世证据（v0.3.7 全量投影）：uncompiled + compiled，
    排除 void。compile 素材取数与 submit 验证门 G3 期望集的同一数据源——
    两处若各查各的会出现「素材来自 A、门期望来自 B」的集合分叉（评审 P2-2）。"""
    rows = conn.execute(
        "SELECT * FROM twin_evidence"
        " WHERE work_type=? AND status IN ('uncompiled','compiled')"
        " ORDER BY id",
        (work_type,),
    ).fetchall()
    return [dict(r) for r in rows]


def voided_evidence(conn: sqlite3.Connection, work_type: str) -> list[dict]:
    """该 work_type 已作废的证据行（素材包「已作废条款」节用）：只取指针信息，
    不读 mema 正文——作废条款的剔除按 `<!-- src -->` 溯源对位旧版参考即可。"""
    rows = conn.execute(
        "SELECT memory_id, subject, compiled_version FROM twin_evidence"
        " WHERE work_type=? AND status='void'"
        " ORDER BY id",
        (work_type,),
    ).fetchall()
    return [dict(r) for r in rows]


def voided_audience_evidence(conn: sqlite3.Connection, audience: str) -> list[dict]:
    """某受众已作废的证据行（画像素材包「已作废条款」节用，评审轮1 P1-2）：按
    audience 查——受众相关行（跨类型行 + aud- 受众级行）的 work_type 各不相同，
    按 work_type 查画像侧永远落空。"""
    rows = conn.execute(
        "SELECT memory_id, subject, compiled_version, work_type FROM twin_evidence"
        " WHERE audience=? AND status='void'"
        " ORDER BY id",
        (audience,),
    ).fetchall()
    return [dict(r) for r in rows]


def evidence_stats(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute(
        "SELECT work_type, COUNT(*) AS n FROM twin_evidence"
        " WHERE status='uncompiled' AND work_type IS NOT NULL"
        " AND work_type NOT LIKE 'aud-%'"  # aud- 是受众画像证据行，不属于任何类型的编译队列
        " GROUP BY work_type",
    ).fetchall()
    return {r["work_type"]: int(r["n"]) for r in rows}


def audience_evidence(conn: sqlite3.Connection, audience: str,
                      exclude_work_type: str | None = None) -> list[dict]:
    """某受众的全部证据（v0.3.6）：含跨类型行（work_type=真类型）与受众级行
    （work_type=aud-{audience}），不分 compiled——画像是全量投影，compiled 状态
    属于类型编译生命周期（AR-2）。exclude_work_type 用于注入雏形去重（该类型的
    行已在 persona_supplement 里）；aud-{audience} 行永远包含（AR-3）。
    v0.3.7：void 行排除——作废条款不进画像投影，受众证据计数随之变化触发
    audience_stale 重抽象。"""
    rows = conn.execute(
        "SELECT * FROM twin_evidence WHERE audience=?"
        " AND status != 'void'"
        " AND (work_type LIKE 'aud-%' OR work_type IS NOT ?)"
        " ORDER BY id",
        (audience, exclude_work_type),
    ).fetchall()
    return [dict(r) for r in rows]


def void_evidence(conn: sqlite3.Connection, memory_id: int) -> dict | None:
    """作废一条证据（v0.3.7 冲突裁定「新替旧/撤销新写的」执行机制）：行级
    status='void'（保留 compiled_version 痕迹供 stale 判定与作废条款节溯源），
    全链路（compile 全量集合/增补/画像投影/统计）按 status 过滤天然排除。
    单向不可逆、幂等（重复 void 返回带 already_void 标记，不再重复触发 stale）；
    返回作废前行（无此行返回 None）。"""
    row = conn.execute(
        "SELECT * FROM twin_evidence WHERE memory_id=?", (int(memory_id),)
    ).fetchone()
    if row is None:
        return None
    d = dict(row)
    if d["status"] != "void":
        conn.execute(
            "UPDATE twin_evidence SET status='void' WHERE memory_id=?", (int(memory_id),)
        )
        conn.commit()
        d["already_void"] = False
    else:
        d["already_void"] = True
    return d


def mark_compiled(conn: sqlite3.Connection,
                  memory_ids: list[int], version: int, work_type: str) -> int:
    """对抗 review#2：必须限定 work_type——否则 submit 带错 id 会把别的类型的
    未编译证据永久吞掉（compiled_version 还指向错误版本）。"""
    if not memory_ids:
        return 0
    ph = ",".join("?" for _ in memory_ids)
    cur = conn.execute(
        f"UPDATE twin_evidence SET status='compiled', compiled_version=?"
        f" WHERE work_type=? AND status='uncompiled' AND memory_id IN ({ph})",
        (version, work_type, *[int(i) for i in memory_ids]),
    )
    conn.commit()
    return cur.rowcount
