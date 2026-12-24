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

    def test_handle_request_turkish_uses_translator_lock(self):
        self.assertTrue(hasattr(worker, "translator_lock"))
        eng = create_engine("sqlite:///:memory:")
        with eng.begin() as conn:
            conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT)"))
            conn.execute(text("INSERT INTO users (id, name) VALUES (1, 'Ada')"))

        published = []
        payload = {
            "type": "QUERY",
            "requestId": "req-tr-lock-1",
            "rawPrompt": "Tum kullanicilari listele",
            "language": "tr",
            "needsRefinement": False,
            "connectionUrl": "",
            "dbId": 999,
        }
        with patch.object(worker, "build_conn_str", return_value=""), \
             patch.object(worker.vanna, "engine", eng), \
             patch.object(worker.mcp_orchestrator, "process_hybrid_context", return_value={"blocked": False}), \
             patch.object(worker.semantic_cache, "get_cached_sql", return_value=None), \
             patch.object(worker.semantic_cache, "save_to_cache"), \
             patch.object(worker.translator, "process", return_value={"englishPrompt": "List all users"}) as mock_tr, \
             patch.object(worker.refiner, "process", return_value={"status": "OK", "generatedSql": "SELECT * FROM users"}), \
             patch.object(worker.r, "publish", side_effect=lambda _ch, msg: published.append(msg)):
            import json as _json
            worker.handle_request({"data": _json.dumps(payload)})

        mock_tr.assert_called_once()
        self.assertEqual(len(published), 1)
        resp = _json.loads(published[0])
        self.assertEqual(resp["status"], "SUCCESS")
        self.assertEqual(resp["errorMessage"], "")
        self.assertEqual(len(resp["resultData"]), 1)

    def test_schema_meta_includes_required_not_null_and_preserves_schema_graph(self):
        from agents.verification.schema_graph import SchemaGraph

        eng = create_engine("sqlite:///:memory:")
        with eng.begin() as conn:
            conn.execute(text("""
                CREATE TABLE hr_org_unit (
                    id INTEGER PRIMARY KEY,
                    code VARCHAR(50) NOT NULL,
                    name VARCHAR(100) NOT NULL,
                    amount NUMERIC NOT NULL,
                    quantity INTEGER NOT NULL,
                    status VARCHAR(20) NOT NULL DEFAULT 'Active',
                    notes TEXT
                )
            """))

        cache_key = "sqlite://test_required_not_null"
        worker.SCHEMA_CACHE.pop(cache_key, None)

        schema = worker.get_schema_meta(eng, user_query="hr_org_unit", db_url=cache_key)
        self.assertIn("Table [hr_org_unit] (PK: id) Columns:", schema)
        self.assertIn("| Required: [code:varchar, name:varchar, amount:numeric, quantity:int]", schema)
        self.assertNotIn("status:", schema)
        self.assertNotIn("notes:", schema)

        # Ensure SchemaGraph still parses column names cleanly without type suffixes
        sg = SchemaGraph(schema)
        self.assertIn("AMOUNT", sg.tables.get("HR_ORG_UNIT", set()))
        self.assertIn("CODE", sg.tables.get("HR_ORG_UNIT", set()))

    def test_insert_non_locking_validation_catches_not_null_and_pk_collision(self):
        from agents.autogen_refiner import DatabaseExecutorAgent

        eng = create_engine("sqlite:///:memory:")
        with eng.begin() as conn:
            conn.execute(text("""
                CREATE TABLE mfg_plant (
                    id INTEGER PRIMARY KEY,
                    code VARCHAR(50) NOT NULL,
                    name VARCHAR(100) NOT NULL,
                    amount NUMERIC NOT NULL,
                    is_active BOOLEAN NOT NULL DEFAULT 1
                )
            """))
            conn.execute(text("INSERT INTO mfg_plant (id, code, name, amount) VALUES (1, 'P0', 'Existing', 100.0)"))

        agent = DatabaseExecutorAgent("DatabaseExecutorAgent", engine=eng, dialect="postgresql")

        with eng.connect() as conn:
            # 1) Missing required NOT NULL column ('amount')
            res_missing = agent._validate_dml_non_locking(
                conn,
                'INSERT INTO "mfg_plant" ("id", "code", "name") VALUES (2, \'P1\', \'Plant 1\')',
            )
            self.assertTrue(res_missing.startswith("DATABASE_ERROR"), res_missing)
            self.assertIn("amount", res_missing)

            # 2) Explicit NULL for NOT NULL column
            res_null = agent._validate_dml_non_locking(
                conn,
                'INSERT INTO "mfg_plant" ("id", "code", "name", "amount") VALUES (2, \'P1\', \'Plant 1\', NULL)',
            )
            self.assertTrue(res_null.startswith("DATABASE_ERROR"), res_null)
            self.assertIn("NULL", res_null)

            # 3) Existing PK collision (id = 1)
            res_pk = agent._validate_dml_non_locking(
                conn,
                'INSERT INTO "mfg_plant" ("id", "code", "name", "amount") VALUES (1, \'P1\', \'Plant 1\', 250.5)',
            )
            self.assertTrue(res_pk.startswith("DATABASE_ERROR"), res_pk)
            self.assertIn("Primary key collision", res_pk)

            # 4) Valid INSERT passes non-locking validation
            res_ok = agent._validate_dml_non_locking(
                conn,
                'INSERT INTO "mfg_plant" ("id", "code", "name", "amount") VALUES (2, \'P2\', \'Plant 2\', 250.5)',
            )
            self.assertTrue(res_ok.startswith("SUCCESS"), res_ok)

    def test_schema_cache_force_refresh_and_background_table_detection(self):
        eng = create_engine("sqlite:///:memory:")
        with eng.begin() as conn:
            conn.execute(text("CREATE TABLE artist (id INTEGER PRIMARY KEY, name TEXT)"))

        cache_key = "sqlite://test_same_url_schema_swap"
        worker.SCHEMA_CACHE.pop(cache_key, None)

        schema1 = worker.get_schema_meta(eng, user_query="artist", db_url=cache_key)
        self.assertIn("Table [artist]", schema1)

        # Simulate Scale 1 -> Scale 2 swap on the SAME db_url
        with eng.begin() as conn:
            conn.execute(text("DROP TABLE artist"))
            conn.execute(text("CREATE TABLE hr_employee (id INTEGER PRIMARY KEY, code TEXT NOT NULL)"))

        # 1) Explicit CONNECT force_refresh purges old schema immediately
        schema2 = worker.get_schema_meta(eng, user_query="", db_url=cache_key, force_refresh=True)
        self.assertIn("Table [hr_employee]", schema2)
        self.assertNotIn("Table [artist]", schema2)

        # 2) Background table added via SSMS/pgAdmin without CONNECT -> auto-refresh on query
        with eng.begin() as conn:
            conn.execute(text("CREATE TABLE fin_company (id INTEGER PRIMARY KEY, name TEXT NOT NULL)"))

        schema3 = worker.get_schema_meta(eng, user_query="List all fin_company rows", db_url=cache_key)
        self.assertIn("Table [fin_company]", schema3)

    def test_delete_non_locking_validation_catches_fk_child_and_passes_when_ordered(self):
        from agents.autogen_refiner import DatabaseExecutorAgent

        eng = create_engine("sqlite:///:memory:")
        with eng.begin() as conn:
            conn.execute(text("CREATE TABLE artist (id INTEGER PRIMARY KEY, country TEXT)"))
            conn.execute(text("CREATE TABLE album (id INTEGER PRIMARY KEY, artist_id INTEGER REFERENCES artist(id))"))
            conn.execute(text("CREATE TABLE track (id INTEGER PRIMARY KEY, album_id INTEGER REFERENCES album(id))"))
            conn.execute(text("CREATE TABLE invoice_line (id INTEGER PRIMARY KEY, track_id INTEGER REFERENCES track(id))"))
            conn.execute(text("INSERT INTO artist VALUES (1, 'Turkey')"))
            conn.execute(text("INSERT INTO album VALUES (10, 1)"))
            conn.execute(text("INSERT INTO track VALUES (100, 10)"))
            conn.execute(text("INSERT INTO invoice_line VALUES (1000, 100)"))

        agent = DatabaseExecutorAgent("DatabaseExecutorAgent", engine=eng, dialect="postgresql")

        with eng.connect() as conn:
            # 1) Deleting track without deleting invoice_line first -> DATABASE_ERROR mentioning invoice_line
            res_blocked = agent._validate_dml_non_locking(
                conn,
                'DELETE FROM "track" WHERE "album_id" IN (SELECT "id" FROM "album" WHERE "artist_id" = 1)',
                previously_deleted_tables=set(),
            )
            self.assertTrue(res_blocked.startswith("DATABASE_ERROR"), res_blocked)
            self.assertIn("invoice_line", res_blocked)

            # 2) Once invoice_line is deleted in an earlier step -> deleting track passes
            res_ok = agent._validate_dml_non_locking(
                conn,
                'DELETE FROM "track" WHERE "album_id" IN (SELECT "id" FROM "album" WHERE "artist_id" = 1)',
                previously_deleted_tables={"invoice_line"},
            )
            self.assertTrue(res_ok.startswith("SUCCESS"), res_ok)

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

    def test_mssql_bulk_catalog_and_timeout(self):
        fake_conn = MagicMock()
        fake_engine = MagicMock()
        fake_engine.dialect.name = "mssql"
        fake_engine.connect.return_value.__enter__.return_value = fake_conn

        col_res = MagicMock()
        col_res.fetchall.return_value = [
            ("Musteri", "Id"),
            ("Musteri", "Ad"),
            ("Siparis", "Id"),
            ("Siparis", "MusteriId"),
        ]
        pk_res = MagicMock()
        pk_res.fetchall.return_value = [("Musteri", "Id"), ("Siparis", "Id")]
        fk_res = MagicMock()
        fk_res.fetchall.return_value = [("Siparis", "MusteriId", "Musteri", "Id")]
        fake_conn.execute.side_effect = [col_res, pk_res, fk_res]

        catalog = worker._build_table_catalog(fake_engine)
        self.assertIn("Musteri", catalog)
        self.assertIn("Siparis", catalog)
        self.assertEqual(catalog["Musteri"]["pks"], ["Id"])
        self.assertEqual(catalog["Siparis"]["fks"], ["MusteriId -> Musteri.Id"])
        self.assertEqual(fake_conn.execute.call_count, 3)

        worker.ENGINE_CACHE.clear()
        ping_conn = MagicMock()
        ping_engine = MagicMock()
        ping_engine.connect.return_value.__enter__.return_value = ping_conn
        mssql_url = "mssql+pyodbc://localhost/Musterisiparis?trusted_connection=yes&driver=ODBC+Driver+17+for+SQL+Server&TrustServerCertificate=yes"
        with patch.object(worker, "create_engine", return_value=ping_engine) as mock_ce:
            worker.get_or_create_engine(mssql_url)
            mock_ce.assert_called_once_with(mssql_url, isolation_level="AUTOCOMMIT", connect_args={"timeout": 10})

    def test_semantic_cache_rules_and_entity_guards(self):
        import chromadb
        from chromadb.config import Settings
        from agents.semantic_cache import SemanticCacheManager

        ephemeral_client = chromadb.EphemeralClient(settings=Settings(anonymized_telemetry=False))
        try:
            ephemeral_client.delete_collection("semantic_cache")
        except Exception:
            pass
        cache = SemanticCacheManager(ephemeral_client)

        # 1. Ayri semantic_cache koleksiyonu olusturulmali
        self.assertEqual(cache.collection.name, "semantic_cache")

        # 2. UPDATE/DELETE/INSERT kesinlikle kaydedilmemeli
        self.assertFalse(cache.save_to_cache("Almanya musterilerini guncelle", "UPDATE Musteri SET Ulke='DE' WHERE Id=1", 1, "mssql", "ROLE_ADMIN"))
        self.assertFalse(cache.save_to_cache("Siparis 5 sil", "DELETE FROM Siparis WHERE Id=5", 1, "mssql", "ROLE_ADMIN"))
        self.assertFalse(cache.save_to_cache("Yeni musteri ekle", "INSERT INTO Musteri VALUES (1, 'Ali')", 1, "mssql", "ROLE_ADMIN"))
        self.assertEqual(cache.collection.count(), 0)

        # 3. Gecerli SELECT kaydedilmeli ve ayni metadata + entity ile cache hit donmeli
        q = "2024 yilindaki Almanya siparislerini listele"
        sql = "SELECT * FROM Siparis WHERE Ulke = 'Germany' AND Yil = 2024"
        self.assertTrue(cache.save_to_cache(q, sql, 1, "mssql", "ROLE_USER"))
        self.assertEqual(cache.get_cached_sql(q, 1, "mssql", "ROLE_USER"), sql)

        # 4. Farkli db_id, dialect veya user_role -> MISS
        self.assertIsNone(cache.get_cached_sql(q, 2, "mssql", "ROLE_USER"))
        self.assertIsNone(cache.get_cached_sql(q, 1, "postgresql", "ROLE_USER"))
        self.assertIsNone(cache.get_cached_sql(q, 1, "mssql", "ROLE_ADMIN"))

        # 5. Sayi (yil/ID) veya ulke/ay farkliysa cosine mesafesi cok dusuk olsa bile MISS
        self.assertFalse(SemanticCacheManager.entities_match(
            "2024 yilindaki Almanya siparislerini listele",
            "2025 yilindaki Almanya siparislerini listele",
        ))
        self.assertFalse(SemanticCacheManager.entities_match(
            "2024 yilindaki Almanya siparislerini listele",
            "2024 yilindaki Fransa siparislerini listele",
        ))
        self.assertFalse(SemanticCacheManager.entities_match(
            "Ocak ayi satislarini goster",
            "Mart ayi satislarini goster",
        ))
        self.assertTrue(SemanticCacheManager.entities_match(
            "2024 yilindaki Almanya siparislerini listele",
            "Almanya icin 2024 yili siparislerini getir",
        ))

    def test_worker_query_uses_semantic_cache_hit_without_llm(self):
        import json
        eng = create_engine("sqlite:///:memory:")
        with eng.begin() as conn:
            conn.execute(text("CREATE TABLE Urun (Id INTEGER PRIMARY KEY, Ad TEXT, Fiyat REAL)"))
            conn.execute(text("INSERT INTO Urun VALUES (1, 'Kalem', 25.0)"))

        published = []
        payload = {
            "type": "QUERY",
            "requestId": "req-cache-hit-1",
            "rawPrompt": "Tum urunleri listele",
            "dbId": 7,
            "userRole": "ROLE_USER",
            "language": "tr",
            "needsRefinement": True,
        }

        with patch.object(worker, "build_conn_str", return_value=""), \
             patch.object(worker.vanna, "engine", eng), \
             patch.object(worker.semantic_cache, "get_cached_sql", return_value="SELECT Id, Ad, Fiyat FROM Urun"), \
             patch.object(worker.refiner, "process") as mock_refiner, \
             patch.object(worker.r, "publish", side_effect=lambda ch, msg: published.append(json.loads(msg))):
            worker.handle_request({"data": json.dumps(payload)})
            mock_refiner.assert_not_called()

        self.assertEqual(len(published), 1)
        resp = published[0]
        self.assertEqual(resp["status"], "SUCCESS")
        self.assertTrue(resp["cache_hit"])
        self.assertEqual(resp["generatedSql"], "SELECT Id, Ad, Fiyat FROM Urun")
        self.assertEqual(len(resp["resultData"]), 1)
        self.assertEqual(resp["resultData"][0]["Ad"], "Kalem")

    def test_multi_db_temporal_manager_all_five_dialects(self):
        from agents.temporal_manager import (
            build_temporal_setup_statements,
            build_archive_sql,
            build_row_history_sql,
            build_restore_sql,
            extract_table_name_from_sql,
        )

        cols = ["Id", "Name", "City"]

        # 1. Setup DDL / Trigger statements for all 5 dialects
        mssql_stmts = build_temporal_setup_statements("Customer", cols, "mssql")
        self.assertEqual(len(mssql_stmts), 2)
        self.assertIn("SYSTEM_VERSIONING = ON", mssql_stmts[1])

        pg_stmts = build_temporal_setup_statements("customer", cols, "postgresql")
        self.assertTrue(any("CREATE TABLE IF NOT EXISTS" in s for s in pg_stmts))
        self.assertTrue(any("CREATE TRIGGER" in s and "BEFORE UPDATE OR DELETE" in s for s in pg_stmts))

        mysql_stmts = build_temporal_setup_statements("customer", cols, "mysql")
        self.assertTrue(any("BEFORE UPDATE" in s for s in mysql_stmts))
        self.assertTrue(any("BEFORE DELETE" in s for s in mysql_stmts))

        ora_stmts = build_temporal_setup_statements("CUSTOMER", cols, "oracle")
        self.assertTrue(any("CUSTOMER_HISTORY" in s for s in ora_stmts))
        self.assertTrue(any("CREATE OR REPLACE TRIGGER" in s for s in ora_stmts))

        fb_stmts = build_temporal_setup_statements("EMPLOYEE", cols, "firebird")
        self.assertTrue(any("EMPLOYEE_HISTORY" in s for s in fb_stmts))
        self.assertTrue(any("CREATE OR ALTER TRIGGER" in s for s in fb_stmts))

        # 2. Archive SQL for all 5 dialects
        self.assertIn("FOR SYSTEM_TIME ALL", build_archive_sql("Customer", "mssql", 100))
        self.assertIn("LIMIT 100", build_archive_sql("customer", "postgresql", 100))
        self.assertIn("LIMIT 100", build_archive_sql("customer", "mysql", 100))
        self.assertIn("FETCH FIRST 100 ROWS ONLY", build_archive_sql("CUSTOMER", "oracle", 100))
        self.assertIn("SELECT FIRST 100", build_archive_sql("EMPLOYEE", "firebird", 100))

        # 3. Row history & Restore SQL quoting
        self.assertIn('WHERE "Id" = 5', build_row_history_sql("customer", "Id", 5, "postgresql"))
        self.assertIn("WHERE `Id` = 5", build_row_history_sql("customer", "Id", 5, "mysql"))
        self.assertEqual(
            build_restore_sql("CUSTOMER", "Id", 5, {"Id": 5, "Name": "Ali", "SysEndTime": "2026-01-01"}, "oracle"),
            'UPDATE "CUSTOMER" SET "Name" = \'Ali\' WHERE "Id" = 5',
        )

        # 4. Table extraction across quoting styles
        self.assertEqual(extract_table_name_from_sql('SELECT * FROM "CUSTOMER" WHERE "ID" = 1'), "CUSTOMER")
        self.assertEqual(extract_table_name_from_sql("UPDATE `orders` SET status='OK' WHERE id=1"), "orders")
        self.assertEqual(extract_table_name_from_sql("SELECT * FROM dbo.[Tedarikci]"), "Tedarikci")

    def test_pii_privacy_shield_mask_rehydrate_and_local_bypass(self):
        import asyncio
        from autogen_agentchat.messages import TextMessage
        from autogen_core import CancellationToken
        from agents.privacy_shield import PiiPrivacyShield, is_cloud_llm
        from agents.autogen_refiner import DatabaseExecutorAgent

        # 1. Yerel model bypass, bulut API aktif
        self.assertFalse(is_cloud_llm({"provider": "ollama", "model": "qwen2.5-coder:latest"}))
        self.assertFalse(is_cloud_llm({"provider": "vllm", "model": "qwen", "baseUrl": "http://localhost:8000/v1"}))
        self.assertFalse(is_cloud_llm({"provider": "custom", "baseUrl": "http://127.0.0.1:11434/v1", "apiKey": "x"}))
        self.assertTrue(is_cloud_llm({"provider": "gemini", "model": "gemini-2.5-flash", "apiKey": "AIza-test"}))
        self.assertTrue(is_cloud_llm({"provider": "openai", "model": "gpt-4o-mini", "apiKey": "sk-test"}))

        # 2. TCKN algoritma dogrulamasi
        self.assertTrue(PiiPrivacyShield.is_valid_tckn("10000000146"))
        self.assertFalse(PiiPrivacyShield.is_valid_tckn("10000000147"))
        self.assertFalse(PiiPrivacyShield.is_valid_tckn("01234567890"))

        # 3. Mask & Re-hydrate (satirlar ve serbest metin)
        original_rows = [{
            "Ad": "Ali Veli",
            "TC": "10000000146",
            "IBAN": "TR120001000000000000000001",
            "TEL": "5321234567",
            "EMAIL": "ali.veli@ornek.com",
            "VERGI_NO": "1234567890",
            "Notlar": "Yedek tel: +90 532 987 65 43, SiparisNo: 10000000147",
        }]

        with PiiPrivacyShield() as shield:
            masked_rows = shield.mask_rows(original_rows)
            # Orijinal veri asla degismemeli
            self.assertEqual(original_rows[0]["IBAN"], "TR120001000000000000000001")
            # Maskelenmis veride gercek PII bulunmamali
            masked_str = str(masked_rows)
            self.assertNotIn("10000000146", masked_str)
            self.assertNotIn("TR120001000000000000000001", masked_str)
            self.assertNotIn("5321234567", masked_str)
            self.assertNotIn("ali.veli@ornek.com", masked_str)
            self.assertNotIn("1234567890", masked_str)
            self.assertNotIn("532 987 65 43", masked_str)
            # Gecersiz TCKN olan SiparisNo maskelenmemeli
            self.assertIn("10000000147", masked_str)
            # Yer tutucular mevcut olmali
            self.assertEqual(masked_rows[0]["TC"], "[TCKN_1]")
            self.assertEqual(masked_rows[0]["IBAN"], "[IBAN_1]")
            self.assertEqual(masked_rows[0]["TEL"], "[PHONE_1]")
            self.assertEqual(masked_rows[0]["EMAIL"], "[EMAIL_1]")
            self.assertEqual(masked_rows[0]["VERGI_NO"], "[VERGI_NO_1]")

            # Dis LLM yaniti simule et ve rehydrate() ile gercek degerlere donustur
            llm_reply = "Musterinin IBAN bilgisi [IBAN_1], telefonu [PHONE_1] ve e-postasi [EMAIL_1] olarak kayitlidir."
            rehydrated = shield.rehydrate(llm_reply)
            self.assertIn("TR120001000000000000000001", rehydrated)
            self.assertIn("5321234567", rehydrated)
            self.assertIn("ali.veli@ornek.com", rehydrated)
            self.assertNotIn("[IBAN_1]", rehydrated)

        # Context manager cikisinda bellek temizlenmis olmali
        self.assertEqual(shield.masked_count, 0)

        # 4. DatabaseExecutorAgent uzerinde bulut maskeleme dogrulamasi
        eng = create_engine("sqlite:///:memory:")
        with eng.begin() as conn:
            conn.execute(text("CREATE TABLE MusteriPii (Id INTEGER PRIMARY KEY, IBAN TEXT, TEL TEXT)"))
            conn.execute(text("INSERT INTO MusteriPii VALUES (1, 'TR330006100519786457841326', '5321112233')"))

        cloud_shield = PiiPrivacyShield()
        executor = DatabaseExecutorAgent("DatabaseExecutorAgent", engine=eng, privacy_shield=cloud_shield)
        msg = TextMessage(content="```sql\nSELECT Id, IBAN, TEL FROM MusteriPii\n```", source="SQL_Expert_Agent")
        resp = asyncio.run(executor.on_messages([msg], CancellationToken()))
        self.assertIn("[IBAN_1]", resp.chat_message.content)
        self.assertIn("[PHONE_1]", resp.chat_message.content)
        self.assertNotIn("TR330006100519786457841326", resp.chat_message.content)
        self.assertNotIn("5321112233", resp.chat_message.content)
        cloud_shield.clear()
        self.assertEqual(cloud_shield.masked_count, 0)

    def test_mcp_orchestrator_router_policy_and_hybrid_context(self):
        import chromadb
        from chromadb.config import Settings
        from agents.mcp_orchestrator import McpPolicyInterceptor, McpToolOrchestrator

        # 1. Policy Interceptor: read_only vs write siniflandirma ve RBAC
        self.assertEqual(McpPolicyInterceptor.classify_tool("read_file"), "read_only")
        self.assertEqual(McpPolicyInterceptor.classify_tool("list_directory"), "read_only")
        self.assertEqual(McpPolicyInterceptor.classify_tool("search_files"), "read_only")
        self.assertEqual(McpPolicyInterceptor.classify_tool("write_file"), "write")
        self.assertEqual(McpPolicyInterceptor.classify_tool("delete_file"), "write")

        ok_read, _ = McpPolicyInterceptor.authorize("read_file", "ROLE_USER")
        self.assertTrue(ok_read)
        ok_write_user, msg_write_user = McpPolicyInterceptor.authorize("write_file", "ROLE_USER")
        self.assertFalse(ok_write_user)
        self.assertIn("Yetki reddedildi", msg_write_user)
        ok_write_admin, _ = McpPolicyInterceptor.authorize("write_file", "ROLE_ADMIN")
        self.assertTrue(ok_write_admin)

        # 2. Sandbox path traversal korumasi
        ephemeral_client = chromadb.EphemeralClient(settings=Settings(anonymized_telemetry=False))
        orch = McpToolOrchestrator(ephemeral_client)
        self.assertEqual(orch.router.collection.name, "mcp_tools")
        self.assertIn("filesystem", orch.servers)
        sandbox_root = orch.servers["filesystem"]["sandbox_root"]
        self.assertTrue(sandbox_root.endswith("shared-docs"))
        with self.assertRaises(PermissionError):
            McpPolicyInterceptor.validate_sandbox_path("../docker-compose.yml", sandbox_root)

        # 3. Araclari indeksle ve saf SQL vs Hibrit Dosya+SQL yonlendirmesini test et
        indexed_count = orch.initialize(live_discover=False)
        self.assertGreaterEqual(indexed_count, 5)

        # Saf DB sorgusu -> MCP tetiklenmemeli (mevcut SQL akisi bozulmaz)
        sql_only_res = orch.process_hybrid_context("En cok siparis veren ilk 5 musteriyi listele", user_role="ROLE_USER")
        self.assertFalse(sql_only_res["used_mcp"])
        self.assertFalse(sql_only_res["blocked"])

        # Standart USER yazma istegi -> Policy Interceptor engellemeli
        blocked_res = orch.process_hybrid_context("shared-docs icindeki bulgular.md dosyasini sil", user_role="ROLE_USER")
        self.assertTrue(blocked_res["used_mcp"])
        self.assertTrue(blocked_res["blocked"])
        self.assertIn("Yetki reddedildi", blocked_res["error_message"])

        # Hibrit Dosya + SQL sorgusu (salt-okunur) -> shared-docs okuyup baglam uretmeli
        with patch.object(orch, "_call_server_tool_async", side_effect=RuntimeError("offline-test-fallback")):
            hybrid_res = orch.process_hybrid_context(
                "shared-docs icindeki bulgular.md dosyasini oku ve veritabanindaki faturalarla karsilastir",
                user_role="ROLE_USER",
            )
        self.assertTrue(hybrid_res["used_mcp"])
        self.assertFalse(hybrid_res["blocked"])
        self.assertIn("EXTERNAL DOCUMENT CONTEXT", hybrid_res["context_text"])
        self.assertIn("bulgular.md", hybrid_res["files_read"])

    def test_decoupled_rule_extraction_and_ast_coverage_verifier(self):
        import asyncio
        from autogen_agentchat.messages import TextMessage
        from autogen_core import CancellationToken
        from agents.rule_verifier import AstCoverageVerifier, extract_rule_contract
        from agents.autogen_refiner import DatabaseExecutorAgent

        rule_contract = {
            "hedef_tablo": "TRACK",
            "guncellenecek_alan": {"UNITPRICE": 1.49},
            "zorunlu_filtreler": [
                {"tablo": "MEDIATYPE", "sutun": "NAME", "deger": "Protected AAC audio file"}
            ],
        }

        # 1. Eksik WHERE filtresi olan tehlikeli SQL -> AST Kapsama Denetcisi yakalamali
        bad_sql = (
            'UPDATE "TRACK" SET "UNITPRICE" = 1.49 '
            'WHERE "MEDIATYPEID" IN (SELECT "MEDIATYPEID" FROM "MEDIATYPE")'
        )
        ok_bad, err_bad = AstCoverageVerifier.verify(bad_sql, rule_contract, dialect="oracle")
        self.assertFalse(ok_bad)
        self.assertIn("COVERAGE_ERROR", err_bad)
        self.assertIn("Protected AAC audio file", err_bad)

        # 2. Alt sorguda zorunlu filtreyi iceren dogru SQL -> AST Kapsama Denetcisi gecirmeli
        good_sql = (
            'UPDATE "TRACK" SET "UNITPRICE" = 1.49 '
            'WHERE "MEDIATYPEID" IN ('
            'SELECT "MEDIATYPEID" FROM "MEDIATYPE" WHERE "NAME" = \'Protected AAC audio file\''
            ')'
        )
        ok_good, err_good = AstCoverageVerifier.verify(good_sql, rule_contract, dialect="oracle")
        self.assertTrue(ok_good)
        self.assertIsNone(err_good)

        # 3. DatabaseExecutorAgent eksik filtreli SQL'i DB'ye hic gondermeden AutoGen dongusune geri firlatmali
        mock_engine = MagicMock()
        executor = DatabaseExecutorAgent(
            "DatabaseExecutorAgent",
            engine=mock_engine,
            rule_contract=rule_contract,
            dialect="oracle",
        )
        msg = TextMessage(content=f"```sql\n{bad_sql}\n```", source="SQL_Expert_Agent")
        resp = asyncio.run(executor.on_messages([msg], CancellationToken()))
        self.assertIn("COVERAGE_ERROR", resp.chat_message.content)
        self.assertIn("Protected AAC audio file", resp.chat_message.content)
        mock_engine.connect.assert_not_called()

        # 4. Deterministik tirnak ici kural yedegi: LLM bos JSON donse bile belgedeki kural korunmali
        doc_schema = (
            "Table [TRACK] Columns: ['TRACKID', 'UNITPRICE', 'MEDIATYPEID']\n"
            "### EXTERNAL DOCUMENT CONTEXT (MCP shared-docs):\n"
            "Kampanya Kurali: Medya turu 'Protected AAC audio file' olan tum parcalarin birim fiyati 1.49 olarak guncellenmelidir.\n"
            "### END OF DOCUMENT CONTEXT\n"
        )
        with patch("agents.llm_factory.generate_fast_completion", return_value='{"hedef_tablo":"TRACK","guncellenecek_alan":{"UNITPRICE":1.49},"zorunlu_filtreler":[]}'):
            extracted = extract_rule_contract("kurallar.txt dosyasina gore guncelle", doc_schema)
        self.assertIsNotNone(extracted)
        self.assertTrue(
            any(f["deger"] == "Protected AAC audio file" for f in extracted["zorunlu_filtreler"])
        )

    def test_missing_file_deterministic_short_circuit_before_llm(self):
        import json
        import chromadb
        from chromadb.config import Settings
        from agents.mcp_orchestrator import McpToolOrchestrator

        ephemeral_client = chromadb.EphemeralClient(settings=Settings(anonymized_telemetry=False))
        orch = McpToolOrchestrator(ephemeral_client)
        orch.initialize(live_discover=False)

        # 1. Var olmayan dosya -> kisa devre (short-circuit) + mevcut dosya onerisi
        res = orch.process_hybrid_context(
            "shared-docs icindeki olmayan_rapor_999.csv dosyasini oku ve veritabaniyla karsilastir",
            user_role="ROLE_USER",
            language="tr",
        )
        self.assertTrue(res["used_mcp"])
        self.assertTrue(res["blocked"])
        self.assertTrue(res["missing_file"])
        self.assertIn("olmayan_rapor_999.csv", res["error_message"])
        self.assertIn("bulgular.md", res["error_message"])

        # 2. Worker akisinda LLM (refiner / AutoGen) hic cagrilmamali
        eng = create_engine("sqlite:///:memory:")
        published = []
        payload = {
            "type": "QUERY",
            "requestId": "req-missing-doc-1",
            "rawPrompt": "[Aktif Yüklenen Belge: hayalet_belge.csv]\nBu belgeyi karsilastir",
            "dbId": 1,
            "userRole": "ROLE_USER",
            "language": "tr",
            "needsRefinement": False,
        }
        with patch.object(worker, "build_conn_str", return_value=""), \
             patch.object(worker.vanna, "engine", eng), \
             patch.object(worker.refiner, "process") as mock_refiner, \
             patch.object(worker.r, "publish", side_effect=lambda ch, msg: published.append(json.loads(msg))):
            worker.handle_request({"data": json.dumps(payload)})
            mock_refiner.assert_not_called()

        self.assertEqual(len(published), 1)
        self.assertEqual(published[0]["status"], "ERROR")
        self.assertIn("hayalet_belge.csv", published[0]["errorMessage"])
        self.assertIn("bulgular.md", published[0]["errorMessage"])

        # 3. Yazma/olusturma/export niyeti ("kaydet", "olustur", "export", "raporla") ->
        #    Eksik Dosya Korumasi ATLANMALI, ADMIN'e write_file izni verilmeli, USER engellenmeli
        admin_write_res = orch.process_hybrid_context(
            "En cok siparis veren 10 musteriyi yeni_rapor_2026.csv olarak kaydet",
            user_role="ROLE_ADMIN",
            language="tr",
        )
        self.assertFalse(admin_write_res["blocked"])
        self.assertEqual(admin_write_res.get("export_target_file"), "yeni_rapor_2026.csv")

        user_write_res = orch.process_hybrid_context(
            "En cok siparis veren 10 musteriyi yeni_rapor_2026.csv olarak export et",
            user_role="ROLE_USER",
            language="tr",
        )
        self.assertTrue(user_write_res["blocked"])
        self.assertNotIn("bulunamadı", user_write_res["error_message"])
        self.assertIn("Yetki reddedildi", user_write_res["error_message"])

    def test_content_addressable_sha256_cache_invalidation_and_dir_scan_skip(self):
        import tempfile
        import chromadb
        from chromadb.config import Settings
        from agents.semantic_cache import SemanticCacheManager
        from agents.mcp_orchestrator import McpToolOrchestrator

        ephemeral_client = chromadb.EphemeralClient(settings=Settings(anonymized_telemetry=False))
        try:
            ephemeral_client.delete_collection("semantic_cache")
        except Exception:
            pass
        cache = SemanticCacheManager(ephemeral_client)

        # 1. Siki esik <= 0.03 (%97+ benzerlik)
        self.assertAlmostEqual(cache.max_distance, 0.03)

        # 2. Ayni soru, gercek dosya SHA-256 degistiginde otomatik cache invalidation
        with tempfile.TemporaryDirectory() as tmp_dir:
            sample_path = os.path.join(tmp_dir, "katalog.csv")
            with open(sample_path, "w", encoding="utf-8") as f:
                f.write("artist,expected\nAC/DC,2\n")
            hash_v1 = McpToolOrchestrator.compute_file_sha256(sample_path)

            q = "katalog.csv dosyasindaki sanatcilarin album sayilarini getir"
            sql_v1 = "SELECT Name, COUNT(*) FROM Artist GROUP BY Name"
            self.assertTrue(cache.save_to_cache(q, sql_v1, 1, "oracle", "ROLE_USER", file_name="katalog.csv", file_hash=hash_v1))
            # Ayni hash ile HIT
            self.assertEqual(cache.get_cached_sql(q, 1, "oracle", "ROLE_USER", file_name="katalog.csv", file_hash=hash_v1), sql_v1)
            # Dosyasiz sorgu ile (NONE) izole -> MISS
            self.assertIsNone(cache.get_cached_sql(q, 1, "oracle", "ROLE_USER", file_name="NONE", file_hash="NONE"))

            # Dosyada tek bir rakam degisince hash degisir -> otomatik MISS (Cache Invalidation)
            with open(sample_path, "w", encoding="utf-8") as f:
                f.write("artist,expected\nAC/DC,3\n")
            hash_v2 = McpToolOrchestrator.compute_file_sha256(sample_path)
            self.assertNotEqual(hash_v1, hash_v2)
            self.assertIsNone(cache.get_cached_sql(q, 1, "oracle", "ROLE_USER", file_name="katalog.csv", file_hash=hash_v2))

        # 3. Dinamik klasor taramasi (tekil dosya adi veya attached_file yok) -> skip_semantic_cache=True
        orch_client = chromadb.EphemeralClient(settings=Settings(anonymized_telemetry=False))
        orch = McpToolOrchestrator(orch_client)
        orch.initialize(live_discover=False)
        with patch.object(orch, "_call_server_tool_async", side_effect=RuntimeError("offline-test-fallback")):
            dir_scan_res = orch.process_hybrid_context(
                "shared-docs klasöründeki dosyaları tara; içinde denetim eşik değeri yazan dosyayı bul, oku ve Invoice tablosunda listele",
                user_role="ROLE_USER",
            )
        self.assertTrue(dir_scan_res["used_mcp"])
        self.assertFalse(dir_scan_res["blocked"])
        self.assertTrue(dir_scan_res["skip_semantic_cache"])

    def test_document_to_db_layout_extractor_and_schema_mapper(self):
        import json
        import tempfile
        import fitz
        from agents.document_to_db import DocumentLayoutExtractor, SchemaDrivenDocumentMapper

        # 1. PyMuPDF ile gercek iki sutunlu + tablo iceren PDF olustur ve layout koruyarak oku
        with tempfile.TemporaryDirectory() as tmp_dir:
            pdf_path = os.path.join(tmp_dir, "fatura_ornek.pdf")
            doc = fitz.open()
            page = doc.new_page(width=595, height=842)
            page.insert_text((40, 60), "Gonderici: ABC Lojistik AS")
            page.insert_text((340, 60), "Alici: Acme Corp")
            page.insert_text((40, 120), "Kalem: Sunucu Bakim  Adet: 2  Tutar: 1500.00")
            doc.save(pdf_path)
            doc.close()

            layout = DocumentLayoutExtractor.extract(pdf_path)
            self.assertEqual(layout["format"], "pdf")
            self.assertIn("ABC Lojistik AS", layout["markdown"])
            self.assertIn("Acme Corp", layout["markdown"])

        # 2. SchemaDrivenDocumentMapper mevcut kayit ID eslestirmesi + FK sirali SQL uretimi
        eng = create_engine("sqlite:///:memory:")
        with eng.begin() as conn:
            conn.execute(text("CREATE TABLE Customer (CustomerId INTEGER PRIMARY KEY, Name TEXT, City TEXT)"))
            conn.execute(text("CREATE TABLE Invoice (InvoiceId INTEGER PRIMARY KEY, CustomerId INTEGER, Total REAL)"))
            conn.execute(text("INSERT INTO Customer VALUES (42, 'Acme Corp', 'Istanbul')"))

        fake_llm_plan = json.dumps({
            "summary": "Acme Corp icin 1 fatura kaydi cikarildi.",
            "operations": [
                {
                    "role": "parent",
                    "table": "Customer",
                    "action": "INSERT",
                    "pk_column": "CustomerId",
                    "match_column": "Name",
                    "match_value": "Acme Corp",
                    "record": {"Name": "Acme Corp", "City": "Istanbul"},
                },
                {
                    "role": "child",
                    "table": "Invoice",
                    "action": "INSERT",
                    "fk_column": "CustomerId",
                    "parent_table": "Customer",
                    "records": [{"Total": 1500.0}],
                },
            ],
        })

        with patch("agents.llm_factory.generate_fast_completion", return_value=fake_llm_plan):
            plan = SchemaDrivenDocumentMapper.map_document_to_schema(
                layout,
                "Table [Customer] (PK: CustomerId) Columns: ['CustomerId', 'Name', 'City']\n"
                "Table [Invoice] (PK: InvoiceId) Columns: ['InvoiceId', 'CustomerId', 'Total'] | FK: [CustomerId -> Customer.CustomerId]",
                engine=eng,
                dialect="postgresql",
                user_query="Bu belgeyi veritabanina aktar",
            )

        parent_op = plan["operations"][0]
        child_op = plan["operations"][1]
        self.assertEqual(parent_op["action"], "MATCH_EXISTING")
        self.assertEqual(parent_op["matched_id"], 42)
        self.assertEqual(child_op["records"][0]["CustomerId"], 42)
        self.assertTrue(any('INSERT INTO "Invoice"' in s and "42" in s for s in plan["previewSqls"]))

    def test_adaptive_multimodal_router_capability_flag(self):
        import json
        import tempfile
        import fitz
        from agents.llm_factory import normalize_llm_config
        from agents.document_to_db import DocumentLayoutExtractor, AdaptiveMultimodalDocumentRouter

        # 1. Capability flag kontrolu
        cfg_gemini = normalize_llm_config({"provider": "gemini", "model": "gemini-2.5-flash", "apiKey": "test-key"})
        self.assertTrue(cfg_gemini["supports_native_vision"])

        cfg_qwen = normalize_llm_config({"provider": "ollama", "model": "qwen2.5-coder:latest"})
        self.assertFalse(cfg_qwen["supports_native_vision"])

        cfg_override = normalize_llm_config({"provider": "custom", "model": "custom-model", "supports_native_vision": True})
        self.assertTrue(cfg_override["supports_native_vision"])

        fake_plan = json.dumps({
            "summary": "Test aktarimi",
            "operations": [
                {"role": "parent", "table": "Customer", "action": "INSERT", "record": {"Name": "Test Co"}}
            ],
        })

        with tempfile.TemporaryDirectory() as tmp_dir:
            pdf_path = os.path.join(tmp_dir, "belge.pdf")
            doc = fitz.open()
            page = doc.new_page()
            page.insert_text((40, 60), "Musteri: Test Co")
            doc.save(pdf_path)
            doc.close()

            # 2. supports_native_vision=True -> Yerel OCR TAMAMEN ATLANMALI, multimodal API cagrilmali
            with patch.object(DocumentLayoutExtractor, "extract") as mock_ocr, \
                 patch("agents.llm_factory.generate_multimodal_completion", return_value=fake_plan) as mock_mm:
                res_cloud = AdaptiveMultimodalDocumentRouter.process_document_to_db(
                    file_path=pdf_path,
                    schema_context="Table [Customer] Columns: ['Id', 'Name']",
                    dialect="postgresql",
                    llm_config=cfg_gemini,
                )
                mock_ocr.assert_not_called()
                mock_mm.assert_called_once()
                self.assertEqual(res_cloud["extractionMode"], "native_multimodal")

            # 3. supports_native_vision=False -> Yerel OCR calismali, multimodal API cagrilmamali
            with patch.object(DocumentLayoutExtractor, "extract", wraps=DocumentLayoutExtractor.extract) as spy_ocr, \
                 patch("agents.llm_factory.generate_fast_completion", return_value=fake_plan) as mock_fast, \
                 patch("agents.llm_factory.generate_multimodal_completion") as mock_mm_unused:
                res_local = AdaptiveMultimodalDocumentRouter.process_document_to_db(
                    file_path=pdf_path,
                    schema_context="Table [Customer] Columns: ['Id', 'Name']",
                    dialect="postgresql",
                    llm_config=cfg_qwen,
                )
                spy_ocr.assert_called_once()
                mock_fast.assert_called_once()
                mock_mm_unused.assert_not_called()
                self.assertEqual(res_local["extractionMode"], "local_ocr")

    def test_database_executor_agent_non_locking_dml_validation(self):
        import asyncio
        from sqlalchemy import create_engine, event, text
        from autogen_agentchat.messages import TextMessage
        from autogen_core import CancellationToken
        from agents.autogen_refiner import DatabaseExecutorAgent

        eng = create_engine("sqlite:///:memory:", isolation_level="AUTOCOMMIT")
        with eng.connect() as conn:
            conn.execute(text("CREATE TABLE Track (TrackId INTEGER PRIMARY KEY, Name TEXT, UnitPrice REAL)"))
            conn.execute(text("INSERT INTO Track (TrackId, Name, UnitPrice) VALUES (1, 'Song A', 0.99)"))
            conn.execute(text("INSERT INTO Track (TrackId, Name, UnitPrice) VALUES (2, 'Song B', 0.99)"))
            conn.execute(text("INSERT INTO Track (TrackId, Name, UnitPrice) VALUES (3, 'Song C', 1.99)"))

        executed_statements = []

        @event.listens_for(eng, "before_cursor_execute")
        def _record_sql(conn, cursor, statement, parameters, context, executemany):
            executed_statements.append(statement.strip())

        agent = DatabaseExecutorAgent(name="Database_Executor_Agent", engine=eng, dialect="postgresql")

        async def _run_sql(sql_str: str) -> str:
            msg = TextMessage(content=f"```sql\n{sql_str}\n```", source="SQL_Expert_Agent")
            resp = await agent.on_messages([msg], CancellationToken())
            return resp.chat_message.content

        # 1. WHERE kosulu olmayan UPDATE reddedilmeli
        res_no_where = asyncio.run(_run_sql("UPDATE Track SET UnitPrice = 5.00"))
        self.assertIn("DATABASE_ERROR", res_no_where)
        self.assertIn("WHERE", res_no_where)

        # 2. Gecersiz SET sutunu salt-okunur WHERE 1 = 0 ile yakalanmali
        res_bad_col = asyncio.run(_run_sql("UPDATE Track SET NonExistentCol = 5.00 WHERE TrackId = 1"))
        self.assertIn("DATABASE_ERROR", res_bad_col)

        # 3. Gecerli UPDATE kilitlemesiz SELECT COUNT(*) ile 2 satir bulmali, veriyi degistirmemeli
        res_ok = asyncio.run(_run_sql("UPDATE Track SET UnitPrice = 2.49 WHERE UnitPrice = 0.99"))
        self.assertIn("SUCCESS", res_ok)
        self.assertIn("2", res_ok)

        # 4. 0 satir eslesen DELETE -> LOGICAL_ERROR
        res_zero = asyncio.run(_run_sql("DELETE FROM Track WHERE TrackId = 999"))
        self.assertIn("LOGICAL_ERROR", res_zero)

        # 5. Gecerli INSERT -> kilitlemesiz sema dogrulamasi, satir eklenmemeli
        res_ins = asyncio.run(_run_sql("INSERT INTO Track (TrackId, Name, UnitPrice) VALUES (4, 'Song D', 1.29)"))
        self.assertIn("SUCCESS", res_ins)

        # Hicbir yazma / transaction kilidi komutu veritabanina gonderilmemis olmali
        for stmt in executed_statements:
            upper_stmt = stmt.upper()
            self.assertFalse(upper_stmt.startswith("UPDATE"), f"Beklenmeyen UPDATE calisti: {stmt}")
            self.assertFalse(upper_stmt.startswith("DELETE"), f"Beklenmeyen DELETE calisti: {stmt}")
            self.assertFalse(upper_stmt.startswith("INSERT"), f"Beklenmeyen INSERT calisti: {stmt}")
            self.assertFalse(upper_stmt.startswith("BEGIN"), f"Beklenmeyen BEGIN calisti: {stmt}")
            self.assertFalse(upper_stmt.startswith("ROLLBACK"), f"Beklenmeyen ROLLBACK calisti: {stmt}")

        # Veritabanindaki orijinal veriler %100 korunmus olmali
        with eng.connect() as conn:
            rows = conn.execute(text("SELECT TrackId, UnitPrice FROM Track ORDER BY TrackId")).fetchall()
            self.assertEqual(rows, [(1, 0.99), (2, 0.99), (3, 1.99)])

    def test_llm_factory_ollama_6gb_vram_options_and_cuda_cpu_fallback(self):
        import asyncio
        import ollama
        from autogen_core.models import UserMessage
        from autogen_ext.models.ollama import OllamaChatCompletionClient
        from agents.llm_factory import (
            DEFAULT_OLLAMA_OPTIONS,
            ResilientOllamaChatCompletionClient,
            create_autogen_model_client,
            generate_fast_completion,
            is_ollama_cuda_or_response_error,
        )

        # 1. Varsayilan 6 GB VRAM secenekleri
        self.assertEqual(DEFAULT_OLLAMA_OPTIONS["num_ctx"], 4096)
        self.assertEqual(DEFAULT_OLLAMA_OPTIONS["num_gpu"], 20)

        client = create_autogen_model_client({"provider": "ollama", "model": "qwen2.5-coder:latest"})
        self.assertIsInstance(client, ResilientOllamaChatCompletionClient)
        self.assertEqual(client._default_ollama_options["num_ctx"], 4096)
        self.assertEqual(client._default_ollama_options["num_gpu"], 20)
        self.assertEqual(client._create_args["options"]["num_ctx"], 4096)
        self.assertEqual(client._create_args["options"]["num_gpu"], 20)

        # 2. Hata tespit yardimcisi
        self.assertTrue(is_ollama_cuda_or_response_error(ollama.ResponseError("CUDA error: out of memory", 500)))
        self.assertTrue(is_ollama_cuda_or_response_error(RuntimeError("0xc0000409 crash")))
        self.assertFalse(is_ollama_cuda_or_response_error(ValueError("normal validation error")))

        # 3. AutoGen turunda CUDA / ResponseError -> num_gpu=0 ile otomatik yeniden deneme
        captured_calls = []

        async def _fake_super_create(self_arg, messages, **kwargs):
            captured_calls.append(kwargs.get("extra_create_args", {}))
            if len(captured_calls) == 1:
                raise ollama.ResponseError("CUDA error: 0xc0000409", 500)
            return "CPU_FALLBACK_OK"

        with patch.object(OllamaChatCompletionClient, "create", new=_fake_super_create):
            result = asyncio.run(client.create([UserMessage(content="SELECT 1", source="user")]))

        self.assertEqual(result, "CPU_FALLBACK_OK")
        self.assertEqual(len(captured_calls), 2)
        self.assertEqual(captured_calls[1]["options"]["num_gpu"], 0)
        self.assertEqual(captured_calls[1]["options"]["num_ctx"], 4096)

        # 4. generate_fast_completion: ilk denemede num_ctx=4096, num_gpu=20; hata halinde num_gpu=0
        fast_calls = []

        def _fake_ollama_generate(**kwargs):
            fast_calls.append(kwargs.get("options", {}))
            if len(fast_calls) == 1:
                raise ollama.ResponseError("llama-server CUDA error", 500)
            return {"response": "SELECT 1"}

        with patch("agents.llm_factory.ollama.generate", side_effect=_fake_ollama_generate):
            out = generate_fast_completion("sys", "usr", {"provider": "ollama", "model": "qwen2.5-coder:latest"})

        self.assertEqual(out, "SELECT 1")
        self.assertEqual(len(fast_calls), 2)
        self.assertEqual(fast_calls[0]["num_ctx"], 4096)
        self.assertEqual(fast_calls[0]["num_gpu"], 20)
        self.assertEqual(fast_calls[1]["num_gpu"], 0)
        self.assertEqual(fast_calls[1]["num_ctx"], 4096)

    def test_translator_preserves_document_tag_and_filenames(self):
        from agents.translator import TranslatorAgent

        t = TranslatorAgent()
        # Disabled olsa bile koruma/geri yukleme yardimcilari deterministik calismali
        raw = "[Aktif Yüklenen Belge: sevk_irsaliyesi.pdf]\nsevk_irsaliyesi.pdf dosyasini veritabaniyla karsilastir"
        protected, tags, token_map = t._protect_file_references(raw)
        self.assertEqual(tags, ["[Aktif Yüklenen Belge: sevk_irsaliyesi.pdf]"])
        self.assertNotIn("sevk_irsaliyesi.pdf", protected)
        self.assertIn("sevk_irsaliyesi.pdf", token_map.values())

        # Seq2Seq modeli token'i kucuk harfe cevirse bile orijinal dosya adi geri yuklenmeli
        tok = next(iter(token_map.keys()))
        fake_translated = f"Compare {tok.lower()} file with database records"
        restored = t._restore_file_references(fake_translated, tags, token_map)
        self.assertIn("[Aktif Yüklenen Belge: sevk_irsaliyesi.pdf]", restored)
        self.assertIn("sevk_irsaliyesi.pdf", restored)
        self.assertNotIn("dispatch_order", restored)

    def test_rule_extractor_document_entities_and_rejects_unfiltered_fetch_first(self):
        from agents.rule_verifier import AstCoverageVerifier, extract_rule_contract

        schema_ctx = (
            "Table [CUSTOMER] Columns: ['CUSTOMERID', 'FIRSTNAME']\n"
            "Table [TRACK] Columns: ['TRACKID', 'NAME', 'UNITPRICE']\n"
            "Table [INVOICE] Columns: ['INVOICEID', 'CUSTOMERID', 'TOTAL']\n"
            "### EXTERNAL DOCUMENT CONTEXT (MCP shared-docs):\n"
            "Müşteri ID: 1\n"
            "Fatura No: 42\n"
            "| TrackId | Parca Adi | Fiyat |\n"
            "| --- | --- | --- |\n"
            "| 5 | Song A | 9.95 |\n"
            "| 12 | Song B | 9.95 |\n"
            "Toplam Tutar: 19.90\n"
            "### END OF DOCUMENT CONTEXT"
        )

        # LLM bos JSON donse bile deterministik varlik cikarici tum ID ve tutarlari zorunlu_filtreler'e eklemeli
        with patch("agents.llm_factory.generate_fast_completion", return_value="{}"):
            contract = extract_rule_contract(
                "sevk_irsaliyesi.pdf belgesini veritabani kayitlariyla karsilastir",
                schema_ctx,
            )

        self.assertIsNotNone(contract)
        extracted_vals = {str(f["deger"]) for f in contract["zorunlu_filtreler"]}
        self.assertTrue({"1", "42", "5", "12", "19.90"}.issubset(extracted_vals))

        # 1. Filtresiz genel FETCH FIRST 10 ROWS ONLY sorgusu reddedilmeli
        ok_generic, err_generic = AstCoverageVerifier.verify(
            'SELECT * FROM "INVOICE" FETCH FIRST 10 ROWS ONLY',
            contract,
            dialect="oracle",
        )
        self.assertFalse(ok_generic)
        self.assertIn("COVERAGE_ERROR", err_generic)
        self.assertIn("WHERE", err_generic)

        # 2. Sayisal substring yanlis eslesme testi (10 != 1)
        ok_wrong_id, _ = AstCoverageVerifier.verify(
            'SELECT * FROM "INVOICE" WHERE "CUSTOMERID" = 10',
            {"zorunlu_filtreler": [{"tablo": "CUSTOMER", "sutun": "CUSTOMERID", "deger": "1"}]},
            dialect="oracle",
        )
        self.assertFalse(ok_wrong_id)

        # 3. Belgedeki ID'lere gore filtrelenmis sorgu gecmeli
        ok_filtered, err_filtered = AstCoverageVerifier.verify(
            'SELECT * FROM "INVOICE" I JOIN "INVOICELINE" IL ON I."INVOICEID" = IL."INVOICEID" '
            'WHERE I."CUSTOMERID" = 1 AND I."INVOICEID" = 42 AND IL."TRACKID" IN (5, 12) AND I."TOTAL" = 19.90',
            contract,
            dialect="oracle",
        )
        self.assertTrue(ok_filtered, msg=err_filtered)

    def test_semantic_cache_invalidate_by_file(self):
        import chromadb
        from chromadb.config import Settings
        from agents.semantic_cache import SemanticCacheManager

        client = chromadb.EphemeralClient(settings=Settings(anonymized_telemetry=False))
        try:
            client.delete_collection(SemanticCacheManager.COLLECTION_NAME)
        except Exception:
            pass
        mgr = SemanticCacheManager(client)
        mgr.save_to_cache(
            "[Aktif Yüklenen Belge: sevk_irsaliyesi.pdf] Karsilastir",
            "SELECT * FROM INVOICE FETCH FIRST 10 ROWS ONLY",
            db_id=1,
            dialect="oracle",
            user_role="ROLE_ADMIN",
            file_name="sevk_irsaliyesi.pdf",
            file_hash="hash-1",
        )
        mgr.save_to_cache(
            "Fransa musterilerini listele",
            "SELECT * FROM CUSTOMER WHERE COUNTRY = 'France'",
            db_id=1,
            dialect="oracle",
            user_role="ROLE_ADMIN",
            file_name="NONE",
            file_hash="NONE",
        )

        deleted = mgr.invalidate_by_file("sevk_irsaliyesi.pdf")
        self.assertEqual(deleted, 1)
        remaining = mgr.collection.get(include=["metadatas"])
        self.assertEqual(len(remaining["ids"]), 1)
        self.assertEqual(remaining["metadatas"][0]["file_name"], "NONE")

    def test_mcp_orchestrator_pdf_never_uses_read_file_uses_pymupdf_or_multimodal(self):
        import json
        import tempfile
        import chromadb
        import fitz
        from chromadb.config import Settings
        from agents.mcp_orchestrator import McpToolOrchestrator

        with tempfile.TemporaryDirectory() as tmp_dir:
            pdf_path = os.path.join(tmp_dir, "sevk_irsaliyesi.pdf")
            doc = fitz.open()
            page = doc.new_page()
            page.insert_text((40, 60), "Musteri ID: 1")
            page.insert_text((40, 80), "TrackId: 5, 12")
            doc.save(pdf_path)
            doc.close()

            cfg_path = os.path.join(tmp_dir, "mcp_servers.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({
                    "mcpServers": {
                        "filesystem": {
                            "enabled": True,
                            "command": "npx",
                            "args": ["-y", "@modelcontextprotocol/server-filesystem", tmp_dir],
                            "sandboxRoot": tmp_dir,
                        }
                    }
                }, f)

            client = chromadb.EphemeralClient(settings=Settings(anonymized_telemetry=False))
            orch = McpToolOrchestrator(client, config_path=cfg_path)
            orch.router.index_tools(orch.DEFAULT_FILESYSTEM_TOOLS)

            # 1. Yerel model (supports_native_vision=False) -> MCP read_file cagrilmamali, PyMuPDF (fitz) ile okunmali
            with patch.object(orch, "call_tool", side_effect=AssertionError("PDF icin MCP read_file cagrilmamali!")):
                res_local = orch.process_hybrid_context(
                    "[Aktif Yüklenen Belge: sevk_irsaliyesi.pdf]\nBu belgeyi veritabanindaki kayitlarla karsilastir",
                    user_role="ROLE_ADMIN",
                    language="tr",
                    skip_visual_ocr=False,
                    llm_config={"provider": "ollama", "model": "qwen2.5-coder:latest", "supports_native_vision": False},
                )
            self.assertTrue(res_local["used_mcp"])
            self.assertIn("Musteri ID: 1", res_local["context_text"])
            self.assertIn("TrackId: 5, 12", res_local["context_text"])

            # 2. Gemini 2.5 Flash (supports_native_vision=True) -> MCP read_file cagrilmamali, multimodal parca olarak okunmali
            with patch.object(orch, "call_tool", side_effect=AssertionError("PDF icin MCP read_file cagrilmamali!")), \
                 patch("agents.llm_factory.generate_multimodal_completion", return_value="Musteri ID: 1\nTrackId: 5, 12") as mock_mm:
                res_cloud = orch.process_hybrid_context(
                    "[Aktif Yüklenen Belge: sevk_irsaliyesi.pdf]\nBu belgeyi veritabanindaki kayitlarla karsilastir",
                    user_role="ROLE_ADMIN",
                    language="tr",
                    skip_visual_ocr=False,
                    llm_config={"provider": "gemini", "model": "gemini-2.5-flash", "apiKey": "k", "supports_native_vision": True},
                )
            mock_mm.assert_called_once()
            self.assertTrue(res_cloud["used_mcp"])
            self.assertIn("Musteri ID: 1", res_cloud["context_text"])
            self.assertNotIn("NATIVE_MULTIMODAL_PASSTHROUGH", res_cloud["context_text"])

    def test_schema_aware_pk_resolution_durum_a_and_b(self):
        import json
        from sqlalchemy import create_engine, text
        from agents.document_to_db import SchemaDrivenDocumentMapper

        eng = create_engine("sqlite:///:memory:", isolation_level="AUTOCOMMIT")
        with eng.connect() as conn:
            # DURUM A: AUTOINCREMENT tanimli tablo
            conn.execute(text("CREATE TABLE AutoOrder (OrderId INTEGER PRIMARY KEY AUTOINCREMENT, CustomerName TEXT)"))
            conn.execute(text("CREATE TABLE AutoItem (ItemId INTEGER PRIMARY KEY AUTOINCREMENT, OrderId INTEGER, Qty INTEGER)"))
            # DURUM B: Chinook tarzi otomatik sayacsiz tablo
            conn.execute(text("CREATE TABLE Invoice (InvoiceId INTEGER PRIMARY KEY, CustomerId INTEGER, Total REAL)"))
            conn.execute(text("CREATE TABLE InvoiceLine (InvoiceLineId INTEGER PRIMARY KEY, InvoiceId INTEGER, TrackId INTEGER)"))
            conn.execute(text("INSERT INTO Invoice VALUES (412, 1, 5.0)"))
            conn.execute(text("INSERT INTO InvoiceLine VALUES (2240, 412, 1)"))

        # 1) DURUM A: PK INSERT'ten tamamen cikarilmali
        raw_auto = json.dumps({
            "summary": "Auto order",
            "operations": [
                {"role": "parent", "table": "AutoOrder", "action": "INSERT", "pk_column": "OrderId", "record": {"OrderId": 1, "CustomerName": "Acme"}},
                {"role": "child", "table": "AutoItem", "action": "INSERT", "fk_column": "OrderId", "parent_table": "AutoOrder", "records": [{"ItemId": 1, "Qty": 2}]},
            ],
        })
        plan_a = SchemaDrivenDocumentMapper._finalize_plan_from_raw_json(raw_auto, "a.pdf", "postgresql", engine=eng)
        self.assertTrue(plan_a["operations"][0]["pk_auto_generated"])
        self.assertNotIn("OrderId", plan_a["operations"][0]["record"])
        self.assertNotIn("ItemId", plan_a["operations"][1]["records"][0])

        # 2) DURUM B: Otomatik sayac yok ve belgede PK eksik -> COALESCE(MAX(PK), 0) + 1 (413, 2241, 2242)
        raw_manual = json.dumps({
            "summary": "Chinook order",
            "operations": [
                {"role": "parent", "table": "Invoice", "action": "INSERT", "pk_column": "InvoiceId", "record": {"CustomerId": 1, "Total": 8.92}},
                {
                    "role": "child", "table": "InvoiceLine", "action": "INSERT",
                    "fk_column": "InvoiceId", "parent_table": "Invoice",
                    "records": [{"TrackId": 1}, {"TrackId": 2}],
                },
            ],
        })
        plan_b = SchemaDrivenDocumentMapper._finalize_plan_from_raw_json(raw_manual, "sevk.pdf", "oracle", engine=eng)
        self.assertFalse(plan_b["operations"][0]["pk_auto_generated"])
        self.assertEqual(plan_b["operations"][0]["record"]["InvoiceId"], 413)
        self.assertEqual(plan_b["operations"][1]["records"][0]["InvoiceLineId"], 2241)
        self.assertEqual(plan_b["operations"][1]["records"][1]["InvoiceLineId"], 2242)
        self.assertEqual(plan_b["operations"][1]["records"][0]["InvoiceId"], 413)
        self.assertEqual(plan_b["operations"][1]["records"][1]["InvoiceId"], 413)

    def test_multi_operation_dml_batch_extraction_fk_ordering_and_ast_verify(self):
        import asyncio
        import json
        from sqlalchemy import create_engine, text
        from autogen_agentchat.messages import TextMessage
        from autogen_core import CancellationToken
        from agents.rule_verifier import AstCoverageVerifier, extract_rule_contract
        from agents.autogen_refiner import DatabaseExecutorAgent

        schema_ctx = (
            "Table [ARTIST] (PK: ARTISTID) Columns: ['ARTISTID', 'NAME']\n"
            "Table [ALBUM] (PK: ALBUMID) Columns: ['ALBUMID', 'TITLE', 'ARTISTID'] | FK: [ARTISTID -> ARTIST.ARTISTID]\n"
            "Table [TRACK] (PK: TRACKID) Columns: ['TRACKID', 'NAME', 'ALBUMID', 'UNITPRICE'] | FK: [ALBUMID -> ALBUM.ALBUMID]\n"
            "### EXTERNAL DOCUMENT CONTEXT (MCP shared-docs):\n"
            "1. Yeni sanatci: Nova Band, yeni album: Midnight, 2 yeni parca ekle.\n"
            "2. Mevcut Classic parcalarin fiyatini 1.49 yap.\n"
            "### END OF DOCUMENT CONTEXT"
        )

        # Bilerek karisik sirada donen LLM JSON'i -> FK sirasina gore 1:ARTIST, 2:ALBUM, 3:TRACK, 4:UPDATE TRACK olmali
        unordered_llm_json = json.dumps({
            "operations": [
                {
                    "step_order": 1,
                    "operation_type": "UPDATE",
                    "target_table": "TRACK",
                    "set_values": {"UNITPRICE": 1.49},
                    "filters": [{"tablo": "TRACK", "sutun": "NAME", "deger": "Classic Song"}],
                    "description": "Fiyat Guncelleme",
                },
                {
                    "step_order": 2,
                    "operation_type": "INSERT",
                    "target_table": "TRACK",
                    "records": [{"NAME": "Track One", "UNITPRICE": 0.99}, {"NAME": "Track Two", "UNITPRICE": 0.99}],
                },
                {
                    "step_order": 3,
                    "operation_type": "INSERT",
                    "target_table": "ALBUM",
                    "records": [{"TITLE": "Midnight"}],
                },
                {
                    "step_order": 4,
                    "operation_type": "INSERT",
                    "target_table": "ARTIST",
                    "records": [{"NAME": "Nova Band"}],
                },
            ]
        })

        with patch("agents.llm_factory.generate_fast_completion", return_value=unordered_llm_json):
            contract = extract_rule_contract("Belgedeki tum islemleri uygula", schema_ctx)

        self.assertIsNotNone(contract)
        ops = contract["operations"]
        self.assertEqual(len(ops), 4)
        self.assertEqual([(o["step_order"], o["operation_type"], o["target_table"]) for o in ops], [
            (1, "INSERT", "ARTIST"),
            (2, "INSERT", "ALBUM"),
            (3, "INSERT", "TRACK"),
            (4, "UPDATE", "TRACK"),
        ])

        # Gecerli coklu SQL (noktali virgul ile ayrilmis): INSERT VALUES + UPDATE kendi WHERE filtresiyle gecmeli
        valid_batch_sql = (
            "INSERT INTO ARTIST (NAME) VALUES ('Nova Band');\n"
            "INSERT INTO ALBUM (TITLE, ARTISTID) VALUES ('Midnight', 1);\n"
            "INSERT INTO TRACK (NAME, ALBUMID, UNITPRICE) VALUES ('Track One', 1, 0.99);\n"
            "INSERT INTO TRACK (NAME, ALBUMID, UNITPRICE) VALUES ('Track Two', 1, 0.99);\n"
            "UPDATE TRACK SET UNITPRICE = 1.49 WHERE NAME = 'Classic Song'"
        )
        ok_batch, err_batch = AstCoverageVerifier.verify(valid_batch_sql, contract, dialect="postgresql")
        self.assertTrue(ok_batch, msg=err_batch)

        # UPDATE filtresi eksikse reddedilmeli
        bad_batch_sql = (
            "INSERT INTO ARTIST (NAME) VALUES ('Nova Band');\n"
            "INSERT INTO ALBUM (TITLE, ARTISTID) VALUES ('Midnight', 1);\n"
            "INSERT INTO TRACK (NAME, ALBUMID, UNITPRICE) VALUES ('Track One', 1, 0.99);\n"
            "INSERT INTO TRACK (NAME, ALBUMID, UNITPRICE) VALUES ('Track Two', 1, 0.99);\n"
            "UPDATE TRACK SET UNITPRICE = 1.49 WHERE UNITPRICE = 0.99"
        )
        ok_bad, err_bad = AstCoverageVerifier.verify(bad_batch_sql, contract, dialect="postgresql")
        self.assertFalse(ok_bad)
        self.assertIn("COVERAGE_ERROR", err_bad)

        # DatabaseExecutorAgent coklu paketi kilitlemesiz dogrulamali ve veriyi degistirmemeli
        eng = create_engine("sqlite:///:memory:", isolation_level="AUTOCOMMIT")
        with eng.connect() as conn:
            conn.execute(text("CREATE TABLE ARTIST (ARTISTID INTEGER PRIMARY KEY, NAME TEXT)"))
            conn.execute(text("CREATE TABLE ALBUM (ALBUMID INTEGER PRIMARY KEY, TITLE TEXT, ARTISTID INTEGER)"))
            conn.execute(text("CREATE TABLE TRACK (TRACKID INTEGER PRIMARY KEY, NAME TEXT, ALBUMID INTEGER, UNITPRICE REAL)"))
            conn.execute(text("INSERT INTO TRACK VALUES (1, 'Classic Song', 1, 0.99)"))

        agent = DatabaseExecutorAgent(
            name="DatabaseExecutorAgent", engine=eng, rule_contract=contract, dialect="postgresql"
        )
        resp = asyncio.run(
            agent.on_messages([TextMessage(content=f"```sql\n{valid_batch_sql}\n```", source="SQL_Expert_Agent")], CancellationToken())
        )
        self.assertIn("SUCCESS", resp.chat_message.content)
        with eng.connect() as conn:
            self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM ARTIST")).scalar(), 0)
            self.assertEqual(conn.execute(text("SELECT UNITPRICE FROM TRACK WHERE TRACKID = 1")).scalar(), 0.99)

    def test_scoped_section_extraction_column_grounding_join_path_and_ast_column_check(self):
        import json
        from agents.rule_verifier import (
            AstCoverageVerifier,
            SchemaGraph,
            extract_rule_contract,
            split_document_sections,
        )

        schema_ctx = (
            "Table [ARTIST] (PK: ARTISTID) Columns: ['ARTISTID', 'NAME']\n"
            "Table [ALBUM] (PK: ALBUMID) Columns: ['ALBUMID', 'TITLE', 'ARTISTID'] | FK: [ARTISTID -> ARTIST.ARTISTID]\n"
            "Table [TRACK] (PK: TRACKID) Columns: ['TRACKID', 'NAME', 'ALBUMID', 'GENREID', 'UNITPRICE'] | FK: [ALBUMID -> ALBUM.ALBUMID]\n"
            "### EXTERNAL DOCUMENT CONTEXT (MCP shared-docs):\n"
            "1. Yeni Sanatci Kaydi\n"
            "Sanatci Adi: Horizon (Ref Kod: 999)\n\n"
            "2. Mevcut Parca Fiyat Guncellemesi\n"
            "ARTISTID = 1 olan sanatcinin tum parcalarinin UNITPRICE degerini 1.49 yap.\n"
            "### END OF DOCUMENT CONTEXT"
        )

        # 1. Bolum bazli ayristirma (Section Chunking)
        doc_only = schema_ctx.split("### EXTERNAL DOCUMENT CONTEXT (MCP shared-docs):")[1].split("### END OF DOCUMENT CONTEXT")[0]
        sections = split_document_sections(doc_only)
        self.assertEqual(len(sections), 2)
        self.assertIn("Horizon", sections[0])
        self.assertNotIn("1.49", sections[0])
        self.assertIn("ARTISTID = 1", sections[1])
        self.assertNotIn("999", sections[1])

        # 2. Scoped Section Extraction: Her bolum modele YALNIZCA kendi metniyle gitmeli (Context Leakage = 0)
        seen_prompts = []

        def _fake_section_llm(sys_p, usr_p, llm_config=None):
            seen_prompts.append(usr_p)
            if "Horizon" in usr_p:
                self.assertNotIn("1.49", usr_p)
                return json.dumps({
                    "operations": [{
                        "operation_type": "INSERT",
                        "target_table": "ARTIST",
                        "records": [{"NAME": "Horizon"}],
                    }]
                })
            self.assertNotIn("999", usr_p)
            return json.dumps({
                "operations": [{
                    "operation_type": "UPDATE",
                    "target_table": "TRACK",
                    "set_values": {"UNITPRICE": 1.49},
                    "filters": [{"tablo": "ARTIST", "sutun": "ARTISTID", "deger": "1"}],
                }]
            })

        with patch("agents.llm_factory.generate_fast_completion", side_effect=_fake_section_llm):
            contract = extract_rule_contract("Belgedeki tum adimlari uygula", schema_ctx)

        self.assertEqual(len(seen_prompts), 2)
        self.assertIsNotNone(contract)
        # Join Path deterministik cozulmus olmali: ARTIST -> ALBUM -> TRACK
        sg = SchemaGraph(schema_ctx)
        jp, jconds = sg.resolve_join_path("TRACK", "ARTIST")
        self.assertEqual(jp, "ARTIST -> ALBUM -> TRACK")
        self.assertEqual(len(jconds), 2)
        self.assertTrue(any(p["path"] == "ARTIST -> ALBUM -> TRACK" for p in contract["join_paths"]))

        # 3. Sutun adi dahil AST kapsama denetimi:
        # LLM kestirme yoldan WHERE GENREID = 1 yazarsa (deger 1 tutsa bile ARTISTID sutunu yok!) -> REDDEDILMELI
        shortcut_sql = (
            "INSERT INTO ARTIST (NAME) VALUES ('Horizon');\n"
            "UPDATE TRACK SET UNITPRICE = 1.49 WHERE GENREID = 1"
        )
        ok_shortcut, err_shortcut = AstCoverageVerifier.verify(shortcut_sql, contract, dialect="oracle")
        self.assertFalse(ok_shortcut)
        self.assertIn("COVERAGE_ERROR", err_shortcut)
        self.assertIn("ARTISTID", err_shortcut)
        self.assertIn("ARTIST -> ALBUM -> TRACK", err_shortcut)

        # Dogru Join Path / alt sorgu (ARTISTID sutunu AST'de mevcut) -> GECMELI
        grounded_sql = (
            "INSERT INTO ARTIST (NAME) VALUES ('Horizon');\n"
            "UPDATE TRACK SET UNITPRICE = 1.49 "
            "WHERE ALBUMID IN (SELECT ALBUMID FROM ALBUM WHERE ARTISTID = 1)"
        )
        ok_grounded, err_grounded = AstCoverageVerifier.verify(grounded_sql, contract, dialect="oracle")
        self.assertTrue(ok_grounded, msg=err_grounded)

    def test_preserve_markdown_table_inserts_and_block_invalid_direct_where_column(self):
        import asyncio
        import json
        from sqlalchemy import create_engine, text
        from autogen_agentchat.messages import TextMessage
        from autogen_core import CancellationToken
        from agents.rule_verifier import extract_rule_contract
        from agents.autogen_refiner import DatabaseExecutorAgent

        schema_ctx = (
            "Table [ARTIST] (PK: ARTISTID) Columns: ['ARTISTID', 'NAME']\n"
            "Table [ALBUM] (PK: ALBUMID) Columns: ['ALBUMID', 'TITLE', 'ARTISTID'] | FK: [ARTISTID -> ARTIST.ARTISTID]\n"
            "Table [TRACK] (PK: TRACKID) Columns: ['TRACKID', 'NAME', 'ALBUMID', 'UNITPRICE'] | FK: [ALBUMID -> ALBUM.ALBUMID]\n"
            "### EXTERNAL DOCUMENT CONTEXT (MCP shared-docs):\n"
            "1. Yeni Sanatci ve Album:\n"
            "Sanatci: Solar, Album: Dawn\n\n"
            "2. Yeni Parca Listesi:\n"
            "| TrackId | Name | AlbumId | UnitPrice |\n"
            "| --- | --- | --- | --- |\n"
            "| 1001 | Sunrise | 500 | 0.99 |\n"
            "| 1002 | Sunset | 500 | 0.99 |\n\n"
            "3. Fiyat Guncelleme:\n"
            "ARTISTID = 1 olan sanatcinin parcalarini 1.29 yap.\n"
            "### END OF DOCUMENT CONTEXT"
        )

        # LLM bilerek TRACK tablosunun INSERT'ini atlasa bile deterministik tablo koruyucu INSERT olarak eklemeli!
        def _fake_llm_missing_track_insert(sys_p, usr_p, llm_config=None):
            if "Solar" in usr_p:
                return json.dumps({
                    "operations": [
                        {"operation_type": "INSERT", "target_table": "ARTIST", "records": [{"NAME": "Solar"}]},
                        {"operation_type": "INSERT", "target_table": "ALBUM", "records": [{"TITLE": "Dawn"}]},
                    ]
                })
            if "1.29" in usr_p:
                return json.dumps({
                    "operations": [
                        {
                            "operation_type": "UPDATE",
                            "target_table": "TRACK",
                            "set_values": {"UNITPRICE": 1.29},
                            "filters": [{"tablo": "ARTIST", "sutun": "ARTISTID", "deger": "1"}],
                        }
                    ]
                })
            return "{}"

        with patch("agents.llm_factory.generate_fast_completion", side_effect=_fake_llm_missing_track_insert):
            contract = extract_rule_contract("Belgedeki tum adimlari veritabanina uygula", schema_ctx)

        self.assertIsNotNone(contract)
        ops = contract["operations"]
        self.assertEqual([(o["step_order"], o["operation_type"], o["target_table"]) for o in ops], [
            (1, "INSERT", "ARTIST"),
            (2, "INSERT", "ALBUM"),
            (3, "INSERT", "TRACK"),
            (4, "UPDATE", "TRACK"),
        ])
        self.assertEqual(len(ops[2]["records"]), 2)
        self.assertEqual(ops[2]["records"][0]["NAME"], "Sunrise")

        # 2. DatabaseExecutorAgent: TRACK tablosunda bulunmayan ARTISTID dogrudan WHERE'de kullanilirsa REDDETMELI
        eng = create_engine("sqlite:///:memory:", isolation_level="AUTOCOMMIT")
        with eng.connect() as conn:
            conn.execute(text("CREATE TABLE ARTIST (ARTISTID INTEGER PRIMARY KEY, NAME TEXT)"))
            conn.execute(text("CREATE TABLE ALBUM (ALBUMID INTEGER PRIMARY KEY, TITLE TEXT, ARTISTID INTEGER)"))
            conn.execute(text("CREATE TABLE TRACK (TRACKID INTEGER PRIMARY KEY, NAME TEXT, ALBUMID INTEGER, UNITPRICE REAL)"))
            conn.execute(text("INSERT INTO ARTIST VALUES (1, 'AC/DC')"))
            conn.execute(text("INSERT INTO ALBUM VALUES (10, 'Highway', 1)"))
            conn.execute(text("INSERT INTO TRACK VALUES (100, 'Song 1', 10, 0.99)"))

        agent = DatabaseExecutorAgent(
            name="DatabaseExecutorAgent", engine=eng, dialect="oracle", schema_context=schema_ctx
        )

        # Gecersiz dogrudan sutun: WHERE ARTISTID = 1 -> FK alt sorgu rehberiyle reddedilmeli
        bad_resp = asyncio.run(agent.on_messages(
            [TextMessage(content="```sql\nUPDATE TRACK SET UNITPRICE = 1.29 WHERE ARTISTID = 1\n```", source="SQL_Expert_Agent")],
            CancellationToken(),
        ))
        self.assertIn("DATABASE_ERROR", bad_resp.chat_message.content)
        self.assertIn("ARTISTID", bad_resp.chat_message.content)
        self.assertIn("ALBUMID IN (SELECT ALBUMID FROM ALBUM WHERE ARTISTID = ...)", bad_resp.chat_message.content)

        # Dogru FK alt sorgusu -> kilitlemesiz SUCCESS donmeli
        good_resp = asyncio.run(agent.on_messages(
            [TextMessage(content="```sql\nUPDATE TRACK SET UNITPRICE = 1.29 WHERE ALBUMID IN (SELECT ALBUMID FROM ALBUM WHERE ARTISTID = 1)\n```", source="SQL_Expert_Agent")],
            CancellationToken(),
        ))
        self.assertIn("SUCCESS", good_resp.chat_message.content)
        self.assertIn("1", good_resp.chat_message.content)

    def test_preserve_explicit_document_values_and_oracle_single_row_inserts(self):
        import json
        from sqlalchemy import create_engine, text
        from agents.document_to_db import SchemaDrivenDocumentMapper
        from agents.rule_verifier import normalize_dml_sql_for_dialect

        eng = create_engine("sqlite:///:memory:", isolation_level="AUTOCOMMIT")
        with eng.connect() as conn:
            conn.execute(text("CREATE TABLE Artist (ArtistId INTEGER PRIMARY KEY, Name TEXT)"))
            conn.execute(text("CREATE TABLE Album (AlbumId INTEGER PRIMARY KEY, Title TEXT, ArtistId INTEGER)"))
            conn.execute(text("CREATE TABLE Track (TrackId INTEGER PRIMARY KEY, Name TEXT, AlbumId INTEGER, UnitPrice REAL)"))
            conn.execute(text("INSERT INTO Artist VALUES (270, 'Existing')"))
            conn.execute(text("INSERT INTO Album VALUES (340, 'Old', 270)"))
            conn.execute(text("INSERT INTO Track VALUES (3500, 'Old Track', 340, 0.99)"))

        # 1. Belgede acikca verilen ID'ler (276, 348, 3504, 3505) ve adlar KESINLIKLE korunmali (MAX+1 ile ezilmemeli)
        raw_explicit = json.dumps({
            "summary": "Explicit catalog",
            "operations": [
                {
                    "role": "parent", "table": "Artist", "action": "INSERT", "pk_column": "ArtistId",
                    "record": {"ArtistId": 276, "Name": "Bosphorus Anatolian Rock"},
                },
                {
                    "role": "child", "table": "Album", "action": "INSERT", "pk_column": "AlbumId",
                    "fk_column": "ArtistId", "parent_table": "Artist",
                    "records": [{"AlbumId": 348, "Title": "Anatolia", "ArtistId": 276}],
                },
                {
                    "role": "child", "table": "Track", "action": "INSERT", "pk_column": "TrackId",
                    "fk_column": "AlbumId", "parent_table": "Album",
                    "records": [
                        {"TrackId": 3504, "Name": "Bosphorus Breeze", "AlbumId": 348, "UnitPrice": 0.99},
                        {"TrackId": 3505, "Name": "Golden Horn", "AlbumId": 348, "UnitPrice": 0.99},
                    ],
                },
            ],
        })
        plan = SchemaDrivenDocumentMapper._finalize_plan_from_raw_json(raw_explicit, "katalog.pdf", "oracle", engine=eng)
        self.assertEqual(plan["operations"][0]["record"]["ArtistId"], 276)
        self.assertEqual(plan["operations"][0]["record"]["Name"], "Bosphorus Anatolian Rock")
        self.assertEqual(plan["operations"][1]["records"][0]["AlbumId"], 348)
        self.assertEqual(plan["operations"][2]["records"][0]["TrackId"], 3504)
        self.assertEqual(plan["operations"][2]["records"][1]["TrackId"], 3505)
        # Her yeni kayit ayri INSERT cumlesi olmali (ORA-00933 yok)
        self.assertEqual(len(plan["previewSqls"]), 4)
        for sql_stmt in plan["previewSqls"]:
            self.assertNotIn("--", sql_stmt)

        # 2. Oracle coklu VALUES INSERT + '--' yorum satiri otomatik tekli INSERT'lere donusturulmeli
        multi_row_oracle = (
            "-- Step 1: Add tracks\n"
            'INSERT INTO "TRACK" ("TRACKID", "NAME", "ALBUMID") VALUES '
            "(3504, 'Bosphorus Breeze', 348), (3505, 'Golden Horn', 348); -- inline comment\n"
        )
        normalized = normalize_dml_sql_for_dialect(multi_row_oracle, dialect="oracle")
        self.assertNotIn("--", normalized)
        parts = [p.strip() for p in normalized.split(";") if p.strip()]
        self.assertEqual(len(parts), 2)
        self.assertIn("3504", parts[0])
        self.assertIn("3505", parts[1])

    def test_referential_completeness_guard_blocks_missing_parent_fk_and_passes_complete_batch(self):
        import asyncio
        from sqlalchemy import create_engine, text
        from autogen_agentchat.messages import TextMessage
        from autogen_core import CancellationToken
        from agents.autogen_refiner import DatabaseExecutorAgent

        schema_ctx = (
            "Table [ARTIST] (PK: ARTISTID) Columns: ['ARTISTID', 'NAME']\n"
            "Table [ALBUM] (PK: ALBUMID) Columns: ['ALBUMID', 'TITLE', 'ARTISTID'] | FK: [ARTISTID -> ARTIST.ARTISTID]\n"
            "Table [TRACK] (PK: TRACKID) Columns: ['TRACKID', 'NAME', 'ALBUMID', 'UNITPRICE'] | FK: [ALBUMID -> ALBUM.ALBUMID]\n"
        )

        eng = create_engine("sqlite:///:memory:", isolation_level="AUTOCOMMIT")
        with eng.connect() as conn:
            conn.execute(text("CREATE TABLE ARTIST (ARTISTID INTEGER PRIMARY KEY, NAME TEXT)"))
            conn.execute(text("CREATE TABLE ALBUM (ALBUMID INTEGER PRIMARY KEY, TITLE TEXT, ARTISTID INTEGER)"))
            conn.execute(text("CREATE TABLE TRACK (TRACKID INTEGER PRIMARY KEY, NAME TEXT, ALBUMID INTEGER, UNITPRICE REAL)"))
            conn.execute(text("INSERT INTO ARTIST VALUES (1, 'Existing Artist')"))

        agent = DatabaseExecutorAgent(
            name="DatabaseExecutorAgent", engine=eng, dialect="oracle", schema_context=schema_ctx
        )

        # 1. Eksik ana tablo (ARTISTID=276 ne DB'de ne pakette var) -> REFERENTIAL_ERROR ile reddedilmeli
        incomplete_sql = (
            "INSERT INTO ALBUM (ALBUMID, TITLE, ARTISTID) VALUES (348, 'Anatolia', 276);\n"
            "INSERT INTO TRACK (TRACKID, NAME, ALBUMID, UNITPRICE) VALUES (3504, 'Bosphorus', 348, 0.99)"
        )
        res_missing = asyncio.run(agent.on_messages(
            [TextMessage(content=f"```sql\n{incomplete_sql}\n```", source="SQL_Expert_Agent")],
            CancellationToken(),
        ))
        self.assertEqual(
            res_missing.chat_message.content,
            "REFERENTIAL_ERROR: 'ALBUM' kaydı için verilen 'ARTISTID=276' ana tabloda ('ARTIST') bulunamadı ve pakette eklenmemiş. "
            "Belgeden ilgili ana tablo kaydını da çıkarıp ilk sıraya INSERT olarak ekle.",
        )

        # 2. Ana tablo (ARTIST 276) ilk sirada INSERT olarak eklendiginde -> SUCCESS
        complete_sql = (
            "INSERT INTO ARTIST (ARTISTID, NAME) VALUES (276, 'Bosphorus Anatolian Rock');\n"
            "INSERT INTO ALBUM (ALBUMID, TITLE, ARTISTID) VALUES (348, 'Anatolia', 276);\n"
            "INSERT INTO TRACK (TRACKID, NAME, ALBUMID, UNITPRICE) VALUES (3504, 'Bosphorus', 348, 0.99)"
        )
        res_complete = asyncio.run(agent.on_messages(
            [TextMessage(content=f"```sql\n{complete_sql}\n```", source="SQL_Expert_Agent")],
            CancellationToken(),
        ))
        self.assertIn("SUCCESS", res_complete.chat_message.content)

        # 3. DB'de zaten fiziksel olarak var olan ana kayit (ARTISTID=1) -> paket ici ARTIST INSERT olmadan da GECMELI
        existing_parent_sql = "INSERT INTO ALBUM (ALBUMID, TITLE, ARTISTID) VALUES (349, 'Live', 1)"
        res_existing = asyncio.run(agent.on_messages(
            [TextMessage(content=f"```sql\n{existing_parent_sql}\n```", source="SQL_Expert_Agent")],
            CancellationToken(),
        ))
        self.assertIn("SUCCESS", res_existing.chat_message.content)

    def test_batch_pk_deduplication_keeps_doc_matched_record_and_fk_order(self):
        import json
        from agents.rule_verifier import (
            DmlOperation,
            SchemaGraph,
            deduplicate_batch_insert_sql,
            deduplicate_insert_operations,
        )
        from agents.document_to_db import SchemaDrivenDocumentMapper

        schema_ctx = (
            "Table [ARTIST] (PK: ARTISTID) Columns: ['ARTISTID', 'NAME']\n"
            "Table [ALBUM] (PK: ALBUMID) Columns: ['ALBUMID', 'TITLE', 'ARTISTID'] | FK: [ARTISTID -> ARTIST.ARTISTID]\n"
            "Table [TRACK] (PK: TRACKID) Columns: ['TRACKID', 'NAME', 'ALBUMID', 'UNITPRICE'] | FK: [ALBUMID -> ALBUM.ALBUMID]\n"
        )
        doc_ctx = (
            "ArtistId: 276\nName: Bosphorus Anatolian Rock\n"
            "AlbumId: 348\nTitle: Anatolian Waves\n"
            "TrackId: 3504\nName: Golden Horn\n"
        )
        sg = SchemaGraph(schema_ctx)

        # 1. DmlOperation duzeyinde mukerrer ALBUMID=348 ayiklama + FK siralama
        ops = [
            DmlOperation(1, "INSERT", "TRACK", records=[{"TRACKID": 3504, "NAME": "Golden Horn", "ALBUMID": 348}]),
            DmlOperation(2, "INSERT", "ALBUM", records=[{"ALBUMID": 348, "TITLE": "New Album", "ARTISTID": 276}]),
            DmlOperation(3, "INSERT", "ALBUM", records=[{"ALBUMID": 348, "TITLE": "Anatolian Waves", "ARTISTID": 276}]),
            DmlOperation(4, "INSERT", "ARTIST", records=[{"ARTISTID": 276, "NAME": "Bosphorus Anatolian Rock"}]),
        ]
        deduped = deduplicate_insert_operations(ops, sg, doc_context=doc_ctx, schema_context=schema_ctx)
        self.assertEqual([(o.step_order, o.target_table) for o in deduped], [
            (1, "ARTIST"),
            (2, "ALBUM"),
            (3, "TRACK"),
        ])
        self.assertEqual(len(deduped[1].records), 1)
        self.assertEqual(deduped[1].records[0]["TITLE"], "Anatolian Waves")

        # 2. SQL duzeyinde mukerrer ALBUMID=348 ayiklama + FK siralama
        dup_sql = (
            "INSERT INTO TRACK (TRACKID, NAME, ALBUMID) VALUES (3504, 'Golden Horn', 348);\n"
            "INSERT INTO ALBUM (ALBUMID, TITLE, ARTISTID) VALUES (348, 'Sample Album', 276);\n"
            "INSERT INTO ALBUM (ALBUMID, TITLE, ARTISTID) VALUES (348, 'Anatolian Waves', 276);\n"
            "INSERT INTO ARTIST (ARTISTID, NAME) VALUES (276, 'Bosphorus Anatolian Rock')"
        )
        clean_sql = deduplicate_batch_insert_sql(dup_sql, sg, dialect="oracle", doc_context=doc_ctx, schema_context=schema_ctx)
        parts = [p.strip() for p in clean_sql.split(";") if p.strip()]
        self.assertEqual(len(parts), 3)
        self.assertIn("INTO ARTIST", parts[0])
        self.assertIn("INTO ALBUM", parts[1])
        self.assertIn("Anatolian Waves", parts[1])
        self.assertNotIn("Sample Album", clean_sql)
        self.assertIn("INTO TRACK", parts[2])

        # 3. Document-to-DB plan duzeyinde mukerrer ALBUMID=348 ayiklama + FK siralama
        raw_plan = json.dumps({
            "summary": "Dedup test",
            "operations": [
                {"role": "child", "table": "TRACK", "action": "INSERT", "records": [{"TRACKID": 3504, "NAME": "Golden Horn", "ALBUMID": 348}]},
                {"role": "child", "table": "ALBUM", "action": "INSERT", "records": [{"ALBUMID": 348, "TITLE": "New Album", "ARTISTID": 276}, {"ALBUMID": 348, "TITLE": "Anatolian Waves", "ARTISTID": 276}]},
                {"role": "parent", "table": "ARTIST", "action": "INSERT", "record": {"ARTISTID": 276, "NAME": "Bosphorus Anatolian Rock"}},
            ],
        })
        plan = SchemaDrivenDocumentMapper._finalize_plan_from_raw_json(
            raw_plan, "test.pdf", "oracle", extracted_markdown=doc_ctx, schema_context=schema_ctx
        )
        self.assertEqual([o["table"] for o in plan["operations"]], ["ARTIST", "ALBUM", "TRACK"])
        self.assertEqual(len(plan["operations"][1]["records"]), 1)
        self.assertEqual(plan["operations"][1]["records"][0]["TITLE"], "Anatolian Waves")

    def test_followup_resolver_gate_rewrite_and_suggestions(self):
        import pandas as pd
        from unittest.mock import patch
        from agents.followup_resolver import (
            sanitize_history,
            is_likely_followup,
            rewrite_followup_query,
            build_followup_suggestions,
        )

        # 1. sanitize_history keeps at most 3 compact turns and strips extra row data
        raw_hist = [
            {"prompt": f"q{i}", "generatedSql": f"SELECT {i}", "columns": ["A", "B"], "rowCount": i, "resultData": [{"A": 1}]}
            for i in range(6)
        ]
        clean_hist = sanitize_history(raw_hist, max_turns=3)
        self.assertEqual(len(clean_hist), 3)
        self.assertEqual([t["prompt"] for t in clean_hist], ["q3", "q4", "q5"])
        self.assertNotIn("resultData", clean_hist[0])

        # 2. Fast gate ignores standalone questions and empty history
        sample_hist = [{
            "prompt": "Fransa'daki müşterileri listele",
            "generatedSql": "SELECT CUSTOMERID, FIRSTNAME, COUNTRY FROM CUSTOMER WHERE COUNTRY = 'France'",
            "columns": ["CUSTOMERID", "FIRSTNAME", "COUNTRY"],
            "rowCount": 5,
        }]
        self.assertFalse(is_likely_followup("Bunların ilk 5'ini getir", []))
        self.assertFalse(is_likely_followup("Tüm sanatçıların albüm sayısını ve toplam gelirini getir", sample_hist))
        self.assertTrue(is_likely_followup("Bunların içinden 2025'te fatura kesilenleri sırala", sample_hist))
        self.assertTrue(is_likely_followup("Show only the top 5 of those", sample_hist))

        # 3. LLM rewrite preserves document tags and extracts previous_sql
        with patch("agents.llm_factory.generate_fast_completion", return_value="Fransa'daki müşteriler arasında 2025 yılında faturası bulunanları listele"):
            res = rewrite_followup_query(
                "[Aktif Yüklenen Belge: rapor.csv]\nBunların içinden 2025'te fatura kesilenleri getir",
                sample_hist,
                llm_config={"provider": "ollama", "model": "qwen2.5-coder:latest"},
                language="tr",
            )
        self.assertTrue(res["is_followup"])
        self.assertIn("[Aktif Yüklenen Belge: rapor.csv]", res["standalone_prompt"])
        self.assertIn("Fransa'daki müşteriler", res["standalone_prompt"])
        self.assertIn("WHERE COUNTRY = 'France'", res["previous_sql"])

        # 4. Graceful deterministic fallback if LLM raises
        with patch("agents.llm_factory.generate_fast_completion", side_effect=RuntimeError("offline")):
            res_fb = rewrite_followup_query("Sadece ilk 3", sample_hist, language="tr")
        self.assertTrue(res_fb["is_followup"])
        self.assertIn("Fransa'daki müşterileri listele", res_fb["standalone_prompt"])
        self.assertIn("Sadece ilk 3", res_fb["standalone_prompt"])

        # 5. Deterministic follow-up suggestion chips (TR and EN)
        df = pd.DataFrame({
            "CUSTOMERID": [1, 2, 3, 4, 5, 6],
            "COUNTRY": ["France", "France", "Germany", "Germany", "USA", "USA"],
            "TOTAL": [10.5, 25.0, 15.0, 42.0, 8.0, 30.0],
        })
        tr_chips = build_followup_suggestions(df, "SELECT CUSTOMERID, COUNTRY, TOTAL FROM INVOICE", language="tr")
        en_chips = build_followup_suggestions(df, "SELECT CUSTOMERID, COUNTRY, TOTAL FROM INVOICE", language="en")
        self.assertGreaterEqual(len(tr_chips), 2)
        self.assertGreaterEqual(len(en_chips), 2)
        self.assertIn("TOTAL", tr_chips[0]["label"])
        self.assertIn("COUNTRY", tr_chips[1]["label"])
        self.assertIn("TOTAL", en_chips[0]["label"])

    def test_email_mcp_policy_fail_closed_and_intent_extraction(self):
        import os
        import tempfile
        import chromadb
        from agents.mcp_orchestrator import McpToolOrchestrator, McpPolicyInterceptor

        # 1. Fail-closed policy: send_email & send_webhook are external_action tools (blocked for ROLE_USER, allowed for ROLE_ADMIN)
        self.assertEqual(McpPolicyInterceptor.classify_tool("send_email"), "external_action")
        self.assertEqual(McpPolicyInterceptor.classify_tool("send_webhook"), "external_action")
        allowed_user, _ = McpPolicyInterceptor.authorize("send_email", "ROLE_USER")
        allowed_admin, _ = McpPolicyInterceptor.authorize("send_email", "ROLE_ADMIN")
        self.assertFalse(allowed_user)
        self.assertTrue(allowed_admin)

        # 2. Intent extraction for Turkish and English on-demand email commands
        intent_tr = McpToolOrchestrator.extract_email_delivery_intent(
            "Geçen ayın satışlarını analiz et ve Excel olarak ahmet@sirket.com'a mail at"
        )
        self.assertIsNotNone(intent_tr)
        self.assertEqual(intent_tr["recipient"], "ahmet@sirket.com")
        self.assertEqual(intent_tr["format"], "xlsx")

        intent_en = McpToolOrchestrator.extract_email_delivery_intent(
            "Analyze sales and email as CSV to finance@corp.io"
        )
        self.assertIsNotNone(intent_en)
        self.assertEqual(intent_en["recipient"], "finance@corp.io")
        self.assertEqual(intent_en["format"], "csv")

        self.assertIsNone(McpToolOrchestrator.extract_email_delivery_intent("Fransa'daki müşterileri listele"))

        # 3. End-to-end McpToolOrchestrator policy check + built-in email tool call (SMTP unset -> SMTP_NOT_CONFIGURED)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            chroma_client = chromadb.PersistentClient(path=os.path.join(tmpdir, "chroma"))
            orch = McpToolOrchestrator(chroma_client=chroma_client)
            orch.initialize(live_discover=False)
            self.assertIn("email", orch.servers)

            blocked_res = orch.process_hybrid_context(
                "Satışları Excel olarak ahmet@sirket.com adresine mail at",
                user_role="ROLE_USER",
            )
            self.assertTrue(blocked_res["blocked"])

            allowed_res = orch.process_hybrid_context(
                "Satışları Excel olarak ahmet@sirket.com adresine mail at",
                user_role="ROLE_ADMIN",
            )
            self.assertFalse(allowed_res["blocked"])
            self.assertEqual(allowed_res["email_delivery"]["recipient"], "ahmet@sirket.com")

            old_host = os.environ.pop("AIDB_SMTP_HOST", None)
            try:
                status = orch.call_tool(
                    "email",
                    "send_email",
                    {"to": "ahmet@sirket.com", "subject": "Test", "body": "Body"},
                    user_role="ROLE_ADMIN",
                )
                self.assertEqual(status, "SMTP_NOT_CONFIGURED")
            finally:
                if old_host is not None:
                    os.environ["AIDB_SMTP_HOST"] = old_host


if __name__ == "__main__":
    unittest.main()