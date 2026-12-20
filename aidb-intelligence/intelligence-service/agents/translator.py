import os
import re

class TranslatorAgent: # İsmini mimariye uygun güncelledik
    def __init__(self):
        self.disabled = os.environ.get("DISABLE_LOCAL_TRANSLATOR", "false").lower() in ("1", "true", "yes")
        self.tr_en_model_name = "Helsinki-NLP/opus-mt-tc-big-tr-en"
        self.tr_en_tokenizer = None
        self.tr_en_model = None
        self.device = None
        if self.disabled:
            print("[Translator] DISABLE_LOCAL_TRANSLATOR=true -> Yerel PyTorch çeviri modeli devre dışı (hafif mod).")
            return
        import torch
        from transformers import AutoTokenizer, AutoModelForSeq2SeqLM
        self.device = torch.device("cpu")
        print(f"[{self.device}] Çeviri modeli yükleniyor...")
        try:
            # Önce yerel önbellekten internetsiz (offline-safe) yükle
            self.tr_en_tokenizer = AutoTokenizer.from_pretrained(self.tr_en_model_name, local_files_only=True)
            self.tr_en_model = AutoModelForSeq2SeqLM.from_pretrained(self.tr_en_model_name, local_files_only=True).to(self.device)
        except Exception:
            # Yerelde henüz indirilmemişse HuggingFace'ten indir
            self.tr_en_tokenizer = AutoTokenizer.from_pretrained(self.tr_en_model_name)
            self.tr_en_model = AutoModelForSeq2SeqLM.from_pretrained(self.tr_en_model_name).to(self.device)

    _ACTIVE_DOC_TAG_RE = re.compile(
        r"\[\s*(?:Aktif\s+Y[üu]klenen\s+Belge|Active\s+Uploaded\s+Document)\s*:\s*[^\]]+\]",
        re.IGNORECASE,
    )
    _FILENAME_RE = re.compile(
        r"(?<![A-Za-z0-9_.-])"
        r"([A-Za-z0-9ğüşöçıİĞÜŞÖÇ_.-]+\.(?:pdf|png|jpg|jpeg|csv|txt|json|xml|md|log|xlsx|xls))"
        r"(?![A-Za-z0-9_.-])",
        re.IGNORECASE,
    )

    def _extract_table_hint(self, text):
        pattern = r"(\w+)\s+tablo(sundaki|sunu|sunda|su|sundan|suna)"
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            table_name = match.group(1)
            return f" Use the table named '{table_name}'."
        return ""

    @classmethod
    def _protect_file_references(cls, text: str):
        """
        '[Aktif Yüklenen Belge: ...]' etiketlerini ve metin icindeki dosya adlarini
        (orn. sevk_irsaliyesi.pdf) ceviri oncesi koruma altina alir.
        """
        if not text:
            return "", [], {}

        preserved_tags = cls._ACTIVE_DOC_TAG_RE.findall(text)
        body = cls._ACTIVE_DOC_TAG_RE.sub("", text).strip()

        token_map = {}

        def _replace_filename(match):
            fname = match.group(1)
            for tok, existing in token_map.items():
                if existing == fname:
                    return tok
            token = f"FILETOKEN{len(token_map)}X"
            token_map[token] = fname
            return token

        protected_body = cls._FILENAME_RE.sub(_replace_filename, body)
        return protected_body, preserved_tags, token_map

    @staticmethod
    def _restore_file_references(translated_text: str, preserved_tags: list, token_map: dict) -> str:
        restored = translated_text or ""
        for token, fname in token_map.items():
            # Seq2Seq modeli token harf buyuklugunu veya bosluklarini degistirse bile yakala
            pattern = re.compile(re.escape(token), re.IGNORECASE)
            if pattern.search(restored):
                restored = pattern.sub(lambda _m, f=fname: f, restored)
            elif fname not in restored:
                restored = f"{restored} ({fname})".strip()

        if preserved_tags:
            tags_prefix = "\n".join(t.strip() for t in preserved_tags)
            restored = f"{tags_prefix}\n{restored}".strip() if restored else tags_prefix
        return restored

    def process(self, command_data):
        """Chain of Responsibility halkası"""
        raw_text = command_data.get("rawPrompt", "")
        if self.disabled or self.tr_en_model is None or self.tr_en_tokenizer is None:
            command_data["englishPrompt"] = raw_text
            return command_data
        print(f"[Translator] Çeviri başlatılıyor: {raw_text}")

        protected_body, preserved_tags, token_map = self._protect_file_references(raw_text)

        if protected_body:
            inputs = self.tr_en_tokenizer(protected_body, return_tensors="pt", padding=True).to(self.device)
            outputs = self.tr_en_model.generate(**inputs)
            translated = self.tr_en_tokenizer.decode(outputs[0], skip_special_tokens=True)

            # Helsinki-NLP modeli bilinmeyen isimlerde (Örn: Mertcan) bazen HTML tag'leri (örn: <a href="400">) üretebilir.
            # Bu tarz halüsinasyonları temizliyoruz.
            translated = re.sub(r'<[^>]+>', '', translated)
            translated = re.sub(r'\d+">', '', translated)
            translated = translated.replace('">', '')
        else:
            translated = ""

        restored = self._restore_file_references(translated, preserved_tags, token_map)
        hint = self._extract_table_hint(raw_text)
        final_prompt = restored + hint

        # Paketi güncelle ve bir sonraki halkaya iletmek üzere dön
        command_data["englishPrompt"] = final_prompt
        print(f"[Translator] Çeviri tamamlandı: {final_prompt}")
        return command_data