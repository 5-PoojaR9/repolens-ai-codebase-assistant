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

    # --- search ranking (see app/services/ranking.py and eval/README.md) ---
    search_ranker: str = "ltr"           # ltr (trained ML model) | ltr_ce (+ cross-encoder) | rerank | rrf
    rerank_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    rerank_candidates: int = 30          # how many hybrid-search results the reranker re-orders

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
    review_important_parts: int = 25     # "Find the bugs" reads the most important files: this many parts of ~150 lines
    max_tool_output_chars: int = 5000    # keeps agent context small for free-tier token limits
    max_file_bytes: int = 500_000        # skip larger source files
    max_upload_mb: int = 100             # ZIP upload limit
    max_extracted_mb: int = 500          # ZIP bomb guard
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]

    # --- accounts ---
    # Sign-up (and changing your email) only accepts addresses at these providers. Add your
    # company's domain to allow work emails. An empty list ([]) allows any domain.
    allowed_email_domains: list[str] = [
        "gmail.com", "yahoo.com", "outlook.com", "yahoo.co.in", "hotmail.com", "live.com",
        "icloud.com", "rediffmail.com", "protonmail.com", "proton.me",
    ]

    # --- password reset emails (optional; without SMTP_HOST the link is printed in the terminal) ---
    app_url: str = "http://localhost:5173"   # where the frontend runs; reset links point here
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    # Optional Brevo API key (xkeysib-...): lets the sign-up page say "this address doesn't exist"
    # when the code email bounces. Not the SMTP key.
    brevo_api_key: str = ""
    unverified_account_hours: int = 24   # never-verified sign-ups are deleted after this

    # --- hosting ---
    # Running generated tests executes uploaded code. On a public server (anyone can sign up and
    # import any repository) turn it off: CODE_EXECUTION_ENABLED=false.
    code_execution_enabled: bool = True
    # The Schema tab can open SQLite files and databases on this computer / its network. On a
    # public server that would let any visitor open the app's own data/app.db, so turn it off:
    # LOCAL_DATABASES_ENABLED=false allows only MySQL/PostgreSQL servers on the public internet.
    local_databases_enabled: bool = True
    # The built frontend (npm run build). When this folder exists, the backend serves the website
    # too, so the whole app runs as one server on one port (how the Docker image works).
    frontend_dist: Path = BACKEND_DIR.parent / "frontend" / "dist"


settings = Settings()
