import os
from typing import Any, Dict, Optional

from agents.document_import.layout_extractor import DocumentLayoutExtractor
from agents.document_import.schema_mapper import SchemaDrivenDocumentMapper


class AdaptiveMultimodalDocumentRouter:
    """
    Aktif LLM yapilandirmasindaki 'supports_native_vision: bool' yetenek bayragina gore
    belge isleme yolunu dinamik olarak secen yonlendirici:
    - supports_native_vision=True  -> Yerel OCR bypass, ham dosya Base64 ile multimodal API'ye gider.
    - supports_native_vision=False -> Yerel OCR (PyMuPDF + RapidOCR) ile metin/Markdown cikarilir ve yerel modele verilir.
    """

    @classmethod
    def process_document_to_db(
        cls,
        file_path: str,
        schema_context: str,
        engine=None,
        dialect: str = "mssql",
        llm_config: Optional[dict] = None,
        user_query: str = "",
        language: str = "tr",
    ) -> Dict[str, Any]:
        from agents.llm_factory import normalize_llm_config
        cfg = normalize_llm_config(llm_config)

        if cfg["supports_native_vision"] and DocumentLayoutExtractor.is_visual_or_pdf(file_path):
            print(
                f"[AdaptiveMultimodalRouter] supports_native_vision=True ({cfg['provider']}/{cfg['model']}) -> "
                f"Yerel OCR bypass edildi, dogrudan multimodal API kullaniliyor: {os.path.basename(file_path)}"
            )
            return SchemaDrivenDocumentMapper.map_document_native_multimodal(
                file_path=file_path,
                schema_context=schema_context,
                engine=engine,
                dialect=dialect,
                llm_config=cfg,
                user_query=user_query,
                language=language,
            )

        print(
            f"[AdaptiveMultimodalRouter] supports_native_vision=False ({cfg['provider']}/{cfg['model']}) -> "
            f"Yerel Layout-Aware OCR (PyMuPDF/RapidOCR) devrede: {os.path.basename(file_path)}"
        )
        layout_res = DocumentLayoutExtractor.extract(file_path)
        return SchemaDrivenDocumentMapper.map_document_to_schema(
            layout_result=layout_res,
            schema_context=schema_context,
            engine=engine,
            dialect=dialect,
            llm_config=cfg,
            user_query=user_query,
            language=language,
        )
