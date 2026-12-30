"""Which AI models PRAgent uses. Edit the lists below. API keys are never configured here or in .env: each user
adds their own keys on the AI models page of the app.

Each entry is "provider:model-id". MASTER plans the review and double-checks what the workers found;
WORKERS check the rules in parallel. Each list is a failover order: when a model is not available on the user's
account, rate-limited or too slow, PRAgent moves to the next one automatically. Entries for providers the user has
no key for are skipped. Override without editing: LLM_MASTER / LLM_WORKERS environment variables (comma-separated).
Not sure which models a key can use? AI models page -> "Find working models" tries them and prints the lines.
"""

MASTER = ["freeai:auto/coding:free", "freeai:auto/reasoning:free", "freeai:cheaperinference/flint-v1.1",
          "groq:openai/gpt-oss-120b", "nvidia:nvidia/nemotron-3-ultra-550b-a55b", "openrouter:openai/gpt-oss-120b:free",
          "sambanova:gpt-oss-120b"]
WORKERS = ["freeai:auto/coding:free", "freeai:auto/reasoning:free", "freeai:cheaperinference/flint-v1.1",
           "groq:openai/gpt-oss-20b", "nvidia:nvidia/nemotron-3-ultra-550b-a55b", "groq:openai/gpt-oss-120b",
           "openrouter:qwen/qwen3-coder:free", "sambanova:gemma-4-31B-it"]
# FreeAI's "auto/...:free" routes pick an available free model for every request (also auto/chat:free).
# Other named FreeAI models: freeai:cheaperinference/nemotron-3.5-lightning-free,
# freeai:cheaperinference/beam-contributor (not cheaperinference/toolcall: it only does tool calls).
# Other models in NVIDIA's catalog: nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b, nvidia:qwen/qwen4-35b-a3b,
# nvidia:z-ai/glm-5.3-flash, nvidia:minimaxai/minimax-m3.1-flash (thinking models can be slow to start).
MAX_PARALLEL_WORKERS = 3   # worker models checking rules at the same time

# Provider endpoints (OpenAI-compatible) and free-tier guard rails. 0 = unlimited.
# limit_scope "account": one budget shared by all models of the provider; "model": a budget per model.
# max_concurrent: requests the provider accepts at the same time (FreeAI: 2 per account, no per-minute limit).
# first_token_seconds: how long to wait for the first word before failing over (default 45).
# request_seconds: how long one answer may take in total (default 120); slow thinking models need more.
# thinking_tokens: extra output budget for models that reason before answering (the reasoning counts as output;
# without it FreeAI's free models can spend the whole budget thinking and return an empty answer).
# SambaNova's free tier allows only 20 requests per model per DAY, so it is kept last as a reserve.
# name / description / signup_url / recommended describe the provider on the AI models page.
# dev_env: environment variable read ONLY by the developer evaluation CLI (python -m pragent.eval, live mode).
PROVIDERS = {
    "freeai": {"base_url": "https://www.freeai.com/api/v1", "needs_key": True, "dev_env": "FREEAI_API_KEY",
               "name": "FreeAI", "recommended": True, "signup_url": "https://www.freeai.com/",
               "description": "Free routes that pick an available model for every request. Covers every AI step on "
                              "its own, so one FreeAI key is enough.",
               "rpm": 0, "tpm": 0, "input_tokens_per_call": 12000, "limit_scope": "account",
               "max_concurrent": 2, "first_token_seconds": 90, "thinking_tokens": 8000, "request_seconds": 240},
    "groq": {"base_url": "https://api.groq.com/openai/v1", "needs_key": True, "dev_env": "GROQ_API_KEY",
             "name": "Groq", "signup_url": "https://console.groq.com/keys",
             "description": "Very fast open models with a small free per-minute allowance. A good backup.",
             "rpm": 25, "tpm": 7500, "input_tokens_per_call": 5000, "limit_scope": "model"},
    "nvidia": {"base_url": "https://integrate.api.nvidia.com/v1", "needs_key": True, "dev_env": "NVIDIA_API_KEY",
               "name": "NVIDIA", "signup_url": "https://build.nvidia.com/",
               "description": "Large NVIDIA-hosted models. Can be slow to start when busy.",
               "rpm": 35, "tpm": 0, "input_tokens_per_call": 12000, "limit_scope": "account"},
    "openrouter": {"base_url": "https://openrouter.ai/api/v1", "needs_key": True, "dev_env": "OPENROUTER_API_KEY",
                   "name": "OpenRouter", "signup_url": "https://openrouter.ai/settings/keys",
                   "description": "Gateway to many free models; free daily limits are small.",
                   "rpm": 16, "tpm": 0, "input_tokens_per_call": 10000, "limit_scope": "account"},
    "sambanova": {"base_url": "https://api.sambanova.ai/v1", "needs_key": True, "dev_env": "SAMBA_NOVA_API_KEY",
                  "name": "SambaNova", "signup_url": "https://cloud.sambanova.ai/apis",
                  "description": "Fast hosted models; the free tier allows only a few requests per day, so it is "
                                 "kept as a last reserve.",
                  "rpm": 18, "tpm": 0, "input_tokens_per_call": 12000, "limit_scope": "model"},
    "ollama": {"base_url": "http://localhost:11434/v1", "needs_key": False, "name": "Ollama (local)",
               "description": "Models running on this computer; no key needed.",
               "rpm": 0, "tpm": 0, "input_tokens_per_call": 6000, "limit_scope": "account"},
}
