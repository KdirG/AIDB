import os
import sys
import unittest
from unittest.mock import patch, MagicMock
from sqlalchemy import create_engine, text

SERVICE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if SERVICE_DIR not in sys.path:
    sys.path.insert(0, SERVICE_DIR)

import worker
from agents.autogen_refiner import run_aidb_agent_workflow_sync


class TestWorkerCoreLogic(unittest.TestCase):
    def test_classify_sql(self):
        self.assertEqual(worker.classify_sql("SELECT * FROM Musteri"), "DQL")
        self.assertEqual(worker.classify_sql("WITH cte AS (SELECT 1) SELECT * FROM cte"), "DQL")
        self.assertEqual(worker.classify_sql("UPDATE Musteri SET Ad='Ali' WHERE Id=1"), "DML")
        self.assertEqual(worker.classify_sql("DELETE FROM Siparis WHERE Id=5"), "DML")
        self.assertEqual(worker.classify_sql("INSERT INTO Musteri VALUES ('A')"), "DML")
        self.assertEqual(worker.classify_sql("CREATE TABLE Test (Id INT)"), "DDL")
        self.assertEqual(worker.classify_sql("DROP TABLE Test"), "DDL")
        self.assertEqual(worker.classify_sql("EXPLAIN ANALYZE"), "UNKNOWN")

    def test_clean_sql(self):
        raw = "```sql\nSELECT TOP 5 * FROM Musteri;\n```"
        self.assertEqual(worker.clean_sql(raw), "SELECT TOP 5 * FROM Musteri")
        self.assertEqual(worker.clean_sql(""), "")

    def test_extract_dml_info_unicode(self):
        table, where = worker.extract_dml_info("UPDATE [Müşteri] SET Ad='Kadir' WHERE Id = 10")
        self.assertEqual(table, "Müşteri")
        self.assertEqual(where, "WHERE Id = 10")

        table2, where2 = worker.extract_dml_info("DELETE FROM Siparişler WHERE Tutar > 100")
        self.assertEqual(table2, "Siparişler")
        self.assertEqual(where2, "WHERE Tutar > 100")

    def test_build_conn_str_jdbc_and_manual(self):
        # 1. Bos payload
        self.assertEqual(worker.build_conn_str({}), "")

        # 2. JDBC SQL Auth
        jdbc = "jdbc:sqlserver://localhost:1433;databaseName=Chinook;user=sa;password=Pass@123;encrypt=true;trustServerCertificate=true;"
        conn = worker.build_conn_str({"connectionUrl": jdbc, "dbType": "mssql"})
        self.assertIn("mssql+pyodbc://sa:", conn)
        self.assertIn("@localhost:1433/Chinook", conn)
        self.assertIn("Encrypt=yes", conn)
        self.assertIn("TrustServerCertificate=yes", conn)

        # 3. Manuel Windows Auth (kullanici adi bos)
        win_conn = worker.build_conn_str({
            "serverName": "localhost",
            "databaseName": "AIDB_System",
            "dbType": "mssql",
            "username": "",
            "password": "",
        })
        self.assertIn("trusted_connection=yes", win_conn)
        self.assertIn("AIDB_System", win_conn)

    def test_get_schema_meta_with_fk_and_cache(self):
        eng = create_engine("sqlite:///:memory:")
        with eng.begin() as conn:
            conn.execute(text("CREATE TABLE Musteri (Id INTEGER PRIMARY KEY, Ad TEXT)"))
            conn.execute(text("CREATE TABLE Siparis (Id INTEGER PRIMARY KEY, MusteriId INTEGER REFERENCES Musteri(Id), Tutar REAL)"))

        cache_key = "sqlite://test_fk_cache"
        worker.SCHEMA_CACHE.pop(cache_key, None)

        schema = worker.get_schema_meta(eng, user_query="musteri siparis", db_url=cache_key)
        self.assertIn("Table [Musteri] (PK: Id)", schema)
        self.assertIn("Table [Siparis] (PK: Id)", schema)
        self.assertIn("FK: [MusteriId -> Musteri.Id]", schema)
        self.assertIn(cache_key, worker.SCHEMA_CACHE)

    def test_hybrid_rag_threshold_for_large_db(self):
        eng = create_engine("sqlite:///:memory:")
        with eng.begin() as conn:
            for i in range(28):
                conn.execute(text(f"CREATE TABLE Tablo_{i} (Id INTEGER PRIMARY KEY, Deger TEXT)"))

        cache_key = "sqlite://test_large_db"
        worker.SCHEMA_CACHE.pop(cache_key, None)

        with patch.object(worker.vanna, "index_schema_summaries") as mock_idx, \
             patch.object(worker.vanna, "retrieve_relevant_tables", return_value=["Table [Tablo_3] (PK: Id) Columns: ['Id', 'Deger']"]):
            schema = worker.get_schema_meta(eng, user_query="Tablo_3 degerleri", db_url=cache_key)
            mock_idx.assert_called_once()
            self.assertIn("ALL TABLE NAMES (28):", schema)
            self.assertIn("Table [Tablo_3]", schema)
            self.assertNotIn("Table [Tablo_25] (PK:", schema)

    def test_autogen_workflow_cancellation(self):
        res = run_aidb_agent_workflow_sync(
            "List all users",
            "Table [users] Columns: ['id', 'name']",
            request_id="req-cancel-test",
            cancel_check=lambda _rid: True,
            language="en",
        )
        self.assertTrue(res.get("cancelled"))
        self.assertEqual(res.get("generatedSql"), "")

    def test_handle_request_skips_cancelled_message(self):
        with worker.cancel_lock:
            worker.cancelled_requests.add("req-skip-1")
        with patch.object(worker.r, "publish") as mock_pub:
            worker.handle_request({"data": '{"type":"QUERY","requestId":"req-skip-1","rawPrompt":"test"}'})
            mock_pub.assert_not_called()

    def test_format_user_friendly_db_error(self):
        raw_err = '(pyodbc.ProgrammingError) (\'42S22\', "[42S22] [Microsoft][ODBC Driver 17 for SQL Server][SQL Server]Invalid column name \'StockLevel\'. (207) (SQLExecDirectW)") [SQL: SELECT * FROM Urun WHERE StockLevel < 10]'
        msg_tr = worker.format_user_friendly_db_error(raw_err, "tr")
        msg_en = worker.format_user_friendly_db_error(raw_err, "en")
        self.assertIn("StockLevel", msg_tr)
        self.assertIn("sütun bulunamadı", msg_tr)
        self.assertNotIn("pyodbc", msg_tr)
        self.assertIn("no column named 'StockLevel'", msg_en)

    def test_multi_db_conn_str_and_dialects(self):
        pg_url = worker.build_conn_str({"connectionUrl": "jdbc:postgresql://dbhost:5432/sales?user=pguser&password=secret"})
        mysql_url = worker.build_conn_str({"connectionUrl": "jdbc:mysql://localhost:3306/shop?user=root&password=123"})
        ora_url = worker.build_conn_str({
            "connectionUrl": "jdbc:oracle:thin:@//ora1:1521/ORCL?user=hr&password=hrpw",
            "username": None,
            "password": None,
        })
        self.assertTrue(pg_url.startswith("postgresql+psycopg2://pguser:secret@dbhost:5432/sales"))
        self.assertTrue(mysql_url.startswith("mysql+pymysql://root:123@localhost:3306/shop"))
        self.assertTrue(ora_url.startswith("oracle+oracledb://hr:hrpw@ora1:1521/?service_name=ORCL"))

        self.assertEqual(worker.limit_preview_sql("Users", "mssql", 100), "SELECT TOP 100 * FROM [Users]")
        self.assertEqual(worker.limit_preview_sql("Users", "postgresql", 100), 'SELECT * FROM "Users" LIMIT 100')
        self.assertEqual(worker.limit_preview_sql("Users", "mysql", 100), "SELECT * FROM `Users` LIMIT 100")
        self.assertEqual(worker.limit_preview_sql("Users", "oracle", 100), 'SELECT * FROM "Users" FETCH FIRST 100 ROWS ONLY')

        status = worker.get_driver_status()
        self.assertIn("postgresql", status)
        self.assertIn("mysql", status)
        self.assertIn("oracle", status)
        self.assertIn("mssql", status)

    def test_oracle_engine_ping_and_errors(self):
        fake_conn = MagicMock()
        fake_engine = MagicMock()
        fake_engine.connect.return_value.__enter__.return_value = fake_conn
        worker.ENGINE_CACHE.clear()
        with patch.object(worker, "create_engine", return_value=fake_engine) as mock_ce:
            worker.get_or_create_engine("oracle+oracledb://hr:hr@localhost:1521/?service_name=XEPDB1")
            mock_ce.assert_called_once_with("oracle+oracledb://hr:hr@localhost:1521/?service_name=XEPDB1")
            executed_sql = str(fake_conn.execute.call_args[0][0])
            self.assertEqual(executed_sql, "SELECT 1 FROM DUAL")

        ora_msg = worker.format_user_friendly_db_error('ORA-00904: "STOCK_LEVEL": invalid identifier', "tr")
        self.assertIn("STOCK_LEVEL", ora_msg)
        self.assertIn("sütun bulunamadı", ora_msg)

        pg_auth_msg = worker.format_user_friendly_db_error(
            '(psycopg2.OperationalError) FATAL: password authentication failed for user "postgres" (Background on this error at: https://sqlalche.me/e/20/e3q8)',
            "tr",
        )
        self.assertIn("Kullanıcı adı veya şifre hatalı", pg_auth_msg)
        self.assertNotIn("psycopg2", pg_auth_msg)

        pg_db_msg = worker.format_user_friendly_db_error('FATAL: database "wrongdb" does not exist', "tr")
        self.assertIn("Belirtilen veritabanı bulunamadı", pg_db_msg)

        tbl_pg, _ = worker.extract_dml_info('UPDATE "Customers" SET name = \'A\' WHERE id = 1')
        tbl_my, _ = worker.extract_dml_info("DELETE FROM `Orders` WHERE id = 2")
        self.assertEqual(tbl_pg, "Customers")
        self.assertEqual(tbl_my, "Orders")

    def test_firebird_conn_str_ping_and_errors(self):
        fb_url = worker.build_conn_str({"connectionUrl": "jdbc:firebirdsql://localhost:3050/employee?user=SYSDBA&password=masterkey"})
        self.assertEqual(fb_url, "firebird+firebirdsql://SYSDBA:masterkey@localhost:3050/employee")
        self.assertEqual(worker.limit_preview_sql("EMPLOYEE", "firebird", 100), 'SELECT FIRST 100 * FROM "EMPLOYEE"')
        self.assertIn("firebird", worker.get_driver_status())

        fake_conn = MagicMock()
        fake_engine = MagicMock()
        fake_engine.connect.return_value.__enter__.return_value = fake_conn
        worker.ENGINE_CACHE.clear()
        with patch.object(worker, "create_engine", return_value=fake_engine) as mock_ce:
            worker.get_or_create_engine(fb_url)
            mock_ce.assert_called_once_with(fb_url)
            self.assertEqual(str(fake_conn.execute.call_args[0][0]), "SELECT 1 FROM RDB$DATABASE")

        fb_col_err = worker.format_user_friendly_db_error("Dynamic SQL Error - Column unknown SALARY_X", "tr")
        self.assertIn("SALARY_X", fb_col_err)
        self.assertIn("sütun bulunamadı", fb_col_err)

    def test_generate_schema_suggestions(self):
        fake_catalog = {
            "ARTIST": {"columns": ["ARTISTID", "NAME"], "pks": ["ARTISTID"], "fks": [], "ref_tables": set()},
            "ALBUM": {"columns": ["ALBUMID", "TITLE", "ARTISTID"], "pks": ["ALBUMID"], "fks": ["ARTISTID -> ARTIST.ARTISTID"], "ref_tables": {"ARTIST"}},
            "INVOICE": {"columns": ["INVOICEID", "TOTAL", "BILLINGCOUNTRY"], "pks": ["INVOICEID"], "fks": [], "ref_tables": set()},
            "payment_p2024_01": {"columns": ["id", "amount"], "pks": ["id"], "fks": [], "ref_tables": set()},
        }
        suggestions = worker.generate_schema_suggestions(fake_catalog)
        self.assertGreaterEqual(len(suggestions), 3)
        self.assertTrue(all("labelTr" in s and "promptTr" in s and "promptEn" in s for s in suggestions))
        self.assertFalse(any("payment_p2024_01" in s["promptTr"] for s in suggestions))

    def test_llm_factory_ollama_and_openai_compatible(self):
        from agents.llm_factory import normalize_llm_config, create_autogen_model_client
        from autogen_ext.models.ollama import OllamaChatCompletionClient
        from autogen_ext.models.openai import OpenAIChatCompletionClient

        cfg_ol = normalize_llm_config({"provider": "ollama", "model": "qwen2.5-coder:3b"})
        self.assertEqual(cfg_ol["provider"], "ollama")
        self.assertEqual(cfg_ol["model"], "qwen2.5-coder:3b")
        self.assertIsInstance(create_autogen_model_client(cfg_ol), OllamaChatCompletionClient)

        cfg_gm = normalize_llm_config({"provider": "gemini", "model": "gemini-2.5-flash", "apiKey": "test-key"})
        self.assertIn("generativelanguage.googleapis.com", cfg_gm["baseUrl"])
        self.assertIsInstance(create_autogen_model_client(cfg_gm), OpenAIChatCompletionClient)


if __name__ == "__main__":
    unittest.main()
