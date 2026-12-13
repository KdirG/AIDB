import ollama
import re

class RefinerAgent:
    def __init__(self, model_name='qwen2.5-coder:latest'):
        self.model_name = model_name

    def process(self, data):
        # Akıllı mod istenmemişse ve bir SQL zaten varsa atla
        if not data.get("useSmartMode") and data.get("generatedSql"):
            return data

        print(f"[RefinerAgent] Stratejik Planlama ve SQL İnşası Başlatıldı...")
        
        user_query = data.get("translatedPrompt") or data.get("englishPrompt")
        relationship_map = data.get("dbSchema", "Schema not provided")
        dialect = (data.get("dialect") or "mssql").lower()
        dialect_rules = {
            "mssql": ("MSSQL", "Use [Table].[Column] syntax. Use TOP N instead of LIMIT."),
            "postgresql": ("PostgreSQL", 'Use "Table"."Column" syntax if needed. Use LIMIT N instead of TOP.'),
            "mysql": ("MySQL", "Use `Table`.`Column` syntax if needed. Use LIMIT N instead of TOP."),
            "oracle": ("Oracle SQL", 'Use "Table"."Column" syntax if needed. Use FETCH FIRST N ROWS ONLY instead of TOP/LIMIT.'),
            "firebird": ("Firebird SQL", 'Use "Table"."Column" syntax if needed. Use SELECT FIRST N ... or FETCH FIRST N ROWS ONLY instead of TOP/LIMIT.'),
        }
        dialect_name, dialect_rule = dialect_rules.get(dialect, dialect_rules["mssql"])
        
        # --- GÜÇLENDİRİLMİŞ TALİMATLAR ---
        system_instructions = f"""You are a Senior SQL Solutions Architect. Your goal is to draft a logical execution plan and generate the FINAL {dialect_name} query.

        RELATIONSHIP MAP (USE ONLY THESE NAMES):
        {relationship_map}

        STRATEGIC GUIDELINES:
        1. DML SAFETY: For DELETE, UPDATE, or INSERT, do NOT use CTEs (WITH clauses). Use direct SQL statements.
        2. FOREIGN KEY AWARENESS: When deleting, delete from CHILD tables first, then PARENT tables.
        3. DQL STRUCTURE: For complex SELECTs, use CTEs (WITH clauses).
        4. {dialect_name}: {dialect_rule}
        5. OUTPUT FORMAT: 
           - Step 1: Technical execution plan.
           - Step 2: The SQL code block inside ```sql ```.
        """

        try:
            full_prompt = f"""
            USER QUERY: {user_query}
            Perform these steps:
            1. Create a technical plan.
            2. Generate the FINAL {dialect_name} QUERY in a ```sql ``` block.
            """
            
            from agents.llm_factory import generate_fast_completion
            llm_cfg = data.get("llmConfig") or {"provider": "ollama", "model": self.model_name}
            full_text = generate_fast_completion(system_instructions, full_prompt, llm_cfg)
            
            # 🔍 1. ADIM: GENİŞLETİLMİŞ REGEX 
            # (SELECT|DELETE|UPDATE|INSERT|CREATE|DROP|ALTER|WITH) hepsini yakalar
            sql_match = re.search(r'```sql\s*(.*?)\s*```', full_text, re.DOTALL | re.IGNORECASE)
            
            if sql_match:
                clean_sql = sql_match.group(1).strip()
            else:
                # Blok yoksa anahtar kelimeden itibaren cımbızla çek
                print("[RefinerAgent] Kod bloğu bulunamadı, anahtar kelime taranıyor...")
                manual_match = re.search(r'(SELECT|DELETE|UPDATE|INSERT|CREATE|DROP|ALTER|WITH).*', full_text, re.DOTALL | re.IGNORECASE)
                clean_sql = manual_match.group(0).strip() if manual_match else full_text

            # 🧹 2. ADIM: Dashboard'ı Bozan Metinleri Temizle
            # Step 1, Step 2, Plan gibi ifadeleri SQL'in içinden ayıklar
            clean_sql = re.sub(r'Step \d+:.*', '', clean_sql, flags=re.IGNORECASE)
            clean_sql = re.sub(r'Technical Execution Plan:.*', '', clean_sql, flags=re.IGNORECASE)
            clean_sql = re.sub(r'###.*', '', clean_sql)
            clean_sql = re.sub(r'```.*', '', clean_sql)
            
            # Son dokunuş temizlik
            clean_sql = clean_sql.strip()

            print(f"DEBUG: [RefinerAgent] Üretilen SQL -> {clean_sql}")
            
            data["generatedSql"] = clean_sql
            data["executionPlan"] = full_text.split("```")[0].strip()
            data["status"] = "SUCCESS"
            print(f"[RefinerAgent] SQL Başarıyla Rafine Edildi.")
            
        except Exception as e:
            print(f"[RefinerAgent] Hata: {str(e)}")
            data["status"] = "REFINER_ERROR"
            data["errorMessage"] = str(e)
            
        return data