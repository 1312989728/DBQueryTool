import unittest

from core.connection_manager import (
    classify_sql_statement,
    get_transaction_confirmation_statements,
    split_sql_statements,
    validate_sql_safety,
)


SCRIPT_SAMPLE = '''CREATE TABLE "DJTEST"."UNIT_OF_MEASURE_DEFINITION" (
"ID" BIGINT NOT NULL,
"UNIT_CODE" VARCHAR(50) NOT NULL,
PRIMARY KEY ("ID")
);
COMMENT ON TABLE "DJTEST"."UNIT_OF_MEASURE_DEFINITION" IS '计量单位定义表';
COMMENT ON COLUMN "DJTEST"."UNIT_OF_MEASURE_DEFINITION"."ID" IS '主键id';'''


class SqlSafetyTests(unittest.TestCase):
    def assertBlocked(self, sql):
        safe, message = validate_sql_safety(sql)
        self.assertFalse(safe, sql)
        self.assertTrue(message)

    def test_delete_requires_effective_filter(self):
        self.assertBlocked("DELETE FROM users")
        self.assertBlocked("DELETE FROM users WHERE 1 = 1")
        self.assertBlocked("/*x*/ DELETE FROM users WHERE TRUE")
        self.assertBlocked("DELETE FROM users WHERE id = id")
        self.assertBlocked("DELETE FROM users WHERE name LIKE '%'")
        self.assertBlocked("DELETE FROM users WHERE id = 7 OR 2 > 1")
        self.assertBlocked("DELETE FROM users WHERE id = 7 OR 1")
        self.assertBlocked("DELETE FROM users WHERE id = 7 OR 1e2")
        self.assertBlocked("DELETE FROM users WHERE note = '--' OR 1=1")
        self.assertTrue(validate_sql_safety("DELETE FROM users WHERE id = 7")[0])
        self.assertTrue(
            validate_sql_safety("DELETE FROM users WHERE id = 7 -- OR 1=1")[0]
        )
        self.assertTrue(validate_sql_safety("DELETE FROM users WHERE id = 7 OR 0")[0])
        self.assertTrue(
            validate_sql_safety("DELETE FROM users WHERE 1=1 AND id = 7")[0]
        )

    def test_destructive_schema_operations_are_blocked(self):
        for sql in (
            "TRUNCATE TABLE users",
            "DROP TABLE users",
            "DROP DATABASE production",
            "DROP SCHEMA public",
            "DROP USER app_user",
            "DROP TABLESPACE data_ts",
        ):
            with self.subTest(sql=sql):
                self.assertBlocked(sql)

    def test_mysql_executable_comments_cannot_hide_destructive_operations(self):
        for sql in (
            "/*!50000 DROP TABLE users */",
            "/*M!100000 TRUNCATE TABLE users */",
            "DELETE FROM users /*! WHERE 1=1 */",
            "DELETE FROM users WHERE id=7 /*! OR 1=1 */",
            "/*! DELETE FROM users */",
            "SELECT 1; /*!99999 DROP DATABASE production */",
        ):
            with self.subTest(sql=sql):
                safe, message = validate_sql_safety(sql, "mysql")
                self.assertFalse(safe)
                self.assertIn("已禁止", message)

    def test_mysql_executable_mutations_require_confirmation(self):
        for sql, kind, risk in (
            ("/*!50000 UPDATE users SET active=0 */", "UPDATE", "missing_where"),
            ("/*M! UPDATE users SET active=0 WHERE id=7 */", "UPDATE", ""),
            ("/*! INSERT INTO users(id) VALUES(7) */", "INSERT", ""),
            ("/*! CALL cleanup() */", "PROCEDURAL", "opaque_procedural_block"),
        ):
            with self.subTest(sql=sql):
                confirmations = get_transaction_confirmation_statements(sql, "mysql")
                self.assertEqual([(item[1], item[3]) for item in confirmations], [(kind, risk)])

    def test_executable_conditions_do_not_fake_safe_where_clauses(self):
        for sql in (
            "DELETE FROM users /*!50000 WHERE id=7 */",
            "DELETE FROM users /*M!100000 WHERE id=7 */",
        ):
            with self.subTest(sql=sql):
                safe, _message = validate_sql_safety(sql, "mysql")
                self.assertFalse(safe)
        confirmations = get_transaction_confirmation_statements(
            "UPDATE users SET active=0 /*!99999 WHERE id=7 */", "mysql"
        )
        self.assertEqual(confirmations[0][3], "missing_where")

    def test_mysql_executable_comment_script_is_preserved_for_server_execution(self):
        sql = "/*!50000 SET @saved_mode=@@sql_mode */; SELECT 1"
        self.assertEqual(split_sql_statements(sql, db_type="mysql"), [
            "/*!50000 SET @saved_mode=@@sql_mode */", "SELECT 1",
        ])
        self.assertTrue(validate_sql_safety(sql, "mysql")[0])

    def test_mixed_version_guards_cannot_hide_unfiltered_delete(self):
        for sql in (
            "/*!50000 DELETE FROM users */ /*!80000 WHERE id=7 */",
            "/*M!100000 DELETE FROM users */ /*M!110000 WHERE id=7 */",
            "/*!50000 DELETE FROM users */ /*M!100000 WHERE id=7 */",
            "/*M!100000 DELETE FROM users */ /*!80000 WHERE id=7 */",
        ):
            with self.subTest(sql=sql):
                self.assertFalse(validate_sql_safety(sql, "mysql")[0])

    def test_mixed_version_update_confirmation_uses_highest_risk(self):
        confirmations = get_transaction_confirmation_statements(
            "/*!50000 UPDATE users SET active=0 */ /*!80000 WHERE id=7 */", "mysql"
        )
        self.assertEqual([(item[1], item[3]) for item in confirmations],
                         [("UPDATE", "missing_where")])

    def test_equal_version_guards_keep_complete_delete_condition(self):
        for sql in (
            "/*!50000 DELETE FROM users */ /*!50000 WHERE id=7 */",
            "/*M!100000 DELETE FROM users */ /*M!100000 WHERE id=7 */",
        ):
            with self.subTest(sql=sql):
                self.assertTrue(validate_sql_safety(sql, "mysql")[0])

    def test_executable_markers_in_literals_and_regular_comments_stay_inert(self):
        for sql in (
            "SELECT '/*! DROP TABLE users */'",
            'SELECT "/*M! DELETE FROM users */"',
            "SELECT 1 /* ordinary /*! DROP TABLE users */",
            "SELECT 1 # /*! DROP TABLE users */\n",
            "SELECT 1 -- /*! DROP TABLE users */\n",
        ):
            with self.subTest(sql=sql):
                self.assertTrue(validate_sql_safety(sql, "mysql")[0])
                self.assertEqual(get_transaction_confirmation_statements(sql, "mysql"), [])

    def test_drop_objects_outside_blocklist_require_confirmation(self):
        confirmations = get_transaction_confirmation_statements(
            "DROP VIEW monthly_report; DROP INDEX ix_users_name"
        )

        self.assertEqual(
            [(position, kind, reason) for position, kind, _, reason in confirmations],
            [(1, "DROP", "destructive_ddl"), (2, "DROP", "destructive_ddl")],
        )
        self.assertFalse(
            get_transaction_confirmation_statements("DROP TABLE users")
        )

    def test_external_data_and_privilege_statements_require_confirmation(self):
        sql = (
            "COPY users TO '/tmp/users.csv'; "
            "LOAD DATA INFILE '/tmp/users.csv' INTO TABLE users; "
            "BULK INSERT dbo.users FROM 'C:/users.csv'; "
            "GRANT SELECT ON users TO reporting; "
            "ALTER USER reporting ACCOUNT LOCK"
        )

        confirmations = get_transaction_confirmation_statements(sql)
        self.assertEqual(
            [(position, kind, reason) for position, kind, _, reason in confirmations],
            [
                (1, "EXTERNAL_DATA", "external_data_access"),
                (2, "EXTERNAL_DATA", "external_data_access"),
                (3, "EXTERNAL_DATA", "external_data_access"),
                (4, "PRIVILEGE", "privilege_change"),
                (5, "PRIVILEGE", "privilege_change"),
            ],
        )

    def test_literal_semicolon_is_not_a_statement_separator(self):
        self.assertTrue(validate_sql_safety("SELECT ';' AS value")[0])
        self.assertEqual(len(split_sql_statements("SELECT ';' AS value")), 1)
        self.assertEqual(
            split_sql_statements("SELECT ';' AS a; SELECT 2"),
            ["SELECT ';' AS a", "SELECT 2"],
        )

    def test_escaped_sqlserver_bracket_does_not_end_identifier(self):
        sql = "SELECT [name]];tail] FROM dbo.users;"

        self.assertEqual(
            split_sql_statements(sql),
            ["SELECT [name]];tail] FROM dbo.users"],
        )
        self.assertEqual(classify_sql_statement(sql), "SELECT")
        self.assertTrue(validate_sql_safety(sql)[0])

    def test_ddl_script_with_comments_is_allowed(self):
        self.assertEqual(len(split_sql_statements(SCRIPT_SAMPLE)), 3)
        safe, message = validate_sql_safety(SCRIPT_SAMPLE)
        self.assertTrue(safe, message)

    def test_script_is_rejected_when_any_statement_is_dangerous(self):
        safe, message = validate_sql_safety("SELECT 1; DELETE FROM users")
        self.assertFalse(safe)
        self.assertIn("第 2/2 条语句", message)
        safe, message = validate_sql_safety(
            "CREATE TABLE t (id INT); DROP TABLE users; SELECT 1"
        )
        self.assertFalse(safe)
        self.assertIn("第 2/3 条语句", message)

    def test_confirmation_covers_mutations_after_read_statements(self):
        confirmations = get_transaction_confirmation_statements(
            "SELECT 1; UPDATE users SET enabled = 0"
        )

        self.assertEqual(
            confirmations,
            [(2, "UPDATE", "UPDATE users SET enabled = 0", "missing_where")],
        )

    def test_confirmation_summarizes_each_mutation_in_script(self):
        confirmations = get_transaction_confirmation_statements(
            "SELECT 1; INSERT INTO users(id) VALUES (1); "
            "UPDATE users SET enabled = 1 WHERE id = 1"
        )

        self.assertEqual(
            [(position, statement_type, risk_reason) for (
                position, statement_type, _, risk_reason
            ) in confirmations],
            [(2, "INSERT", ""), (3, "UPDATE", "")],
        )

    def test_update_with_obviously_true_filter_is_high_risk(self):
        confirmations = get_transaction_confirmation_statements(
            "UPDATE users SET enabled = 0 WHERE id = 7 OR 1 = 1"
        )

        self.assertEqual(confirmations[0][3], "tautological_where")

    def test_update_with_literal_containing_or_is_not_high_risk(self):
        confirmations = get_transaction_confirmation_statements(
            "UPDATE users SET enabled = 0 WHERE note = 'OR 1 = 1'"
        )

        self.assertEqual(confirmations[0][3], "")

    def test_anonymous_procedural_block_requires_explicit_confirmation(self):
        confirmations = get_transaction_confirmation_statements(
            "BEGIN DELETE FROM users; COMMIT; END;", "oracle"
        )

        self.assertEqual(
            confirmations,
            [
                (
                    1,
                    "PROCEDURAL",
                    "BEGIN DELETE FROM users; COMMIT; END;",
                    "opaque_procedural_block",
                )
            ],
        )

    def test_procedure_invocations_require_confirmation(self):
        for sql in (
            "CALL purge_old_rows()",
            "EXEC dbo.purge_old_rows",
            "EXECUTE dbo.purge_old_rows",
        ):
            with self.subTest(sql=sql):
                confirmations = get_transaction_confirmation_statements(sql)
                self.assertEqual(
                    [(kind, reason) for _, kind, _, reason in confirmations],
                    [("PROCEDURAL", "opaque_procedural_block")],
                )

    def test_postgresql_do_block_requires_confirmation(self):
        confirmations = get_transaction_confirmation_statements(
            "DO $$ BEGIN DELETE FROM users; END $$", "postgresql"
        )

        self.assertEqual(
            [(kind, reason) for _, kind, _, reason in confirmations],
            [("PROCEDURAL", "opaque_procedural_block")],
        )

    def test_procedural_block_after_read_statement_requires_confirmation(self):
        sql = "SELECT 1 FROM DUAL; BEGIN DELETE FROM users; COMMIT; END;"
        statements = split_sql_statements(sql, db_type="oracle")
        self.assertEqual(
            statements,
            ["SELECT 1 FROM DUAL", "BEGIN DELETE FROM users; COMMIT; END;"],
        )
        confirmations = get_transaction_confirmation_statements(sql, "oracle")

        self.assertEqual(
            [(position, kind, reason) for position, kind, _, reason in confirmations],
            [(2, "PROCEDURAL", "opaque_procedural_block")],
        )

    def test_declare_block_after_other_statement_stays_intact(self):
        sql = (
            "SELECT 1 FROM DUAL;\n"
            "DECLARE\n  row_count NUMBER;\n"
            "BEGIN\n  SELECT COUNT(*) INTO row_count FROM users;\n"
            "  IF row_count > 0 THEN NULL; END IF;\n"
            "END;\n/\nSELECT 2 FROM DUAL;"
        )

        self.assertEqual(
            split_sql_statements(sql, db_type="oracle"),
            [
                "SELECT 1 FROM DUAL",
                "DECLARE\n  row_count NUMBER;\n"
                "BEGIN\n  SELECT COUNT(*) INTO row_count FROM users;\n"
                "  IF row_count > 0 THEN NULL; END IF;\n"
                "END;",
                "SELECT 2 FROM DUAL",
            ],
        )

    def test_nested_plsql_blocks_and_case_expression_stay_intact(self):
        sql = (
            "SELECT 1 FROM DUAL;\n"
            "BEGIN\n"
            "  value := CASE WHEN enabled = 1 THEN 'yes' ELSE 'no' END;\n"
            "  BEGIN NULL; END;\n"
            "END;\n"
            "SELECT 2 FROM DUAL"
        )

        self.assertEqual(
            split_sql_statements(sql, db_type="oracle"),
            [
                "SELECT 1 FROM DUAL",
                "BEGIN\n"
                "  value := CASE WHEN enabled = 1 THEN 'yes' ELSE 'no' END;\n"
                "  BEGIN NULL; END;\n"
                "END;",
                "SELECT 2 FROM DUAL",
            ],
        )

    def test_comment_only_segments_are_dropped(self):
        sql = "SELECT 1;\n-- 说明\n/* 另一段注释 */\nSELECT 2;\n-- 结尾注释没有语句"
        statements = split_sql_statements(sql)
        self.assertEqual(len(statements), 2)
        self.assertTrue(statements[0].startswith("SELECT 1"))
        self.assertTrue(statements[1].endswith("SELECT 2"))

    def test_parentheses_do_not_split(self):
        sql = "CREATE TABLE t (id INT, note VARCHAR(9) DEFAULT 'a;b');"
        self.assertEqual(len(split_sql_statements(sql)), 1)

    def test_plsql_block_stays_in_one_piece(self):
        block = "BEGIN\n  UPDATE t SET a=1 WHERE id=2;\n  COMMIT;\nEND;"
        self.assertEqual(len(split_sql_statements(block)), 1)

    def test_dollar_quoted_body_is_not_split(self):
        sql = "DO $$ BEGIN PERFORM 1; END $$;\nSELECT 1"
        self.assertEqual(len(split_sql_statements(sql)), 2)

    def test_oracle_alternative_quoted_literal_keeps_semicolons(self):
        sql = "SELECT q'[it's; safe]' FROM dual; SELECT 2"
        self.assertEqual(
            split_sql_statements(sql),
            ["SELECT q'[it's; safe]' FROM dual", "SELECT 2"],
        )

    def test_mysql_hash_comment_does_not_activate_commented_sql(self):
        sql = "SELECT 1# comment; DELETE FROM users WHERE id = 1"
        self.assertEqual(split_sql_statements(sql, db_type="mysql"), [sql])
        self.assertTrue(validate_sql_safety(sql, "mysql")[0])

    def test_empty_mysql_line_comments_do_not_hide_following_statements(self):
        for marker in ("--", "#"):
            with self.subTest(marker=marker):
                sql = f"SELECT 1 {marker}\n; DELETE FROM users"
                self.assertEqual(
                    split_sql_statements(sql, db_type="mysql"),
                    [f"SELECT 1 {marker}", "DELETE FROM users"],
                )
                safe, message = validate_sql_safety(sql, "mysql")
                self.assertFalse(safe, sql)
                self.assertTrue(message)

    def test_mysql_hash_comment_does_not_supply_delete_filter(self):
        sql = "DELETE FROM users# WHERE id = 1"
        safe, message = validate_sql_safety(sql, "mysql")
        self.assertFalse(safe, sql)
        self.assertTrue(message)
        self.assertEqual(classify_sql_statement(sql, "mysql"), "DELETE")

    def test_mysql_hash_comment_markers_inside_strings_are_not_comments(self):
        sql = "DELETE FROM users WHERE note = '#' OR 1=1"
        safe, message = validate_sql_safety(sql, "mysql")
        self.assertFalse(safe, sql)
        self.assertTrue(message)

    def test_empty_script_is_rejected(self):
        self.assertBlocked("")
        self.assertBlocked("   \n-- 只有注释\n")

    def test_cte_statement_is_classified(self):
        sql = "WITH old_rows AS (SELECT id FROM users) DELETE FROM users WHERE id = 7"
        self.assertEqual(classify_sql_statement(sql), "DELETE")

    def test_postgresql_write_ctes_cannot_hide_behind_select(self):
        for condition in ("", "WHERE TRUE"):
            sql = f"WITH moved AS (DELETE FROM users {condition} RETURNING *) SELECT * FROM moved WHERE id=1"
            self.assertFalse(validate_sql_safety(sql, "postgresql")[0])
        sql = (
            "SELECT 1; WITH ids AS (SELECT 1), changed AS (/* write */ UPDATE users SET active=0 RETURNING *) "
            "SELECT * FROM changed WHERE id=7"
        )
        items = get_transaction_confirmation_statements(sql, "postgresql")
        self.assertEqual([(item[0], item[1], item[3]) for item in items], [(2, "UPDATE", "missing_where")])
        read = "WITH ids AS (SELECT 'DELETE FROM t' AS note) SELECT * FROM ids"
        self.assertTrue(validate_sql_safety(read, "postgresql")[0])
        self.assertFalse(get_transaction_confirmation_statements(read, "postgresql"))

    def test_session_locks_and_autocommit_changes_are_rejected(self):
        for db_type, sql in (
            ("mysql", "LOCK TABLES users WRITE"),
            ("mysql", "FLUSH TABLES WITH READ LOCK"),
            ("mysql", "SELECT IFNULL(GET_LOCK('users', 0), 0)"),
            ("mysql", "/*! SET @@session.autocommit=1 */"),
            ("postgresql", "SELECT pg_catalog.pg_advisory_lock(7)"),
            ("postgresql", "SELECT (SELECT pg_try_advisory_lock_shared(7))"),
            ("postgresql", "LOCK TABLE users IN ACCESS EXCLUSIVE MODE"),
        ):
            with self.subTest(sql=sql):
                self.assertFalse(validate_sql_safety(sql, db_type)[0])
        self.assertTrue(validate_sql_safety("SELECT 'get_lock(1)'", "mysql")[0])
        self.assertTrue(validate_sql_safety("SELECT pg_advisory_xact_lock(7)", "postgresql")[0])

    def test_alter_table_requires_high_risk_confirmation(self):
        items = get_transaction_confirmation_statements("ALTER TABLE users DROP COLUMN email", "sqlserver")
        self.assertEqual(items[0][3], "schema_change")


if __name__ == "__main__":
    unittest.main()
