"""GitHub and GitLab for the data folder: sign in (GitHub's device flow or a personal access token), the accounts
signed in, repositories (list, create, publish this folder), pull/merge requests (propose changes, list, check one
out). Clone, remotes and sync are plain git and live in gitrepo. docs/hosting-api.md describes the routes.

Tokens are kept only by git's own credential helper (Keychain, Git Credential Manager, libsecret...), through
`git credential fill/approve/reject` on stdin: never in ApiMan's files, a command line, a URL, an answer or an error.
A token is read from the helper for the one request (or job) that needs it.

Every outgoing request goes to a configured host only: github.com / gitlab.com, or an https base URL the user added
in these settings (a GitHub Enterprise or self-hosted GitLab server). The settings live in the user's home folder,
never in the data folder, so neither an imported collection nor a cloned repository can add a host. Redirects
never leave the host, answers are size- and time-capped, and everything a provider says (names, branches, URLs) is
validated like user input before it reaches git or the page."""
import http.client
import json
import os
import re
import secrets
import shlex
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

from . import config, gitrepo
from .gitrepo import GitError

# An OAuth app's client id ("Enable Device Flow" ticked) for "Sign in with GitHub". Empty: GitHub sign-in is by
# personal access token until the owner registers an app and puts its id here (or a user sets githubClientId).
GITHUB_CLIENT_ID = ""
SETTINGS_FILE = Path.home() / ".apiman-hosting.json"  # outside the data folder on purpose (see the module docstring)
TIMEOUT = 20                     # seconds for one provider request
MAX_RESPONSE = 4 * 1024 * 1024   # bytes read from one provider answer
ACCOUNT_TTL = 60                 # seconds an account check is reused
BUILTIN = {"https://github.com": ("github", "GitHub"), "https://gitlab.com": ("gitlab", "GitLab")}
TOKEN_RE = re.compile(r"[\x21-\x7e]{8,512}")
SEG = r"[A-Za-z0-9_][A-Za-z0-9._-]{0,99}"
PATH_RE = re.compile(rf"{SEG}(/{SEG}){{1,19}}")   # owner/repo, or group/subgroup/project on GitLab
NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
FIX = {"darwin": "git config --global credential.helper osxkeychain",
       "win32": "git config --global credential.helper manager",
       "linux": "git config --global credential.helper 'cache --timeout=28800'"}
GH_FINE_GRAINED = ["Contents: Read and write", "Pull requests: Read and write", "Metadata: Read"]

_ACCOUNTS = {}  # base -> (time, account answer): never holds a token
FLOWS = {}      # device sign-ins in progress: id -> {host, device_code, ...}; in memory only, gone on restart
_FLOW_LOCK = threading.Lock()  # ponytail: one lock for all device polls; they're rare and quick


def _clean(text, token=None):
    """Provider text made safe for the page: never the token, nor anything that looks like an auth header value."""
    text = str(text)[:500]
    if token:
        text = text.replace(token, "•••")
    return gitrepo.scrub(re.sub(r"(?i)\b(bearer|token|basic|private-token|authorization)([\s:=\"']+)[^\s\"',}]+", r"\1\2•••", text))


# ---------------------------------------------------------------- settings and hosts

def _base(url):
    """A host's base URL, normalised ("https://git.example.com"), or ValueError. https only, no path or credentials.
    Internal hosts are allowed: adding one is the user's own choice, made only through the settings route."""
    u = urllib.parse.urlsplit(url if isinstance(url, str) else "")
    try:
        u.port
    except ValueError:
        raise ValueError("Invalid host URL") from None
    loopback_test = gitrepo.ALLOW_LOCAL_REMOTES and u.scheme == "http" and u.hostname == "127.0.0.1"  # tests only
    if (u.scheme != "https" and not loopback_test) or not u.hostname or u.username is not None or u.password is not None \
            or u.path not in ("", "/") or u.query or u.fragment or len(url) > 300:
        raise ValueError("A host is an https:// address with nothing after it, like https://git.example.com")
    return f"{u.scheme}://{u.netloc.lower()}"


def settings():
    try:
        s = json.loads(SETTINGS_FILE.read_text("utf-8"))
        return _settings_ok(s if isinstance(s, dict) else {})
    except (OSError, ValueError):
        return _settings_ok({})


def _settings_ok(s):
    cid = s.get("githubClientId") or ""
    if not isinstance(cid, str) or not re.fullmatch(r"[A-Za-z0-9._-]{0,100}", cid):
        raise ValueError("Invalid githubClientId")
    hosts, seen = [], set(BUILTIN)
    if not isinstance(s.get("hosts", []), list) or len(s.get("hosts", [])) > 20:
        raise ValueError("Invalid hosts")
    for h in s.get("hosts", []):
        if not isinstance(h, dict) or h.get("provider") not in ("github", "gitlab"):
            raise ValueError("Each host needs provider github or gitlab")
        base = _base(h.get("base"))
        if base in seen:
            raise ValueError(f"{base} is listed twice")
        seen.add(base)
        name, hcid = h.get("name") or "", h.get("clientId") or ""
        if not isinstance(name, str) or len(name) > 60 or any(ord(c) < 32 for c in name):
            raise ValueError("Invalid host name")
        if not isinstance(hcid, str) or not re.fullmatch(r"[A-Za-z0-9._-]{0,100}", hcid):
            raise ValueError("Invalid clientId")
        hosts.append({"provider": h["provider"], "base": base, "name": name, "clientId": hcid})
    minutes = s.get("autoPullMinutes", 0)
    if not isinstance(minutes, int) or isinstance(minutes, bool) or not 0 <= minutes <= 1440:
        raise ValueError("autoPullMinutes is a whole number of minutes, 0 (off) to 1440")
    return {"githubClientId": cid, "hosts": hosts, "autoPullMinutes": minutes}


def put_settings(body):
    """Replaces the fields given (githubClientId, hosts, autoPullMinutes); the page's settings route only."""
    if not isinstance(body, dict):
        raise ValueError("Invalid request body")
    s = _settings_ok({**settings(), **{k: body[k] for k in ("githubClientId", "hosts", "autoPullMinutes") if k in body}})
    fd, tmp = tempfile.mkstemp(dir=SETTINGS_FILE.parent, prefix=".apiman-hosting-")  # owner-only, renamed over
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=1)
    os.replace(tmp, SETTINGS_FILE)
    _ACCOUNTS.clear()
    return s


def hosts():
    s = settings()
    out = {base: {"provider": p, "base": base, "name": name, "clientId": (s["githubClientId"] or GITHUB_CLIENT_ID) if p == "github" else ""}
           for base, (p, name) in BUILTIN.items()}
    for h in s["hosts"]:
        out[h["base"]] = {**h, "name": h["name"] or urllib.parse.urlsplit(h["base"]).hostname}
    return out


def host(base):
    """The configured host a request names (by its base URL); a request can't name any other."""
    h = hosts().get(base if isinstance(base, str) else "")
    if not h:
        raise ValueError("Unknown host: add it in Settings first")
    return h


def _api(h):
    if h["provider"] == "gitlab":
        return h["base"] + "/api/v4"
    return "https://api.github.com" if h["base"] == "https://github.com" else h["base"] + "/api/v3"


# ---------------------------------------------------------------- talking to a provider

def _call(h, method, path, token=None, body=None, form=None, query=None, web=False):
    """(status, headers, parsed JSON) of one request to h's API (or its website, web=True). Same origin only: a
    redirect elsewhere is refused before anything is sent there. https (tests: loopback http), capped, timed."""
    base = h["base"] if web else _api(h)
    origin = urllib.parse.urlsplit(base)
    url = base + path + ("?" + urllib.parse.urlencode(query) if query else "")
    headers = {"Accept": "application/json" if web or h["provider"] == "gitlab" else "application/vnd.github+json",
               "User-Agent": "ApiMan"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    elif form is not None:
        data, headers["Content-Type"] = urllib.parse.urlencode(form).encode(), "application/x-www-form-urlencoded"
    for _ in range(4):
        u = urllib.parse.urlsplit(url)
        if (u.scheme, u.netloc.lower()) != (origin.scheme, origin.netloc.lower()):
            raise GitError("redirect_refused", f"{h['name']} redirected to another site ({u.hostname}); ApiMan didn't "
                                               "follow it.", 502)
        conn = (http.client.HTTPSConnection(u.hostname, u.port, timeout=TIMEOUT, context=_tls())
                if u.scheme == "https" else http.client.HTTPConnection(u.hostname, u.port, timeout=TIMEOUT))
        try:
            conn.request(method, (u.path or "/") + ("?" + u.query if u.query else ""), body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read(MAX_RESPONSE + 1)
        except (OSError, http.client.HTTPException) as e:
            raise GitError("network", f"Couldn't reach {u.hostname}" + (" (it took too long)." if isinstance(e, TimeoutError) else "."), 502) from None
        finally:
            conn.close()
        if len(raw) > MAX_RESPONSE:
            raise GitError("too_large", f"{h['name']} answered with more than {MAX_RESPONSE // (1024 * 1024)} MB.", 502)
        if resp.status in (301, 302, 303, 307, 308) and resp.getheader("Location"):
            url = urllib.parse.urljoin(url, resp.getheader("Location"))
            if resp.status not in (307, 308):
                method, data = "GET", None
                headers.pop("Content-Type", None)
            continue
        try:
            parsed = json.loads(raw) if raw.strip() else None
        except ValueError:
            parsed = None
        return resp.status, resp.headers, parsed
    raise GitError("redirect_refused", f"{h['name']} redirected too many times.", 502)


def _tls():
    ctx = config.tls_context()
    if config.CA_FILE:
        ctx.load_verify_locations(cafile=config.CA_FILE)  # --ca-file: a company CA for a self-hosted server
    return ctx


def _json(h, method, path, token, ok=(200,), **kw):
    """The parsed answer of a successful call, or a GitError with a stable code and the provider's message (cleaned)."""
    status, headers, data = _call(h, method, path, token, **kw)
    if status in ok:
        return data, headers
    msg = ""
    if isinstance(data, dict):
        msg = data.get("message") or data.get("error_description") or data.get("error") or ""
        errs = data.get("errors")
        if isinstance(errs, list) and errs and isinstance(errs[0], dict) and errs[0].get("message"):
            msg = f"{msg}: {errs[0]['message']}"
    msg = _clean(msg if isinstance(msg, str) else json.dumps(msg), token)
    said = f" {h['name']} said: {msg}" if msg else ""
    if status == 401:
        raise GitError("bad_token", f"{h['name']} didn't accept the token (wrong, expired or revoked): sign in again.", 502)
    if status == 403 and headers.get("X-RateLimit-Remaining") == "0" or status == 429:
        raise GitError("rate_limited", f"{h['name']} is rate-limiting requests: try again in a few minutes.", 502)
    if status == 403:
        raise GitError("forbidden", f"The token isn't allowed to do this (missing scope or permission).{said}", 502)
    if status == 404:
        raise GitError("not_found", f"{h['name']} doesn't know it, or the token can't see it.{said}", 502)
    if status in (400, 409, 422) and re.search(r"(?i)already (exists|been taken)|has already|name.*taken", msg):
        raise GitError("exists", f"It already exists.{said}", 409)
    raise GitError("provider", f"{h['name']} answered {status}.{said}", 502)


def _field(d, *keys, kind=str, limit=1000):
    """A value from untrusted provider JSON, of the expected type (strings cut to limit), else None."""
    for k in keys:
        d = d.get(k) if isinstance(d, dict) else None
    if kind is str:
        return d[:limit] if isinstance(d, str) else None
    return d if isinstance(d, kind) and not isinstance(d, bool) or kind is bool and isinstance(d, bool) else None


def _web_url(h, url):
    """A provider's link handed to the page only when it points at the host's own website."""
    return url if isinstance(url, str) and url.startswith(h["base"] + "/") and not any(c.isspace() for c in url) else None


# ---------------------------------------------------------------- the credential helper

def _git(args, stdin=None):
    """git run outside any repository (an empty private folder), so no repository's config is read: only the
    user's own credential helpers answer. Never prompts (GCM included). Returns (code, stdout text)."""
    exe = gitrepo.git_exe()[0]
    cwd = gitrepo._no_hooks()
    env = gitrepo._env()
    env.update(GIT_CEILING_DIRECTORIES=os.path.dirname(cwd), GCM_INTERACTIVE="never")
    code, out, _ = gitrepo._exec([exe, "--no-pager", "-c", "credential.interactive=false", *args], cwd, env, 30, 1 << 16,
                                 stdin=stdin)
    return code, out.decode("utf-8", "replace")


def helper(h):
    """The credential helper git uses for h ("osxkeychain", "manager"...), or None."""
    code, out = _git(["config", "--get-urlmatch", "credential.helper", h["base"]])
    value = out.strip().splitlines()[-1].strip() if not code and out.strip() else ""
    return value or None


def helper_info(h):
    value = helper(h)
    if not value:
        return {"configured": False, "code": "no_helper", "fix": FIX.get(sys.platform, FIX["linux"])}
    try:
        first = shlex.split(value.lstrip("!"), posix=True)[0]
    except (ValueError, IndexError):
        first = value
    name = re.split(r"[\\/]", first)[-1]
    return {"configured": True, "name": name, "plaintext": name in ("store", "git-credential-store")}


def _need_helper(h):
    info = helper_info(h)
    if not info["configured"]:
        raise GitError("no_helper", "Git has no credential helper to keep your sign-in safely, and ApiMan won't keep "
                                    f"tokens itself. Run this once in a terminal, then try again: {info['fix']}",
                       409, fix=info["fix"])
    return info


def _cred(action, h, extra=None):
    u = urllib.parse.urlsplit(h["base"])
    fields = {"protocol": u.scheme, "host": u.netloc, **(extra or {})}
    if any(not isinstance(v, str) or any(c in v for c in "\0\r\n") for v in fields.values()):
        raise ValueError("Invalid credential")
    code, out = _git(["credential", action], "".join(f"{k}={v}\n" for k, v in fields.items()).encode() + b"\n")
    got = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    return code, got


def _stored(h):
    """{"username", "password"} git's helper holds for h, or None (asked so that nothing can prompt)."""
    code, got = _cred("fill", h)
    return {"username": got.get("username", ""), "password": got["password"]} if not code and got.get("password") else None


def _token(h):
    """The token for h, read from the helper for this one request."""
    _need_helper(h)
    cred = _stored(h)
    if not cred:
        raise GitError("not_signed_in", f"You're not signed in to {h['name']}.", 409, host=h["base"])
    return cred["password"]


def _store(h, login, token):
    """Keeps the token in git's helper for h, replacing what it held for that host, and checks it was kept."""
    old = _stored(h)
    if old and old["password"] != token:
        _cred("reject", h, old)
    code, _ = _cred("approve", h, {"username": login or "token", "password": token})
    after = _stored(h)
    if code or not after or after["password"] != token:
        raise GitError("store_failed", "Git's credential helper didn't keep the token, so you'd be signed out again "
                                       "at once. Check the helper (git config --global credential.helper).", 409)
    _ACCOUNTS.pop(h["base"], None)


# ---------------------------------------------------------------- sign in, accounts, sign out

def _check_token(h, token):
    """Who the token belongs to and which scopes it has against those ApiMan needs."""
    user, headers = _json(h, "GET", "/user", token)
    if h["provider"] == "github":
        login = _field(user, "login", limit=100)
        scopes = headers.get("X-OAuth-Scopes")
        if scopes is not None:  # classic token or OAuth app token
            present = [s.strip() for s in scopes.split(",") if s.strip()]
            info = {"kind": "oauth" if token.startswith("gho_") else "classic", "scopes": present, "needed": ["repo"],
                    "missing": [] if "repo" in present else ["repo"]}
        else:  # fine-grained tokens (and app tokens) don't reveal their permissions: they show when used
            info = {"kind": "fine-grained", "scopes": None, "needed": GH_FINE_GRAINED, "missing": None}
    else:
        login = _field(user, "username", limit=100)
        try:
            present = _field(_json(h, "GET", "/personal_access_tokens/self", token)[0], "scopes", kind=list)
        except GitError:  # an OAuth token, or a GitLab older than 15.5
            present = None
        present = [s for s in present if isinstance(s, str)][:50] if present is not None else None
        info = {"kind": "personal", "scopes": present, "needed": ["api"],
                "missing": None if present is None else [] if "api" in present else ["api"],
                "canPushPull": None if present is None else "api" in present or {"read_repository", "write_repository"} <= set(present)}
    if not login or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", login):
        raise GitError("provider", f"{h['name']} didn't say whose token this is.", 502)
    return {"host": h["base"], "provider": h["provider"], "login": login, "name": _field(user, "name", limit=200), **info,
            "ok": not info["missing"]}


def sign_in_token(body):
    """Personal access token: checked against the provider, then kept by git's credential helper."""
    body = body if isinstance(body, dict) else {}
    h = host(body.get("host"))
    token = body.get("token")
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token.strip()):
        raise ValueError("Paste the whole token (no spaces)")
    token = token.strip()
    _need_helper(h)
    info = _check_token(h, token)
    _store(h, info["login"], token)
    return info


def device_start(body):
    """GitHub's device flow, step 1: a code for the user to enter at the verification page."""
    h = host((body or {}).get("host") if isinstance(body, dict) else None)
    if h["provider"] != "github":
        raise ValueError("Sign in to GitLab with a personal access token")
    if not h["clientId"]:
        raise GitError("no_client_id", "Sign-in with GitHub isn't set up in this copy of ApiMan (it needs an OAuth app's "
                                       "client id). Use a personal access token instead.", 409)
    _need_helper(h)
    d, _ = _json(h, "POST", "/login/device/code", None, web=True, form={"client_id": h["clientId"], "scope": "repo"})
    code, user_code = _field(d, "device_code", limit=200), _field(d, "user_code", limit=50)
    if not code or not user_code or not re.fullmatch(r"[A-Z0-9-]{4,20}", user_code):
        raise GitError("provider", f"{h['name']} didn't start the sign-in" + (f": {_clean(d.get('error'))}" if isinstance(d, dict) and d.get("error") else "."), 502)
    interval = min(max(_field(d, "interval", kind=int) or 5, 0), 60)
    expires = min(max(_field(d, "expires_in", kind=int) or 900, 1), 1800)
    now = time.time()
    with _FLOW_LOCK:
        for k in [k for k, f in FLOWS.items() if f["expires"] < now]:
            del FLOWS[k]
        fid = secrets.token_urlsafe(12)
        FLOWS[fid] = {"host": h["base"], "device_code": code, "interval": interval, "next": now + interval, "expires": now + expires}
    return {"id": fid, "userCode": user_code, "verificationUri": _web_url(h, d.get("verification_uri")) or h["base"] + "/login/device",
            "expiresIn": expires, "interval": interval}


def device_poll(body):
    """Step 2, called by the page every `interval` seconds: one quick check, never a wait. state: pending (retryIn),
    done (signed in: the token answer), expired, denied or failed."""
    fid = (body or {}).get("id") if isinstance(body, dict) else None
    with _FLOW_LOCK:
        f = FLOWS.get(fid) if isinstance(fid, str) else None
        if not f:
            raise FileNotFoundError("flow")
        now = time.time()
        if now > f["expires"]:
            del FLOWS[fid]
            return {"state": "expired", "error": "The code expired: start again."}
        if now < f["next"]:
            return {"state": "pending", "retryIn": round(f["next"] - now, 1)}
        h = host(f["host"])
        f["next"] = now + f["interval"]
        d, _ = _json(h, "POST", "/login/oauth/access_token", None, web=True, ok=(200, 400),
                     form={"client_id": h["clientId"], "device_code": f["device_code"],
                           "grant_type": "urn:ietf:params:oauth:grant-type:device_code"})
        err = _field(d, "error", limit=100)
        if err == "authorization_pending":
            return {"state": "pending", "retryIn": f["interval"]}
        if err == "slow_down":
            f["interval"] = min(max(_field(d, "interval", kind=int) or f["interval"] + 5, f["interval"] + 1), 60)
            f["next"] = now + f["interval"]
            return {"state": "pending", "retryIn": f["interval"], "interval": f["interval"]}
        token = _field(d, "access_token", limit=600)
        del FLOWS[fid]
        if err or not token or not TOKEN_RE.fullmatch(token):
            state = {"expired_token": "expired", "access_denied": "denied"}.get(err, "failed")
            return {"state": state, "error": {"expired": "The code expired: start again.",
                                              "denied": "Sign-in was cancelled on GitHub."}.get(state, f"Sign-in failed ({_clean(err or 'no token')}).")}
    info = _check_token(h, token)
    _store(h, info["login"], token)
    return {"state": "done", **info}


def account(h):
    hit = _ACCOUNTS.get(h["base"])
    if hit and time.time() - hit[0] < ACCOUNT_TTL:
        return hit[1]
    a = {"host": h["base"], "provider": h["provider"], "name": h["name"], "deviceFlow": bool(h["clientId"]),
         "signedIn": False, "login": None, "valid": None}
    if not helper(h):
        a["code"] = "no_helper"
    else:
        cred = _stored(h)
        if cred:
            a.update(signedIn=True, login=cred["username"] or None)
            try:
                a.update(login=_field(_json(h, "GET", "/user", cred["password"])[0], "login" if h["provider"] == "github" else "username", limit=100), valid=True)
            except GitError as e:
                a.update(valid=False, error=str(e), code=e.code)
    _ACCOUNTS[h["base"]] = (time.time(), a)
    return a


def accounts():
    hs = list(hosts().values())
    return {"helper": helper_info(hs[0]), "accounts": [account(h) for h in hs]}


def sign_out(body):
    """Removes the host's credential from git's helper (git credential reject)."""
    h = host((body or {}).get("host") if isinstance(body, dict) else None)
    _need_helper(h)
    cred = _stored(h)
    if cred:
        _cred("reject", h, cred)
    _ACCOUNTS.pop(h["base"], None)
    return {"host": h["base"], "signedOut": True, "hadCredential": bool(cred)}


# ---------------------------------------------------------------- repositories

def _repo(h, r):
    """One repository from the provider, every field checked; cloneUrl is built from the host, never taken as given."""
    if h["provider"] == "github":
        full, owner, private, default, pushed = (_field(r, "full_name"), _field(r, "owner", "login"), _field(r, "private", kind=bool),
                                                 _field(r, "default_branch", limit=200), _field(r, "pushed_at", limit=40))
    else:
        full, owner, default, pushed = (_field(r, "path_with_namespace"), _field(r, "namespace", "full_path"),
                                        _field(r, "default_branch", limit=200), _field(r, "last_activity_at", limit=40))
        private = _field(r, "visibility") != "public" if _field(r, "visibility") else None
    ok = bool(full and PATH_RE.fullmatch(full) and (h["provider"] == "gitlab" or full.count("/") == 1))
    return {"name": _field(r, "name", limit=200), "owner": owner, "fullName": full, "private": private,
            "defaultBranch": default if default and gitrepo.BRANCH_RE.fullmatch(default) else None,
            "cloneUrl": f"{h['base']}/{full}.git" if ok else None, "webUrl": f"{h['base']}/{full}" if ok else None,
            "pushedAt": pushed, "description": _field(r, "description", limit=500), "id": _field(r, "id", kind=int)}


def list_repos(query):
    """The signed-in user's repositories, most recently pushed first. q filters by name."""
    h = host(query.get("host"))
    page, per = int(query.get("page") or 1), int(query.get("perPage") or 30)
    if not 1 <= page <= 1000 or not 1 <= per <= 100:
        raise ValueError("page is 1-1000, perPage 1-100")
    q = query.get("q") or ""
    if len(q) > 100:
        raise ValueError("Search text is too long")
    token = _token(h)
    if h["provider"] == "gitlab":
        data, headers = _json(h, "GET", "/projects", token, query={"membership": "true", "simple": "true", "per_page": per, "page": page,
                                                                  "order_by": "last_activity_at", **({"search": q} if q else {})})
        more = bool((headers.get("X-Next-Page") or "").strip())
    elif not q:
        data, headers = _json(h, "GET", "/user/repos", token, query={"per_page": per, "page": page, "sort": "pushed"})
        more = 'rel="next"' in (headers.get("Link") or "")
    else:  # ponytail: GitHub can't search "repos I can access" by name, so the first 1000 are filtered here
        found = []
        for n in range(1, 11):
            batch, headers = _json(h, "GET", "/user/repos", token, query={"per_page": 100, "page": n, "sort": "pushed"})
            batch = batch if isinstance(batch, list) else []
            found += [r for r in batch if q.lower() in str(_field(r, "full_name") or "").lower()]
            if len(batch) < 100 or len(found) >= page * per:
                break
        data, more = found[(page - 1) * per: page * per], len(found) > page * per
    return {"host": h["base"], "page": page, "hasMore": more,
            "repos": [_repo(h, r) for r in (data if isinstance(data, list) else []) if isinstance(r, dict)]}


def _create_repo(h, token, name, private, description):
    if h["provider"] == "github":
        r, _ = _json(h, "POST", "/user/repos", token, ok=(201,), body={"name": name, "private": private, "description": description, "auto_init": False})
    else:
        r, _ = _json(h, "POST", "/projects", token, ok=(201,), body={"name": name, "path": name, "description": description,
                                                                   "visibility": "private" if private else "public"})
    repo = _repo(h, r if isinstance(r, dict) else {})
    if not repo["cloneUrl"]:
        raise GitError("provider", f"{h['name']} created the repository but its answer couldn't be used.", 502)
    return repo


def _repo_args(body):
    h = host(body.get("host"))
    name, desc = body.get("name"), body.get("description") or ""
    if not isinstance(name, str) or not NAME_RE.fullmatch(name) or name in (".", "..") or name.lower().endswith(".git"):
        raise ValueError("Repository names use letters, digits, '.', '_' and '-'")
    if not isinstance(desc, str) or len(desc) > 350 or any(c in desc for c in "\r\n\0"):
        raise ValueError("Invalid description")
    return h, name, body.get("private", True) is not False, desc


def create_repo(body):
    """A new repository (private unless private: false) on the host, empty."""
    h, name, private, desc = _repo_args(body if isinstance(body, dict) else {})
    return _create_repo(h, _token(h), name, private, desc)


def _steps(done):
    """Runs one named step of a multi-step job; a failure says which steps completed and how to carry on."""
    def step(name, fn, recovery):
        try:
            out = fn()
        except Exception as e:
            err = e if isinstance(e, GitError) else GitError("git", gitrepo.scrub(str(e)) or "It failed.", 502)
            err.extra.update(completed=list(done), failedStep=name, recovery=recovery)
            raise err from None
        done.append(name)
        return out
    return step


def publish(root, body):
    """Puts this folder's repository on the host: creates the repository, adds it as `origin`, pushes the current
    branch (a job)."""
    body = body if isinstance(body, dict) else {}
    h, name, private, desc = _repo_args(body)
    b = gitrepo._on_branch(root, "publish")
    r = gitrepo.repo(root)
    if r["prefix"]:  # pushing it would put the whole repository around the data folder on the host, not just the folder
        raise GitError("in_bigger_repo", f"Your data folder is inside a bigger repository ({r['top']}): publishing would put "
                                         "all of it, with its history, on the host. Publish that repository from a "
                                         "terminal, or make the data folder a repository of its own.")
    if not b["head"]:
        raise GitError("no_commits", "Commit something first: there's nothing to publish yet.")
    if "origin" in gitrepo._remote_names(root):
        raise GitError("exists", "This repository already has a remote called origin.")
    gitrepo._overrides(gitrepo._config(root), False, True)
    token = _token(h)

    def work():
        done = []
        step = _steps(done)
        repo = step("create", lambda: _create_repo(h, token, name, private, desc), "Nothing was changed.")
        step("remote", lambda: gitrepo.add_remote_unlocked(root, "origin", repo["cloneUrl"]),
             f"The repository {repo['fullName']} was created on {h['name']} but isn't connected here: add it as a "
             "remote (POST /api/git/remotes), then push.")
        step("push", lambda: gitrepo.push_branch(root, "origin", b["branch"]),
             f"The repository was created and added as origin; push again (POST /api/git/push).")
        return {"repo": repo, "completed": done, **gitrepo._ab(root)}
    return gitrepo._start_job("publish", work)


# ---------------------------------------------------------------- the workspace's project: pull/merge requests

def _parse_remote(url):
    """(host or host:port, how to compare, project path) of a remote URL."""
    m = re.fullmatch(r"(?i)(https?)://([^/@]+@)?([^/]+)/(.+)", url)
    if m:
        return m[3].lower(), "netloc", m[4]
    m = re.fullmatch(r"(?i)ssh://([^/@]+@)?([^/:]+)(:\d+)?/(.+)", url) or re.fullmatch(r"([^@/:]+@)?([^/:]+)():(.+)", url)
    return (m[2].lower(), "hostname", m[4]) if m else (None, None, None)


def project(root, remote=None):
    """(host, "owner/repo", remote name) of the data folder's repository, from a remote's URL."""
    gitrepo.repo(root)
    b = gitrepo.list_branches(root)
    name = gitrepo._remote(root, remote or gitrepo._default_remote(root, b["branch"]))
    url = gitrepo._text(gitrepo.run(root, ["remote", "get-url", name])[1]).strip()
    where, how, path = _parse_remote(url)
    path = re.sub(r"(?i)\.git$", "", (path or "").strip("/"))
    for h in hosts().values():
        u = urllib.parse.urlsplit(h["base"])
        if where and where == (u.netloc.lower() if how == "netloc" else u.hostname):
            if not PATH_RE.fullmatch(path) or (h["provider"] == "github" and path.count("/") != 1):
                raise GitError("unknown_project", f"Can't tell which project {name} is from its URL.", 409, remote=name)
            return h, path, name
    raise GitError("unknown_host", f"The remote {name} isn't on GitHub, GitLab or a host added in Settings.", 409, remote=name)


def _proj(path):
    return urllib.parse.quote(path, safe="")


def _default_branch(h, path, token):
    r, _ = _json(h, "GET", f"/repos/{path}" if h["provider"] == "github" else f"/projects/{_proj(path)}", token)
    d = _field(r, "default_branch", limit=200)
    if not d or not gitrepo.BRANCH_RE.fullmatch(d):
        raise GitError("provider", f"{h['name']} didn't say which branch is the default.", 502)
    return d


def _open_pr(h, path, token, branch, title, text, base=None):
    base = base or _default_branch(h, path, token)
    if h["provider"] == "github":
        r, _ = _json(h, "POST", f"/repos/{path}/pulls", token, ok=(201,), body={"title": title, "body": text, "head": branch, "base": base})
        number, url = _field(r, "number", kind=int), _web_url(h, _field(r, "html_url"))
    else:
        r, _ = _json(h, "POST", f"/projects/{_proj(path)}/merge_requests", token, ok=(201,),
                     body={"source_branch": branch, "target_branch": base, "title": title, "description": text})
        number, url = _field(r, "iid", kind=int), _web_url(h, _field(r, "web_url"))
    return {"number": number, "url": url, "base": base}


def _pr_text(body):
    title, text = body.get("title"), body.get("body") or ""
    if not isinstance(title, str) or not title.strip() or len(title) > 256 or any(c in title for c in "\r\n\0"):
        raise ValueError("Write a title (one line)")
    if not isinstance(text, str) or len(text) > 65536 or "\0" in text:
        raise ValueError("The description is too long")
    base = body.get("base")
    if base is not None and (not isinstance(base, str) or not gitrepo.BRANCH_RE.fullmatch(base)):
        raise ValueError("Invalid base branch")
    return title.strip(), text, base


def open_pull(root, body):
    """A pull/merge request for the current branch (already pushed) against the default branch (or base)."""
    body = body if isinstance(body, dict) else {}
    title, text, base = _pr_text(body)
    h, path, _ = project(root, body.get("remote"))
    b = gitrepo.list_branches(root)
    if not b["branch"]:
        raise GitError("detached", "You're not on a branch (detached HEAD).")
    if not b["upstream"]:
        raise GitError("no_upstream", f"{b['branch']} isn't on the remote yet: push it first.")
    return _open_pr(h, path, _token(h), b["upstream"].split("/", 1)[1], title, text, base)


def propose(root, body):
    """Propose changes, as a job: a new branch from HEAD, commit the chosen files, push it, open the pull/merge
    request. Never forced; a failing step stops there and the job says which steps completed."""
    body = body if isinstance(body, dict) else {}
    branch = gitrepo.branch_name(root, body.get("branch"))
    message, paths = gitrepo.commit_args(root, body)
    title, text, base = _pr_text(body)
    h, path, remote = project(root, body.get("remote"))
    gitrepo._on_branch(root, "propose changes")
    gitrepo._need_identity(root)
    if gitrepo._ref_exists(root, f"refs/heads/{branch}"):
        raise GitError("exists", f"A branch called {branch} already exists.")
    gitrepo._overrides(gitrepo._config(root), False, True)
    token = _token(h)

    def work():
        done = []
        step = _steps(done)
        step("branch", lambda: gitrepo._switch(root, ["switch", "--no-guess", "--no-recurse-submodules", "-c", branch]),
             "Nothing was changed.")
        head = step("commit", lambda: gitrepo.commit_paths(root, message, paths),
                    f"You're on the new branch {branch} with your changes still there, uncommitted. Fix the problem and "
                    "commit, or switch back to your branch.")
        step("push", lambda: gitrepo.push_branch(root, remote, branch),
             f"The commit is on the local branch {branch} but not on the remote: push it (POST /api/git/push), then "
             "open the request (POST /api/hosting/pulls).")
        pr = step("request", lambda: _open_pr(h, path, token, branch, title, text, base),
                  f"{branch} is pushed: open the request again (POST /api/hosting/pulls) or on the website.")
        return {"branch": branch, "commit": head["commit"], **pr, "completed": done}
    return gitrepo._start_job("propose", work)


def _pr(h, root, r):
    """One open pull/merge request from the provider, every field checked; branch null when git would refuse it."""
    if h["provider"] == "github":
        head_repo, base_repo = _field(r, "head", "repo", "full_name"), _field(r, "base", "repo", "full_name")
        out = {"number": _field(r, "number", kind=int), "title": _field(r, "title"), "author": _field(r, "user", "login", limit=100),
               "branch": _field(r, "head", "ref", limit=300), "base": _field(r, "base", "ref", limit=300),
               "fork": head_repo is None or head_repo != base_repo, "forkRepo": head_repo if head_repo != base_repo else None,
               "updated": _field(r, "updated_at", limit=40), "url": _web_url(h, _field(r, "html_url")), "draft": _field(r, "draft", kind=bool)}
    else:
        out = {"number": _field(r, "iid", kind=int), "title": _field(r, "title"), "author": _field(r, "author", "username", limit=100),
               "branch": _field(r, "source_branch", limit=300), "base": _field(r, "target_branch", limit=300),
               "fork": _field(r, "source_project_id", kind=int) != _field(r, "target_project_id", kind=int), "forkRepo": None,
               "updated": _field(r, "updated_at", limit=40), "url": _web_url(h, _field(r, "web_url")), "draft": _field(r, "draft", kind=bool)}
    try:
        out["branch"] = gitrepo.branch_name(root, out["branch"])
    except ValueError:
        out["branch"], out["branchInvalid"] = None, True
    out["checks"] = None  # not cheaply available from the list endpoints
    return out


def list_pulls(root, query):
    h, path, remote = project(root, query.get("remote"))
    token = _token(h)
    if h["provider"] == "github":
        data, _ = _json(h, "GET", f"/repos/{path}/pulls", token, query={"state": "open", "per_page": 50, "sort": "updated", "direction": "desc"})
    else:
        data, _ = _json(h, "GET", f"/projects/{_proj(path)}/merge_requests", token,
                        query={"state": "opened", "per_page": 50, "order_by": "updated_at"})
    items = [_pr(h, root, r) for r in (data if isinstance(data, list) else []) if isinstance(r, dict)]
    return {"host": h["base"], "project": path, "remote": remote, "pulls": [p for p in items if p["number"]]}


def checkout_pull(root, body):
    """Fetches a pull/merge request's branch and switches to it (a job). The branch name comes from the provider
    (never the page) and is validated. A fork's branch is fetched by the request's own ref into a local
    pull/<number> branch with no upstream: read-only, nothing is added as a remote."""
    body = body if isinstance(body, dict) else {}
    number = body.get("number")
    if not isinstance(number, int) or isinstance(number, bool) or not 1 <= number <= 10**9:
        raise ValueError("Invalid number")
    h, path, remote = project(root, body.get("remote"))
    token = _token(h)
    r, _ = _json(h, "GET", f"/repos/{path}/pulls/{number}" if h["provider"] == "github"
                 else f"/projects/{_proj(path)}/merge_requests/{number}", token)
    pr = _pr(h, root, r if isinstance(r, dict) else {})
    if not pr["branch"]:
        raise ValueError(f"The request's branch name isn't one git accepts safely; ApiMan won't fetch it")
    gitrepo._on_branch(root, "check out a request")
    gitrepo._overrides(gitrepo._config(root), False, True)
    if pr["fork"]:
        src = f"refs/pull/{number}/head" if h["provider"] == "github" else f"refs/merge-requests/{number}/head"
        dest, local = f"refs/apiman/pull/{number}", f"pull/{number}"
    else:
        src, dest, local = f"refs/heads/{pr['branch']}", f"refs/remotes/{remote}/{pr['branch']}", pr["branch"]

    def work():
        # "+": only the remote-tracking ref (or ApiMan's own ref) follows the remote; no local branch is ever forced
        gitrepo._net(root, ["fetch", "--no-recurse-submodules", "--", remote, f"+{src}:{dest}"])
        existing = gitrepo._ref_exists(root, f"refs/heads/{local}")
        if existing:
            gitrepo._switch(root, ["switch", "--no-guess", "--no-recurse-submodules", "--", local])
        elif pr["fork"]:
            gitrepo._switch(root, ["switch", "--no-guess", "--no-recurse-submodules", "--no-track", "-c", local, dest])
        else:
            gitrepo._switch(root, ["switch", "--no-guess", "--no-recurse-submodules", "--track", "-c", local, dest])
        out = {"number": number, "branch": local, "fork": pr["fork"], "readOnly": pr["fork"], "existing": existing, **gitrepo._ab(root)}
        if pr["fork"]:
            out["note"] = ("This request comes from a fork: its branch was fetched read-only as " + local + ". Pushing it "
                           "won't update the request; suggest changes on the website instead.")
        elif existing:
            out["note"] = f"You already had {local}: switched to it as it was (behind: {out['behind']}). Pull to update it."
        return out
    return gitrepo._start_job("checkout", work)
