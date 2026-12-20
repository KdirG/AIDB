import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse


LOCAL_PROVIDERS = {"ollama", "vllm", "lmstudio", "local"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "host.docker.internal", "::1"}
CLOUD_PROVIDERS = {"openai", "gemini", "groq", "anthropic", "openrouter", "azure", "mistral", "deepseek"}


def is_cloud_llm(llm_config: Optional[dict]) -> bool:
    """
    Aktif LLM yapilandirmasinin dis bulut API olup olmadigini belirler.
    Yerel modellerde (Ollama / Qwen2.5-Coder / vLLM / localhost) False doner ve
    PiiPrivacyShield katmani tamamen bypass edilir.
    """
    if not llm_config:
        return False
    provider = (llm_config.get("provider") or "ollama").strip().lower()
    if provider in LOCAL_PROVIDERS:
        return False

    base_url = (llm_config.get("baseUrl") or llm_config.get("base_url") or "").strip()
    if base_url:
        host = (urlparse(base_url).hostname or "").lower()
        if host in LOCAL_HOSTS:
            return False

    api_key = (llm_config.get("apiKey") or llm_config.get("api_key") or "").strip()
    return bool(api_key) or provider in CLOUD_PROVIDERS


class PiiPrivacyShield:
    """
    LLM Egress Privacy Shield (Mask & Re-hydrate).
    Yalnizca dis bulut LLM API'lerine giden veritabani sonuclarini maskeler,
    yanit dondugunde rehydrate() ile gercek degerleri geri yukler.
    Eslesme haritasi yalnizca ilgili istegin belleginde tutulur, asla loglanmaz
    veya veritabanina yazilmaz; istek bitiminde clear() ile bellekten silinir.
    """

    _IBAN_REGEX = re.compile(r"\bTR\d{2}(?:[\s-]?\d{4}){5}[\s-]?\d{2}\b", re.IGNORECASE)
    _EMAIL_REGEX = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
    _TCKN_CANDIDATE_REGEX = re.compile(r"(?<!\d)(\d{11})(?!\d)")
    _PHONE_TR_REGEX = re.compile(
        r"(?<!\d)(?:\+90|0090|0)?[\s.-]?\(?(?:5\d{2}|[2-4]\d{2})\)?[\s.-]?\d{3}[\s.-]?\d{2}[\s.-]?\d{2}(?!\d)"
    )
    _PHONE_INTL_REGEX = re.compile(
        r"(?<!\d)\+\d{1,3}[\s.-]?\(?\d{2,4}\)?[\s.-]?\d{3,4}[\s.-]?\d{2,4}(?!\d)"
    )

    _SENSITIVE_COLUMN_RULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
        ("TCKN", ("tckn", "tc_no", "tcno", "tc_kimlik", "kimlik_no", "kimlikno", "national_id", "ssn")),
        ("IBAN", ("iban", "bank_account", "hesap_no", "hesapno")),
        ("PHONE", ("telefon", "phone", "mobile", "cep_tel", "ceptel", "gsm", "fax")),
        ("EMAIL", ("email", "e_mail", "eposta", "e_posta", "mail")),
        ("VERGI_NO", ("vergi_no", "vergino", "vkn", "tax_no", "taxno", "tax_id")),
        ("PASSPORT", ("pasaport", "passport")),
        ("CARD", ("kredi_karti", "kart_no", "card_no", "credit_card")),
    )
    _EXACT_SENSITIVE_COLUMNS: Dict[str, str] = {
        "tc": "TCKN",
        "tel": "PHONE",
        "vkn": "VERGI_NO",
        "gsm": "PHONE",
    }

    def __init__(self):
        self._placeholder_to_real: Dict[str, str] = {}
        self._real_to_placeholder: Dict[str, str] = {}
        self._counters: Dict[str, int] = {}

    def __enter__(self) -> "PiiPrivacyShield":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.clear()

    @staticmethod
    def is_valid_tckn(value: str) -> bool:
        """11 haneli T.C. Kimlik Numarasi algoritma dogrulamasi."""
        if not value or not value.isdigit() or len(value) != 11 or value[0] == "0":
            return False
        digits = [int(ch) for ch in value]
        odd_sum = sum(digits[0:9:2])   # d1 + d3 + d5 + d7 + d9
        even_sum = sum(digits[1:8:2])  # d2 + d4 + d6 + d8
        d10 = ((odd_sum * 7) - even_sum) % 10
        if d10 != digits[9]:
            return False
        d11 = sum(digits[:10]) % 10
        return d11 == digits[10]

    @classmethod
    def classify_sensitive_column(cls, column_name: str) -> Optional[str]:
        if not column_name:
            return None
        norm = re.sub(r"[^a-z0-9_]", "_", column_name.strip().lower()).strip("_")
        if norm in cls._EXACT_SENSITIVE_COLUMNS:
            return cls._EXACT_SENSITIVE_COLUMNS[norm]
        tokens = set(t for t in norm.split("_") if t)
        if "tc" in tokens:
            return "TCKN"
        if "tel" in tokens:
            return "PHONE"
        for tag, keywords in cls._SENSITIVE_COLUMN_RULES:
            if any(kw in norm for kw in keywords):
                return tag
        return None

    def _register(self, category: str, real_value: str) -> str:
        if real_value in self._real_to_placeholder:
            return self._real_to_placeholder[real_value]
        idx = self._counters.get(category, 0) + 1
        self._counters[category] = idx
        placeholder = f"[{category}_{idx}]"
        self._real_to_placeholder[real_value] = placeholder
        self._placeholder_to_real[placeholder] = real_value
        return placeholder

    def mask_text(self, text: str) -> str:
        """Metin icindeki IBAN, E-posta, algoritma dogrulamali TCKN ve telefonlari maskeler."""
        if not text or not isinstance(text, str):
            return text

        masked = self._IBAN_REGEX.sub(lambda m: self._register("IBAN", m.group(0)), text)
        masked = self._EMAIL_REGEX.sub(lambda m: self._register("EMAIL", m.group(0)), masked)

        def _replace_tckn(match: re.Match) -> str:
            candidate = match.group(1)
            if self.is_valid_tckn(candidate):
                return self._register("TCKN", candidate)
            return candidate

        masked = self._TCKN_CANDIDATE_REGEX.sub(_replace_tckn, masked)
        masked = self._PHONE_TR_REGEX.sub(lambda m: self._register("PHONE", m.group(0)), masked)
        masked = self._PHONE_INTL_REGEX.sub(lambda m: self._register("PHONE", m.group(0)), masked)
        return masked

    def mask_rows(self, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Veritabanindan donen satirlari orijinal veriyi bozmadan kopyalayip maskeler.
        Hem hassas sutun adlarini (TC, IBAN, TEL, EMAIL, VERGI_NO vb.) hem de
        serbest metin icindeki PII degerlerini yakalar.
        """
        if not rows:
            return []

        masked_rows: List[Dict[str, Any]] = []
        for row in rows:
            masked_row: Dict[str, Any] = {}
            for col_name, value in row.items():
                if value is None:
                    masked_row[col_name] = None
                    continue

                col_tag = self.classify_sensitive_column(str(col_name))
                if col_tag is not None:
                    raw_str = str(value).strip()
                    if raw_str:
                        masked_row[col_name] = self._register(col_tag, raw_str)
                    else:
                        masked_row[col_name] = value
                elif isinstance(value, str):
                    masked_row[col_name] = self.mask_text(value)
                elif isinstance(value, int) and not isinstance(value, bool):
                    str_val = str(value)
                    if len(str_val) == 11 and self.is_valid_tckn(str_val):
                        masked_row[col_name] = self._register("TCKN", str_val)
                    else:
                        masked_row[col_name] = value
                else:
                    masked_row[col_name] = value
            masked_rows.append(masked_row)
        return masked_rows

    def rehydrate(self, text: str) -> str:
        """
        Dis LLM API yanitindaki [IBAN_1], [PHONE_1], [TCKN_1] vb. yer tutuculari
        bellekteki eslesme haritasini kullanarak gercek degerleriyle degistirir.
        """
        if not text or not self._placeholder_to_real:
            return text
        keys = sorted(self._placeholder_to_real.keys(), key=len, reverse=True)
        pattern = re.compile("|".join(re.escape(k) for k in keys))
        return pattern.sub(lambda m: self._placeholder_to_real[m.group(0)], text)

    @property
    def masked_count(self) -> int:
        return len(self._placeholder_to_real)

    def clear(self) -> None:
        """Eslesme haritasini bellekten tamamen temizler."""
        self._placeholder_to_real.clear()
        self._real_to_placeholder.clear()
        self._counters.clear()
