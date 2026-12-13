"""达梦（DM8）人工验收脚本 —— 只操作 DJTEST 模式。

用途：把《达梦生产验收清单.md》里能在代码层自动跑的项一次性跑完。
约束：
  * 所有 DDL / DML 均带 ``"DJTEST".`` 前缀，**不会触碰其它模式**；
  * 唯一例外是只读的系统视图计数（用于验证连接泄漏），不改任何数据；
  * 建表用固定前缀 ``QA_DM_``，结束时只删除本脚本创建的表。

运行：
    set QT_QPA_PLATFORM=offscreen
    python tests/manual_dm_acceptance.py
"""

import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.connection_manager import (  # noqa: E402
    ConnectionManager as CM,
    _open_connection,
)
from core.crypto_utils import decrypt_password  # noqa: E402
from models.connection_config import ConnectionConfig  # noqa: E402

SCHEMA = "DJTEST"
TABLE = "QA_DM_TEST_20261023"
FQTN = f'"{SCHEMA}"."{TABLE}"'
CONFIG_PATH = r"D:\002-AiLaboratory\PM\DB\DBQueryTool-1.2.4\data\connections.json"

results = []


def check(item, name, ok, detail=""):
    results.append((item, name, bool(ok), detail))
    flag = "PASS" if ok else "FAIL"
    print(f"[{flag}] {item} {name}" + (f" -> {detail}" if detail else ""))
    return ok


def load_config():
    raw = json.load(open(CONFIG_PATH, encoding="utf-8"))
    node = raw["items"][0]["connection"]
    cfg = ConnectionConfig(id="qa-dm", name="qa", db_type="dm")
    cfg.host = node["host"]
    cfg.port = node["port"]
    cfg.user = node["user"]
    cfg.encrypted_password = node["encrypted_password"]
    cfg.database = SCHEMA
    return cfg


def drop_table_if_exists(cfg):
    """只删本脚本自己的表（走驱动直连，应用的安全规则不允许 DROP）。"""
    conn = _open_connection(cfg)
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT COUNT(*) FROM ALL_TABLES WHERE OWNER = ? AND TABLE_NAME = ?",
            (SCHEMA, TABLE),
        )
        exists = cur.fetchone()[0]
        if exists:
            cur.execute(f"DROP TABLE {FQTN}")
            conn.commit()
            print(f"[清理] 已删除遗留测试表 {FQTN}")
    finally:
        conn.close()


def session_count(cfg):
    """只读计数：当前账号在服务端的会话数（验证连接泄漏用）。"""
    conn = _open_connection(cfg)
    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM V$SESSIONS WHERE USER_NAME = ?", (cfg.user,))
        return cur.fetchone()[0]
    finally:
        conn.close()


def main():
    cfg = load_config()
    print(f"目标：{cfg.host}:{cfg.port} / 模式 {SCHEMA} / 用户 {cfg.user}")
    assert decrypt_password(cfg.encrypted_password), "密码解密失败"
    print("-" * 78)

    # ---------- C. 测试连接 ----------
    ok_count = 0
    durations = []
    last_msg = ""
    for _ in range(5):
        t0 = time.monotonic()
        ok, msg = CM.test_connection(cfg)
        durations.append(round(time.monotonic() - t0, 2))
        ok_count += 1 if ok else 0
        last_msg = msg
    check("C01", "测试连接 5/5 成功", ok_count == 5, f"{ok_count}/5 耗时 {durations}")
    check("C01", "返回版本信息", "版本" in last_msg or "8.1" in last_msg, last_msg.replace("\n", " ")[:80])

    # ---------- D. 元数据（只读） ----------
    ok, dbs = CM.list_databases(cfg)
    check("D01", "模式列表可取", ok, f"共 {len(dbs) if ok else dbs} 个模式")
    check("D01", "包含 DJTEST", ok and SCHEMA in dbs)

    ok, tables = CM.list_tables(cfg, SCHEMA)
    check("D02", f"{SCHEMA} 表列表可取（当前 {len(tables) if ok else '-'} 张）", ok, str(tables)[:120])
    check("D04", "空模式返回空列表而非报错", ok and isinstance(tables, list))

    ok, views = CM.list_views(cfg, SCHEMA)
    check("D06", f"{SCHEMA} 视图列表可取", ok, str(views)[:80])

    # ---------- F03. 多语句建表脚本 ----------
    drop_table_if_exists(cfg)
    ddl_script = f"""-- 达梦验收测试表（脚本仅作用于 DJTEST）
CREATE TABLE {FQTN} (
  ID BIGINT NOT NULL,
  NAME VARCHAR(50) NOT NULL,
  REMARK CLOB,
  CREATED_AT TIMESTAMP DEFAULT SYSDATE,
  CONSTRAINT PK_{TABLE} PRIMARY KEY (ID)
);
COMMENT ON TABLE {FQTN} IS '验收测试表';
COMMENT ON COLUMN {FQTN}.ID IS '主键id';
COMMENT ON COLUMN {FQTN}.REMARK IS '备注;含分号的注释';
COMMENT ON COLUMN {FQTN}.NAME IS '名称';"""
    ok, res = CM.execute_query(cfg, SCHEMA, ddl_script)
    check("F03", "多语句建表脚本执行成功", ok, str(res)[:160] if not ok else "")
    if ok:
        check("F03", "语句计数为 5 条", res.statement_count == 5, f"statement_count={res.statement_count}")
        check("F03", "事务已提交", res.committed, f"committed={res.committed}")

    ok, tables = CM.list_tables(cfg, SCHEMA)
    check("D03", "新表出现在表列表", ok and TABLE in tables, str(tables)[:120])

    ok, cols = CM.get_table_columns(cfg, SCHEMA, TABLE)
    names = [c["name"] for c in cols] if ok else []
    check("D04", "字段列表正确", ok and names == ["ID", "NAME", "REMARK", "CREATED_AT"], str(names))
    if ok:
        remark = next((c for c in cols if c["name"] == "REMARK"), {})
        check("D05", "字段注释取到（含分号）", "备注;含分号的注释" in str(remark.get("comment")),
              f"REMARK.comment={remark.get('comment')!r}")
        ts = next((c for c in cols if c["name"] == "CREATED_AT"), {})
        check("D04", "类型与默认值可读", "TIMESTAMP" in str(ts.get("type", "")).upper(), f"{ts.get('type')}")

    # ---------- G. DDL ----------
    ok, ddl = CM.get_table_ddl(cfg, SCHEMA, TABLE)
    check("G01", "DDL 可取", ok, "" if ok else str(ddl)[:120])
    if ok:
        check("G01", f"来源标注={ddl.status}/{ddl.source}", bool(ddl.ddl.strip()),
              f"len={len(ddl.ddl)}")
        upper = ddl.ddl.upper()
        check("G02", "DDL 含字段定义", "ID" in upper and "REMARK" in upper)
        check("G02", "DDL 含主键约束", "PRIMARY KEY" in upper or "PK_" in upper)

    # ---------- F07. 含分号字面量 + 中文 + CLOB ----------
    insert_script = f"""INSERT INTO {FQTN} (ID, NAME, REMARK) VALUES (1, '单位A', '普通备注');
INSERT INTO {FQTN} (ID, NAME, REMARK) VALUES (2, '是否已删除;记录删除的时间戳', '含分号的字面量');
INSERT INTO {FQTN} (ID, NAME, REMARK) VALUES (3, '单位C', '中文字符串与emoji测试');"""
    ok, res = CM.execute_query(cfg, SCHEMA, insert_script)
    check("F07", "含分号字面量的脚本执行成功", ok, str(res)[:160] if not ok else "")
    if ok:
        check("F07", "影响行数 3", res.affected_rows == 3, f"affected={res.affected_rows}")
        check("F07", "语句计数 3", res.statement_count == 3, f"count={res.statement_count}")

    # ---------- E. 预览 / ROWNUM / CLOB ----------
    ok, payload = CM.query_table_preview(cfg, SCHEMA, TABLE)
    if ok:
        columns, rows = payload
        check("E01", "双击预览出数据", len(rows) == 3, f"{len(rows)} 行 / {len(columns)} 列")
        remark_idx = [i for i, c in enumerate(columns) if "REMARK" in c.upper()]
        if remark_idx:
            values = [r[remark_idx[0]] for r in rows]
            check("E03", "CLOB 显示为文本而非对象", all(isinstance(v, str) or v is None for v in values),
                  str([type(v).__name__ for v in values]))
            check("E03", "CLOB 内容完整", any("含分号的字面量" in str(v) for v in values),
                  str(values)[:120])
        name_idx = [i for i, c in enumerate(columns) if c.upper() == "NAME"]
        if name_idx:
            cname = [str(r[name_idx[0]]) for r in rows]
            check("E07", "中文不乱码", any("单位" in v for v in cname), str(cname)[:100])
    else:
        check("E01", "双击预览出数据", False, str(payload)[:120])

    ok, res = CM.execute_query(cfg, SCHEMA, f"SELECT * FROM {FQTN} ORDER BY ID")
    if ok:
        check("F01", "单条 SELECT 出结果集", res.has_result_set and res.total_count == 3,
              f"rows={res.total_count}")
        types = {type(v).__name__ for row in res.rows for v in row}
        check("E03", "结果集内无 Lob 对象", not any("Lob" in t for t in types), str(types))

    # ---------- F05. 安全规则 ----------
    ok, msg = CM.execute_query(cfg, SCHEMA, f'DROP TABLE {FQTN}')
    check("F05", "DROP TABLE 被拒绝", (not ok) and "不允许删除表" in str(msg), str(msg)[:80])

    ok, msg = CM.execute_query(cfg, SCHEMA, f'DELETE FROM {FQTN}')
    check("F11", "无 WHERE 的 DELETE 被拒绝", not ok, str(msg)[:80])

    # ---------- F04. 脚本中途失败 ----------
    fail_script = f"""CREATE TABLE "{SCHEMA}"."QA_DM_FAIL_CASE" (ID BIGINT);
COMMENT ON COLUMN "{SCHEMA}"."QA_DM_FAIL_CASE".NOT_EXIST IS '故意写错';"""
    ok, msg = CM.execute_query(cfg, SCHEMA, fail_script)
    text = str(msg)
    check("F04", "中途失败有语句定位", (not ok) and "第 2/2 条语句" in text, text.replace("\n", " ")[:120])
    check("F04", "追加达梦隐式提交告警", "隐式提交" in text, text.replace("\n", " ")[:160])
    # 收尾：这条失败脚本的 CREATE 已被隐式提交，必须清理（仍在 DJTEST 内）
    conn = _open_connection(cfg)
    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM ALL_TABLES WHERE OWNER = ? AND TABLE_NAME = 'QA_DM_FAIL_CASE'", (SCHEMA,))
        if cur.fetchone()[0]:
            cur.execute(f'DROP TABLE "{SCHEMA}"."QA_DM_FAIL_CASE"')
            conn.commit()
            print("[清理] 已删除失败用例残留表 QA_DM_FAIL_CASE")
    finally:
        conn.close()

    # ---------- I01. 连接泄漏 ----------
    before = session_count(cfg)
    for _ in range(20):
        t = threading.Thread(target=lambda: CM.list_tables(cfg, SCHEMA))
        t.start()
        t.join()
    after = session_count(cfg)
    check("I01", "20 次后台任务后会话数不线性增长", after - before < 15,
          f"前 {before} / 后 {after} / 增加 {after - before}")
    check("I01", "本地缓存条数受控", len(CM._active_connections) <= 20,
          f"缓存条数={len(CM._active_connections)}")

    # ---------- 清理 ----------
    drop_table_if_exists(cfg)
    ok, tables = CM.list_tables(cfg, SCHEMA)
    leftovers = [t for t in tables if t.startswith("QA_DM_")] if ok else []
    check("CLEAN", "测试表已清理，模式内无 QA_DM_* 残留", not leftovers, str(leftovers))

    # ---------- 汇总 ----------
    print("=" * 78)
    failed = [r for r in results if not r[2]]
    print(f"共 {len(results)} 项，通过 {len(results) - len(failed)}，失败 {len(failed)}")
    for item, name, _ok, detail in failed:
        print(f"  ✗ {item} {name} -> {detail}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
