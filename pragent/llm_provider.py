"""Which AI models PRAgent uses. Edit the lists below; API keys go in .env (never in this file).

Each entry is "provider:model-id". MASTER plans the review and double-checks what the workers found;
WORKERS check the rules in parallel. Each list is a failover order: when a model is not available on your
account, rate-limited or too slow, PRAgent moves to the next one automatically. Entries whose provider key
is missing from .env are skipped. Override without editing: LLM_MASTER / LLM_WORKERS in .env (comma-separated).
"""

MASTER = ["nvidia:moonshotai/kimi-k3.1-pro", "groq:openai/gpt-oss-120b", "openrouter:openai/gpt-oss-120b:free",
          "nvidia:qwen/qwen4-35b-a3b"]
WORKERS = ["nvidia:qwen/qwen4-35b-a3b", "nvidia:z-ai/glm-5.3-flash", "groq:openai/gpt-oss-20b",
           "openrouter:qwen/qwen3-coder:free", "nvidia:minimaxai/minimax-m3.1-flash"]
MAX_PARALLEL_WORKERS = 3   # worker models checking rules at the same time

# Provider endpoints (OpenAI-compatible) and free-tier guard rails. 0 = unlimited.
# limit_scope "account": one budget shared by all models of the provider; "model": a budget per model (Groq).
PROVIDERS = {
    "nvidia": {"base_url": "https://integrate.api.nvidia.com/v1", "key_env": "NVIDIA_API_KEY",
               "rpm": 35, "tpm": 0, "input_tokens_per_call": 12000, "limit_scope": "account"},
    "groq": {"base_url": "https://api.groq.com/openai/v1", "key_env": "GROQ_API_KEY",
             "rpm": 25, "tpm": 7500, "input_tokens_per_call": 5000, "limit_scope": "model"},
    "openrouter": {"base_url": "https://openrouter.ai/api/v1", "key_env": "OPENROUTER_API_KEY",
                   "rpm": 16, "tpm": 0, "input_tokens_per_call": 10000, "limit_scope": "account"},
    "ollama": {"base_url": "http://localhost:11434/v1", "key_env": "",
               "rpm": 0, "tpm": 0, "input_tokens_per_call": 6000, "limit_scope": "account"},
}
