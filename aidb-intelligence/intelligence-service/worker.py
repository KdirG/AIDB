import os
import sys
import importlib.util
import subprocess
import redis
import json
import re
import time
import threading
from concurrent.futures import ThreadPoolExecutor
import pandas as pd
import datetime
import traceback
import plotly.utils
import plotly.express as px
import random
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.pool import NullPool
from urllib.parse import quote_plus, unquote

from agents.translator import TranslatorAgent
from agents.vanna_agent import vn as vanna
from agents.refiner import RefinerAgent
from agents.semantic_cache import SemanticCacheManager
from agents.mcp_orchestrator import McpToolOrchestrator
from agents.temporal_manager import (
    ensure_temporal_versioning,
    build_archive_sql,
    build_row_history_sql,
    build_restore_sql,
    extract_table_name_from_sql,
    is_missing_history_error,
)


r = redis.Redis(
    host=os.environ.get("REDIS_HOST", "localhost"),
    port=int(os.environ.get("REDIS_PORT", "6379")),
    db=0,
    decode_responses=True,
)
REQUEST_CHANNEL = "aidb_prompt_queue"
RESPONSE_CHANNEL = "aidb_response_queue"
CANCEL_CHANNEL = "aidb_cancel_queue"

cancelled_requests = set()
cancel_lock = threading.Lock()

def is_request_cancelled(request_id):
    if not request_id:
        return False
    with cancel_lock:
        if request_id in cancelled_requests:
            return True
    try:
        if r.exists(f"aidb_cancel:{request_id}"):
            with cancel_lock:
                cancelled_requests.add(request_id)
            return True
    except Exception:
        pass
    return False

def _listen_cancellations():
    try:
        pubsub = r.pubsub()
        pubsub.subscribe(CANCEL_CHANNEL)
        for msg in pubsub.listen():
            if msg['type'] == 'message':
                req_id = str(msg['data']).strip()
                if req_id:
                    with cancel_lock:
                        cancelled_requests.add(req_id)
                    print(f"[Worker] İptal sinyali alındı (Pub/Sub): {req_id}")
    except Exception as e:
        print(f"[Worker] İptal dinleyici hatası: {e}")

translator = TranslatorAgent()
refiner = RefinerAgent()
semantic_cache = SemanticCacheManager(
    vanna.chroma_client,
    embedding_function=getattr(vanna, "embedding_function", None),
)
mcp_orchestrator = McpToolOrchestrator(
    vanna.chroma_client,
    embedding_function=getattr(vanna, "embedding_function", None),
)

ANSWERS_POOL = [
    "İstediğiniz verileri analiz ettim, sonuçlar aşağıda listelenmiştir.",
    "Sorgu başarıyla tamamlandı, ilgili kayıtları hazırladım.",
    "Veritabanı tarandı ve aradığınız bilgilere ulaşıldı.",
    "Analiz sonuçları hazır; detayları aşağıda inceleyebilirsiniz.",
    "Verileriniz başarıyla çekildi, raporunuzu hazırladım."
]

ANSWERS_POOL_EN = [
    "I analyzed the requested data; the results are listed below.",
    "The query completed successfully and the matching records are ready.",
    "The database was scanned and the requested information was retrieved.",
    "Analysis results are ready; you can review the details below.",
    "Your data was fetched successfully and the report has been prepared."
]

SUCCESS_ANSWERS = [
    "İşlem başarıyla tamamlandı, veritabanı güncellendi.",
    "İstediğiniz değişiklik uygulandı, her şey yolunda!",
    "Tablo/Sütun operasyonu başarıyla sonuçlandı.",
    "Hedef operasyon onaylandı ve veritabanına işlendi.",
    "Değişiklikler kalıcı hale getirildi, işlem başarılı."
]



from services.chart_service import generate_chart_logic
from services.driver_service import (
    DRIVER_PACKAGES,
    get_driver_status,
    _select_pypi_wheel,
    install_db_driver,
)
from services.db_connector import (
    classify_sql,
    detect_db_dialect,
    quote_identifier,
    limit_preview_sql,
    build_conn_str,
    get_or_create_engine as _get_or_create_engine_impl,
    run_sql_with_engine,
    format_user_friendly_db_error,
    clean_sql,
    extract_dml_info,
    ENGINE_CACHE,
    engine_cache,
    engine_lock,
    translator_lock,
)
from services.schema_service import (
    SCHEMA_CACHE,
    schema_lock,
    SCHEMA_CACHE_TTL_SECONDS,
    HYBRID_RAG_TABLE_THRESHOLD,
    _build_oracle_table_catalog,
    _build_mssql_table_catalog,
    _build_table_catalog,
    generate_schema_suggestions,
    get_schema_meta as _get_schema_meta_impl,
)


def get_or_create_engine(conn_str: str):
    return _get_or_create_engine_impl(conn_str, vanna_agent=vanna, create_engine_fn=create_engine)


def get_schema_meta(engine, user_query: str = "", db_url: str = None, force_refresh: bool = False):
    return _get_schema_meta_impl(
        engine,
        user_query=user_query,
        db_url=db_url,
        vanna_agent=vanna,
        threshold=HYBRID_RAG_TABLE_THRESHOLD,
        force_refresh=force_refresh,
    )


def handle_request(message):
    try:
        raw_payload = json.loads(message['data'])
        request_type = raw_payload.get("type", "QUERY")
        request_id = raw_payload.get("requestId")

        if is_request_cancelled(request_id):
            print(f"[Worker] İstek başlamadan iptal edildi, atlanıyor: {request_id}")
            return
        user_prompt = raw_payload.get("rawPrompt") or raw_payload.get("prompt") or ""
        confirmed_sql = raw_payload.get("generatedSql", "")
        
        # ✨ Java'dan gelen canModify (DML) yetkisini al ✨
        user_can_modify = raw_payload.get("allowDdl", False)

        final_response = {
            "requestId": request_id, "status": "PENDING", "type": request_type,
            "sqlType": "UNKNOWN", "rawPrompt": user_prompt, "generatedSql": confirmed_sql,
            "resultData": [], "chart": None, "answer": "", "errorMessage": ""
        }

        # 0. SÜRÜCÜ DURUMU KONTROLÜ & TEK TIKLA KURULUM (DB Bağlantısı gerektirmez)
        if request_type == "DRIVER_STATUS":
            time.sleep(0.3)
            drivers = get_driver_status()
            final_response.update({
                "status": "SUCCESS",
                "resultData": [drivers],
                "answer": "Driver status checked."
            })
            r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
            return

        if request_type == "INSTALL_DRIVER":
            time.sleep(0.3)
            target_db_type = raw_payload.get("dbType", "")

            def _emit_progress(prog: dict):
                r.publish(RESPONSE_CHANNEL, json.dumps({
                    "requestId": request_id,
                    "status": "PROGRESS",
                    "type": "INSTALL_DRIVER",
                    "resultData": [prog],
                }, default=str))

            res = install_db_driver(target_db_type, progress_callback=_emit_progress)
            drivers = get_driver_status()
            final_response.update({
                "status": "SUCCESS" if res.get("success") else "ERROR",
                "resultData": [drivers],
                "answer": res.get("message", ""),
                "errorMessage": "" if res.get("success") else res.get("message", "")
            })
            r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
            return

        # ✨ KRİTİK: Thread-safe Bağlantı Çözümü ✨
        new_conn_str = build_conn_str(raw_payload)
        try:
            target_engine = get_or_create_engine(new_conn_str) if new_conn_str else vanna.engine
        except Exception as conn_err:
            if request_type == "CONNECT":
                time.sleep(0.5)
                req_lang = (raw_payload.get("language") or "tr").lower()
                final_response["status"] = "ERROR"
                final_response["errorMessage"] = format_user_friendly_db_error(str(conn_err), req_lang)
                r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
                return
            raise conn_err
        target_url = new_conn_str or getattr(vanna, 'db_url', None)

        # 1. CONNECT İŞLEMİ
        if request_type == "CONNECT":
            # Test amaçlı bağlandıysak sadece engine oluşmuş mu diye bakıyoruz
            if not target_engine:
                final_response["status"] = "ERROR"
                final_response["errorMessage"] = "Gerçek bağlantı kurulamadı (ODBC/TCP Hatası veya Sunucu Yanıt Vermedi)."
            else:
                # Baglanti aninda semayi (ve >25 tabloysa ChromaDB'yi) zorla tazele
                get_schema_meta(target_engine, db_url=target_url, force_refresh=True)
                cache_key = target_url or str(getattr(target_engine, 'url', 'default'))
                with schema_lock:
                    cached_tables = (SCHEMA_CACHE.get(cache_key) or {}).get("tables") or {}
                suggestions = generate_schema_suggestions(cached_tables)
                final_response["status"] = "SUCCESS"
                final_response["resultData"] = suggestions
                final_response["answer"] = "Veritabanı profili hazır ve teste bağlandı."
            r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
            return

        # 2. ONAYLANMIŞ SORGULAR
        elif request_type == "EXECUTE_CONFIRMED":
            if not target_url or not target_engine:
                final_response.update({"status": "ERROR", "errorMessage": " Bağlantı koptu. Lütfen veritabanını tekrar seçip işlemi yeniden deneyin."})
                r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
                return

            print(f"[Worker] EXECUTE_CONFIRMED alındı. DB URL: {target_url}")
            print(f"[Worker] Çalıştırılacak Onaylı SQL: {confirmed_sql}")
            try:
                sql_type = classify_sql(confirmed_sql)
                dialect = detect_db_dialect(target_engine, raw_payload)
                table_name = None
                # OTOMATIK TEMPORAL TABLE YAPILANDIRMASI (Tum 5 veritabani: MSSQL, PostgreSQL, MySQL, Oracle, Firebird)
                if sql_type == "DML":
                    table_name, _ = extract_dml_info(confirmed_sql)
                    if table_name:
                        ensure_temporal_versioning(target_engine, table_name, dialect)
                
                start_exec = time.time()
                
                # SQLAlchemy ile DML işlemlerini açıkça Commit etmemiz lazım, yoksa pandas kilitler (Deadlock)
                if sql_type == "DML":
                    print("[Worker-DEBUG] DML işlemi çalıştırılıyor (auto-commit block)...")
                    with target_engine.begin() as conn:
                        conn.execute(text(confirmed_sql))
                    print("[Worker-DEBUG] DML işlemi başarıyla tamamlandı ve Commit edildi.")
                    df = None
                else:
                    print("[Worker-DEBUG] SELECT sorgusu çalıştırılıyor...")
                    df = run_sql_with_engine(target_engine, confirmed_sql)
                    print("[Worker-DEBUG] SELECT işlemi tamamlandı.")
                    
                exec_duration = int((time.time() - start_exec) * 1000)
                
                # ✨ OTOMATİK VERİ LİSTELEME (DML SONRASI) ✨
                if sql_type == "DML" and table_name:
                    try:
                        preview_sql = limit_preview_sql(table_name, dialect, 100)
                        print(f"[Worker-DEBUG] Güncel veriler çekiliyor: {preview_sql}")
                        df = run_sql_with_engine(target_engine, preview_sql)
                        for col in df.select_dtypes(include=['datetime64', 'datetime', 'datetimetz']).columns:
                            df[col] = df[col].dt.strftime('%Y-%m-%d %H:%M:%S')
                        print("[Worker-DEBUG] Güncel veriler başarıyla çekildi.")
                    except Exception as show_err:
                        print(f"[Worker] Otomatik tablo getirme hatası: {show_err}")

                final_response.update({
                    "status": "SUCCESS", 
                    "answer": random.choice(SUCCESS_ANSWERS) + " İşlem sonrası güncel kayıtlar aşağıda listelenmiştir.",
                    "resultData": df.to_dict(orient="records") if df is not None and not df.empty else [],
                    "generatedSql": confirmed_sql,
                    "sqlType": classify_sql(confirmed_sql),
                    "executionTime": exec_duration
                })
            except Exception as e:
                print(f"[Worker] Onaylı SQL çalıştırılırken HATA: {e}")
                req_lang = (raw_payload.get("language") or "tr").lower()
                final_response.update({"status": "ERROR", "errorMessage": format_user_friendly_db_error(str(e), req_lang)})
            r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
            return

        # 3. GEÇMİŞ BİLGİSİ (TEMPORAL TABLE)
        elif request_type == "HISTORY_QUERY":
            if not target_engine:
                final_response.update({"status": "ERROR", "errorMessage": "Veritabanı bağlantısı kurulamadı."})
                r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
                return

            dialect = detect_db_dialect(target_engine, raw_payload)
            row_data = raw_payload.get("rowData", {})
            original_sql = raw_payload.get("originalSql", "")

            print(f"[Worker] HISTORY_QUERY Alındı ({dialect}). Row: {row_data}, SQL: {original_sql}")

            # Tabloyu bul (tum tirnak bicimleri: [], "", ``)
            table_name = extract_table_name_from_sql(original_sql)
            if not table_name:
                final_response.update({"status": "ERROR", "errorMessage": "Orijinal sorgudan tablo adı çıkarılamadı."})
                r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
                return

            # PK bul
            inspector = inspect(target_engine)
            pk_col = None
            pk_val = None
            try:
                pk_info = inspector.get_pk_constraint(table_name)
                if pk_info and pk_info.get('constrained_columns'):
                    pk_col_real = pk_info['constrained_columns'][0]
                    for k, v in row_data.items():
                        if k.lower() == pk_col_real.lower():
                            pk_col = pk_col_real
                            pk_val = v
                            break
            except Exception as e:
                print(f"[Worker] PK Constraint bulunamadı: {e}")

            if not pk_col:
                for k, v in row_data.items():
                    if k.lower() == 'id':
                        pk_col = k
                        pk_val = v
                        break
            if not pk_col:
                pk_col = list(row_data.keys())[0]
                pk_val = list(row_data.values())[0]

            history_sql = build_row_history_sql(table_name, pk_col, pk_val, dialect)
            print(f"[Worker] Çalıştırılacak History SQL ({dialect}): {history_sql}")

            try:
                df = pd.read_sql(history_sql, target_engine)
                for col in df.select_dtypes(include=['datetime64', 'datetime', 'datetimetz']).columns:
                    df[col] = df[col].dt.strftime('%Y-%m-%d %H:%M:%S.%f')

                final_response.update({
                    "status": "SUCCESS",
                    "resultData": df.to_dict(orient="records"),
                    "generatedSql": history_sql
                })
            except Exception as e:
                print(f"[Worker] History Hatası: {e}")
                err_str = str(e)
                if is_missing_history_error(err_str):
                    final_response.update({"status": "ERROR", "errorMessage": "Bu tabloda henüz veri değişikliği yapılmamıştır. Geçmiş kaydı yalnızca UPDATE/DELETE işlemi sonrasında tutulur."})
                else:
                    final_response.update({"status": "ERROR", "errorMessage": err_str})
                
            r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
            return


        # 4. NORMAL QUERY (Sorgu) VEYA SİSTEM GERİ YÜKLEME (RESTORE)
        elif request_type == "QUERY":
            if not target_engine:
                raise Exception("Veritabanı bağlantısı kurulamadı. URL eksik veya hatalı.")

            # DETERMINISTIC RESTORE (AI KULLANILMAZ - Tum 5 veritabani destekli)
            if user_prompt.startswith("[SYSTEM_RESTORE]"):
                dialect = detect_db_dialect(target_engine, raw_payload)
                payload_str = user_prompt.replace("[SYSTEM_RESTORE]", "").strip()
                payload = json.loads(payload_str)

                table_name = extract_table_name_from_sql(payload.get("originalSql", ""))
                if not table_name:
                    raise Exception("Orijinal sorgudan tablo adı çıkarılamadı.")

                inspector = inspect(target_engine)
                pk_col = None
                pk_val = None
                row_data = payload["rowData"]
                try:
                    pk_info = inspector.get_pk_constraint(table_name)
                    if pk_info and pk_info.get('constrained_columns'):
                        pk_real = pk_info['constrained_columns'][0]
                        for k, v in row_data.items():
                            if k.lower() == pk_real.lower():
                                pk_col = k
                                pk_val = v
                                break
                except Exception:
                    pass

                if not pk_col:
                    pk_col = list(row_data.keys())[0]
                    pk_val = row_data.get(pk_col)
                if pk_val is None:
                    raise Exception("Primary Key değeri bulunamadı.")

                generated_sql = build_restore_sql(table_name, pk_col, pk_val, row_data, dialect)

                final_response.update({
                    "sqlType": "DML",
                    "generatedSql": generated_sql,
                    "status": "AWAITING_APPROVAL",
                    "answer": "Geri Yükleme Kodu Oluşturuldu. Lütfen Onaylayın.",
                    "connectionUrl": new_conn_str,
                    "dbId": raw_payload.get("dbId"),
                    "allowDdl": user_can_modify,
                    "rawPrompt": "Geçmiş Versiyona Dönüş İsteği (System Restore)"
                })
                r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
                return

            # DETERMINISTIC ARCHIVE LISTING (AI KULLANILMAZ - Tum 5 veritabani destekli)
            if user_prompt.startswith("[SYSTEM_ARCHIVE]"):
                dialect = detect_db_dialect(target_engine, raw_payload)
                payload_str = user_prompt.replace("[SYSTEM_ARCHIVE]", "").strip()
                payload = json.loads(payload_str)

                table_name = extract_table_name_from_sql(payload.get("originalSql", ""))
                if not table_name:
                    raise Exception("Sorgudan tablo adı çıkarılamadı.")

                archive_sql = build_archive_sql(table_name, dialect, limit=100)

                start_exec = time.time()
                try:
                    df = run_sql_with_engine(target_engine, archive_sql)
                    exec_duration = int((time.time() - start_exec) * 1000)

                    if df is not None and not df.empty:
                        for col in df.select_dtypes(include=['datetime64', 'datetime', 'datetimetz']).columns:
                            df[col] = df[col].dt.strftime('%Y-%m-%d %H:%M:%S')

                    final_response.update({
                        "status": "SUCCESS",
                        "resultData": df.to_dict(orient="records") if df is not None and not df.empty else [],
                        "generatedSql": archive_sql,
                        "sqlType": "DQL",
                        "executionTime": exec_duration,
                        "answer": f"{table_name} tablosuna ait sistem arşivi (Temporal History) başarıyla getirildi. Listeden dilediğiniz satırı 'Geri Yükle' butonuyla kurtarabilirsiniz."
                    })
                except Exception as e:
                    err_str = str(e)
                    if is_missing_history_error(err_str):
                        final_response.update({
                            "status": "ERROR",
                            "errorMessage": f"{table_name} tablosunda henüz herhangi bir veri değişikliği (UPDATE/DELETE) yapılmamıştır. Geçmiş kaydı (Temporal History) yalnızca değişiklik yapılan tablolarda tutulur. Bu tabloda bir güncelleme veya silme işlemi gerçekleştirdikten sonra arşive erişebilirsiniz."
                        })
                    else:
                        final_response.update({"status": "ERROR", "errorMessage": "Arşiv listelenirken hata oluştu: " + err_str})

                final_response.update({
                    "connectionUrl": new_conn_str,
                    "dbId": raw_payload.get("dbId"),
                    "allowDdl": user_can_modify,
                    "rawPrompt": "Tüm Tablo Geçmişini Görüntüleme İsteği (System Archive)"
                })
                r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
                return

            # STANDART AI SORGUSU (Semantic Cache + AutoGen Self-Correction Destekli)
            total_start = time.time()
            mode = raw_payload.get("needsRefinement", True)
            language = (raw_payload.get("language") or "tr").lower()
            is_en = language == "en"
            try:
                dialect = detect_db_dialect(target_engine, raw_payload)
                cache_db_id = raw_payload.get("dbId") if raw_payload.get("dbId") is not None else (raw_payload.get("databaseName") or target_url)
                cache_user_role = raw_payload.get("userRole") or "ROLE_USER"

                from agents.llm_factory import normalize_llm_config
                active_llm_cfg = normalize_llm_config({
                    "provider": raw_payload.get("llmProvider") or "ollama",
                    "model": raw_payload.get("llmModel") or "qwen2.5-coder:latest",
                    "baseUrl": raw_payload.get("llmBaseUrl") or "",
                    "apiKey": raw_payload.get("llmApiKey") or "",
                    "supports_native_vision": raw_payload.get("supportsNativeVision"),
                })

                # 0. MCP SEMANTIC TOOL ROUTER & POLICY INTERCEPTOR (Dis arac gerekmiyorsa saf SQL akisina devam)
                from agents.document_to_db import SchemaDrivenDocumentMapper
                is_doc_import_req = SchemaDrivenDocumentMapper.has_import_intent(user_prompt)
                mcp_res = mcp_orchestrator.process_hybrid_context(
                    user_prompt,
                    user_role=cache_user_role,
                    language=language,
                    skip_visual_ocr=bool(active_llm_cfg["supports_native_vision"] and is_doc_import_req),
                    llm_config=active_llm_cfg,
                )
                if mcp_res.get("blocked"):
                    final_response.update({
                        "status": "ERROR",
                        "errorMessage": mcp_res.get("error_message") or "MCP araç yetkisi reddedildi.",
                        "connectionUrl": new_conn_str,
                        "dbId": raw_payload.get("dbId"),
                        "rawPrompt": user_prompt,
                    })
                    r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
                    return
                mcp_doc_context = mcp_res.get("context_text") or ""
                mcp_export_file = mcp_res.get("export_target_file")
                mcp_email_delivery = mcp_res.get("email_delivery")
                cache_file_name = mcp_res.get("file_name") or "NONE"
                cache_file_hash = mcp_res.get("file_hash") or "NONE"
                skip_semantic_cache = bool(mcp_res.get("skip_semantic_cache"))

                # 0b. DOCUMENT-TO-DB (ADAPTIVE MULTIMODAL ROUTER -> SEMA GUDUMLU AKTARIM ONIZLEMESI)
                mcp_files_read = mcp_res.get("files_read") or []
                if mcp_files_read:
                    from agents.document_to_db import (
                        DocumentLayoutExtractor,
                        SchemaDrivenDocumentMapper,
                        AdaptiveMultimodalDocumentRouter,
                    )
                    primary_doc = mcp_files_read[0]
                    if SchemaDrivenDocumentMapper.has_import_intent(user_prompt) and (
                        DocumentLayoutExtractor.is_visual_or_pdf(primary_doc)
                        or "veritaban" in user_prompt.lower()
                        or "import" in user_prompt.lower()
                    ):
                        if not user_can_modify:
                            final_response.update({
                                "status": "ERROR",
                                "errorMessage": (
                                    "Permission denied: Document-to-DB import requires write access."
                                    if is_en
                                    else "Yetki reddedildi: Belgeden veritabanına aktarım için yazma yetkisi gereklidir."
                                ),
                                "connectionUrl": new_conn_str,
                                "dbId": raw_payload.get("dbId"),
                                "rawPrompt": user_prompt,
                            })
                            r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
                            return

                        sandbox_root = mcp_orchestrator.servers["filesystem"]["sandbox_root"]
                        doc_path = os.path.join(sandbox_root, primary_doc)
                        schema_for_import = get_schema_meta(target_engine, user_query=user_prompt, db_url=target_url)
                        import_plan = AdaptiveMultimodalDocumentRouter.process_document_to_db(
                            file_path=doc_path,
                            schema_context=schema_for_import,
                            engine=target_engine,
                            dialect=dialect,
                            llm_config=active_llm_cfg,
                            user_query=user_prompt,
                            language=language,
                        )
                        total_duration = int((time.time() - total_start) * 1000)
                        final_response.update({
                            "status": "DOCUMENT_IMPORT_PREVIEW",
                            "sqlType": "DML",
                            "generatedSql": ";\n".join(import_plan.get("previewSqls") or []),
                            "resultData": [import_plan],
                            "answer": import_plan.get("summary") or (
                                "Document extracted and mapped to database schema. Please review and edit fields before confirming."
                                if is_en
                                else "Belge okundu ve aktif veritabanı şemasıyla eşleştirildi. Onaylamadan önce alanları inceleyip düzenleyebilirsiniz."
                            ),
                            "totalTime": total_duration,
                            "connectionUrl": new_conn_str,
                            "dbId": raw_payload.get("dbId"),
                            "allowDdl": user_can_modify,
                            "rawPrompt": user_prompt,
                        })
                        r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
                        return

                # 0c. FOLLOW-UP SORGU COZUMLEYICI (Yalnizca onceki tura gonderim varsa bagimsiz soruya cevirir)
                from agents.followup_resolver import rewrite_followup_query, build_followup_suggestions
                sql_input_prompt = (
                    (mcp_email_delivery.get("cleaned_prompt") or user_prompt)
                    if mcp_email_delivery
                    else user_prompt
                )
                followup_res = rewrite_followup_query(
                    sql_input_prompt,
                    raw_payload.get("conversationHistory"),
                    llm_config=active_llm_cfg,
                    language=language,
                )
                is_followup_query = bool(followup_res.get("is_followup"))
                effective_prompt = followup_res.get("standalone_prompt") or sql_input_prompt
                followup_previous_sql = followup_res.get("previous_sql") or ""
                followup_history_context = followup_res.get("history_context") or ""
                if is_followup_query:
                    print(f"[FollowUp] Takip sorusu algilandi -> Bagimsiz soru: {effective_prompt}")

                # 1. SEMANTIC CACHE KONTROLU (SHA-256 dosya parmak izi ile Content-Addressable Cache)
                # Not: Takip sorulari ham haliyle degil, yeniden yazilmis bagimsiz soru uzerinden aranir.
                cached_sql = None if skip_semantic_cache else semantic_cache.get_cached_sql(
                    effective_prompt,
                    cache_db_id,
                    dialect,
                    cache_user_role,
                    file_name=cache_file_name,
                    file_hash=cache_file_hash,
                )
                cache_hit = False
                analyst_report = ""

                if cached_sql:
                    cache_hit = True
                    eng_query = effective_prompt
                    generated_sql = clean_sql(cached_sql)
                    print(f"[Worker] Semantic Cache Hit! LLM/AutoGen atlandi, canli DB sorgulaniyor: {generated_sql}")
                else:
                    if is_en:
                        eng_query = effective_prompt
                    else:
                        with translator_lock:
                            t_res = translator.process({"rawPrompt": effective_prompt})
                        eng_query = t_res.get("englishPrompt", "").strip() or effective_prompt

                    if is_request_cancelled(request_id):
                        print(f"[Worker] Çeviri sonrası istek iptal edildi: {request_id}")
                        return

                    # 2. CEVIRI SONRASI SEMANTIC CACHE KONTROLU (all-MiniLM-L6-v2 Ingilizce tabanli oldugu icin)
                    if not skip_semantic_cache and not is_en and eng_query and eng_query.strip().lower() != effective_prompt.strip().lower():
                        cached_sql_en = semantic_cache.get_cached_sql(
                            eng_query,
                            cache_db_id,
                            dialect,
                            cache_user_role,
                            file_name=cache_file_name,
                            file_hash=cache_file_hash,
                        )
                        if cached_sql_en:
                            cache_hit = True
                            generated_sql = clean_sql(cached_sql_en)
                            print(f"[Worker] Semantic Cache Hit (EN normalized)! LLM/AutoGen atlandi: {generated_sql}")

                if not cache_hit:
                    schema = get_schema_meta(
                        target_engine,
                        user_query=eng_query,
                        db_url=target_url,
                    )
                    if mcp_doc_context:
                        schema = f"{schema}\n\n{mcp_doc_context}"

                    llm_config = {
                        "provider": raw_payload.get("llmProvider") or "ollama",
                        "model": raw_payload.get("llmModel") or "qwen2.5-coder:latest",
                        "baseUrl": raw_payload.get("llmBaseUrl") or "",
                        "apiKey": raw_payload.get("llmApiKey") or "",
                    }
                    if mode:
                        print(f"[Worker] AutoGen Self-Correction İş Akışı Başlatılıyor ({dialect}, {llm_config['provider']}/{llm_config['model']})...")
                        from agents.autogen_refiner import run_aidb_agent_workflow_sync
                        workflow_res = run_aidb_agent_workflow_sync(
                            eng_query,
                            schema,
                            request_id=request_id,
                            cancel_check=is_request_cancelled,
                            language=language,
                            engine=target_engine,
                            dialect=dialect,
                            llm_config=llm_config,
                            conversation_context=followup_history_context,
                            previous_sql=followup_previous_sql,
                        )
                        if workflow_res.get("cancelled") or is_request_cancelled(request_id):
                            print(f"[Worker] AutoGen iş akışı kullanıcı tarafından durduruldu: {request_id}")
                            return
                        generated_sql = clean_sql(workflow_res.get("generatedSql", ""))
                        analyst_report = workflow_res.get("report", "")
                    else:
                        quick_prompt = eng_query
                        if followup_previous_sql:
                            quick_prompt = f"{eng_query}\n\nPrevious SQL for context:\n{followup_previous_sql}"
                        refiner_res = refiner.process({"translatedPrompt": quick_prompt, "dbSchema": schema, "useSmartMode": False, "dialect": dialect, "llmConfig": llm_config})
                        if is_request_cancelled(request_id):
                            print(f"[Worker] Refiner sonrası istek iptal edildi: {request_id}")
                            return
                        if refiner_res.get("status") == "REFINER_ERROR" and refiner_res.get("errorMessage"):
                            raw_ref_err = str(refiner_res.get("errorMessage"))
                            if "401" in raw_ref_err or "Unauthorized" in raw_ref_err:
                                raise Exception(
                                    "Active AI model API key is invalid or unauthorized (401). Please check your API key in System Admin."
                                    if is_en
                                    else "Aktif yapay zeka modelinin API anahtarı geçersiz veya yetkisiz (401 Unauthorized). Lütfen Sistem Yönetim Merkezi > Yapay Zeka Model Yönetimi bölümünden kontrol edin."
                                )
                            raise Exception(raw_ref_err)
                        generated_sql = clean_sql(refiner_res.get("generatedSql", ""))

                if not generated_sql: raise Exception("Could not generate SQL." if is_en else "SQL üretilemedi.")
                
                sql_type = classify_sql(generated_sql)
                final_response["sqlType"] = sql_type
                final_response["generatedSql"] = generated_sql
                final_response["cache_hit"] = cache_hit

                # A) SELECT Sorgusu (Canli veri her zaman DB'den cekilir, satirlar onbelleklenmez)
                if sql_type == "DQL":
                    start_exec = time.time()
                    df = run_sql_with_engine(target_engine, generated_sql)
                    exec_duration = int((time.time() - start_exec) * 1000)

                    # Hatasiz calisan SELECT sorgusunun yalnizca SQL sablonunu onbellege kaydet
                    # (Dinamik klasor taramasi yapildiysa veya belge ekli olmasina ragmen WHERE icermeyen genel sorguysa KAYDETME)
                    is_unfiltered_doc_query = (
                        cache_file_name != "NONE"
                        and "WHERE" not in (generated_sql or "").upper()
                    )
                    if not cache_hit and not skip_semantic_cache and not is_unfiltered_doc_query:
                        semantic_cache.save_to_cache(
                            effective_prompt,
                            generated_sql,
                            cache_db_id,
                            dialect,
                            cache_user_role,
                            file_name=cache_file_name,
                            file_hash=cache_file_hash,
                        )
                        if eng_query and eng_query.strip().lower() != effective_prompt.strip().lower():
                            semantic_cache.save_to_cache(
                                eng_query,
                                generated_sql,
                                cache_db_id,
                                dialect,
                                cache_user_role,
                                file_name=cache_file_name,
                                file_hash=cache_file_hash,
                            )
                    
                    chart_data = None
                    if not df.empty:
                        chart_data = generate_chart_logic(df, eng_query)
                    for col in df.select_dtypes(include=['datetime64', 'datetime']).columns:
                        df[col] = df[col].dt.strftime('%Y-%m-%d %H:%M:%S')
                    
                    # Kullanici sonucu dosya olarak kaydetmek/export etmek istediyse Filesystem MCP write_file ile yaz
                    generated_files = []
                    if mcp_export_file and "filesystem" in mcp_orchestrator.servers:
                        try:
                            sandbox_root = mcp_orchestrator.servers["filesystem"]["sandbox_root"]
                            out_path = os.path.join(sandbox_root, mcp_export_file)
                            ext = os.path.splitext(mcp_export_file)[1].lower()
                            if ext == ".json":
                                file_body = df.to_json(orient="records", force_ascii=False, indent=2)
                            elif ext == ".csv":
                                file_body = df.to_csv(index=False)
                            else:
                                file_body = df.to_string(index=False) if not df.empty else "(0 rows)"
                            mcp_orchestrator.call_tool(
                                "filesystem",
                                "write_file",
                                {"path": out_path, "content": file_body},
                                user_role=cache_user_role,
                            )
                            generated_files.append(mcp_export_file)
                            print(f"[MCP-Export] Rapor dosyasi olusturuldu: {mcp_export_file}")
                        except Exception as exp_err:
                            print(f"[MCP-Export] Dosya yazma hatasi ({mcp_export_file}): {exp_err}")

                    # Kullanici sonucu anlik olarak e-posta ile gondermek istediyse:
                    # Human-in-the-Loop (HITL) Onay Karti + PII Gizlilik Kalkanı taramasi hazirla (otomatik gonderme!)
                    pending_email_approval = None
                    email_delivery_note = ""
                    if mcp_email_delivery and "email" in mcp_orchestrator.servers:
                        try:
                            from agents.privacy_shield import PiiPrivacyShield

                            sandbox_root = mcp_orchestrator.servers["email"]["sandbox_root"]
                            os.makedirs(sandbox_root, exist_ok=True)
                            fmt = (mcp_email_delivery.get("format") or "xlsx").lower()
                            stamp = time.strftime("%Y%m%d_%H%M%S")
                            att_name = f"aidb_report_{stamp}.{fmt}"
                            att_path = os.path.join(sandbox_root, att_name)
                            if fmt == "csv":
                                df.to_csv(att_path, index=False, encoding="utf-8-sig")
                            elif fmt == "json":
                                with open(att_path, "w", encoding="utf-8") as jf:
                                    jf.write(df.to_json(orient="records", force_ascii=False, indent=2))
                            else:
                                df.to_excel(att_path, index=False)
                            if att_name not in generated_files:
                                generated_files.append(att_name)

                            recipient = mcp_email_delivery["recipient"]
                            subject = f"{mcp_email_delivery.get('subject') or 'AIDB Report'} ({len(df)} {'rows' if is_en else 'satır'})"
                            raw_body = (
                                f"Hello,\n\nAttached is the requested AIDB analysis report ({att_name}, {len(df)} rows).\n\nQuery:\n{generated_sql}"
                                if is_en
                                else f"Merhaba,\n\nTalep edilen AIDB analiz raporu ekte yer almaktadır ({att_name}, {len(df)} satır).\n\nSorgu:\n{generated_sql}"
                            )

                            # PII Gizlilik Kalkani taramasi (TCKN, IBAN, Telefon, E-posta, hassas sutunlar)
                            shield = PiiPrivacyShield()
                            try:
                                sample_records = df.head(200).to_dict(orient="records") if not df.empty else []
                                shield.mask_rows(sample_records)
                                masked_body = shield.mask_text(raw_body)
                                pii_types = sorted(shield._counters.keys())
                                pii_count = len(shield._placeholder_to_real)
                            finally:
                                shield.clear()

                            pending_email_approval = {
                                "recipient": recipient,
                                "subject": subject,
                                "body": masked_body if pii_count > 0 else raw_body,
                                "attachmentName": att_name,
                                "exportFormat": fmt.upper(),
                                "rowCount": int(len(df)),
                                "piiWarning": pii_count > 0,
                                "piiCount": pii_count,
                                "piiDetectedTypes": pii_types,
                                "maskPiiDefault": True,
                            }
                            email_delivery_note = (
                                f"\n\nEmail draft prepared for {recipient} ({att_name}). Please review and confirm on the Email Approval Card below before sending."
                                if is_en
                                else f"\n\n{recipient} adresi için e-posta taslağı hazırlandı ({att_name}). Gönderim öncesi aşağıdaki E-posta Onay Kartını inceleyip onaylayın."
                            )
                        except Exception as mail_err:
                            print(f"[MCP-Email] E-posta taslagi hazirlama hatasi: {mail_err}")
                            email_delivery_note = (
                                f"\n\nFailed to prepare email draft: {mail_err}"
                                if is_en
                                else f"\n\nE-posta taslağı hazırlanamadı: {mail_err}"
                            )

                    fallback_answer = random.choice(ANSWERS_POOL_EN if is_en else ANSWERS_POOL)
                    # Sorgu canli DB'de basariyla calistiysa sahte dogrulama hatasi metnini gosterme
                    if analyst_report and (
                        analyst_report.startswith("Sorgu doğrulama başarısız oldu")
                        or analyst_report.startswith("Query validation failed")
                    ):
                        analyst_report = ""
                    final_answer_text = analyst_report if analyst_report else fallback_answer
                    if generated_files:
                        saved_names = ", ".join(generated_files)
                        suffix = (
                            f"\n\nReport file saved: {saved_names}"
                            if is_en
                            else f"\n\nRapor dosyası oluşturuldu: {saved_names}"
                        )
                        final_answer_text = f"{final_answer_text}{suffix}"
                    if email_delivery_note:
                        final_answer_text = f"{final_answer_text}{email_delivery_note}"
                    total_duration = int((time.time() - total_start) * 1000)
                    followup_suggestions = build_followup_suggestions(df, generated_sql, language=language, max_items=3)
                    final_response.update({
                        "status": "SUCCESS", "resultData": df.to_dict(orient="records"),
                        "chart": chart_data, 
                        "answer": final_answer_text,
                        "executionTime": exec_duration,
                        "totalTime": total_duration,
                        "cache_hit": cache_hit,
                        "generatedFiles": generated_files,
                        "followUpSuggestions": followup_suggestions,
                        "rewrittenPrompt": effective_prompt if is_followup_query else "",
                        "pendingEmailApproval": pending_email_approval,
                    })

                # B) DML/DDL veya UNKNOWN Sorgusu (Tam Yetkili Kullanıcılar İçin)
                elif (sql_type in ["DML", "DDL", "UNKNOWN"]) and user_can_modify:
                    final_response.update({
                        "status": "AWAITING_APPROVAL",
                        "answer": (
                            "Critical operation request received. This command will modify the database. Please review and approve the SQL code."
                            if is_en
                            else "Kritik işlem talebi alındı. Bu komut veritabanını değiştirecektir. Lütfen SQL kodunu inceleyip onaylayın."
                        )
                    })

                # C) Yetki Yoksa Direkt Reddet
                else:
                    final_response.update({
                        "status": "ERROR",
                        "errorMessage": (
                            f"Permission denied: This operation aims to make permanent changes ({sql_type}) to the database. You only have read access."
                            if is_en
                            else f"Yetki reddedildi: Bu işlem veritabanı üzerinde kalıcı değişiklik ({sql_type}) yapmayı amaçlamaktadır. Sadece okuma yetkiniz bulunmaktadır."
                        )
                    })
                
                if is_request_cancelled(request_id):
                    print(f"[Worker] Yanıt yayınlanmadan önce istek iptal edildi: {request_id}")
                    return

                final_response.update({
                    "connectionUrl": new_conn_str,
                    "dbId": raw_payload.get("dbId"),
                    "allowDdl": user_can_modify,
                    "rawPrompt": user_prompt
                })
                r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))
            except Exception as e:
                print(f"[Worker Inner Error] QUERY error: {str(e)}")
                traceback.print_exc()
                friendly_err = format_user_friendly_db_error(str(e), language)
                final_response.update({"status": "ERROR", "errorMessage": friendly_err, "connectionUrl": new_conn_str})
                r.publish(RESPONSE_CHANNEL, json.dumps(final_response, default=str))

    except Exception as e:
        print(f"[KRİTİK HATA]: {str(e)}")
        print(f"DEBUG Payload: {raw_payload if 'raw_payload' in locals() else 'Payload okunamadı'}")
        traceback.print_exc()

def main():
    max_workers = int(os.environ.get("AIDB_WORKER_THREADS", "4"))
    print(f"[*] AIDB Worker Aktif. Dinamik Bağlantı ve Çoklu İş Parçacığı Modu Devrede (ThreadPool={max_workers}).")
    # MCP araclarini ChromaDB 'mcp_tools' koleksiyonuna arka planda indeksle
    mcp_init_thread = threading.Thread(target=mcp_orchestrator.initialize, kwargs={"live_discover": True}, daemon=True)
    mcp_init_thread.start()
    cancel_thread = threading.Thread(target=_listen_cancellations, daemon=True)
    cancel_thread.start()
    p = r.pubsub()
    p.subscribe(REQUEST_CHANNEL)
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        for message in p.listen():
            if message['type'] == 'message':
                executor.submit(handle_request, message)

if __name__ == "__main__":
    main()