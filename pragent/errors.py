"""Plain-English explanations for every error code PRAgent can show (title, message, what to do)."""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

_KEYS = "Open AI models in the sidebar and update or replace the key marked \"Needs attention\"."
_MODELS = ("Open AI models in the sidebar and press Test all models (or Find working models) to see which models "
           "work on your account.")

CATALOG: Dict[str, Tuple[str, str, List[str]]] = {
    "llm_model_unavailable": ("AI model not available",
                              "The provider says this model is not available on your account.",
                              [_MODELS, "Replace the model in pragent/llm_provider.py (or LLM_MASTER / LLM_WORKERS)."]),
    "llm_policy_blocked": ("Blocked by your provider settings",
                           "The provider refused the model because of a privacy or data setting on your account.",
                           ["On OpenRouter: open openrouter.ai/settings/privacy, allow the free model endpoints "
                            "(model training / data policy), save, then press Test all models.", _MODELS]),
    "llm_rate_limited": ("AI models are busy",
                         "The free-tier rate limit was reached on every model that could take the request.",
                         ["Wait a minute, then press Run again.",
                          "Add a key for another provider (FreeAI, Groq, NVIDIA, OpenRouter or SambaNova) so "
                          "PRAgent can switch."]),
    "llm_quota": ("Free AI credits used up", "The provider says the account has no credit or quota left.",
                  ["Use another provider's key, or wait for the free quota to reset."]),
    "llm_auth": ("AI key rejected", "The provider rejected the API key.", [_KEYS]),
    "llm_timeout": ("The AI model took too long", "The model did not answer in time.",
                    ["Press Run again; PRAgent will try another model if this one stays slow.",
                     "A model that often does not start answering is queued at the provider: move it lower in "
                     "pragent/llm_provider.py."]),
    "llm_server_error": ("The AI provider had a problem", "The provider returned a server error.",
                         ["Press Run again in a minute."]),
    "llm_unreachable": ("Can't reach the AI provider", "The network connection to the provider failed.",
                        ["Check the internet connection, VPN or proxy on this computer."]),
    "llm_empty": ("The AI gave an empty answer", "The model returned no text.",
                  ["Press Run again; another model will be tried."]),
    "llm_bad_json": ("The AI gave an unusable answer", "The model's reply was not in the required format.",
                     ["Press Run again; another model will be tried."]),
    "llm_prompt_too_large": ("This PR is too large for the AI model", "The model could not take a prompt this big.",
                             ["Add a model with a larger context window to pragent/llm_provider.py."]),
    "llm_bad_request": ("The AI provider refused the request", "The provider did not accept the request.",
                        [_MODELS]),
    "llm_unavailable": ("No AI model could answer", "Every configured model failed or is unavailable right now.",
                        [_MODELS, "Press Run again in a minute."]),
    "no_llm": ("AI is not set up", "You have not added an AI provider key, so only the owner's automatic checks "
               "ran.", ["Open AI models in the sidebar and add a key (one FreeAI key covers every AI feature)."]),
    "ai_not_configured": ("AI features are not configured",
                          "AI reviews need at least one AI provider key from you.",
                          ["Open AI models in the sidebar, add a key (FreeAI is recommended and free), validate it "
                           "and save it."]),
    "review_deadline": ("The review took too long", "The review hit its time limit before every rule was checked.",
                        ["Press Run again: finished checks are cached, so the next run is faster."]),
    "cancelled": ("Review cancelled", "You stopped this review.", ["Press Run review to start again."]),
    "agent_no_answer": ("The AI checker did not finish", "The checker model gave no clear answer for some rules.",
                        ["Press Run again; another model will be tried."]),
    "too_many_checks": ("Too many rules for one review", "This PR touches more rules than one review can check.",
                        ["Split the PR, or raise max_tasks in pragent/config.py."]),
    "file_unreadable": ("Some files could not be read",
                        "GitHub sent no diff for some files (binary or very large), so rules covering them were "
                        "not checked.", ["Look at those files on GitHub yourself."]),
    "github_token_missing": ("GitHub sign-in needed", "No GitHub token is available for this request.",
                             ["Sign in again with your GitHub token."]),
    "github_unauthorized": ("GitHub token rejected", "GitHub no longer accepts your token (it was revoked or it "
                            "expired).", ["Sign in again with a new token. Create one at github.com > Settings > "
                                          "Developer settings > Personal access tokens."]),
    "github_forbidden": ("No access on GitHub", "The token cannot read this repository or pull request.",
                         ["Use a token with read access to the repository."]),
    "github_not_found": ("Not found on GitHub", "The repository or pull request no longer exists, or is private.",
                         ["Refresh the list of pull requests."]),
    "github_rate_limited": ("GitHub rate limit reached", "GitHub paused requests for this token.",
                            ["Wait until the time shown, then try again."]),
    "github_timeout": ("GitHub is slow", "GitHub did not answer in time.", ["Try again in a moment."]),
    "github_unreachable": ("Can't reach GitHub", "The connection to GitHub failed.",
                           ["Check the internet connection, VPN or proxy."]),
    "proxy_blocked": ("Blocked by a proxy", "A corporate proxy blocked the request to GitHub.",
                      ["Ask IT to allow api.github.com, or use another network."]),
    "pr_head_moving": ("The PR is changing", "New commits arrived while the PR was being read.",
                       ["Wait a few seconds and run the review again."]),
    "github_no_merge_base": ("Branches have no common history", "GitHub could not compare the PR branches.",
                             ["Check that the PR's base branch still exists."]),
    "github_error": ("GitHub error", "GitHub returned an unexpected error.", ["Try again in a moment."]),
    "login_required": ("Please sign in", "Your session has ended.", ["Sign in again to continue."]),
    "session_expired": ("Your session expired", "You were inactive for a while, so the credentials you used for "
                        "this session only were forgotten.", ["Sign in again with your GitHub token."]),
    "token_required": ("GitHub token needed", "This profile does not keep its GitHub token, so enter it again.",
                       ["Paste your GitHub token to continue."]),
    "not_remembered": ("Profile not remembered on this browser", "Continue-as is only offered on a browser that "
                       "signed in before.", ["Sign in with your GitHub token."]),
    "consent_required": ("Choose how to use your token", "Say whether PRAgent may save your token or use it for "
                         "this session only.", ["Pick one of the two options and continue."]),
    "authorization_required": ("Authorization needed", "PRAgent only uses an AI key after you authorize it.",
                               ["Tick the authorization box on the key card, then save."]),
    "key_invalid": ("AI key rejected", "The provider says this key is not valid.",
                    ["Copy the key again from the provider's website (no spaces), or create a new key."]),
    "vault_unavailable": ("Credentials can't be saved right now", "The encryption key for saved credentials is not "
                          "available on this server.", ["Use the credential for this session only, or ask the "
                                                         "administrator to check PRAGENT_KEY_DIR (see INSTALL.md)."]),
    "storage_unavailable": ("Storage problem", "PRAgent could not read or write its database.",
                            ["Check that the data folder (or Docker volume) is writable and not full, then retry."]),
    "credential_unreadable": ("Saved credential can't be read", "A saved credential could not be decrypted (the "
                              "installation's encryption key changed).", ["Enter the credential again."]),
    "internal_error": ("Something went wrong", "The review failed unexpectedly.",
                       ["Press Run again. If it keeps failing, the server log has the details."]),
}


def describe(code: str, message: str = "", **extra: Any) -> Dict[str, Any]:
    """{code, title, message, hints, detail}: `message` from the raising code is kept as technical detail."""
    title, plain, hints = CATALOG.get(code) or CATALOG["internal_error"]
    out: Dict[str, Any] = {"code": code, "title": title, "message": plain, "hints": list(hints),
                           "detail": (message or "").strip()}
    if out["detail"] == plain:
        out["detail"] = ""
    out.update({k: v for k, v in extra.items() if v not in (None, "", [], {})})
    return out


def short_reason(code: str, message: str = "") -> str:
    """One line for a rule that could not be checked ("AI models are busy: ...")."""
    title = (CATALOG.get(code) or ("", "", []))[0]
    if title and message:
        return f"{title}. {message}"
    return title or message or "Unknown error."
