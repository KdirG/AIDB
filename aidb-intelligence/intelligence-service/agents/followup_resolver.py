import re
from typing import Any, Dict, List, Optional

from agents.privacy_shield import PiiPrivacyShield, is_cloud_llm


_FOLLOWUP_PATTERNS_TR = [
    r"\b(bunlar\w*|onlar\w*|bunun|bunu|buna|bundan|şunlar\w*)\b",
    r"\b(bu\s+(sonuç\w*|kayıt\w*|liste\w*|tablo\w*|veri\w*|müşteri\w*|fatura\w*|ürün\w*|satır\w*))\b",
    r"\b(az\s+önce\w*|önceki|yukarıdaki|son\s+sorgu\w*)\b",
    r"\b(içinden|içinde|arasından|arasında|peki\s+ya|peki|bir\s+de|ayrıca|buna\s+ek)\b",
    r"^\s*(sadece|yalnızca|yalnizca|yalnız|şimdi|simdi|ilk\s+\d+|son\s+\d+|en\s+(yüksek|düşük|fazla|az|çok)|sırala|sirala|grupla|filtrele|toplamını|toplamini|sayısını|sayisini|ortalamasını|ortalamasini)\b",
]

_FOLLOWUP_PATTERNS_EN = [
    r"\b(these|those|them|their|theirs|from\s+that|of\s+those|among\s+them|from\s+above|previous\s+query|last\s+query|last\s+result\w*)\b",
    r"\b(this\s+(result\w*|list|table|data|set|query))\b",
    r"^\s*(only|just|now|also|what\s+about|how\s+about|instead|exclude|without|filter|sort|order\s+by|group\s+by|top\s+\d+|limit\s+\d+|break\s*down|by\s+\w+|for\s+\w+)\b",
    r"\b(update\s+them|delete\s+them|remove\s+them)\b",
]

_COMPILED_FOLLOWUP_PATTERNS = [
    re.compile(p, re.IGNORECASE | re.UNICODE)
    for p in (_FOLLOWUP_PATTERNS_TR + _FOLLOWUP_PATTERNS_EN)
]

_TAG_PATTERN = re.compile(r"\[Aktif\s+Yüklenen\s+Belge:[^\]]+\]", re.IGNORECASE)


def sanitize_history(history: Any, max_turns: int = 3) -> List[Dict[str, Any]]:
    """Keeps at most the last `max_turns` compact turns (prompt, generatedSql, columns, rowCount). Never keeps row data."""
    if not isinstance(history, list) or not history:
        return []
    cleaned: List[Dict[str, Any]] = []
    for item in history[-max_turns:]:
        if not isinstance(item, dict):
            continue
        prompt = str(item.get("prompt") or "").strip()[:500]
        sql = str(item.get("generatedSql") or item.get("sql") or "").strip()[:2000]
        if not prompt and not sql:
            continue
        cols_raw = item.get("columns")
        cols: List[str] = []
        if isinstance(cols_raw, list):
            for c in cols_raw[:25]:
                cs = str(c).strip()
                if cs:
                    cols.append(cs[:80])
        turn: Dict[str, Any] = {
            "prompt": prompt,
            "generatedSql": sql,
            "columns": cols,
        }
        if isinstance(item.get("rowCount"), (int, float)):
            turn["rowCount"] = int(item["rowCount"])
        cleaned.append(turn)
    return cleaned


def is_likely_followup(prompt: str, history: List[Dict[str, Any]]) -> bool:
    """Fast deterministic gate: returns False with 0ms overhead when prompt is standalone or history is empty."""
    if not prompt or not history:
        return False
    stripped = _TAG_PATTERN.sub("", prompt).strip()
    if not stripped:
        return False

    for pat in _COMPILED_FOLLOWUP_PATTERNS:
        if pat.search(stripped):
            return True

    # Very short fragment (<= 4 words) without an explicit SQL verb often refines the previous query
    words = re.findall(r"\w+", stripped, flags=re.UNICODE)
    if 1 <= len(words) <= 4:
        lower = stripped.lower()
        standalone_starters = (
            "select", "with", "show tables", "list all", "tüm ", "tum ",
            "bütün ", "butun ", "kaç ", "kac ", "how many", "what are",
        )
        if not any(lower.startswith(s) for s in standalone_starters):
            return True

    return False


def format_history_context(history: List[Dict[str, Any]]) -> str:
    """Formats compact prior turns for SQL_Expert_Agent prompt context."""
    if not history:
        return ""
    lines = ["CONVERSATION CONTEXT (PRIOR TURNS - MOST RECENT LAST):"]
    for idx, turn in enumerate(history, 1):
        lines.append(f"Turn {idx} User Question: {turn.get('prompt', '')}")
        if turn.get("generatedSql"):
            lines.append(f"Turn {idx} Executed SQL: {turn['generatedSql']}")
        if turn.get("columns"):
            lines.append(f"Turn {idx} Result Columns: {', '.join(turn['columns'])}")
    return "\n".join(lines)


def _extract_latest_sql(history: List[Dict[str, Any]]) -> str:
    for turn in reversed(history):
        sql = (turn.get("generatedSql") or "").strip()
        if sql:
            return sql
    return ""


def rewrite_followup_query(
    prompt: str,
    history: Any,
    llm_config: Optional[Dict[str, Any]] = None,
    language: str = "tr",
) -> Dict[str, Any]:
    """
    Resolves a follow-up question into a self-contained standalone question using prior turn context.
    Returns:
        {
            "is_followup": bool,
            "standalone_prompt": str,
            "previous_sql": str,
            "history_context": str,
        }
    """
    clean_history = sanitize_history(history, max_turns=3)
    if not is_likely_followup(prompt, clean_history):
        return {
            "is_followup": False,
            "standalone_prompt": prompt,
            "previous_sql": "",
            "history_context": "",
        }

    previous_sql = _extract_latest_sql(clean_history)
    history_context = format_history_context(clean_history)
    preserved_tags = _TAG_PATTERN.findall(prompt or "")
    body_prompt = _TAG_PATTERN.sub("", prompt or "").strip()

    is_en = (language or "tr").lower() == "en"
    lang_label = "English" if is_en else "Turkish"

    system_msg = (
        f"You rewrite follow-up database questions into a single self-contained standalone question in {lang_label}. "
        "Focus on the MOST RECENT prior turn and ignore unrelated older turns. "
        "Preserve all numbers, dates, IDs, quoted names, and filters from the most recent prior turn and the new follow-up. "
        "NEVER invent new filters, amounts, dates, or column conditions that were not explicitly stated by the user. "
        "Do NOT write SQL. Do NOT add explanations, bullets, or quotes. Output ONLY the rewritten standalone question."
    )
    user_msg = (
        f"{history_context}\n\n"
        f"New Follow-Up Request: {body_prompt}\n\n"
        f"Rewritten Standalone Question ({lang_label}):"
    )

    rewritten = ""
    shield = PiiPrivacyShield() if is_cloud_llm(llm_config) else None
    try:
        from agents.llm_factory import generate_fast_completion

        masked_user_msg = shield.mask_text(user_msg) if shield else user_msg
        raw_out = generate_fast_completion(
            system_prompt=system_msg,
            user_prompt=masked_user_msg,
            llm_config=llm_config,
        )
        if raw_out:
            candidate = shield.rehydrate(raw_out) if shield else raw_out
            candidate = candidate.strip().strip('"').strip("'").strip()
            # Guard against accidental SQL or multi-line chatter
            first_line = next((ln.strip() for ln in candidate.splitlines() if ln.strip()), "")
            if first_line and not re.match(r"^(SELECT|UPDATE|DELETE|INSERT|WITH)\b", first_line, re.IGNORECASE):
                rewritten = first_line
    except Exception as exc:
        print(f"[FollowUpResolver] LLM rewrite failed, using deterministic fallback: {exc}")
    finally:
        if shield is not None:
            shield.clear()

    if not rewritten:
        last_prompt = (clean_history[-1].get("prompt") or "").strip()
        rewritten = f"{last_prompt} ({body_prompt})" if last_prompt else body_prompt

    if preserved_tags:
        tag_prefix = " ".join(preserved_tags)
        if tag_prefix not in rewritten:
            rewritten = f"{tag_prefix} {rewritten}".strip()

    return {
        "is_followup": True,
        "standalone_prompt": rewritten,
        "previous_sql": previous_sql,
        "history_context": history_context,
    }


def _is_id_column(col_name: str) -> bool:
    low = (col_name or "").strip().lower()
    return low == "id" or low.endswith("_id") or low.endswith("id")


def build_followup_suggestions(
    df: Any,
    generated_sql: str = "",
    language: str = "tr",
    max_items: int = 3,
) -> List[Dict[str, str]]:
    """
    Deterministically generates up to `max_items` clickable follow-up suggestions
    based on the returned DataFrame's columns and shape (0ms, no extra LLM call).
    """
    if df is None or getattr(df, "empty", True):
        return []
    try:
        row_count = len(df)
        cols = [str(c) for c in list(df.columns)]
    except Exception:
        return []
    if not cols or row_count < 2:
        return []

    is_en = (language or "tr").lower() == "en"
    sql_upper = (generated_sql or "").upper()
    suggestions: List[Dict[str, str]] = []

    numeric_cols: List[str] = []
    date_cols: List[str] = []
    cat_cols: List[str] = []

    for col in cols:
        if _is_id_column(col):
            continue
        series = df[col]
        dtype_str = str(getattr(series, "dtype", "")).lower()
        col_low = col.lower()
        if "date" in dtype_str or "time" in dtype_str or any(k in col_low for k in ("date", "tarih", "created", "year", "yil")):
            date_cols.append(col)
        elif any(k in dtype_str for k in ("int", "float", "decimal", "number")):
            numeric_cols.append(col)
        else:
            try:
                nunique = int(series.dropna().nunique())
                if 2 <= nunique <= min(30, max(2, row_count - 1)):
                    cat_cols.append(col)
            except Exception:
                pass

    # 1. Top 5 by primary numeric metric (if more than 5 rows)
    if numeric_cols and row_count > 5:
        metric = numeric_cols[0]
        if is_en:
            suggestions.append({
                "label": f"Top 5 by {metric}",
                "prompt": f"From these results, show only the top 5 rows ordered by {metric} descending",
            })
        else:
            suggestions.append({
                "label": f"{metric} en yüksek 5",
                "prompt": f"Bu sonuçlar arasından {metric} değerine göre en yüksek ilk 5 kaydı getir",
            })

    # 2. Group by categorical column (if not already grouped)
    if cat_cols and "GROUP BY" not in sql_upper:
        cat = cat_cols[0]
        if is_en:
            suggestions.append({
                "label": f"Group by {cat}",
                "prompt": f"Group these results by {cat} and show the count per group",
            })
        else:
            suggestions.append({
                "label": f"{cat} bazında grupla",
                "prompt": f"Bu sonuçları {cat} alanına göre grupla ve her gruptaki kayıt sayısını göster",
            })

    # 3. Period breakdown by date column
    if date_cols and len(suggestions) < max_items:
        dcol = date_cols[0]
        if is_en:
            suggestions.append({
                "label": f"Breakdown by {dcol}",
                "prompt": f"Summarize these results by year and month using {dcol}",
            })
        else:
            suggestions.append({
                "label": f"{dcol} dönem özeti",
                "prompt": f"Bu sonuçları {dcol} alanına göre yıl ve ay bazında özetle",
            })

    # 4. Aggregate stats on numeric column
    if numeric_cols and len(suggestions) < max_items:
        metric = numeric_cols[0]
        if is_en:
            suggestions.append({
                "label": f"Total & average {metric}",
                "prompt": f"Calculate the total, average, minimum, and maximum of {metric} for these results",
            })
        else:
            suggestions.append({
                "label": f"{metric} toplam ve ortalama",
                "prompt": f"Bu sonuçlar için {metric} toplam, ortalama, en düşük ve en yüksek değerlerini hesapla",
            })

    return suggestions[:max_items]
