import asyncio
import base64
from collections import deque
import json
import mimetypes
import os
import re
import threading
import time
import urllib.error
import urllib.request
import ollama
from autogen_ext.models.ollama import OllamaChatCompletionClient
from autogen_ext.models.openai import OpenAIChatCompletionClient

DEFAULT_BASE_URLS = {
    "ollama": "http://localhost:11434",
    "openai": "https://api.openai.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/",
    "groq": "https://api.groq.com/openai/v1",
}

# Gemini Free Tier 15 RPM limitini asmamak icin guvenli kayan pencere (sliding window) hiz sinirlayici
DEFAULT_GEMINI_RPM_LIMIT = int(os.environ.get("AIDB_GEMINI_RPM_LIMIT", "14"))


def is_gemini_endpoint(provider: str, base_url: str = "") -> bool:
    return (provider or "").strip().lower() == "gemini" or "generativelanguage.googleapis.com" in (base_url or "").lower()


def _extract_retry_delay_seconds(err: Exception, default_sec: float = 5.0) -> float:
    msg = str(err or "")
    for pat in (r"Please retry in\s+([0-9]+(?:\.[0-9]+)?)s", r"retryDelay['\"]?\s*:\s*['\"]?([0-9]+(?:\.[0-9]+)?)s"):
        m = re.search(pat, msg, re.IGNORECASE)
        if m:
            try:
                return min(max(float(m.group(1)) + 0.5, 1.0), 35.0)
            except ValueError:
                pass
    return default_sec


def _is_rate_limit_error(err: Exception) -> bool:
    if err is None:
        return False
    if err.__class__.__name__ == "RateLimitError":
        return True
    if isinstance(err, urllib.error.HTTPError) and err.code == 429:
        return True
    msg = str(err).lower()
    return "429" in msg or "rate_limit" in msg or "resource_exhausted" in msg or "quota exceeded" in msg


class SlidingWindowRateLimiter:
    """Thread-safe ve async-uyumlu kayan pencere (60s) RPM hiz sinirlayici."""

    def __init__(self, max_requests: int = DEFAULT_GEMINI_RPM_LIMIT, window_seconds: float = 60.0):
        self.max_requests = max(0, int(max_requests))
        self.window_seconds = float(window_seconds)
        self._timestamps = deque()
        self._lock = threading.Lock()

    def _reserve_or_wait_time(self) -> float:
        if self.max_requests <= 0:
            return 0.0
        now = time.monotonic()
        with self._lock:
            cutoff = now - self.window_seconds
            while self._timestamps and self._timestamps[0] <= cutoff:
                self._timestamps.popleft()
            if len(self._timestamps) < self.max_requests:
                self._timestamps.append(now)
                return 0.0
            oldest = self._timestamps[0]
            return max(0.05, (oldest + self.window_seconds) - now + 0.05)

    def acquire_sync(self) -> None:
        while True:
            wait = self._reserve_or_wait_time()
            if wait <= 0.0:
                return
            print(f"[LLMFactory] Gemini RPM limiti ({self.max_requests}/dk) koruma beklemesi: {wait:.2f}s...")
            time.sleep(wait)

    async def acquire_async(self, cancellation_token=None) -> None:
        while True:
            if cancellation_token is not None and cancellation_token.is_cancelled():
                return
            wait = self._reserve_or_wait_time()
            if wait <= 0.0:
                return
            print(f"[LLMFactory] Gemini RPM limiti ({self.max_requests}/dk) koruma beklemesi: {wait:.2f}s...")
            await asyncio.sleep(wait)


GEMINI_RATE_LIMITER = SlidingWindowRateLimiter(max_requests=DEFAULT_GEMINI_RPM_LIMIT, window_seconds=60.0)


class RateLimitedOpenAIChatCompletionClient(OpenAIChatCompletionClient):
    """Gemini gibi RPM sinirli bulut API'leri icin kayan pencere + 429 retry destekli AutoGen istemcisi."""

    def __init__(self, *args, rate_limiter: SlidingWindowRateLimiter = None, max_429_retries: int = 2, **kwargs):
        self._rate_limiter = rate_limiter
        self._max_429_retries = max(0, int(max_429_retries))
        super().__init__(*args, **kwargs)

    async def create(
        self,
        messages,
        *,
        tools=(),
        tool_choice="auto",
        json_output=None,
        extra_create_args=None,
        cancellation_token=None,
    ):
        for attempt in range(self._max_429_retries + 1):
            if self._rate_limiter is not None:
                await self._rate_limiter.acquire_async(cancellation_token=cancellation_token)
            try:
                return await super().create(
                    messages,
                    tools=tools,
                    tool_choice=tool_choice,
                    json_output=json_output,
                    extra_create_args=dict(extra_create_args or {}),
                    cancellation_token=cancellation_token,
                )
            except Exception as err:
                if (
                    attempt < self._max_429_retries
                    and (cancellation_token is None or not cancellation_token.is_cancelled())
                    and _is_rate_limit_error(err)
                ):
                    delay = _extract_retry_delay_seconds(err)
                    print(f"[LLMFactory] HTTP 429 algilandi (deneme {attempt + 1}/{self._max_429_retries}), {delay:.1f}s bekleniyor...")
                    await asyncio.sleep(delay)
                    continue
                raise

    async def create_stream(
        self,
        messages,
        *,
        tools=(),
        tool_choice="auto",
        json_output=None,
        extra_create_args=None,
        cancellation_token=None,
    ):
        for attempt in range(self._max_429_retries + 1):
            if self._rate_limiter is not None:
                await self._rate_limiter.acquire_async(cancellation_token=cancellation_token)
            yielded_any = False
            try:
                async for chunk in super().create_stream(
                    messages,
                    tools=tools,
                    tool_choice=tool_choice,
                    json_output=json_output,
                    extra_create_args=dict(extra_create_args or {}),
                    cancellation_token=cancellation_token,
                ):
                    yielded_any = True
                    yield chunk
                return
            except Exception as err:
                if (
                    not yielded_any
                    and attempt < self._max_429_retries
                    and (cancellation_token is None or not cancellation_token.is_cancelled())
                    and _is_rate_limit_error(err)
                ):
                    delay = _extract_retry_delay_seconds(err)
                    print(f"[LLMFactory] Stream HTTP 429 algilandi (deneme {attempt + 1}/{self._max_429_retries}), {delay:.1f}s bekleniyor...")
                    await asyncio.sleep(delay)
                    continue
                raise

# 6 GB VRAM (RTX 4050) donanimi icin guvenli varsayilan Ollama secenekleri
# VRAM tasmasini ve 0xc0000409 CUDA cokmesini onlemek icin num_ctx ve num_gpu sinirlanir.
DEFAULT_OLLAMA_OPTIONS = {
    "num_ctx": 4096,
    "num_gpu": 20,
}


def is_ollama_cuda_or_response_error(err: Exception) -> bool:
    """CUDA bellek/surucu cokmesi (0xc0000409 vb.) veya Ollama ResponseError hatalarini tespit eder."""
    if err is None:
        return False
    response_error_cls = getattr(ollama, "ResponseError", None)
    if response_error_cls is not None and isinstance(err, response_error_cls):
        return True
    if err.__class__.__name__ == "ResponseError":
        return True
    msg = str(err).lower()
    markers = (
        "cuda",
        "0xc0000409",
        "responseerror",
        "llama-server",
        "status code: 500",
        "out of memory",
        "cublas",
        "vram",
    )
    return any(m in msg for m in markers)


class ResilientOllamaChatCompletionClient(OllamaChatCompletionClient):
    """
    6 GB VRAM dostu varsayilan Ollama secenekleri (num_ctx=4096, num_gpu=20) ile calisan
    ve AutoGen mesaj dongusunun herhangi bir turunda CUDA error / ResponseError olusursa
    o adimi otomatik olarak num_gpu=0 (CPU fallback) ile yeniden deneyen istemci.
    """

    def __init__(self, **kwargs):
        merged_options = {**DEFAULT_OLLAMA_OPTIONS, **dict(kwargs.get("options") or {})}
        kwargs["options"] = merged_options
        self._default_ollama_options = dict(merged_options)
        super().__init__(**kwargs)

    def _build_cpu_fallback_extra_args(self, extra_create_args: dict) -> dict:
        fallback_extra = dict(extra_create_args or {})
        merged_opts = {
            **self._default_ollama_options,
            **dict(fallback_extra.get("options") or {}),
            "num_gpu": 0,
        }
        fallback_extra["options"] = merged_opts
        return fallback_extra

    async def create(
        self,
        messages,
        *,
        tools=(),
        tool_choice="auto",
        json_output=None,
        extra_create_args=None,
        cancellation_token=None,
    ):
        extra_args = dict(extra_create_args or {})
        try:
            return await super().create(
                messages,
                tools=tools,
                tool_choice=tool_choice,
                json_output=json_output,
                extra_create_args=extra_args,
                cancellation_token=cancellation_token,
            )
        except Exception as err:
            if (
                (cancellation_token is None or not cancellation_token.is_cancelled())
                and is_ollama_cuda_or_response_error(err)
            ):
                print(
                    f"[LLMFactory] AutoGen turunda Ollama CUDA/ResponseError algilandi ({err}). "
                    "Bu adim num_gpu=0 (CPU fallback) ile otomatik yeniden deneniyor..."
                )
                fallback_extra = self._build_cpu_fallback_extra_args(extra_args)
                return await super().create(
                    messages,
                    tools=tools,
                    tool_choice=tool_choice,
                    json_output=json_output,
                    extra_create_args=fallback_extra,
                    cancellation_token=cancellation_token,
                )
            raise

    async def create_stream(
        self,
        messages,
        *,
        tools=(),
        tool_choice="auto",
        json_output=None,
        extra_create_args=None,
        cancellation_token=None,
    ):
        extra_args = dict(extra_create_args or {})
        yielded_any = False
        try:
            async for chunk in super().create_stream(
                messages,
                tools=tools,
                tool_choice=tool_choice,
                json_output=json_output,
                extra_create_args=extra_args,
                cancellation_token=cancellation_token,
            ):
                yielded_any = True
                yield chunk
            return
        except Exception as err:
            if (
                not yielded_any
                and (cancellation_token is None or not cancellation_token.is_cancelled())
                and is_ollama_cuda_or_response_error(err)
            ):
                print(
                    f"[LLMFactory] AutoGen stream turunda Ollama CUDA/ResponseError algilandi ({err}). "
                    "Bu adim num_gpu=0 (CPU fallback) ile otomatik yeniden deneniyor..."
                )
                fallback_extra = self._build_cpu_fallback_extra_args(extra_args)
                async for chunk in super().create_stream(
                    messages,
                    tools=tools,
                    tool_choice=tool_choice,
                    json_output=json_output,
                    extra_create_args=fallback_extra,
                    cancellation_token=cancellation_token,
                ):
                    yield chunk
                return
            raise

# Model bazli yetenek kaydi (Capability Registry)
MODEL_CAPABILITIES = {
    "gemini-2.5-flash": {"supports_native_vision": True},
    "gemini-2.5-pro": {"supports_native_vision": True},
    "gemini-2.0-flash": {"supports_native_vision": True},
    "gemini-1.5-pro": {"supports_native_vision": True},
    "gemini-1.5-flash": {"supports_native_vision": True},
    "gpt-4o": {"supports_native_vision": True},
    "gpt-4o-mini": {"supports_native_vision": True},
    "gpt-4.1": {"supports_native_vision": True},
    "gpt-4.1-mini": {"supports_native_vision": True},
    "claude-3-5-sonnet": {"supports_native_vision": True},
    "claude-3-7-sonnet": {"supports_native_vision": True},
    "claude-sonnet-4": {"supports_native_vision": True},
    "qwen2.5-coder": {"supports_native_vision": False},
    "qwen2.5-coder:latest": {"supports_native_vision": False},
    "qwen2.5-coder:3b": {"supports_native_vision": False},
    "qwen2.5-coder:7b": {"supports_native_vision": False},
    "llama3": {"supports_native_vision": False},
    "deepseek-coder": {"supports_native_vision": False},
}


def resolve_native_vision_capability(provider: str, model: str, explicit_flag=None) -> bool:
    """
    Modelin dogrudan gorsel/PDF (multimodal) yetenegini yapilandirma bayragi
    veya yetenek kaydi uzerinden cozumler.
    """
    if isinstance(explicit_flag, bool):
        return explicit_flag
    m_key = (model or "").strip().lower()
    if m_key in MODEL_CAPABILITIES:
        return bool(MODEL_CAPABILITIES[m_key]["supports_native_vision"])
    # Tag'li model adi (orn. qwen2.5-coder:14b veya gemini-2.5-flash-preview)
    base_name = m_key.split(":")[0]
    if base_name in MODEL_CAPABILITIES:
        return bool(MODEL_CAPABILITIES[base_name]["supports_native_vision"])
    for registered_key, caps in MODEL_CAPABILITIES.items():
        if m_key.startswith(registered_key):
            return bool(caps["supports_native_vision"])
    return False


def normalize_llm_config(llm_config: dict | None = None) -> dict:
    cfg = llm_config or {}
    provider = (cfg.get("provider") or "ollama").strip().lower()
    model = (cfg.get("model") or cfg.get("modelName") or "qwen2.5-coder:latest").strip()
    base_url = (cfg.get("baseUrl") or cfg.get("base_url") or DEFAULT_BASE_URLS.get(provider, "")).strip()
    api_key = (cfg.get("apiKey") or cfg.get("api_key") or "").strip()
    if api_key and not api_key.isascii():
        raise ValueError(
            "API anahtarı geçersiz (ASCII dışı) karakter içeriyor. "
            "Lütfen Sistem Yönetim Merkezi > Yapay Zeka Model Yönetimi bölümünden geçerli bir API anahtarı girin."
        )
    explicit_vision = cfg.get("supports_native_vision")
    if explicit_vision is None:
        explicit_vision = cfg.get("supportsNativeVision")
    supports_native_vision = resolve_native_vision_capability(provider, model, explicit_vision)
    return {
        "provider": provider,
        "model": model,
        "baseUrl": base_url,
        "apiKey": api_key,
        "supports_native_vision": supports_native_vision,
    }


def create_autogen_model_client(llm_config: dict | None = None):
    """AutoGen v0.4+ için seçili sağlayıcıya (Ollama / OpenAI / Gemini / Groq / Custom) uygun istemci döner."""
    cfg = normalize_llm_config(llm_config)
    provider = cfg["provider"]
    model = cfg["model"]

    if provider == "ollama":
        custom_options = (llm_config or {}).get("options") if isinstance(llm_config, dict) else None
        merged_options = {**DEFAULT_OLLAMA_OPTIONS, **dict(custom_options or {})}
        kwargs = {
            "model": model,
            "options": merged_options,
        }
        if cfg["baseUrl"] and cfg["baseUrl"] != DEFAULT_BASE_URLS["ollama"]:
            kwargs["host"] = cfg["baseUrl"]
        return ResilientOllamaChatCompletionClient(**kwargs)

    # OpenAI, Gemini, Groq ve diğer OpenAI-uyumlu endpointler
    resolved_base_url = cfg["baseUrl"] or DEFAULT_BASE_URLS.get(provider, DEFAULT_BASE_URLS["openai"])
    client_cls = RateLimitedOpenAIChatCompletionClient if is_gemini_endpoint(provider, resolved_base_url) else OpenAIChatCompletionClient
    extra_kwargs = {"rate_limiter": GEMINI_RATE_LIMITER} if client_cls is RateLimitedOpenAIChatCompletionClient else {}
    return client_cls(
        model=model,
        api_key=cfg["apiKey"] or "EMPTY",
        base_url=resolved_base_url,
        model_info={
            "vision": cfg["supports_native_vision"],
            "function_calling": True,
            "json_output": True,
            "family": "unknown",
            "structured_output": True,
        },
        **extra_kwargs,
    )


def generate_fast_completion(system_prompt: str, user_prompt: str, llm_config: dict | None = None) -> str:
    """Hızlı mod için Ollama veya OpenAI-uyumlu /chat/completions çağrısı yapar."""
    cfg = normalize_llm_config(llm_config)
    provider = cfg["provider"]
    model = cfg["model"]

    if provider == "ollama":
        primary_options = {**DEFAULT_OLLAMA_OPTIONS, "temperature": 0.1}
        try:
            response = ollama.generate(
                model=model,
                system=system_prompt,
                prompt=user_prompt,
                options=primary_options,
            )
        except Exception as gpu_err:
            if is_ollama_cuda_or_response_error(gpu_err):
                print(f"[LLMFactory] Ollama GPU/CUDA hatası algılandı, CPU (num_gpu=0) ile tekrar deneniyor ({model})...")
                fallback_options = {**primary_options, "num_gpu": 0}
                response = ollama.generate(
                    model=model,
                    system=system_prompt,
                    prompt=user_prompt,
                    options=fallback_options,
                )
            else:
                raise gpu_err
        return response["response"].strip()

    base_url = (cfg["baseUrl"] or DEFAULT_BASE_URLS.get(provider, DEFAULT_BASE_URLS["openai"])).rstrip("/")
    endpoint = f"{base_url}/chat/completions"
    payload = json.dumps({
        "model": model,
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }).encode("utf-8")

    headers = {"Content-Type": "application/json"}
    if cfg["apiKey"]:
        headers["Authorization"] = f"Bearer {cfg['apiKey']}"

    req = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
    use_gemini_limiter = is_gemini_endpoint(provider, base_url)
    for attempt in range(3):
        if use_gemini_limiter:
            GEMINI_RATE_LIMITER.acquire_sync()
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            return body["choices"][0]["message"]["content"].strip()
        except Exception as err:
            if use_gemini_limiter and attempt < 2 and _is_rate_limit_error(err):
                delay = _extract_retry_delay_seconds(err)
                print(f"[LLMFactory] Fast completion HTTP 429, {delay:.1f}s bekleniyor...")
                time.sleep(delay)
                continue
            raise


def generate_multimodal_completion(
    system_prompt: str,
    user_prompt: str,
    file_path: str,
    llm_config: dict | None = None,
) -> str:
    """
    supports_native_vision=True olan bulut multimodal modeller (Gemini 2.5 Flash, GPT-4o, Claude vb.)
    icin PDF veya gorsel dosyasini yerel OCR'a sokmadan dogrudan Base64 formatinda API'ye gonderir.
    """
    cfg = normalize_llm_config(llm_config)
    if not cfg["supports_native_vision"]:
        raise ValueError("Aktif model dogrudan gorsel/belge (supports_native_vision) desteklemiyor.")

    if not file_path or not os.path.isfile(file_path):
        raise FileNotFoundError(f"Multimodal islenecek dosya bulunamadi: {file_path}")

    mime_type, _ = mimetypes.guess_type(file_path)
    if not mime_type:
        ext = os.path.splitext(file_path)[1].lower()
        mime_type = {
            ".pdf": "application/pdf",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
        }.get(ext, "application/octet-stream")

    with open(file_path, "rb") as f:
        b64_data = base64.b64encode(f.read()).decode("ascii")
    data_uri = f"data:{mime_type};base64,{b64_data}"

    provider = cfg["provider"]
    model = cfg["model"]
    base_url = (cfg["baseUrl"] or DEFAULT_BASE_URLS.get(provider, DEFAULT_BASE_URLS["openai"])).rstrip("/")
    endpoint = f"{base_url}/chat/completions"

    payload = json.dumps({
        "model": model,
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_prompt},
                    {"type": "image_url", "image_url": {"url": data_uri}},
                ],
            },
        ],
    }).encode("utf-8")

    headers = {"Content-Type": "application/json"}
    if cfg["apiKey"]:
        headers["Authorization"] = f"Bearer {cfg['apiKey']}"

    req = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
    use_gemini_limiter = is_gemini_endpoint(provider, base_url)
    for attempt in range(3):
        if use_gemini_limiter:
            GEMINI_RATE_LIMITER.acquire_sync()
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            return body["choices"][0]["message"]["content"].strip()
        except Exception as err:
            if use_gemini_limiter and attempt < 2 and _is_rate_limit_error(err):
                delay = _extract_retry_delay_seconds(err)
                print(f"[LLMFactory] Multimodal HTTP 429, {delay:.1f}s bekleniyor...")
                time.sleep(delay)
                continue
            raise
