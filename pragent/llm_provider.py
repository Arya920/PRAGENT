"""Which LLM PRAgent talks to. Edit the five lines below to switch provider.

Any OpenAI-compatible chat-completions API works. The API key itself goes in .env,
in the variable named by API_KEY_ENV. Never put a key in this file.
"""

PROVIDER = "nvidia"                                   # label shown in the UI
BASE_URL = "https://integrate.api.nvidia.com/v1"      # OpenAI-compatible base URL (ends with /v1)
MODEL = "nvidia/nemotron-3-ultra-550b-a55b"           # model id at that provider (env LLM_MODEL overrides)
API_KEY_ENV = "NVIDIA_API_KEY"                        # .env variable holding the key ("" = no key needed)
LIMITS = {"rpm": 35, "tpm": 0, "input_tokens_per_call": 12000}  # free-tier guard rails (0 = unlimited)

# ---- Ready-made presets: copy one over the five lines above -------------------------------
# NVIDIA, smaller and faster:   MODEL = "qwen/qwen4-35b-a3b"   (or "z-ai/glm-5.3-flash")
# Groq free tier (tight ~8K tokens/min; blocked by some corporate proxies):
#   PROVIDER = "groq"; BASE_URL = "https://api.groq.com/openai/v1"; MODEL = "openai/gpt-oss-120b"
#   API_KEY_ENV = "GROQ_API_KEY"; LIMITS = {"rpm": 10, "tpm": 8000, "input_tokens_per_call": 3000}
# OpenRouter free models (model ids end in ":free"):
#   PROVIDER = "openrouter"; BASE_URL = "https://openrouter.ai/api/v1"; MODEL = "<model>:free"
#   API_KEY_ENV = "OPENROUTER_API_KEY"; LIMITS = {"rpm": 15, "tpm": 0, "input_tokens_per_call": 8000}
# Ollama on this machine (no key):
#   PROVIDER = "ollama"; BASE_URL = "http://localhost:11434/v1"; MODEL = "qwen2.5-coder:14b"
#   API_KEY_ENV = ""; LIMITS = {"rpm": 0, "tpm": 0, "input_tokens_per_call": 6000}
