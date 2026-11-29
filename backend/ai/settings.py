"""AI settings: which providers are set up, their base URLs, the default model for each task, and the switches.

They live in the user's home folder (~/.apiman-ai.json), never in the data folder: a collection someone sends you,
or a repository you clone, can't add a provider or change where a key is sent. They change only through the
authenticated settings route. No key is ever in this file (keys.py).
"""
import ipaddress
import json
import os
import re
import tempfile
import threading
import urllib.parse
from pathlib import Path

SETTINGS_FILE = Path.home() / ".apiman-ai.json"
TEST_BASES = {}  # tests only: kind -> base URL of a fake provider on 127.0.0.1 (the real ones are fixed below)
_LOCK = threading.Lock()

ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}")
MAX_PROVIDERS = 20

# What ApiMan knows about each kind of provider. base: fixed for hosted services (never from settings); wire: the
# request format; env: where a key may also come from; model: today's default from the provider's own docs (docs/ai.md
# cites them), which the user can replace with any model id, and which the live model list overrides in the picker.
KINDS = {
    "anthropic":  {"name": "Anthropic Claude", "base": "https://api.anthropic.com", "wire": "anthropic", "env": ["ANTHROPIC_API_KEY"], "key": True,
                   "model": "claude-opus-5-5", "suggest": ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"]},
    "openai":     {"name": "OpenAI", "base": "https://api.openai.com/v1", "wire": "responses", "wires": ["responses", "chat"], "env": ["OPENAI_API_KEY"], "key": True,
                   "model": "gpt-6.2-sol", "suggest": ["gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra", "gpt-6-luna"]},
    "gemini":     {"name": "Google Gemini", "base": "https://generativelanguage.googleapis.com/v1beta/openai", "wire": "chat", "env": ["GEMINI_API_KEY", "GOOGLE_API_KEY"], "key": True,
                   "model": "gemini-4-hydrogen", "suggest": ["gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon", "gemini-4-argon"]},
    "azure":      {"name": "Azure OpenAI", "base": None, "wire": "responses", "wires": ["responses", "chat"], "env": ["AZURE_OPENAI_API_KEY"], "key": True, "model": "", "suggest": []},
    "openrouter": {"name": "OpenRouter", "base": "https://openrouter.ai/api/v1", "wire": "chat", "env": ["OPENROUTER_API_KEY"], "key": True, "model": "openrouter/auto", "suggest": ["openrouter/auto"]},
    "groq":       {"name": "Groq", "base": "https://api.groq.com/openai/v1", "wire": "chat", "env": ["GROQ_API_KEY"], "key": True,
                   "model": "openai/gpt-oss-120b", "suggest": ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "llama-3.3-70b-versatile"]},
    "mistral":    {"name": "Mistral", "base": "https://api.mistral.ai/v1", "wire": "chat", "env": ["MISTRAL_API_KEY"], "key": True, "model": "mistral-large-latest", "suggest": ["mistral-large-latest"]},
    "ollama":     {"name": "Ollama (this computer)", "base": None, "default_base": "http://127.0.0.1:11434/v1", "wire": "chat", "env": [], "key": False, "local": True, "model": "", "suggest": []},
    "lmstudio":   {"name": "LM Studio (this computer)", "base": None, "default_base": "http://127.0.0.1:1234/v1", "wire": "chat", "env": [], "key": False, "local": True, "model": "", "suggest": []},
    "compatible": {"name": "OpenAI-compatible endpoint", "base": None, "wire": "chat", "wires": ["chat", "responses"], "env": [], "key": "optional", "model": "", "suggest": []},
}
# What a feature sends to the provider, for the notice the screens show (docs/ai.md → What leaves this computer).
FEATURES = {
    "assistant": "The assistant: your messages, and what its tools return (request names, URLs, responses, run results), masked.",
    "explain":   "Explain a response or error: the request (method, URL, headers, body) and the response it got, masked.",
    "tests":     "Write tests: the request and a sample response, masked, and the test code already there.",
    "build":     "Build a request from a description: your description and the names of the collection's requests and variables.",
}
TASKS = ("default", *FEATURES)
DEFAULTS = {"providers": [], "tasks": {}, "features": {f: True for f in FEATURES}, "maskSecrets": True}


def loopback(host):
    host = (host or "").strip("[]").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def base_url(url):
    """A provider's base URL, normalised, or ValueError: https anywhere; plain http only on this computer (a local
    Ollama at http://127.0.0.1:11434). No credentials, query or fragment in it."""
    u = urllib.parse.urlsplit(url.strip() if isinstance(url, str) else "")
    try:
        u.port
    except ValueError:
        raise ValueError("That base URL isn't valid.") from None
    if not u.hostname or u.username is not None or u.password is not None or u.query or u.fragment or len(url) > 300 or any(c.isspace() for c in url.strip()):
        raise ValueError("A base URL is an address like https://api.example.com/v1, with no sign-in, ? or # in it.")
    if u.scheme != "https" and not (u.scheme == "http" and loopback(u.hostname)):
        raise ValueError("A base URL must be https://. Plain http:// is allowed only for this computer (localhost, 127.0.0.1): "
                         "a key sent over http to another machine can be read on the way.")
    return f"{u.scheme}://{u.netloc.lower()}{u.path.rstrip('/')}"


def origin(url):
    u = urllib.parse.urlsplit(url)
    return (u.scheme, (u.hostname or "").lower(), u.port or (443 if u.scheme == "https" else 80))


def _provider(p):
    if not isinstance(p, dict):
        raise ValueError("Invalid provider")
    kind = p.get("kind")
    if kind not in KINDS:
        raise ValueError(f"Unknown kind of provider: {kind!r}. Known: {', '.join(KINDS)}.")
    spec = KINDS[kind]
    pid = p.get("id") or kind
    if not isinstance(pid, str) or not ID_RE.fullmatch(pid):
        raise ValueError("A provider's id is lower-case letters, digits, - and _ (at most 40).")
    name = p.get("name") if isinstance(p.get("name"), str) and p["name"].strip() else spec["name"]
    out = {"id": pid, "kind": kind, "name": name.strip()[:60]}
    if spec["base"] is None:  # the user's own address
        raw = p.get("baseUrl") or spec.get("default_base")
        if not raw:
            raise ValueError(f"{spec['name']}: give its base URL." + (" For Azure: https://YOUR-RESOURCE.openai.azure.com" if kind == "azure" else ""))
        out["baseUrl"] = base_url(raw)
    wire = p.get("wire") or spec["wire"]
    if wire not in spec.get("wires", [spec["wire"]]):
        raise ValueError(f"{spec['name']}: wire is one of {', '.join(spec.get('wires', [spec['wire']]))}.")
    out["wire"] = wire
    model = p.get("model") if p.get("model") is not None else spec["model"]
    if model and (not isinstance(model, str) or not MODEL_RE.fullmatch(model)):
        raise ValueError("That model id isn't valid.")
    out["model"] = model or ""
    if kind == "azure":  # the dated route, for resources not yet on /openai/v1: a deployment name and an api-version
        for k, pattern in (("apiVersion", r"[0-9A-Za-z.-]{0,40}"), ("deployment", r"[A-Za-z0-9._-]{0,80}")):
            v = p.get(k) or ""
            if not isinstance(v, str) or not re.fullmatch(pattern, v):
                raise ValueError(f"Azure: {k} isn't valid.")
            if v:
                out[k] = v
    if p.get("tools") is False:  # the user knows this model has no tool support: tools are never sent to it
        out["tools"] = False
    return out


def check(s):
    """Settings as they may be stored, or ValueError."""
    if not isinstance(s, dict):
        raise ValueError("Invalid settings")
    providers = s.get("providers", [])
    if not isinstance(providers, list) or len(providers) > MAX_PROVIDERS:
        raise ValueError(f"At most {MAX_PROVIDERS} providers.")
    out, seen = [], set()
    for p in providers:
        p = _provider(p)
        if p["id"] in seen:
            raise ValueError(f"Two providers have the id {p['id']!r}.")
        seen.add(p["id"])
        out.append(p)
    tasks = {}
    for task, choice in (s.get("tasks") or {}).items() if isinstance(s.get("tasks", {}), dict) else []:
        if task not in TASKS or not isinstance(choice, dict):
            raise ValueError(f"Unknown task: {task!r}. Tasks: {', '.join(TASKS)}.")
        if choice.get("provider") not in seen:
            raise ValueError(f"The task {task!r} names a provider that isn't set up.")
        model = choice.get("model") or ""
        if model and (not isinstance(model, str) or not MODEL_RE.fullmatch(model)):
            raise ValueError("That model id isn't valid.")
        tasks[task] = {"provider": choice["provider"], "model": model}
    features = {f: True for f in FEATURES}
    for f, on in (s.get("features") or {}).items() if isinstance(s.get("features", {}), dict) else []:
        if f not in FEATURES or not isinstance(on, bool):
            raise ValueError(f"Unknown feature: {f!r}.")
        features[f] = on
    mask = s.get("maskSecrets", True)
    if not isinstance(mask, bool):
        raise ValueError("maskSecrets is true or false.")
    return {"providers": out, "tasks": tasks, "features": features, "maskSecrets": mask}


def load():
    try:
        return check(json.loads(SETTINGS_FILE.read_text("utf-8")))
    except (OSError, ValueError):
        return check({})


def save(body, on_moved=None):
    """Stores new settings (the keys given in body replace the stored ones). on_moved(provider id) is called for a
    provider whose address changed or that was removed: its key must not follow it to another server."""
    if not isinstance(body, dict):
        raise ValueError("Invalid settings")
    with _LOCK:
        old = load()
        new = check({**old, **{k: body[k] for k in ("providers", "tasks", "features", "maskSecrets") if k in body}})
        before = {p["id"]: (p["kind"], p.get("baseUrl")) for p in old["providers"]}
        after = {p["id"]: (p["kind"], p.get("baseUrl")) for p in new["providers"]}
        moved = [pid for pid, was in before.items() if after.get(pid) != was]
        fd, tmp = tempfile.mkstemp(dir=SETTINGS_FILE.parent, prefix=".apiman-ai-")  # owner-only, renamed over
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(new, f, indent=1)
        os.replace(tmp, SETTINGS_FILE)
    for pid in moved:
        if on_moved:
            on_moved(pid)
    return new


def provider(pid, s=None):
    """A configured provider with its resolved base URL, or ValueError."""
    s = s or load()
    p = next((p for p in s["providers"] if p["id"] == pid), None)
    if not p:
        raise ValueError(f"No AI provider {pid!r} is set up." if pid else "No AI provider is set up yet.")
    spec = KINDS[p["kind"]]
    return {**p, "base": TEST_BASES.get(p["kind"]) or spec["base"] or p["baseUrl"], "spec": spec}


def choose(task=None, pid=None, model=None, s=None):
    """(provider, model) for a request: what it names, else the task's default, else the default task's, else the
    first provider; the model likewise, ending at the provider's own default."""
    s = s or load()
    picked = s["tasks"].get(task) or s["tasks"].get("default") or {}
    pid = pid or picked.get("provider") or (s["providers"][0]["id"] if s["providers"] else None)
    p = provider(pid, s)
    model = model or (picked.get("model") if picked.get("provider") == p["id"] else "") or p["model"]
    if not model:
        raise ValueError(f"Choose a model for {p['name']}: none is set.")
    if not MODEL_RE.fullmatch(model):
        raise ValueError("That model id isn't valid.")
    return p, model
