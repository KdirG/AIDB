import hashlib
import os
import json
import pandas as pd
from sqlalchemy import create_engine, inspect, text
from vanna.legacy.ollama import Ollama
from vanna.legacy.chromadb import ChromaDB_VectorStore

class AIDBVanna(ChromaDB_VectorStore, Ollama):
    def __init__(self, config=None, db_url=None):
        config = config or {'model': 'qwen2.5-coder'}
        if os.environ.get("OLLAMA_HOST") and "ollama_host" not in config:
            config["ollama_host"] = os.environ["OLLAMA_HOST"]
        ChromaDB_VectorStore.__init__(self, config={'path': os.environ.get('CHROMA_PATH', './vanna_storage')})
        try:
            Ollama.__init__(self, config=config)
        except Exception as ollama_err:
            print(f"[Vanna] Ollama başlatma uyarısı (harici API modunda devam ediliyor): {ollama_err}")
            self.model = config.get('model', 'qwen2.5-coder')
        self.allow_llm_to_see_data = True
        self.engine = None
        self.db_url = None
        self.db_type = None
        self.is_connected = False
        
        if db_url:
            self.set_db_connection(db_url)

    def set_db_connection(self, db_url: str, db_type: str = None):
        try:
            if self.engine: self.engine.dispose()
            
            # ✨ GÜNCELLEME: DML/DDL işlemleri için AUTOCOMMIT modunu açıyoruz
            self.engine = create_engine(db_url, isolation_level="AUTOCOMMIT")
            self.db_url = db_url
            self.db_type = db_type or self._detect_db_type(db_url)
            
            with self.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            
            # ✨ GÜNCELLEME: run_sql artık hem SELECT hem EXECUTE yapabilir
            def run_sql(sql: str) -> pd.DataFrame:
                sql_upper = sql.strip().upper()
                
                # Eğer sorgu bir SELECT veya WITH değilse (yani DELETE, ALTER vb. ise)
                if not (sql_upper.startswith("SELECT") or sql_upper.startswith("WITH")):
                    with self.engine.begin() as conn:
                        conn.execute(text(sql))
                    return pd.DataFrame() # Yazma işlemlerinde boş tablo dön
                
                # Normal SELECT işlemleri için
                return pd.read_sql(sql, self.engine)
            
            self.run_sql = run_sql
            self.is_connected = True
            return True
        except Exception as e:
            self.is_connected = False
            raise Exception(f"Database connection failed: {str(e)}")

    def _detect_db_type(self, db_url: str) -> str:
        url = db_url.lower()
        if 'mssql' in url: return 'mssql'
        if 'postgres' in url: return 'postgresql'
        if 'mysql' in url: return 'mysql'
        return 'sqlite'

    def invalidate_schema_index(self, db_url: str = None):
        """Clear tracked schema signatures and stale DDL vectors in ChromaDB."""
        if not hasattr(self, '_indexed_dbs'):
            self._indexed_dbs = set()
        if not hasattr(self, '_indexed_signatures'):
            self._indexed_signatures = {}
        if db_url:
            self._indexed_dbs.discard(db_url)
            self._indexed_signatures.pop(db_url, None)
        else:
            self._indexed_dbs.clear()
            self._indexed_signatures.clear()
        try:
            ddl_col = getattr(self, "ddl_collection", None)
            if ddl_col is not None:
                existing = ddl_col.get()
                ids = (existing or {}).get("ids") or []
                if ids:
                    ddl_col.delete(ids=ids)
        except Exception as e:
            print(f"[VannaRAG] Eski DDL temizleme uyarisi: {e}")

    def index_schema_summaries(self, db_url: str, table_summaries: dict, force_refresh: bool = False):
        """Buyuk veritabanlari icin tablo ozetlerini ChromaDB vektor deposuna indeksler."""
        if not hasattr(self, '_indexed_dbs'):
            self._indexed_dbs = set()
        if not hasattr(self, '_indexed_signatures'):
            self._indexed_signatures = {}

        sig_raw = "|".join(sorted(str(k).lower() for k in (table_summaries or {}).keys()))
        signature = hashlib.sha256(sig_raw.encode("utf-8")).hexdigest()[:16]

        if not force_refresh and self._indexed_signatures.get(db_url) == signature:
            return

        if force_refresh or self._indexed_signatures.get(db_url) != signature:
            self.invalidate_schema_index(db_url)

        try:
            for table_name, info in table_summaries.items():
                self.add_ddl(info["summary"])
            self._indexed_dbs.add(db_url)
            self._indexed_signatures[db_url] = signature
            print(f"[VannaRAG] {len(table_summaries)} tablo ChromaDB'ye indekslendi (sig={signature}).")
        except Exception as e:
            print(f"[VannaRAG] Indeksleme uyarisi: {e}")

    def retrieve_relevant_tables(self, question: str, n_results: int = 10) -> list:
        """Soruyla en alakali tablo DDL/ozetlerini ChromaDB'den getirir."""
        try:
            return self.get_related_ddl(question=question, n_results=n_results) or []
        except Exception as e:
            print(f"[VannaRAG] Arama uyarisi: {e}")
            return []

    def process(self, command_data):
        prompt = command_data.get("englishPrompt") or command_data.get("rawPrompt")
        print(f"[VannaAgent] SQL üretimi başlatıldı: {prompt}")
        
        try:
            generated_sql = self.generate_sql(prompt)
            command_data["generatedSql"] = generated_sql
            print(f"[VannaAgent] SQL Üretildi: {generated_sql}")
            
        except Exception as e:
            print(f"[VannaAgent] Hata: {str(e)}")
            command_data["generatedSql"] = None
            command_data["error"] = str(e)
            
        return command_data

# Instance oluştur
vn = AIDBVanna(config={'model': 'qwen2.5-coder'})