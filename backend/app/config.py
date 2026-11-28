from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    # --- chat model (answers questions) ---
    llm_provider: str = "groq"           # groq | gemini | cerebras | openrouter | openai | ollama
    llm_model: str = ""                  # empty = provider default (see CHAT_PRESETS in llm.py)
    llm_fallback_models: list[str] = []  # empty = provider default fallbacks
    llm_timeout_s: int = 90
    # Largest prompt (estimated tokens) sent in one request. Groq's free tier rejects any
    # request over 8,000 tokens/minute, so stay below that with room for the reply.
    # Raise it for paid tiers or providers with bigger limits.
    llm_max_request_tokens: int = 6000

    # --- embeddings (indexes code) ---
    embed_provider: str = "local"        # local (free, on your CPU) | gemini
    embed_model: str = ""                # empty = provider default
    embed_dim: int = 768                 # gemini only
    # Gemini free tier allows 30k embedding tokens/minute. 0 = no pacing (paid tier).
    embed_tokens_per_minute: int = 25_000

    # --- API keys (only the ones for the providers you use) ---
    groq_api_key: str = ""
    gemini_api_key: str = ""
    cerebras_api_key: str = ""
    openrouter_api_key: str = ""
    openai_api_key: str = ""
    ollama_base_url: str = "http://localhost:11434/v1"

    # --- app ---
    # Kept outside backend/ so cloned repos (full of .py files) never trigger uvicorn --reload.
    data_dir: Path = BACKEND_DIR.parent / "data"
    max_agent_steps: int = 12
    max_tool_output_chars: int = 5000    # keeps agent context small for free-tier token limits
    max_file_bytes: int = 500_000        # skip larger source files
    max_upload_mb: int = 100             # ZIP upload limit
    max_extracted_mb: int = 500          # ZIP bomb guard
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]


settings = Settings()
