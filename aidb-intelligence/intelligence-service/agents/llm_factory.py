import json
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
    return {
        "provider": provider,
        "model": model,
        "baseUrl": base_url,
        "apiKey": api_key,
    }


def create_autogen_model_client(llm_config: dict | None = None):
    """AutoGen v0.4+ için seçili sağlayıcıya (Ollama / OpenAI / Gemini / Groq / Custom) uygun istemci döner."""
    cfg = normalize_llm_config(llm_config)
    provider = cfg["provider"]
    model = cfg["model"]

    if provider == "ollama":
        kwargs = {"model": model}
        if cfg["baseUrl"] and cfg["baseUrl"] != DEFAULT_BASE_URLS["ollama"]:
            kwargs["host"] = cfg["baseUrl"]
        return OllamaChatCompletionClient(**kwargs)

    # OpenAI, Gemini, Groq ve diğer OpenAI-uyumlu endpointler
    return OpenAIChatCompletionClient(
        model=model,
        api_key=cfg["apiKey"] or "EMPTY",
        base_url=cfg["baseUrl"] or DEFAULT_BASE_URLS.get(provider, DEFAULT_BASE_URLS["openai"]),
        model_info={
            "vision": False,
            "function_calling": True,
            "json_output": True,
            "family": "unknown",
            "structured_output": True,
        },
    )


def generate_fast_completion(system_prompt: str, user_prompt: str, llm_config: dict | None = None) -> str:
    """Hızlı mod için Ollama veya OpenAI-uyumlu /chat/completions çağrısı yapar."""
    cfg = normalize_llm_config(llm_config)
    provider = cfg["provider"]
    model = cfg["model"]

    if provider == "ollama":
        try:
            response = ollama.generate(
                model=model,
                system=system_prompt,
                prompt=user_prompt,
                options={"temperature": 0.1},
            )
        except Exception as gpu_err:
            if "CUDA" in str(gpu_err) or "500" in str(gpu_err) or "llama-server" in str(gpu_err):
                print(f"[LLMFactory] Ollama GPU/CUDA hatası algılandı, CPU (num_gpu=0) ile tekrar deneniyor ({model})...")
                response = ollama.generate(
                    model=model,
                    system=system_prompt,
                    prompt=user_prompt,
                    options={"temperature": 0.1, "num_gpu": 0},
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
    with urllib.request.urlopen(req, timeout=60) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return body["choices"][0]["message"]["content"].strip()
