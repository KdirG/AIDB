import hashlib
import re
import threading
from typing import Dict, Optional, Set


class SemanticCacheManager:
    """
    ChromaDB tabanli Semantic Caching katmani.
    Mevcut Vanna ChromaDB istemcisini kullanarak 'semantic_cache' adinda ayri bir
    koleksiyon yonetir. Yalnizca hatasiz calisan SELECT sorgularinin SQL sablonunu
    onbellekler; canli veritabanindan donen satirlari asla onbelleklemez.
    """

    COLLECTION_NAME = "semantic_cache"
    MAX_COSINE_DISTANCE = 0.03  # >= %97 kosinus benzerligi (False Positive onlemi)

    _STARTER_WORDS: Set[str] = {
        "list", "show", "get", "find", "select", "give", "fetch", "display",
        "count", "sum", "average", "avg", "top", "what", "which", "who",
        "how", "where", "when", "all", "total", "calculate", "return",
        "listele", "goster", "göster", "getir", "bul", "sec", "seç", "ver",
        "say", "topla", "ortalama", "en", "son", "ilk", "hangi", "kim",
        "kac", "kaç", "tum", "tüm", "butun", "bütün", "toplam", "hesapla",
        "bana", "lutfen", "lütfen",
    }

    _MONTH_ALIASES: Dict[str, str] = {
        "ocak": "m01", "january": "m01", "jan": "m01",
        "subat": "m02", "şubat": "m02", "february": "m02", "feb": "m02",
        "mart": "m03", "march": "m03", "mar": "m03",
        "nisan": "m04", "april": "m04", "apr": "m04",
        "mayis": "m05", "mayıs": "m05", "may": "m05",
        "haziran": "m06", "june": "m06", "jun": "m06",
        "temmuz": "m07", "july": "m07", "jul": "m07",
        "agustos": "m08", "ağustos": "m08", "august": "m08", "aug": "m08",
        "eylul": "m09", "eylül": "m09", "september": "m09", "sep": "m09",
        "ekim": "m10", "october": "m10", "oct": "m10",
        "kasim": "m11", "kasım": "m11", "november": "m11", "nov": "m11",
        "aralik": "m12", "aralık": "m12", "december": "m12", "dec": "m12",
    }

    _COUNTRY_ALIASES: Dict[str, str] = {
        "turkiye": "tr", "türkiye": "tr", "turkey": "tr",
        "almanya": "de", "germany": "de",
        "fransa": "fr", "france": "fr",
        "ingiltere": "gb", "england": "gb", "uk": "gb",
        "amerika": "us", "abd": "us", "usa": "us",
        "italya": "it", "italy": "it",
        "ispanya": "es", "spain": "es",
        "brezilya": "br", "brazil": "br",
        "kanada": "ca", "canada": "ca",
        "japonya": "jp", "japan": "jp",
        "cin": "cn", "çin": "cn", "china": "cn",
        "hollanda": "nl", "netherlands": "nl",
        "belcika": "be", "belçika": "be", "belgium": "be",
        "polonya": "pl", "poland": "pl",
        "avusturya": "at", "austria": "at",
        "isvec": "se", "isveç": "se", "sweden": "se",
        "norvec": "no", "norveç": "no", "norway": "no",
        "portekiz": "pt", "portugal": "pt",
        "hindistan": "in", "india": "in",
        "rusya": "ru", "russia": "ru",
        "meksika": "mx", "mexico": "mx",
        "arjantin": "ar", "argentina": "ar",
        "avustralya": "au", "australia": "au",
        "yunanistan": "gr", "greece": "gr",
        "isvicre": "ch", "isviçre": "ch", "switzerland": "ch",
    }

    def __init__(self, chroma_client, embedding_function=None, max_distance: float = MAX_COSINE_DISTANCE):
        self.chroma_client = chroma_client
        self.embedding_function = embedding_function
        self.max_distance = max_distance
        self._lock = threading.Lock()
        self.collection = self.chroma_client.get_or_create_collection(
            name=self.COLLECTION_NAME,
            embedding_function=self.embedding_function,
            metadata={"hnsw:space": "cosine"},
        )

    @staticmethod
    def _normalize_meta(db_id, dialect, user_role, file_name="NONE", file_hash="NONE"):
        norm_db_id = str(db_id if db_id is not None and str(db_id).strip() != "" else "default").strip()
        norm_dialect = str(dialect or "mssql").strip().lower()
        norm_role = str(user_role or "ROLE_USER").strip().upper()
        norm_file_name = str(file_name).strip() if file_name and str(file_name).strip() else "NONE"
        norm_file_hash = str(file_hash).strip() if file_hash and str(file_hash).strip() else "NONE"
        return norm_db_id, norm_dialect, norm_role, norm_file_name, norm_file_hash

    @staticmethod
    def _is_safe_select_sql(sql: str) -> bool:
        if not sql or not isinstance(sql, str):
            return False
        cleaned = re.sub(r"^\s*(?:--[^\n]*\n|\s)+", "", sql).strip().rstrip(";").strip()
        if not cleaned:
            return False
        # Coklu ifade (stacked queries) engelle
        without_strings = re.sub(r"'(?:''|[^'])*'", "''", cleaned)
        if ";" in without_strings:
            return False
        upper = without_strings.upper()
        if not upper.startswith("SELECT "):
            return False
        forbidden = (
            "INSERT ", "UPDATE ", "DELETE ", "DROP ", "ALTER ",
            "TRUNCATE ", "CREATE ", "MERGE ", "EXEC ", "EXECUTE ",
        )
        if any(tok in upper for tok in forbidden):
            return False
        return True

    @classmethod
    def extract_entities(cls, text: str) -> Dict[str, Set[str]]:
        """
        Sorudaki sayilari (yil, ID, limit vb.), tirnak ici degerleri,
        aylari, ulkeleri ve ozel isimleri cikarir.
        """
        if not text:
            return {"numbers": set(), "quoted": set(), "months": set(), "proper_nouns": set()}

        numbers = set(re.findall(r"\b\d+(?:[.,]\d+)?\b", text))
        quoted = {
            m.strip().lower()
            for m in re.findall(r"'([^']+)'|\"([^\"]+)\"", text)
            for m in m
            if m and m.strip()
        }

        months: Set[str] = set()
        proper_nouns: Set[str] = set()

        # Kelimeleri sirasiyla tara (ozel isimler ve Turkce kesme ekleri icin)
        tokens = re.findall(r"[A-Za-zÇĞİÖŞÜçğıöşü][A-Za-zÇĞİÖŞÜçğıöşü0-9_'’-]*", text)
        for idx, raw_tok in enumerate(tokens):
            base = re.split(r"['’]", raw_tok, maxsplit=1)[0]
            if not base:
                continue
            lower = base.lower()

            if lower in cls._MONTH_ALIASES:
                months.add(cls._MONTH_ALIASES[lower])
                continue

            if lower in cls._COUNTRY_ALIASES:
                proper_nouns.add(cls._COUNTRY_ALIASES[lower])
                continue

            # Kesme isareti ile ayrilmis ozel isimler (orn. Istanbul'da, Ali'nin)
            if ("'" in raw_tok or "’" in raw_tok) and len(base) >= 2:
                proper_nouns.add(lower)
                continue

            # Tamami buyuk harf kisaltma/kod (orn. VIP, EUR, SKU01)
            if len(base) >= 2 and base.isupper() and lower not in cls._STARTER_WORDS:
                proper_nouns.add(lower)
                continue

            # Buyuk harfle baslayan ozel isimler (cumle basi ilk kelime haric; ilk kelime zaten buyuk baslar)
            if idx > 0 and base[0].isupper() and len(base) >= 2:
                if lower not in cls._STARTER_WORDS:
                    proper_nouns.add(lower)

        return {
            "numbers": numbers,
            "quoted": quoted,
            "months": months,
            "proper_nouns": proper_nouns,
        }

    @classmethod
    def entities_match(cls, question_a: str, question_b: str) -> bool:
        ent_a = cls.extract_entities(question_a)
        ent_b = cls.extract_entities(question_b)
        return (
            ent_a["numbers"] == ent_b["numbers"]
            and ent_a["quoted"] == ent_b["quoted"]
            and ent_a["months"] == ent_b["months"]
            and ent_a["proper_nouns"] == ent_b["proper_nouns"]
        )

    def get_cached_sql(
        self,
        question: str,
        db_id,
        dialect: str,
        user_role: str,
        file_name: str = "NONE",
        file_hash: str = "NONE",
    ) -> Optional[str]:
        """
        Metadata filtresi (db_id, dialect, user_role, file_name, file_hash) ile
        semantic_cache koleksiyonunda arama yapar.
        Kosinus mesafesi <= 0.03 (benzerlik >= %97) VE sayi/ozel isimler birebir eslesirse
        onbellekteki SQL sorgusunu dondurur.
        """
        if not question or not question.strip():
            return None

        norm_db_id, norm_dialect, norm_role, norm_file_name, norm_file_hash = self._normalize_meta(
            db_id, dialect, user_role, file_name, file_hash
        )
        where_filter = {
            "$and": [
                {"db_id": norm_db_id},
                {"dialect": norm_dialect},
                {"user_role": norm_role},
                {"file_name": norm_file_name},
                {"file_hash": norm_file_hash},
            ]
        }

        try:
            with self._lock:
                total = self.collection.count()
                if total == 0:
                    return None
                n_results = min(3, total)
                res = self.collection.query(
                    query_texts=[question.strip()],
                    n_results=n_results,
                    where=where_filter,
                    include=["documents", "metadatas", "distances"],
                )

            docs = (res.get("documents") or [[]])[0]
            metas = (res.get("metadatas") or [[]])[0]
            dists = (res.get("distances") or [[]])[0]

            for doc, meta, dist in zip(docs, metas, dists):
                if dist is None or dist > self.max_distance:
                    continue
                if not self.entities_match(question, doc or ""):
                    continue
                cached_sql = (meta or {}).get("sql")
                if cached_sql and self._is_safe_select_sql(cached_sql):
                    print(
                        f"[SemanticCache] CACHE HIT (distance={dist:.4f}, db_id={norm_db_id}, "
                        f"dialect={norm_dialect}, role={norm_role}, file={norm_file_name})"
                    )
                    return cached_sql
            return None
        except Exception as e:
            print(f"[SemanticCache] Okuma uyarisi: {e}")
            return None

    def save_to_cache(
        self,
        question: str,
        sql: str,
        db_id,
        dialect: str,
        user_role: str,
        file_name: str = "NONE",
        file_hash: str = "NONE",
    ) -> bool:
        """
        Yalnizca SELECT ile baslayan ve veritabaninda hatasiz calismis sorgularin
        SQL sablonunu semantic_cache koleksiyonuna kaydeder (SHA-256 dosya parmak izi ile).
        UPDATE/DELETE/INSERT sorgularini kesinlikle kaydetmez.
        """
        if not question or not question.strip():
            return False
        if not self._is_safe_select_sql(sql):
            return False

        norm_q = question.strip()
        clean_sql = sql.strip().rstrip(";").strip()
        norm_db_id, norm_dialect, norm_role, norm_file_name, norm_file_hash = self._normalize_meta(
            db_id, dialect, user_role, file_name, file_hash
        )
        doc_id = hashlib.sha256(
            f"{norm_db_id}|{norm_dialect}|{norm_role}|{norm_file_name}|{norm_file_hash}|{norm_q.lower()}".encode("utf-8")
        ).hexdigest()

        metadata = {
            "db_id": norm_db_id,
            "dialect": norm_dialect,
            "user_role": norm_role,
            "file_name": norm_file_name,
            "file_hash": norm_file_hash,
            "sql": clean_sql,
        }

        try:
            with self._lock:
                self.collection.upsert(
                    ids=[doc_id],
                    documents=[norm_q],
                    metadatas=[metadata],
                )
            print(
                f"[SemanticCache] SQL onbellege kaydedildi (db_id={norm_db_id}, "
                f"dialect={norm_dialect}, role={norm_role}, file={norm_file_name})"
            )
            return True
        except Exception as e:
            print(f"[SemanticCache] Kayit uyarisi: {e}")
            return False

    def invalidate_by_file(self, file_name: str) -> int:
        """Belirtilen dosya adina (metadata veya soru metni) ait semantic_cache kayitlarini temizler."""
        target = (file_name or "").strip().lower()
        if not target:
            return 0
        try:
            with self._lock:
                all_items = self.collection.get(include=["metadatas", "documents"])
                ids = all_items.get("ids") or []
                metas = all_items.get("metadatas") or []
                docs = all_items.get("documents") or []
                to_delete = []
                for idx, doc_id in enumerate(ids):
                    meta = metas[idx] if idx < len(metas) and metas[idx] else {}
                    doc = docs[idx] if idx < len(docs) and docs[idx] else ""
                    meta_fname = str(meta.get("file_name", "")).strip().lower()
                    if target in meta_fname or target in str(doc).lower():
                        to_delete.append(doc_id)
                if to_delete:
                    self.collection.delete(ids=to_delete)
                    print(f"[SemanticCache] '{file_name}' icin {len(to_delete)} eski onbellek kaydi silindi.")
                return len(to_delete)
        except Exception as e:
            print(f"[SemanticCache] Onbellek temizleme uyarisi: {e}")
            return 0
