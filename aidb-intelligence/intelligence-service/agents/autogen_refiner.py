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
from sqlalchemy import text
from agents.vanna_agent import vn as vanna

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
    SQL sorgularını güvenli bir transaction rollback mekanizması ile veritabanında test eden,
    fiziksel (Syntax/Şema) ve mantıksal (Empty Result) hataları raporlayan özel AutoGen Ajanı.
    """
    def __init__(self, name: str, engine=None):
        super().__init__(name, "Sorguları transaction rollback ile veritabanında test eden ajan.")
        self._engine = engine

    @property
    def produced_message_types(self) -> Sequence[type[ChatMessage]]:
        return (TextMessage,)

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
            
        # SQL temizleme işlemleri
        clean_sql = re.sub(r'^```sql\s*|\s*```$', '', sql_query, flags=re.IGNORECASE).strip()
        clean_sql = clean_sql.strip(';')
        
        print(f"\n[{self.name}] Veritabanında SQL doğrulanıyor:\n{clean_sql}\n")
        
        # Vanna / hedef engine kontrolü
        db_engine = self._engine or vanna.engine
        if not db_engine:
            return Response(chat_message=TextMessage(
                content="DATABASE_ERROR: Veritabanı bağlantısı henüz kurulmadı. Lütfen önce bağlantıyı sağlayın.",
                source=self.name
            ))
            
        # Güvenli Transaction Rollback Bloğu
        try:
            with db_engine.connect() as conn:
                trans = conn.begin()
                try:
                    # Sorguyu çalıştır
                    result = conn.execute(text(clean_sql))
                    
                    sql_upper = clean_sql.upper()
                    # Okuma (DQL) Sorgusu ise satır kontrolü yap
                    if sql_upper.startswith("SELECT") or sql_upper.startswith("WITH"):
                        rows = result.fetchall()
                        column_names = result.keys()
                        
                        # Kalıcı hale getirmeden hemen geri al (Rollback)
                        trans.rollback()
                        
                        if len(rows) == 0:
                            # Senaryo B: Mantıksal Hata (Boş veri dönmesi)
                            feedback = (
                                "LOGICAL_ERROR: Sorgu çalıştı ama 0 satır döndü (Empty Result). "
                                "Filtre değerlerini, WHERE koşullarını veya tarih formatlarını şemaya bakarak düzeltin."
                            )
                        else:
                            # Senaryo C: Tam Başarı
                            # İlk 3 satırı al ve string formatında göster
                            sample_data = [dict(zip(column_names, row)) for row in rows[:3]]
                            feedback = (
                                f"SUCCESS: Sorgu başarıyla çalıştırıldı ve {len(rows)} satır veri döndü.\n"
                                f"Veri Örneği (İlk 3 Satır):\n{sample_data}"
                            )
                    else:
                        # Yazma/Güncelleme (DML/DDL) Sorgusu ise
                        affected = result.rowcount
                        trans.rollback()  # DML'i kesinlikle rollback et!
                        feedback = f"SUCCESS: DML/DDL sorgusu başarıyla doğrulandı. Etkilenen tahmini satır sayısı: {affected}"
                        
                    return Response(chat_message=TextMessage(content=feedback, source=self.name))
                    
                except Exception as inner_e:
                    # İç hata durumunda transaction'ı kapat
                    try:
                        trans.rollback()
                    except:
                        pass
                    raise inner_e
                    
        except Exception as e:
            # Senaryo A: Fiziksel Hata (Syntax, invalid column vb.)
            feedback = f"DATABASE_ERROR: SQL çalıştırılırken veritabanı hatası alındı. Mesaj: {str(e)}"
            return Response(chat_message=TextMessage(content=feedback, source=self.name))

    async def on_reset(self, cancellation_token: CancellationToken) -> None:
        pass


DIALECT_GUIDES = {
    "mssql": ("MSSQL (T-SQL)", "Use TOP N instead of LIMIT. Quote identifiers with [brackets] if needed."),
    "postgresql": ("PostgreSQL", "Use LIMIT N instead of TOP. Quote identifiers with double quotes \"name\" if needed. Use ILIKE for case-insensitive matching."),
    "mysql": ("MySQL", "Use LIMIT N instead of TOP. Quote identifiers with backticks `name` if needed."),
    "oracle": ("Oracle SQL", "Use FETCH FIRST N ROWS ONLY (or ROWNUM) instead of TOP/LIMIT. Quote identifiers with double quotes \"name\" if needed."),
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

    try:
        # 1. Aktif Model İstemcisini Oluştur (Admin seçimine göre Ollama veya OpenAI-uyumlu API)
        from agents.llm_factory import create_autogen_model_client
        client = create_autogen_model_client(llm_config)

        # 2. SQL Expert Ajanı
        sql_expert = AssistantAgent(
            name="SQL_Expert_Agent",
            model_client=client,
            system_message=f"""You are a SQL Expert specializing in {dialect_name}.
Your only job is to write a valid {dialect_name} query based on the user request and the DB schema.
DIALECT RULES: {dialect_rule}
You MUST ONLY use table and column names that explicitly exist in DB SCHEMA below. NEVER invent or guess column names (e.g., StockLevel, Category) that are not in DB SCHEMA.
You MUST ALWAYS output your SQL query in a ```sql ... ``` block. Do NOT write any other text or explanation outside the code block.

DB SCHEMA:
{schema_context}

If the last message from DatabaseExecutorAgent contains an error:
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

        # 3. Database Executor Ajanı (Custom)
        db_executor = DatabaseExecutorAgent(name="DatabaseExecutorAgent", engine=engine)

        # 4. Operasyon Analisti Ajanı
        analyst_system_message = (
            """You are a Data Analyst.
Analyze the database query results and prepare a clear, concise summary report strictly in English.
Focus purely on explaining what the query retrieved and summarizing the data sample.
Do NOT use Turkish. Do NOT mention any communication channels (like Slack, Email, etc.) or how to share the report. Keep the report focused entirely on the data analysis.
"""
            if is_en
            else """You are a Data Analyst.
Analyze the database query results and prepare a Turkish summary report.
Focus purely on explaining what the query retrieved and summarizing the data sample.
Do NOT mention any communication channels (like Slack, Email, etc.) or how to share the report. Keep the report focused entirely on the data analysis.
"""
        )
        operation_analyst = AssistantAgent(
            name="Operation_Analyst_Agent",
            model_client=client,
            system_message=analyst_system_message,
        )

        # 5. RoundRobinGroupChat Kurulumu (SQL üretimi ve doğrulama ajanları arasında)
        # Koşul: SUCCESS kelimesi geçtiğinde veya maksimum 8 adımda dur.
        termination = TextMentionTermination("SUCCESS") | MaxMessageTermination(8)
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
                    final_sql = match.group(1).strip()
                    break
                elif any(k in msg.content.upper() for k in ["SELECT", "WITH", "UPDATE", "DELETE"]):
                    final_sql = msg.content.strip()
                    break

        analyst_report = ""
        if is_success:
            print("[*] SQL başarıyla doğrulandı. Analist rapor hazırlıyor...")
            if is_en:
                analyst_task = f"""Prepare a clear, detailed summary report in English using the SQL query and sample data returned from the database below.
Query: {final_sql}
Sample Data: {last_msg}"""
            else:
                analyst_task = f"""Aşağıdaki SQL sorgusu ve veritabanından dönen veri örneğini kullanarak Türkçe detaylı bir analiz raporu hazırla. 
Sorgu: {final_sql}
Veri Örneği: {last_msg}"""

            analyst_result = await operation_analyst.run(
                task=analyst_task,
                cancellation_token=cancellation_token,
            )
            if cancellation_token.is_cancelled():
                return {"generatedSql": "", "report": "", "cancelled": True}

            analyst_report = analyst_result.messages[-1].content if analyst_result.messages else ""

            # Raporu gönder
            if analyst_report:
                send_report_to_channels(analyst_report)
        else:
            # Hata durumunda hatayı döndür
            analyst_report = (
                f"Query validation failed. Error details:\n{last_msg}"
                if is_en
                else f"Sorgu doğrulama başarısız oldu. Hata ayrıntısı:\n{last_msg}"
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
        )
    )
