import json
import re
import asyncio
from typing import Sequence
from autogen_ext.models.ollama import OllamaChatCompletionClient
from autogen_agentchat.agents import AssistantAgent, BaseChatAgent
from autogen_agentchat.base import Response
from autogen_agentchat.messages import ChatMessage, TextMessage
from autogen_agentchat.teams import RoundRobinGroupChat
from autogen_agentchat.conditions import TextMentionTermination, MaxMessageTermination
from autogen_core import CancellationToken
from sqlalchemy import inspect, text
from agents.vanna_agent import vn as vanna
from agents.privacy_shield import PiiPrivacyShield, is_cloud_llm
from agents.rule_verifier import (
    AstCoverageVerifier,
    SQLGLOT_DIALECT_MAP,
    SchemaGraph,
    deduplicate_batch_insert_sql,
    extract_document_context,
    extract_rule_contract,
    normalize_dml_sql_for_dialect,
    split_sql_statements,
)

try:
    import sqlglot
    from sqlglot import exp as sg_exp
except ImportError:
    sqlglot = None
    sg_exp = None

def _clean_analyst_report(text: str) -> str:
    """Analist raporundaki ham Markdown baslik (#, ##, ###) ve gereksiz isaretleri temizler."""
    if not text:
        return ""
    cleaned = re.sub(r"(?m)^\s*#{1,6}\s*", "", text)
    cleaned = re.sub(r"\*\*(.*?)\*\*", r"\1", cleaned)
    cleaned = re.sub(r"(?m)^\s*[-*_]{3,}\s*$", "", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


# --- OPERASYONEL FONKSİYON SİMÜLASYONU ---
def send_report_to_channels(report: str) -> None:
    """
    Hazırlanan raporu kanallara (Slack/Email vb.) gönderen operasyonel fonksiyon.
    """
    print(f"\n[Operation] Rapor kanallara (Slack/Email) başarıyla gönderiliyor...\n"
          f"------------------ GÖNDERİLEN RAPOR ------------------\n"
          f"{report}\n"
          f"------------------------------------------------------\n")


# --- DÜZELTME VE DOĞRULAMA AJANI (DATABASE EXECUTOR) ---
class DatabaseExecutorAgent(BaseChatAgent):
    """
    SQL sorgularını kilitlemesiz (non-locking) olarak doğrulayan özel AutoGen Ajanı:
    - SELECT/WITH sorgularını salt-okunur çalıştırır ve fiziksel/mantıksal hataları raporlar.
    - UPDATE/DELETE/INSERT sorgularını kesinlikle BEGIN/ROLLBACK veya yazma kilidi açmadan
      AST (sqlglot) + salt-okunur şema/SELECT COUNT(*) sorgularıyla doğrular.
    """
    def __init__(
        self,
        name: str,
        engine=None,
        privacy_shield: PiiPrivacyShield = None,
        rule_contract: dict = None,
        dialect: str = "mssql",
        schema_context: str = "",
    ):
        super().__init__(name, "Sorguları kilitlemesiz (non-locking) olarak veritabanında doğrulayan ajan.")
        self._engine = engine
        self._privacy_shield = privacy_shield
        self._rule_contract = rule_contract
        self._dialect = dialect
        self._schema_context = schema_context or ""
        self._doc_context = extract_document_context(self._schema_context)
        self._schema_graph = SchemaGraph(self._schema_context)
        self._table_meta_cache = {}
        self._reverse_fk_cache = None

    @property
    def produced_message_types(self) -> Sequence[type[ChatMessage]]:
        return (TextMessage,)

    def _parse_sql_ast(self, clean_sql: str):
        if sqlglot is None:
            return None, None
        sg_dialect = SQLGLOT_DIALECT_MAP.get((self._dialect or "").lower())
        try:
            tree = sqlglot.parse_one(clean_sql, read=sg_dialect) if sg_dialect else sqlglot.parse_one(clean_sql)
            return tree, sg_dialect
        except Exception:
            if sg_dialect:
                tree = sqlglot.parse_one(clean_sql)
                return tree, None
            raise

    @staticmethod
    def _to_sql(node, sg_dialect) -> str:
        return node.sql(dialect=sg_dialect) if sg_dialect else node.sql()

    def _get_table_constraints(self, conn, table_name: str):
        """Read and cache column nullability/defaults and PK metadata without locking."""
        if not table_name:
            return None
        key = table_name.strip('"`[] ').lower()
        if key in self._table_meta_cache:
            return self._table_meta_cache[key]
        try:
            inspector = inspect(conn)
            all_tables = inspector.get_table_names()
            actual = next((t for t in all_tables if t.lower() == key), None)
            if not actual:
                self._table_meta_cache[key] = None
                return None
            cols = inspector.get_columns(actual)
            pk_info = inspector.get_pk_constraint(actual) or {}
            pks = pk_info.get("constrained_columns") or []
            meta = {"actual_name": actual, "columns": cols, "pks": pks}
            self._table_meta_cache[key] = meta
            return meta
        except Exception:
            return None

    @staticmethod
    def _extract_literal_value(expr):
        if expr is None or isinstance(expr, sg_exp.Null):
            return None, True
        if isinstance(expr, sg_exp.Literal):
            if expr.is_int:
                try:
                    return int(expr.this), True
                except ValueError:
                    return expr.this, True
            if expr.is_number:
                try:
                    return float(expr.this), True
                except ValueError:
                    return expr.this, True
            return str(expr.this), True
        if isinstance(expr, sg_exp.Neg) and isinstance(expr.this, sg_exp.Literal) and expr.this.is_number:
            try:
                val = -int(expr.this.this) if expr.this.is_int else -float(expr.this.this)
                return val, True
            except ValueError:
                return None, False
        return None, False

    def _validate_insert_constraints(self, conn, tree, table_sql: str, table_name: str, col_names: list, sg_dialect) -> str:
        meta = self._get_table_constraints(conn, table_name)
        if not meta:
            return ""

        dialect_low = (self._dialect or "").lower()
        pk_list = meta["pks"]
        pk_low = {p.lower() for p in pk_list}

        required_cols = []
        not_null_low = set()
        for c in meta["columns"]:
            cname = c.get("name") or ""
            clow = cname.lower()
            if c.get("nullable") is False:
                not_null_low.add(clow)
                has_default = c.get("default") is not None or c.get("identity") is not None
                auto_inc = c.get("autoincrement")
                is_auto = (auto_inc is True) or (
                    clow in pk_low and (auto_inc == "auto" or dialect_low in ("oracle", "firebird"))
                )
                if not has_default and not is_auto:
                    required_cols.append(cname)

        # 1) Missing required NOT NULL columns (when explicit column list is provided)
        if col_names:
            provided_low = {c.lower() for c in col_names}
            missing = [c for c in required_cols if c.lower() not in provided_low]
            if missing:
                return (
                    f"DATABASE_ERROR: INSERT into '{meta['actual_name']}' is missing required NOT NULL column(s): {missing}. "
                    "Add all missing NOT NULL columns with valid, realistic non-null values."
                )

        # 2) Explicit NULL literal for a NOT NULL column & read-only PK collision check
        values_node = tree.args.get("expression")
        if col_names and isinstance(values_node, sg_exp.Values):
            pk_col_idx = None
            pk_col_actual = None
            if len(pk_list) == 1:
                pk_target = pk_list[0].lower()
                for idx, cn in enumerate(col_names):
                    if cn.lower() == pk_target:
                        pk_col_idx = idx
                        pk_col_actual = pk_list[0]
                        break

            pk_literals = []
            for row_tuple in (values_node.expressions or []):
                if not isinstance(row_tuple, sg_exp.Tuple):
                    continue
                row_exprs = row_tuple.expressions or []
                for idx, cn in enumerate(col_names):
                    if idx >= len(row_exprs):
                        break
                    val_expr = row_exprs[idx]
                    if cn.lower() in not_null_low and isinstance(val_expr, sg_exp.Null):
                        return (
                            f"DATABASE_ERROR: INSERT into '{meta['actual_name']}' passes NULL for NOT NULL column '{cn}'. "
                            "Replace NULL with a valid non-null value."
                        )
                    if pk_col_idx is not None and idx == pk_col_idx:
                        lit_val, is_lit = self._extract_literal_value(val_expr)
                        if is_lit and lit_val is not None:
                            pk_literals.append(lit_val)

            if pk_col_actual and pk_literals:
                unique_pks = list(dict.fromkeys(pk_literals))
                q_pk = self._to_sql(sg_exp.column(pk_col_actual, quoted=True), sg_dialect)
                placeholders = ", ".join(f":pk_{i}" for i in range(len(unique_pks)))
                params = {f"pk_{i}": v for i, v in enumerate(unique_pks)}
                try:
                    existing = conn.execute(
                        text(f"SELECT {q_pk} FROM {table_sql} WHERE {q_pk} IN ({placeholders})"),
                        params,
                    ).fetchall()
                    if existing:
                        found = [r[0] for r in existing]
                        return (
                            f"DATABASE_ERROR: Primary key collision on '{meta['actual_name']}.{pk_col_actual}': "
                            f"value(s) {found} already exist in the database. "
                            f"Omit the auto-increment PK column or use a non-conflicting ID higher than current MAX({pk_col_actual})."
                        )
                except Exception:
                    pass

        return ""

    def _get_reverse_fk_map(self, conn) -> dict:
        """
        Build and cache parent_table_lower -> list of non-cascading child FK references
        using read-only SQLAlchemy inspection (zero locks, all 5 dialects).
        """
        if self._reverse_fk_cache is not None:
            return self._reverse_fk_cache
        rev_map = {}
        try:
            inspector = inspect(conn)
            for child_tbl in inspector.get_table_names():
                try:
                    fks = inspector.get_foreign_keys(child_tbl) or []
                except Exception:
                    fks = []
                for fk in fks:
                    ref_tbl = fk.get("referred_table")
                    if not ref_tbl or ref_tbl.lower() == child_tbl.lower():
                        continue
                    opts = fk.get("options") or {}
                    ondelete = str(opts.get("ondelete") or "").strip().upper()
                    if ondelete in ("CASCADE", "SET NULL", "SET DEFAULT"):
                        continue
                    src_cols = fk.get("constrained_columns") or []
                    ref_cols = fk.get("referred_columns") or []
                    if len(src_cols) != 1 or len(ref_cols) != 1:
                        continue
                    rev_map.setdefault(ref_tbl.lower(), []).append({
                        "child_table": child_tbl,
                        "fk_col": src_cols[0],
                        "ref_col": ref_cols[0],
                    })
        except Exception:
            rev_map = {}
        self._reverse_fk_cache = rev_map
        return rev_map

    def _validate_delete_fk_dependencies(
        self,
        conn,
        parent_table_name: str,
        from_clause: str,
        where_sql: str,
        previously_deleted_tables: set,
        sg_dialect,
    ) -> str:
        if not parent_table_name:
            return ""
        rev_map = self._get_reverse_fk_map(conn)
        children = rev_map.get(parent_table_name.strip('"`[] ').lower()) or []
        if not children:
            return ""

        deleted_low = {t.lower() for t in (previously_deleted_tables or set())}
        blockers = []
        grandchildren_hints = []
        for ch in children:
            child_tbl = ch["child_table"]
            if child_tbl.lower() in deleted_low:
                continue
            q_child = self._to_sql(sg_exp.table_(child_tbl, quoted=True), sg_dialect)
            q_fk = self._to_sql(sg_exp.column(ch["fk_col"], quoted=True), sg_dialect)
            q_ref = self._to_sql(sg_exp.column(ch["ref_col"], quoted=True), sg_dialect)
            check_sql = (
                f"SELECT COUNT(*) FROM {q_child} "
                f"WHERE {q_fk} IN (SELECT {q_ref} {from_clause} {where_sql})"
            )
            try:
                cnt = int(conn.execute(text(check_sql)).scalar() or 0)
            except Exception:
                continue
            if cnt > 0:
                blockers.append(
                    f"{child_tbl}.{ch['fk_col']} -> {parent_table_name}.{ch['ref_col']} ({cnt} referencing row(s))"
                )
                for gc in (rev_map.get(child_tbl.lower()) or []):
                    gc_tbl = gc["child_table"]
                    if gc_tbl.lower() not in deleted_low:
                        grandchildren_hints.append(f"{gc_tbl}.{gc['fk_col']} -> {child_tbl}.{gc['ref_col']}")

        if not blockers:
            return ""

        hint = ""
        if grandchildren_hints:
            hint = f" Note: child table(s) also have downstream dependents {grandchildren_hints}; delete leaf tables first."
        return (
            f"DATABASE_ERROR: Cannot DELETE from '{parent_table_name}' because child table(s) still reference matching rows: "
            f"{blockers}. Add DELETE statements for those child table(s) BEFORE deleting from '{parent_table_name}' "
            f"(leaf-to-parent order).{hint}"
        )

    def _validate_dml_non_locking(self, conn, clean_sql: str, previously_deleted_tables: set = None) -> str:
        """
        UPDATE / DELETE / INSERT sorgularını hiçbir veritabanı kilidi (row/table lock)
        veya BEGIN/ROLLBACK transaction'ı açmadan doğrular.
        """
        if sqlglot is None or sg_exp is None:
            return (
                "DATABASE_ERROR: Kilitlemesiz DML doğrulaması için sqlglot kütüphanesi gereklidir."
            )

        tree, sg_dialect = self._parse_sql_ast(clean_sql)

        if isinstance(tree, (sg_exp.Update, sg_exp.Delete)):
            where_node = tree.args.get("where")
            if where_node is None:
                return (
                    "DATABASE_ERROR: Güvenlik kuralı gereği WHERE koşulu olmayan UPDATE/DELETE "
                    "sorgusuna izin verilmez. Lütfen geçerli bir WHERE koşulu ekleyin."
                )

            table_sql = self._to_sql(tree.this, sg_dialect)
            from_node = tree.args.get("from") or tree.args.get("from_")
            joins = tree.args.get("joins") or []
            joins_sql = " ".join(self._to_sql(j, sg_dialect) for j in joins)

            # Gecersiz dogrudan sutun yasagi: Hedef tabloda fiziksel olarak bulunmayan bir sutun
            # (orn. TRACK tablosunda dogrudan WHERE ARTISTID = 1) kullanildiysa FK alt sorgu yoluna zorla
            target_tbl_name = getattr(tree.this, "name", "") or ""
            direct_col_err = self._schema_graph.validate_direct_where_columns(
                target_tbl_name,
                where_node,
                has_from_or_join=bool(from_node or joins),
            )
            if direct_col_err:
                return direct_col_err

            if from_node is not None:
                from_raw = self._to_sql(from_node, sg_dialect)
                target_name = getattr(tree.this, "alias_or_name", "") or ""
                if target_name and re.search(rf"\b{re.escape(target_name)}\b", from_raw, re.IGNORECASE):
                    from_clause = f"{from_raw} {joins_sql}".strip()
                else:
                    from_inner = re.sub(r"^\s*FROM\s+", "", from_raw, flags=re.IGNORECASE)
                    from_clause = f"FROM {table_sql}, {from_inner} {joins_sql}".strip()
            else:
                from_clause = f"FROM {table_sql} {joins_sql}".strip()

            # 1) UPDATE ise SET hedef sütunlarının varlığını salt-okunur (WHERE 1 = 0) doğrula
            if isinstance(tree, sg_exp.Update):
                set_cols = []
                for expr in (tree.expressions or []):
                    if isinstance(expr, sg_exp.EQ) and expr.this is not None:
                        set_cols.append(self._to_sql(expr.this, sg_dialect))
                if set_cols:
                    schema_check_sql = f"SELECT {', '.join(set_cols)} {from_clause} WHERE 1 = 0"
                    conn.execute(text(schema_check_sql))

            # 2) Etkilenecek satır sayısını salt-okunur SELECT COUNT(*) ile hesapla (sıfır kilit)
            where_sql = self._to_sql(where_node, sg_dialect)
            count_sql = f"SELECT COUNT(*) {from_clause} {where_sql}"
            affected = int(conn.execute(text(count_sql)).scalar() or 0)

            if affected == 0:
                return (
                    "LOGICAL_ERROR: Kilitlemesiz doğrulama çalıştı ancak WHERE koşuluna uyan 0 kayıt bulundu. "
                    "Filtre değerlerini, sütun adlarını veya büyük/küçük harf duyarlılığını şemaya bakarak düzeltin."
                )

            # 3) DELETE ise silinecek satirlara referans veren (pakette henuz silinmemis) FK child tablolari kontrol et
            if isinstance(tree, sg_exp.Delete):
                del_table_name = getattr(tree.this, "name", "") or self._to_sql(tree.this, sg_dialect).strip('"`[] ')
                fk_err = self._validate_delete_fk_dependencies(
                    conn,
                    del_table_name,
                    from_clause,
                    where_sql,
                    previously_deleted_tables,
                    sg_dialect,
                )
                if fk_err:
                    return fk_err

            return (
                f"SUCCESS: DML sorgusu kilitlemesiz (non-locking) olarak doğrulandı. "
                f"Etkilenecek tahmini satır sayısı: {affected}"
            )

        if isinstance(tree, sg_exp.Insert):
            table_name = ""
            raw_col_names = []
            if isinstance(tree.this, sg_exp.Schema):
                table_sql = self._to_sql(tree.this.this, sg_dialect)
                table_name = getattr(tree.this.this, "name", "") or ""
                cols = [self._to_sql(c, sg_dialect) for c in (tree.this.expressions or [])]
                raw_col_names = [getattr(c, "name", "") or self._to_sql(c, sg_dialect).strip('"`[] ') for c in (tree.this.expressions or [])]
                if cols:
                    conn.execute(text(f"SELECT {', '.join(cols)} FROM {table_sql} WHERE 1 = 0"))
                else:
                    conn.execute(text(f"SELECT 1 FROM {table_sql} WHERE 1 = 0"))
            elif tree.this is not None:
                table_sql = self._to_sql(tree.this, sg_dialect)
                table_name = getattr(tree.this, "name", "") or ""
                conn.execute(text(f"SELECT 1 FROM {table_sql} WHERE 1 = 0"))
            else:
                table_sql = ""

            if table_name and table_sql:
                constraint_err = self._validate_insert_constraints(
                    conn, tree, table_sql, table_name, raw_col_names, sg_dialect
                )
                if constraint_err:
                    return constraint_err

            return "SUCCESS: INSERT sorgusu kilitlemesiz (non-locking) AST ve şema doğrulamasından geçti."

        return "SUCCESS: Sorgu kilitlemesiz (non-locking) AST sözdizimi doğrulamasından geçti."

    async def on_messages(self, messages: Sequence[ChatMessage], cancellation_token: CancellationToken) -> Response:
        if cancellation_token.is_cancelled():
            raise asyncio.CancelledError("İşlem kullanıcı tarafından iptal edildi.")

        # En son SQL_Expert_Agent tarafından üretilen SQL bloğunu bul
        sql_query = None
        for msg in reversed(messages):
            if msg.source == "SQL_Expert_Agent" and isinstance(msg.content, str):
                match = re.search(r'```sql\s*(.*?)\s*```', msg.content, re.DOTALL | re.IGNORECASE)
                if match:
                    sql_query = match.group(1).strip()
                    break
                # Fallback: Eğer markdown bloğu yoksa ama SELECT/WITH/DML kelimeleri varsa düz sorgudur
                content_upper = msg.content.upper()
                if any(k in content_upper for k in ["SELECT", "WITH", "UPDATE", "DELETE", "INSERT"]):
                    sql_query = msg.content.strip()
                    break
        
        if not sql_query:
            return Response(chat_message=TextMessage(
                content="DATABASE_ERROR: Geçerli bir SQL sorgusu bulunamadı. Lütfen SQL sorgusunu ```sql ... ``` bloğu içinde yazın.",
                source=self.name
            ))
            
        # SQL temizleme işlemleri (-- yorumlarini kaldir, Oracle tekli INSERT'e ayir ve mukerrer PK INSERT'lerini temizle)
        clean_sql = re.sub(r'^```sql\s*|\s*```$', '', sql_query, flags=re.IGNORECASE).strip()
        clean_sql = normalize_dml_sql_for_dialect(clean_sql, dialect=self._dialect)
        clean_sql = deduplicate_batch_insert_sql(
            clean_sql,
            schema_graph=self._schema_graph,
            dialect=self._dialect,
            doc_context=self._doc_context,
            schema_context=self._schema_context,
        )
        clean_sql = clean_sql.strip(';')

        # Deterministik AST Kapsama Denetcisi (Kuralda zorunlu filtre eksikse DB'ye gitmeden reddet)
        if self._rule_contract:
            is_covered, coverage_err = AstCoverageVerifier.verify(
                clean_sql, self._rule_contract, dialect=self._dialect
            )
            if not is_covered:
                print(f"\n[{self.name}] AST Kapsama Denetimi BASARISIZ:\n{coverage_err}\n")
                return Response(chat_message=TextMessage(content=coverage_err, source=self.name))

        print(f"\n[{self.name}] Veritabanında SQL doğrulanıyor:\n{clean_sql}\n")
        
        # Vanna / hedef engine kontrolü
        db_engine = self._engine or vanna.engine
        if not db_engine:
            return Response(chat_message=TextMessage(
                content="DATABASE_ERROR: Veritabanı bağlantısı henüz kurulmadı. Lütfen önce bağlantıyı sağlayın.",
                source=self.name
            ))
            
        # Kilitlemesiz (Non-Locking) Doğrulama Bloğu (BEGIN/ROLLBACK veya yazma kilidi açılmaz)
        try:
            with db_engine.connect() as conn:
                # Referential Completeness Guard: Her INSERT satirinin FK degerinin
                # ya paketteki onceki bir INSERT adiminda ya da canli ana tabloda var oldugunu dogrula
                ref_err = self._schema_graph.validate_referential_completeness(
                    clean_sql, conn=conn, dialect=self._dialect
                )
                if ref_err:
                    print(f"\n[{self.name}] Referential Completeness Denetimi BASARISIZ:\n{ref_err}\n")
                    return Response(chat_message=TextMessage(content=ref_err, source=self.name))

                stmts = split_sql_statements(clean_sql)
                if len(stmts) > 1:
                    step_summaries = []
                    deleted_tables = set()
                    for idx_s, stmt in enumerate(stmts, start=1):
                        st_upper = stmt.lstrip().upper()
                        if st_upper.startswith("SELECT") or st_upper.startswith("WITH"):
                            conn.execute(text(stmt)).fetchall()
                            step_summaries.append(f"Adım {idx_s}: SELECT doğrulandı")
                        else:
                            step_fb = self._validate_dml_non_locking(
                                conn, stmt, previously_deleted_tables=deleted_tables
                            )
                            if step_fb.startswith("DATABASE_ERROR") or step_fb.startswith("LOGICAL_ERROR"):
                                return Response(chat_message=TextMessage(
                                    content=f"Adım {idx_s} hatası -> {step_fb}",
                                    source=self.name,
                                ))
                            if st_upper.startswith("DELETE"):
                                try:
                                    del_tree, _ = self._parse_sql_ast(stmt)
                                    if isinstance(del_tree, sg_exp.Delete) and del_tree.this is not None:
                                        dt_name = getattr(del_tree.this, "name", "") or ""
                                        if dt_name:
                                            deleted_tables.add(dt_name.lower())
                                except Exception:
                                    pass
                            step_summaries.append(f"Adım {idx_s}: {step_fb}")
                    feedback = (
                        f"SUCCESS: Çoklu işlem paketi ({len(stmts)} adım) kilitlemesiz (non-locking) olarak doğrulandı.\n"
                        + "\n".join(step_summaries)
                    )
                    return Response(chat_message=TextMessage(content=feedback, source=self.name))

                sql_upper = clean_sql.lstrip().upper()
                if sql_upper.startswith("SELECT") or sql_upper.startswith("WITH"):
                    # Salt-okunur DQL doğrulaması
                    result = conn.execute(text(clean_sql))
                    rows = result.fetchall()
                    column_names = result.keys()

                    if len(rows) == 0:
                        feedback = (
                            "LOGICAL_ERROR: Sorgu çalıştı ama 0 satır döndü (Empty Result). "
                            "Sadece büyük/küçük harf duyarlılığı, JOIN anahtarı veya tarih fonksiyonu hatası varsa düzeltin. "
                            "Kullanıcının istemediği yeni WHERE filtreleri veya sayısal değerler (tutar, ID vb.) KESİNLİKLE UYDURMAYIN."
                        )
                    else:
                        sample_data = [dict(zip(column_names, row)) for row in rows[:3]]
                        if self._privacy_shield is not None:
                            sample_data = self._privacy_shield.mask_rows(sample_data)
                        feedback = (
                            f"SUCCESS: Sorgu başarıyla çalıştırıldı ve {len(rows)} satır veri döndü.\n"
                            f"Veri Örneği (İlk 3 Satır):\n{sample_data}"
                        )
                else:
                    # DML / DDL: kesinlikle çalıştırma veya rollback kilidi açma; AST + salt-okunur doğrula
                    feedback = self._validate_dml_non_locking(conn, clean_sql)

                return Response(chat_message=TextMessage(content=feedback, source=self.name))

        except Exception as e:
            # Senaryo A: Fiziksel Hata (Syntax, invalid column vb.)
            feedback = f"DATABASE_ERROR: SQL doğrulanırken veritabanı hatası alındı. Mesaj: {str(e)}"
            return Response(chat_message=TextMessage(content=feedback, source=self.name))

    async def on_reset(self, cancellation_token: CancellationToken) -> None:
        pass


DIALECT_GUIDES = {
    "mssql": ("MSSQL (T-SQL)", "Use TOP N instead of LIMIT. Quote identifiers with [brackets] if needed."),
    "postgresql": ("PostgreSQL", "Use LIMIT N instead of TOP. Quote identifiers with double quotes \"name\" if needed. Use ILIKE for case-insensitive matching."),
    "mysql": ("MySQL", "Use LIMIT N instead of TOP. Quote identifiers with backticks `name` if needed."),
    "oracle": (
        "Oracle SQL",
        "Use FETCH FIRST N ROWS ONLY (or ROWNUM) instead of TOP/LIMIT. Quote identifiers with double quotes \"name\" if needed. "
        "NEVER use multi-row 'INSERT INTO T VALUES (...), (...)' syntax (causes ORA-00933); ALWAYS write one separate 'INSERT INTO T (...) VALUES (...);' statement per row. "
        "NEVER include '--' SQL comments.",
    ),
    "firebird": ("Firebird SQL", "Use SELECT FIRST N ... or FETCH FIRST N ROWS ONLY instead of TOP/LIMIT. Quote identifiers with double quotes \"name\" if needed."),
}


# --- ANA İŞ AKIŞI FONKSİYONU ---
async def run_aidb_agent_workflow(
    user_query: str,
    schema_context: str,
    request_id: str = None,
    cancel_check=None,
    language: str = "tr",
    engine=None,
    dialect: str = "mssql",
    llm_config: dict = None,
    conversation_context: str = "",
    previous_sql: str = "",
) -> dict:
    """
    AutoGen v0.4+ asenkron iş akışını başlatan ana fonksiyon.
    SQL üretimi, doğrulanması (self-correction) ve analizi süreçlerini yönetir.
    """
    is_en = (language or "tr").lower() == "en"
    dialect_key = (dialect or "mssql").lower()
    dialect_name, dialect_rule = DIALECT_GUIDES.get(dialect_key, DIALECT_GUIDES["mssql"])
    print(f"[*] AIDB AutoGen İş Akışı Başlatıldı ({'EN' if is_en else 'TR'}, {dialect_name}). Soru: {user_query}")

    cancellation_token = CancellationToken()

    async def _watch_cancellation():
        if not cancel_check:
            return
        while not cancellation_token.is_cancelled():
            try:
                if cancel_check(request_id):
                    print(f"[AutoGen] İptal sinyali alındı, ajan durduruluyor: {request_id}")
                    cancellation_token.cancel()
                    break
            except Exception:
                pass
            await asyncio.sleep(0.2)

    watcher_task = asyncio.create_task(_watch_cancellation())
    privacy_shield = PiiPrivacyShield() if is_cloud_llm(llm_config) else None
    if privacy_shield is not None:
        print("[PrivacyShield] Bulut LLM API algilandi: Mask & Re-hydrate katmani aktif.")

    try:
        # 1. Aktif Model İstemcisini Oluştur (Admin seçimine göre Ollama veya OpenAI-uyumlu API)
        from agents.llm_factory import create_autogen_model_client
        client = create_autogen_model_client(llm_config)

        # 1b. Iki Asamali Ayristirma: Kural Cikarici (Sadece JSON sozlesmesi uretir)
        rule_contract = extract_rule_contract(user_query, schema_context, llm_config=llm_config)
        rule_contract_prompt = ""
        if rule_contract:
            join_paths_block = ""
            resolved_jps = rule_contract.get("join_paths") or []
            if resolved_jps:
                jp_lines = []
                for jp in resolved_jps:
                    conds_str = " -> ".join(jp.get("conditions") or [])
                    jp_lines.append(
                        f"  * Filter Column: {jp.get('filter_column')} | Join Path: {jp.get('path')} | ON: {conds_str}"
                    )
                join_paths_block = (
                    "\nDETERMINISTIC SCHEMA JOIN PATHS (MANDATORY - DO NOT SUBSTITUTE ANOTHER COLUMN ON TARGET TABLE):\n"
                    + "\n".join(jp_lines)
                    + "\n"
                )
            rule_contract_prompt = (
                "\nMANDATORY EXTRACTED RULE & DOCUMENT ENTITY CONTRACT (JSON - EVERY FILTER/ID AND EXACT COLUMN MUST APPEAR IN SQL WHERE/SUBQUERY/JOIN):\n"
                f"{json.dumps(rule_contract, ensure_ascii=False, indent=2)}\n"
                f"{join_paths_block}"
                "CRITICAL DOCUMENT FILTER RULE:\n"
                "- If 'operations' contains multiple independent steps (e.g. INSERT + UPDATE/DELETE), output each step as its own semicolon-separated SQL statement in exact step_order.\n"
                "- DATA TABLE RULE: NEVER convert Markdown data table rows into UPDATE statements; emit every table row as an INSERT statement in FK order (e.g. ARTIST -> ALBUM -> TRACK).\n"
                "- PRESERVE EXPLICIT VALUES: If the document explicitly gives Primary Keys (e.g. ArtistId: 276, AlbumId: 348, TrackId: 3504) or exact names (e.g. 'Bosphorus Anatolian Rock'), use those EXACT values verbatim; NEVER invent placeholders like 'New Artist Name'.\n"
                "- NO SQL COMMENTS & SINGLE-ROW ORACLE INSERTS: NEVER add '--' comments inside SQL. On Oracle, ALWAYS emit one separate 'INSERT INTO T (...) VALUES (...);' per row.\n"
                "- NEVER merge new INSERT record IDs into an UPDATE/DELETE WHERE clause.\n"
                "- INVALID DIRECT COLUMN BAN: NEVER put a column directly in UPDATE <TARGET> ... WHERE <COL> = ... if <COL> does NOT physically exist on <TARGET> (e.g. NEVER write UPDATE TRACK SET ... WHERE ARTISTID = 1). ALWAYS use the Foreign Key subquery (e.g. WHERE ALBUMID IN (SELECT ALBUMID FROM ALBUM WHERE ARTISTID = 1)).\n"
                "- NEVER substitute a different column on the target table (e.g. do NOT replace ARTIST.ARTISTID with TRACK.GENREID); ALWAYS follow the deterministic Join Path (via JOIN or IN subquery).\n"
                "- When zorunlu_filtreler contains IDs or values extracted from an uploaded document, you MUST NOT write a generic unfiltered query like 'FETCH FIRST 10 ROWS ONLY', 'LIMIT 10', or 'TOP 10'.\n"
                "- You MUST filter using a WHERE clause with the exact extracted column names and values.\n"
                "- If DatabaseExecutorAgent returns COVERAGE_ERROR, you MUST add the missing column/filter and follow the required Join Path, then regenerate the SQL.\n"
            )

        followup_prompt_block = ""
        if conversation_context or previous_sql:
            prev_sql_section = f"\nPREVIOUS EXECUTED SQL:\n```sql\n{previous_sql}\n```\n" if previous_sql else ""
            followup_prompt_block = (
                "\nFOLLOW-UP CONVERSATION CONTEXT:\n"
                f"{conversation_context}\n"
                f"{prev_sql_section}"
                "FOLLOW-UP RULES:\n"
                "- This request refines or builds upon the prior query above.\n"
                "- Reuse the verified tables, joins, and WHERE scope from PREVIOUS EXECUTED SQL unless the user explicitly changes them.\n"
                "- If the follow-up asks for UPDATE or DELETE on those records, preserve the exact WHERE filter from PREVIOUS EXECUTED SQL (NEVER emit an unfiltered UPDATE/DELETE).\n"
            )

        # 2. SQL Expert Ajanı
        sql_expert = AssistantAgent(
            name="SQL_Expert_Agent",
            model_client=client,
            system_message=f"""You are a SQL Expert specializing in {dialect_name}.
Your only job is to write a valid {dialect_name} query based on the user request and the DB schema.
DIALECT RULES: {dialect_rule}
You MUST ONLY use table and column names that explicitly exist in DB SCHEMA below. NEVER invent or guess column names (e.g., StockLevel, Category) that are not in DB SCHEMA.
For INSERT statements, you MUST include every column listed under 'Required' (NOT NULL) with valid, realistic non-null values, and avoid hardcoding Primary Key IDs (like id = 1) that may already exist.
NEVER invent extra WHERE filters, amounts, dates, or literal values that were not explicitly requested by the user.
You MUST ALWAYS output your SQL query in a ```sql ... ``` block. Do NOT write any other text or explanation outside the code block.
{rule_contract_prompt}{followup_prompt_block}
DB SCHEMA:
{schema_context}

If the last message from DatabaseExecutorAgent contains an error:
- For REFERENTIAL_ERROR (missing parent table INSERT for a Foreign Key value):
  1. Read the exact child table, FK column/value, and missing parent table reported in REFERENTIAL_ERROR.
  2. Find the corresponding parent record in the document/context and prepend an INSERT INTO <parent_table> (...) VALUES (...); statement FIRST (before the child INSERT).
- For COVERAGE_ERROR (missing mandatory WHERE filter):
  1. Read the exact missing filter value reported in COVERAGE_ERROR.
  2. Add that filter explicitly inside the WHERE clause (or subquery WHERE clause) of your SQL.
- For DATABASE_ERROR (syntax/columns/tables errors):
  1. Analyze the syntax or schema error carefully.
  2. Cross-reference the database schema columns and tables.
  3. Correct the SQL query and output it.
  
- For LOGICAL_ERROR (query ran successfully but returned 0 rows/empty results):
  1. This means your search filter value or casing is incorrect (e.g., 'admin' vs 'Admin').
  2. Modify the filter to be case-insensitive (e.g., use UPPER([column]) = 'VALUE' or [column] LIKE 'value%') or look at the casing in the user query.
  3. Or relax the constraints (e.g. remove unnecessary WHERE clauses or date filters).
  4. Generate the modified SQL query.
"""
        )

        # 3. Database Executor Ajanı (Custom - Bulut API Privacy Shield + AST Kapsama Denetçisi + Şema Grafı destekli)
        db_executor = DatabaseExecutorAgent(
            name="DatabaseExecutorAgent",
            engine=engine,
            privacy_shield=privacy_shield,
            rule_contract=rule_contract,
            dialect=dialect_key,
            schema_context=schema_context,
        )

        # 4. Operasyon Analisti Ajanı
        placeholder_note = (
            " Preserve any bracketed placeholders such as [TCKN_1], [IBAN_1], [PHONE_1], [EMAIL_1], [VERGI_NO_1] verbatim without changing their format."
            if privacy_shield is not None
            else ""
        )
        analyst_system_message = (
            f"""You are a Data Analyst.
Analyze the database query results and prepare a clear, concise summary report strictly in English.
Focus purely on explaining what the query retrieved and summarizing the data sample.
Write in clean plain text without Markdown heading symbols (#, ##, ###) or bold asterisks (**).
Do NOT use Turkish. Do NOT mention any communication channels (like Slack, Email, etc.) or how to share the report. Keep the report focused entirely on the data analysis.{placeholder_note}
"""
            if is_en
            else f"""You are a Data Analyst.
Analyze the database query results and prepare a Turkish summary report.
Focus purely on explaining what the query retrieved and summarizing the data sample.
Write in clean plain text without Markdown heading symbols (#, ##, ###) or bold asterisks (**).
Do NOT mention any communication channels (like Slack, Email, etc.) or how to share the report. Keep the report focused entirely on the data analysis.{placeholder_note}
"""
        )
        operation_analyst = AssistantAgent(
            name="Operation_Analyst_Agent",
            model_client=client,
            system_message=analyst_system_message,
        )

        # 5. RoundRobinGroupChat Kurulumu (SQL üretimi ve doğrulama ajanları arasında)
        # Koşul: SUCCESS kelimesi geçtiğinde veya maksimum 9 mesajda (1 task + 4 [SQL, Executor] çifti) dur.
        termination = TextMentionTermination("SUCCESS") | MaxMessageTermination(9)
        team = RoundRobinGroupChat(
            [sql_expert, db_executor],
            termination_condition=termination
        )

        # 6. SQL Düzeltme Sohbetini Başlat
        task_prompt = f"User Request: {user_query}"
        result = await team.run(task=task_prompt, cancellation_token=cancellation_token)

        if cancellation_token.is_cancelled():
            return {"generatedSql": "", "report": "", "cancelled": True}

        # 7. Nihai Çıktıları Ayrıştır
        final_sql = ""
        last_msg = result.messages[-1].content if result.messages else ""
        is_success = "SUCCESS" in last_msg

        # En son geçerli SQL'i bulmak için mesajları tersten tarayalım
        for msg in reversed(result.messages):
            if msg.source == "SQL_Expert_Agent" and isinstance(msg.content, str):
                match = re.search(r'```sql\s*(.*?)\s*```', msg.content, re.DOTALL | re.IGNORECASE)
                if match:
                    final_sql = normalize_dml_sql_for_dialect(match.group(1).strip(), dialect=dialect_key)
                    final_sql = deduplicate_batch_insert_sql(
                        final_sql,
                        schema_graph=db_executor._schema_graph,
                        dialect=dialect_key,
                        doc_context=db_executor._doc_context,
                        schema_context=schema_context,
                    )
                    break
                elif any(k in msg.content.upper() for k in ["SELECT", "WITH", "UPDATE", "DELETE", "INSERT"]):
                    final_sql = normalize_dml_sql_for_dialect(msg.content.strip(), dialect=dialect_key)
                    final_sql = deduplicate_batch_insert_sql(
                        final_sql,
                        schema_graph=db_executor._schema_graph,
                        dialect=dialect_key,
                        doc_context=db_executor._doc_context,
                        schema_context=schema_context,
                    )
                    break

        # Eğer son mesaj SQL_Expert_Agent'tan kaldıysa ve henüz doğrulanmadıysa, son bir kez doğrula
        if not is_success and final_sql and result.messages and result.messages[-1].source == "SQL_Expert_Agent":
            verify_resp = await db_executor.on_messages([result.messages[-1]], cancellation_token)
            if verify_resp and verify_resp.chat_message and isinstance(verify_resp.chat_message.content, str):
                last_msg = verify_resp.chat_message.content
                is_success = "SUCCESS" in last_msg

        # Harici belge bağlamı (MCP shared-docs) varsa analist ajanına da aktar
        doc_ctx_match = re.search(
            r"(### EXTERNAL DOCUMENT CONTEXT \(MCP shared-docs\):.*?### END OF DOCUMENT CONTEXT)",
            schema_context or "",
            re.DOTALL,
        )
        doc_ctx_block = f"\n\n{doc_ctx_match.group(1)}" if doc_ctx_match else ""

        analyst_report = ""
        if is_success:
            print("[*] SQL başarıyla doğrulandı. Analist rapor hazırlıyor...")
            if is_en:
                analyst_task = f"""Prepare a clear, detailed summary report in English using the SQL query and sample data returned from the database below.
User Question: {user_query}
Query: {final_sql}
Sample Data: {last_msg}{doc_ctx_block}"""
            else:
                analyst_task = f"""Aşağıdaki SQL sorgusu, veritabanından dönen veri örneği ve varsa harici belge bağlamını kullanarak Türkçe detaylı bir analiz ve karşılaştırma raporu hazırla.
Kullanıcı Sorusu: {user_query}
Sorgu: {final_sql}
Veri Örneği: {last_msg}{doc_ctx_block}"""

            analyst_result = await operation_analyst.run(
                task=analyst_task,
                cancellation_token=cancellation_token,
            )
            if cancellation_token.is_cancelled():
                return {"generatedSql": "", "report": "", "cancelled": True}

            analyst_report = analyst_result.messages[-1].content if analyst_result.messages else ""

            # Dis LLM yanitini kullaniciya donmeden once gercek degerlerle re-hydrate et ve # basliklarini temizle
            if privacy_shield is not None and analyst_report:
                analyst_report = privacy_shield.rehydrate(analyst_report)
            if analyst_report:
                analyst_report = _clean_analyst_report(analyst_report)

            # Raporu gönder
            if analyst_report:
                send_report_to_channels(analyst_report)
        else:
            # Hata durumunda hatayı döndür
            display_err = privacy_shield.rehydrate(last_msg) if privacy_shield is not None else last_msg
            analyst_report = (
                f"Query validation failed. Error details:\n{display_err}"
                if is_en
                else f"Sorgu doğrulama başarısız oldu. Hata ayrıntısı:\n{display_err}"
            )

        return {
            "generatedSql": final_sql if final_sql else ("Could not generate SQL." if is_en else "Sorgu üretilemedi."),
            "report": analyst_report,
            "cancelled": False,
        }
    except asyncio.CancelledError:
        print(f"[AutoGen] İş akışı iptal edildi: {request_id}")
        return {"generatedSql": "", "report": "", "cancelled": True}
    finally:
        watcher_task.cancel()
        if privacy_shield is not None:
            privacy_shield.clear()


# --- SENKRON ÇAĞRI ARAYÜZÜ (worker.py Entegrasyonu için) ---
def run_aidb_agent_workflow_sync(
    user_query: str,
    schema_context: str,
    request_id: str = None,
    cancel_check=None,
    language: str = "tr",
    engine=None,
    dialect: str = "mssql",
    llm_config: dict = None,
    conversation_context: str = "",
    previous_sql: str = "",
) -> dict:
    """
    worker.py gibi senkron kod yapılarından asenkron AutoGen iş akışını çalıştırmak için
    güvenli ve nest_asyncio uyumlu senkron wrapper.
    """
    import nest_asyncio
    nest_asyncio.apply()
    
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        
    return loop.run_until_complete(
        run_aidb_agent_workflow(
            user_query,
            schema_context,
            request_id=request_id,
            cancel_check=cancel_check,
            language=language,
            engine=engine,
            dialect=dialect,
            llm_config=llm_config,
            conversation_context=conversation_context,
            previous_sql=previous_sql,
        )
    )