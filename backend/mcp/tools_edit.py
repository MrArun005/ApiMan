"""Tools that create and change what is in the data folder: collections, folders, requests, environments and
variables. With these an assistant can set an API up from nothing.

Two rules hold for everything here (docs/mcp.md → Full access, and its limits):

- **No secret is ever read back.** A variable's value is returned only when the variable is neither marked Secret
  nor named like one; everything else shows as •••. Setting a secret is allowed (write-only).
- **Credentials in a request are placeholders.** An auth field or a secret-looking header (Authorization,
  X-Api-Key, Cookie…) must reference a variable ({{token}}), never hold the value itself: the value lives in an
  environment, where it is masked, and never in a collection file that gets committed and shared.
"""
import json
import re

from .. import masking
from ..stores import SCHEMA_V21, StateStore
from .registry import obj, text, tool
from .tools_core import VAR_RE, raw_url, walk

METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
AUTH_FIELDS = {"bearer": ("token",), "basic": ("username", "password"), "apikey": ("key", "value", "in"), "noauth": (), "inherit": ()}
AUTH_SECRET = ("token", "password", "value")
PLACEHOLDER = re.compile(r"\s*(?:(?:Bearer|Basic|Token)\s+)?{{\s*[^{}]+?\s*}}\s*", re.I)
STR = {"type": "string"}
PAIRS = {"type": "object", "description": "name → value", "additionalProperties": {"type": "string"}}
AUTH = {"type": "object", "description": 'How the request signs in: {"type": "bearer", "token": "{{token}}"}, {"type": "basic", "username": "bob", "password": "{{password}}"}, '
                                         '{"type": "apikey", "key": "X-Api-Key", "value": "{{apiKey}}", "in": "header" | "query"}, {"type": "noauth"}, or {"type": "inherit"} (from the folder or collection). '
                                         "Secret parts must be {{variables}}: put the real value in an environment with set_variable."}


def _need_placeholder(what, value):
    if value and not PLACEHOLDER.fullmatch(str(value)):
        raise ValueError(f"{what} must be a variable, like {{{{token}}}}, not the value itself. Save the value with set_variable (secret: true) in an environment, "
                         "then reference it here: a credential written into a collection ends up in git and in everyone's copy.")


def _auth(a):
    if a is None:
        return None
    if not isinstance(a, dict) or a.get("type") not in AUTH_FIELDS:
        raise ValueError(f"auth.type is one of: {', '.join(AUTH_FIELDS)}. (OAuth 2.0 is set up in ApiMan itself: it needs a sign-in window.)")
    kind = a["type"]
    unknown = set(a) - {"type", *AUTH_FIELDS[kind]}
    if unknown:
        raise ValueError(f"auth of type {kind} takes: {', '.join(AUTH_FIELDS[kind]) or 'nothing else'} (not {', '.join(sorted(unknown))}).")
    for f in AUTH_SECRET:
        if f in a:
            _need_placeholder(f"auth.{f}", a[f])
    if kind in ("noauth", "inherit"):
        return {"type": kind}
    if kind == "apikey" and a.get("in", "header") not in ("header", "query"):
        raise ValueError('auth.in is "header" or "query".')
    return {"type": kind, kind: [{"key": f, "value": str(a[f]), "type": "string"} for f in AUTH_FIELDS[kind] if a.get(f) not in (None, "")]}


def _auth_out(auth):
    """An auth block as an assistant may see it: its type, and its fields with anything that isn't a placeholder hidden."""
    if not isinstance(auth, dict) or not auth.get("type"):
        return None
    out = {"type": auth["type"]}
    for p in auth.get(auth["type"]) or []:
        if isinstance(p, dict) and p.get("key"):
            v = str(p.get("value", ""))
            out[p["key"]] = v if p["key"] not in ("token", "password", "value", "accessToken", "clientSecret", "refreshToken") or PLACEHOLDER.fullmatch(v) or not v else "•••"
    return out


def _find_folder(col, path, create=False):
    """The folder at "A / B" in a collection (the collection itself for ""), made on the way when create is set."""
    node = col
    for name in [p.strip() for p in str(path or "").split("/") if p.strip()]:
        nxt = next((it for it in node.setdefault("item", []) if isinstance(it.get("item"), list) and it.get("name") == name), None)
        if nxt is None:
            if not create:
                raise ValueError(f"No folder {name!r} in {node.get('name') or 'the collection'}.")
            nxt = {"name": name, "item": []}
            node["item"].append(nxt)
        node = nxt
    return node


def _find_request(col, name):
    name = str(name or "").strip()
    found = [(it, p) for it, p in walk(col.get("item")) if it.get("name") == name or " / ".join([*(x.get("name", "") for x in p), it.get("name", "")]) == name]
    if not found:
        raise ValueError(f"No request {name!r}. Use list_requests to see them.")
    if len(found) > 1:
        raise ValueError(f"{len(found)} requests are called {name!r}: name it with its folder, e.g. 'Folder / {name}'.")
    return found[0]


def _script(events, listen):
    for e in events or []:
        if isinstance(e, dict) and e.get("listen") == listen:
            lines = (e.get("script") or {}).get("exec")
            return "\n".join(lines) if isinstance(lines, list) else str(lines or "")
    return ""


def _set_script(item, listen, code):
    events = [e for e in item.get("event") or [] if not (isinstance(e, dict) and e.get("listen") == listen)]
    if code and code.strip():
        events.append({"listen": listen, "script": {"type": "text/javascript", "exec": code.split("\n")}})
    if events:
        item["event"] = events
    else:
        item.pop("event", None)


def _save(ctx, meta, col):
    ctx.app.stores["collections"].put(meta["id"], col)


# ---------------------------------------------------------------- collections and folders
@tool("create_collection", "Create an empty collection. With the git layout on (get_settings), it is a folder of one file per request.",
      input=obj(required=["name"], name=text("The collection's name"), description=text("What this API is (optional)")),
      title="Create a collection", destructive=False, open_world=False)
def create_collection(ctx, a):
    name = str(a["name"]).strip()
    if not name:
        raise ValueError("Give the collection a name.")
    if any(c["name"].lower() == name.lower() for c in ctx.app.collections()):
        raise ValueError(f"A collection called {name!r} already exists.")
    data = {"info": {"name": name, "schema": SCHEMA_V21, **({"description": str(a["description"])} if a.get("description") else {})}, "item": []}
    layout = "v3" if StateStore(ctx.app.root).git_layout() else "json"
    return {"id": ctx.app.stores["collections"].create(data, None, layout), "name": name, "layout": "git (one file per request)" if layout == "v3" else "one JSON file"}


@tool("delete_collection", "Delete a whole collection and every request in it. Ask the user first.",
      input=obj(required=["collection"], collection=text("Collection name or id")), title="Delete a collection", destructive=True, open_world=False)
def delete_collection(ctx, a):
    meta, col = ctx.app.find_collection(a["collection"])
    n = sum(1 for _ in walk(col.get("item")))
    ctx.app.stores["collections"].delete(meta["id"])
    return {"deleted": meta["name"], "requests": n}


@tool("create_folder", "Create a folder in a collection (nested folders as 'Parent / Child').",
      input=obj(required=["collection", "folder"], collection=text("Collection name or id"), folder=text("Folder path, e.g. 'Orders' or 'Orders / Admin'"),
                auth=AUTH), title="Create a folder", destructive=False, idempotent=True, open_world=False)
def create_folder(ctx, a):
    meta, col = ctx.app.find_collection(a["collection"])
    node = _find_folder(col, a["folder"], create=True)
    if a.get("auth") is not None:
        node["auth"] = _auth(a["auth"])
    _save(ctx, meta, col)
    return {"collection": meta["name"], "folder": a["folder"]}


@tool("delete_folder", "Delete a folder and every request in it. Ask the user first.",
      input=obj(required=["collection", "folder"], collection=text("Collection name or id"), folder=text("Folder path, e.g. 'Orders / Admin'")),
      title="Delete a folder", destructive=True, open_world=False)
def delete_folder(ctx, a):
    meta, col = ctx.app.find_collection(a["collection"])
    parts = [p.strip() for p in str(a["folder"]).split("/") if p.strip()]
    if not parts:
        raise ValueError("Name the folder to delete.")
    parent = _find_folder(col, " / ".join(parts[:-1]))
    hit = next((it for it in parent.get("item", []) if isinstance(it.get("item"), list) and it.get("name") == parts[-1]), None)
    if hit is None:
        raise ValueError(f"No folder {parts[-1]!r} there.")
    n = sum(1 for _ in walk(hit.get("item")))
    parent["item"].remove(hit)
    _save(ctx, meta, col)
    return {"deleted": a["folder"], "requests": n}


# ---------------------------------------------------------------- requests
@tool("get_request", "A saved request in full: method, URL, headers, body, auth, description and its pre-request and test scripts. Credentials show as their {{variable}} or •••.",
      input=obj(required=["collection", "request"], collection=text("Collection name or id"), request=text("Request name, or 'Folder / Name'")),
      title="Get a request", read_only=True, open_world=False)
def get_request(ctx, a):
    meta, col = ctx.app.find_collection(a["collection"])
    item, parents = _find_request(col, a["request"])
    req = item["request"] if isinstance(item["request"], dict) else {"url": item["request"], "method": "GET"}
    body = req.get("body") or {}
    out = {"name": item.get("name"), "folder": " / ".join(p.get("name", "") for p in parents), "method": str(req.get("method") or "GET").upper(), "url": masking.mask_url(raw_url(req)[0]),
           "headers": masking.mask_headers({h.get("key"): h.get("value", "") for h in req.get("header") or [] if isinstance(h, dict) and h.get("key") and not h.get("disabled")
                                            and not PLACEHOLDER.fullmatch(str(h.get("value", "")))})
           | {h["key"]: h.get("value", "") for h in req.get("header") or [] if isinstance(h, dict) and h.get("key") and not h.get("disabled") and PLACEHOLDER.fullmatch(str(h.get("value", "")))},
           "auth": _auth_out(req.get("auth")) or {"type": "inherit"}}
    if body.get("mode") == "raw":
        out["body"] = masking.mask_body(body.get("raw") or "")
        out["bodyType"] = ((body.get("options") or {}).get("raw") or {}).get("language") or "text"
    elif body.get("mode") in ("urlencoded", "formdata"):
        out["bodyType"] = "form" if body["mode"] == "urlencoded" else "form-data"
        out["form"] = {p.get("key"): "•••" if masking.secret_name(p.get("key", "")) and not PLACEHOLDER.fullmatch(str(p.get("value", ""))) else p.get("value", "<file>" if p.get("type") == "file" else "")
                       for p in body.get(body["mode"]) or [] if isinstance(p, dict) and p.get("key")}
    elif body.get("mode") == "graphql":
        out["bodyType"], out["body"] = "graphql", json.dumps(body.get("graphql") or {})
    if isinstance(req.get("description"), str) and req["description"]:
        out["description"] = req["description"]
    for listen, key in (("prerequest", "preRequestScript"), ("test", "tests")):
        code = _script(item.get("event"), listen)
        if code:
            out[key] = code
    examples = [r.get("name") for r in item.get("response") or [] if isinstance(r, dict)]
    if examples:
        out["examples"] = examples
    return out


@tool("save_request", "Create a request, or change one that exists (only the fields you give change). Use {{variables}} for anything that differs between environments, "
      "and always for credentials. Scripts use Postman's pm.* commands (pm.test, pm.expect, pm.response, pm.environment.set…).",
      input=obj(required=["collection", "request"], collection=text("Collection name or id"), request=text("Request name, or 'Folder / Name' (the folder is created if needed)"),
                method={"type": "string", "enum": list(METHODS)}, url=text("The URL, e.g. {{baseUrl}}/users/:id?active=true"),
                headers={**PAIRS, "description": "Header name → value. Replaces the request's headers. Secret headers (Authorization, X-Api-Key, Cookie…) must be {{variables}}."},
                body=text("The raw body (JSON as text, XML, plain text), or a GraphQL query when bodyType is graphql"),
                bodyType={"type": "string", "enum": ["json", "text", "xml", "html", "form", "graphql", "none"], "description": "What the body is (default json when a body is given)"},
                form={**PAIRS, "description": "Fields of a URL-encoded form body (bodyType form)"}, graphqlVariables=text("GraphQL variables as JSON text"),
                auth=AUTH, description=text("What the request does"), preRequestScript=text("JavaScript run before the request ('' removes it)"),
                tests=text("JavaScript run after the response: pm.test(...) assertions ('' removes it)"), newName=text("Rename the request to this")),
      title="Create or change a request", destructive=False, idempotent=True, open_world=False)
def save_request(ctx, a):
    meta, col = ctx.app.find_collection(a["collection"])
    parts = [p.strip() for p in str(a["request"]).split("/") if p.strip()]
    if not parts:
        raise ValueError("Give the request a name.")
    name, folder_path = parts[-1], " / ".join(parts[:-1])
    try:
        item, found_in = _find_request(col, a["request"])
        parts = [*(p.get("name", "") for p in found_in), item.get("name", "")]
        created = False
    except ValueError as e:
        if "requests are called" in str(e):
            raise
        folder = _find_folder(col, folder_path, create=True)
        item = {"name": name, "request": {"method": "GET", "header": [], "url": {"raw": ""}}}
        folder.setdefault("item", []).append(item)
        created = True
    if not isinstance(item["request"], dict):
        item["request"] = {"method": "GET", "header": [], "url": {"raw": str(item["request"])}}
    req = item["request"]
    if created and not a.get("url"):
        raise ValueError("A new request needs a url.")
    if a.get("method"):
        req["method"] = a["method"]
    if a.get("url") is not None:
        url = str(a["url"]).strip()
        if re.search(r"://[^/@\s]+:[^/@\s]+@", url) and not re.search(r"://[^/@\s]*{{", url):
            raise ValueError("Don't put a user name and password in the URL: use auth (type basic) with {{variables}}.")
        for k, v in re.findall(r"[?&]([^=&#]+)=([^&#]*)", url):
            if masking.secret_name(k):
                _need_placeholder(f"The {k} parameter in the URL", v)
        path_vars = [{"key": k, "value": ""} for k in dict.fromkeys(re.findall(r"(?<=/):([A-Za-z_][A-Za-z0-9_]*)", url.split("?")[0].split("://", 1)[-1]))]
        old = {v.get("key"): v for v in (req.get("url") or {}).get("variable") or []} if isinstance(req.get("url"), dict) else {}
        req["url"] = {"raw": url, **({"variable": [old.get(v["key"], v) for v in path_vars]} if path_vars else {})}
    if a.get("headers") is not None:
        for k, v in a["headers"].items():
            if masking.secret_name(k):
                _need_placeholder(f"The {k} header", v)
        req["header"] = [{"key": str(k), "value": str(v)} for k, v in a["headers"].items()]
    kind = a.get("bodyType") or ("json" if a.get("body") is not None else "form" if a.get("form") is not None else None)
    if kind == "none":
        req.pop("body", None)
    elif kind == "form":
        for k, v in (a.get("form") or {}).items():
            if masking.secret_name(k):
                _need_placeholder(f"The form field {k}", v)
        req["body"] = {"mode": "urlencoded", "urlencoded": [{"key": str(k), "value": str(v)} for k, v in (a.get("form") or {}).items()]}
    elif kind == "graphql":
        req["body"] = {"mode": "graphql", "graphql": {"query": a.get("body") or "", "variables": a.get("graphqlVariables") or ""}}
    elif kind:
        if a.get("body") is None:
            raise ValueError("Give the body.")
        if kind == "json":
            try:
                json.loads(VAR_RE.sub("0", a["body"]))
            except ValueError as e:
                raise ValueError(f"The body isn't valid JSON ({e}). Fix it, or set bodyType to text.") from None
        req["body"] = {"mode": "raw", "raw": a["body"], "options": {"raw": {"language": kind}}}
    if a.get("auth") is not None:
        auth = _auth(a["auth"])
        if auth["type"] == "inherit":
            req.pop("auth", None)
        else:
            req["auth"] = auth
    if a.get("description") is not None:
        req["description"] = str(a["description"])
    for key, listen in (("preRequestScript", "prerequest"), ("tests", "test")):
        if a.get(key) is not None:
            _set_script(item, listen, a[key])
    if a.get("newName"):
        item["name"] = str(a["newName"]).strip()
    _save(ctx, meta, col)
    return {"collection": meta["name"], "request": " / ".join([*parts[:-1], item["name"]]), "created": created, "method": req.get("method"), "url": masking.mask_url(raw_url(req)[0]),
            "variables": sorted({m for m in VAR_RE.findall(json.dumps(req)) if not m.startswith("$")})}


@tool("delete_request", "Delete a saved request. Ask the user first.",
      input=obj(required=["collection", "request"], collection=text("Collection name or id"), request=text("Request name, or 'Folder / Name'")),
      title="Delete a request", destructive=True, open_world=False)
def delete_request(ctx, a):
    meta, col = ctx.app.find_collection(a["collection"])
    item, parents = _find_request(col, a["request"])
    (parents[-1] if parents else col)["item"].remove(item)
    _save(ctx, meta, col)
    return {"deleted": a["request"], "collection": meta["name"]}


@tool("set_collection_auth", "Set the auth every request of a collection inherits (secret parts as {{variables}}).",
      input=obj(required=["collection", "auth"], collection=text("Collection name or id"), auth=AUTH), title="Set a collection's auth", destructive=False, idempotent=True, open_world=False)
def set_collection_auth(ctx, a):
    meta, col = ctx.app.find_collection(a["collection"])
    auth = _auth(a["auth"])
    if auth["type"] == "inherit":
        col.pop("auth", None)
    else:
        col["auth"] = auth
    _save(ctx, meta, col)
    return {"collection": meta["name"], "auth": _auth_out(col.get("auth")) or {"type": "none"}}


# ---------------------------------------------------------------- environments and variables
def _env_doc(ctx, ref, create=False):
    store = ctx.app.stores["environments"]
    if str(ref).strip().lower() == "globals":
        try:
            return "globals.json", store.get("globals.json")
        except (FileNotFoundError, ValueError, KeyError):
            return "globals.json", {"name": "Globals", "values": [], "_postman_variable_scope": "globals"}
    rows = ctx.app.environments()
    hit = next((e for e in rows if e["id"] == ref), None) or next((e for e in rows if e["name"].lower() == str(ref).strip().lower()), None)
    if not hit:
        raise ValueError(f"No environment {ref!r}. Environments: {', '.join(e['name'] for e in rows) or 'none'} (create_environment makes one).")
    return hit["id"], store.get(hit["id"])


def _visible(v):
    """A variable for an assistant: its value only when it is neither marked Secret nor named like one."""
    secret = v.get("type") == "secret" or masking.secret_name(v.get("key", ""))
    return {"name": v.get("key"), "secret": bool(secret), "value": "•••" if secret and v.get("value") not in (None, "") else str(v.get("value", "")),
            **({"enabled": False} if v.get("enabled") is False or v.get("disabled") else {})}


@tool("create_environment", "Create an environment (Dev, Staging, Production…), optionally with starting variables. Secrets are added with set_variable.",
      input=obj(required=["name"], name=text("The environment's name"), variables={**PAIRS, "description": "Variable name → value, for values that aren't secret (base URLs, ids)"}),
      title="Create an environment", destructive=False, open_world=False)
def create_environment(ctx, a):
    name = str(a["name"]).strip()
    if not name or name.lower() == "globals":
        raise ValueError("Give the environment a name (Globals already exists: use set_variable with environment 'globals').")
    if any(e["name"].lower() == name.lower() for e in ctx.app.environments()):
        raise ValueError(f"An environment called {name!r} already exists.")
    values = []
    for k, v in (a.get("variables") or {}).items():
        if masking.secret_name(k):
            raise ValueError(f"{k!r} looks like a secret: add it with set_variable and secret: true, so it is kept out of git and never shown.")
        values.append({"key": str(k), "value": str(v), "type": "default", "enabled": True})
    layout = "v3" if StateStore(ctx.app.root).git_layout() else "json"
    return {"id": ctx.app.stores["environments"].create({"name": name, "values": values}, None, layout), "name": name, "variables": [v["key"] for v in values]}


@tool("get_variables", "The variables of an environment, of Globals, or of a collection. Values are shown only for variables that aren't secret; secrets show as •••.",
      input=obj(environment=text("Environment name or id, or 'globals'"), collection=text("Or: a collection, for its own variables")),
      title="Get variables", read_only=True, open_world=False)
def get_variables(ctx, a):
    if a.get("collection"):
        meta, col = ctx.app.find_collection(a["collection"])
        return {"collection": meta["name"], "variables": [_visible(v) for v in col.get("variable") or [] if isinstance(v, dict) and v.get("key")]}
    if not a.get("environment"):
        raise ValueError("Name an environment ('globals' for Globals) or a collection.")
    _, doc = _env_doc(ctx, a["environment"])
    return {"environment": doc.get("name"), "variables": [_visible(v) for v in doc.get("values") or [] if isinstance(v, dict) and v.get("key")]}


@tool("set_variable", "Set a variable in an environment, in Globals, or on a collection. Mark tokens, passwords and keys secret: they are then stored outside git, masked "
      "everywhere, and can never be read back. Better still, ask the user to type a secret into ApiMan themselves so it never passes through this conversation.",
      input=obj(required=["name", "value"], name=text("Variable name, as used in {{name}}"), value=text("Its value"), environment=text("Environment name or id, or 'globals'"),
                collection=text("Or: a collection, for a collection variable"), secret={"type": "boolean", "description": "true for a token, password or key"}),
      title="Set a variable", destructive=False, idempotent=True, open_world=False)
def set_variable(ctx, a):
    key = str(a["name"]).strip()
    if not key or "{" in key or "}" in key:
        raise ValueError("A variable's name has no { or } in it.")
    secret = bool(a.get("secret")) or masking.secret_name(key)
    if secret:
        ctx.hide(a["value"])
    row = {"key": key, "value": str(a["value"]), "type": "secret" if secret else "default", "enabled": True}
    if a.get("collection"):
        meta, col = ctx.app.find_collection(a["collection"])
        col["variable"] = [v for v in col.get("variable") or [] if v.get("key") != key] + [{k: v for k, v in row.items() if k != "enabled"}]
        _save(ctx, meta, col)
        return {"collection": meta["name"], "name": key, "secret": secret}
    if not a.get("environment"):
        raise ValueError("Name an environment ('globals' for Globals) or a collection.")
    doc_id, doc = _env_doc(ctx, a["environment"])
    doc["values"] = [v for v in doc.get("values") or [] if v.get("key") != key] + [row]
    store = ctx.app.stores["environments"]
    if doc_id == "globals.json" and not store.exists("globals.json"):
        store.put("globals.json", doc)
    else:
        store.put(doc_id, doc)
    return {"environment": doc.get("name"), "name": key, "secret": secret}


@tool("delete_variable", "Remove a variable from an environment, Globals or a collection. Ask the user first.",
      input=obj(required=["name"], name=text("Variable name"), environment=text("Environment name or id, or 'globals'"), collection=text("Or: a collection")),
      title="Delete a variable", destructive=True, open_world=False)
def delete_variable(ctx, a):
    key = str(a["name"]).strip()
    if a.get("collection"):
        meta, col = ctx.app.find_collection(a["collection"])
        before = len(col.get("variable") or [])
        col["variable"] = [v for v in col.get("variable") or [] if v.get("key") != key]
        _save(ctx, meta, col)
        return {"collection": meta["name"], "deleted": before != len(col["variable"])}
    if not a.get("environment"):
        raise ValueError("Name an environment ('globals' for Globals) or a collection.")
    doc_id, doc = _env_doc(ctx, a["environment"])
    before = len(doc.get("values") or [])
    doc["values"] = [v for v in doc.get("values") or [] if v.get("key") != key]
    ctx.app.stores["environments"].put(doc_id, doc)
    return {"environment": doc.get("name"), "deleted": before != len(doc["values"])}


@tool("delete_environment", "Delete an environment and its variables. Ask the user first.",
      input=obj(required=["environment"], environment=text("Environment name or id")), title="Delete an environment", destructive=True, open_world=False)
def delete_environment(ctx, a):
    doc_id, doc = _env_doc(ctx, a["environment"])
    if doc_id == "globals.json":
        raise ValueError("Globals can't be deleted: delete its variables instead.")
    ctx.app.stores["environments"].delete(doc_id)
    return {"deleted": doc.get("name")}


@tool("import_collection", "Import a Postman collection (v2.1 JSON, as text) as a new collection. Credentials found in it are kept as they are: review it with the user.",
      input=obj(required=["json"], json=text("The collection's JSON")), title="Import a Postman collection", destructive=False, open_world=False)
def import_collection(ctx, a):
    try:
        data = json.loads(a["json"])
    except ValueError as e:
        raise ValueError(f"That isn't JSON ({e}).") from None
    if not (isinstance(data, dict) and isinstance(data.get("info"), dict) and isinstance(data.get("item"), list)):
        raise ValueError("That isn't a Postman v2.1 collection (it needs info and item).")
    layout = "v3" if StateStore(ctx.app.root).git_layout() else "json"
    doc_id = ctx.app.stores["collections"].create(data, None, layout)
    return {"id": doc_id, "name": data["info"].get("name"), "requests": sum(1 for _ in walk(data.get("item")))}
