"""Importing through MCP: a cURL command as a saved request, an OpenAPI or Swagger spec as a collection.

Both are Python ports of what the app's Import does in the page (js/curl.js, js/openapi.js), so a request imported by
an assistant is the same one a person would get. One thing differs: a credential found in a cURL command is never
written into the collection. Its value goes into a secret variable and the request refers to it as {{name}}
(docs/mcp.md → Full access → Its limits).
"""
import json
import re
import urllib.parse
from pathlib import Path

from .. import masking
from ..stores import SCHEMA_V21, StateStore
from .registry import obj, text, tool
from .spec_yaml import parse_spec_text
from .tools_core import walk
from .tools_edit import PLACEHOLDER, _env_doc, _find_folder, _save

SPEC_LIMIT = 20 * 1024 * 1024
UNSET = object()  # JavaScript's undefined: "no example", which is not the same as an example that is null


# ---------------------------------------------------------------- cURL
def shell_split(s):
    """A command line as its arguments, the way a shell reads it (quotes, $'…', line continuations)."""
    out, cur, in_tok, i = [], [], False, 0
    s = re.sub(r"[\\^]\r?\n", " ", s)
    while i < len(s):
        c = s[i]
        if c == "'":
            in_tok = True
            j = s.find("'", i + 1)
            if j == -1:
                raise ValueError("Unclosed single quote in the cURL command.")
            cur.append(s[i + 1:j])
            i = j
        elif c == '"':
            in_tok = True
            i += 1
            while i < len(s) and s[i] != '"':
                if s[i] == "\\" and i + 1 < len(s) and s[i + 1] in '"\\$`':
                    i += 1
                cur.append(s[i])
                i += 1
            if i >= len(s):
                raise ValueError("Unclosed double quote in the cURL command.")
        elif c == "$" and s[i + 1:i + 2] == "'":
            in_tok = True
            i += 2
            while i < len(s) and s[i] != "'":
                if s[i] == "\\" and i + 1 < len(s):
                    i += 1
                    cur.append({"n": "\n", "t": "\t", "r": "\r"}.get(s[i], s[i]))
                else:
                    cur.append(s[i])
                i += 1
        elif c.isspace():
            if in_tok:
                out.append("".join(cur))
                cur, in_tok = [], False
        elif c == "\\" and i + 1 < len(s):
            in_tok = True
            i += 1
            cur.append(s[i])
        else:
            in_tok = True
            cur.append(c)
        i += 1
    if in_tok:
        out.append("".join(cur))
    return out


TAKES_ARG = {"-o", "--output", "-w", "--write-out", "-m", "--max-time", "--connect-timeout", "--retry", "-x", "--proxy", "--cacert", "--cert", "--key", "-T", "--upload-file",
             "-r", "--range", "--limit-rate", "-c", "--cookie-jar", "--resolve", "--retry-delay", "--retry-max-time", "-E", "--capath", "--interface", "--proxy-user", "-U",
             "--oauth2-bearer", "--aws-sigv4", "--ciphers", "--tls-max", "--max-redirs", "-K", "--config", "-D", "--dump-header", "--connect-to", "--trace", "--trace-ascii",
             "--stderr", "-z", "--time-cond", "-y", "--speed-time", "-Y", "--speed-limit", "--keepalive-time", "--noproxy", "--unix-socket", "--pinnedpubkey", "--cert-type",
             "--key-type", "--pass", "--dns-servers", "--local-port", "-C", "--continue-at", "--max-filesize", "-Q", "--quote", "--request-target", "--proto", "--proto-default"}


def parse_curl(cmd):
    """A cURL command → {"method", "url", "headers": [[name, value]], "basic": (user, password) | None, "body": a Postman body | None}."""
    tokens = shell_split(cmd.strip())
    if not tokens or not re.fullmatch(r"(?i)curl(\.exe)?", tokens[0]):
        raise ValueError("That doesn't look like a cURL command (it should start with curl).")
    headers, data, form, method, url, get_mode, basic, bearer = [], [], [], "", "", False, None, None
    i = 1
    while i < len(tokens):
        tk = tokens[i]
        long = re.fullmatch(r"(--[\w-]+)=(.*)", tk, re.S)
        flag = long.group(1) if long else tk

        def val():
            nonlocal i
            if long:
                return long.group(2)
            if i + 1 >= len(tokens):
                raise ValueError(f"{tk} needs a value.")
            i += 1
            return tokens[i]

        if flag in ("-X", "--request"):
            method = val().upper()
            if not re.fullmatch(r"[A-Z]{1,16}", method):
                raise ValueError(f'"{method}" isn\'t a valid HTTP method.')
        elif re.fullmatch(r"-X[A-Z]+", tk):
            method = tk[2:]
        elif flag in ("-H", "--header"):
            name, sep, value = val().partition(":")
            if sep and name.strip():
                headers.append([name.strip(), value.strip()])
        elif flag in ("-d", "--data", "--data-raw", "--data-binary", "--data-ascii"):
            data.append(val())
        elif flag == "--data-urlencode":
            k, sep, v = val().partition("=")
            data.append(f"{k}={urllib.parse.quote(v, safe='')}" if sep else urllib.parse.quote(k, safe=""))
        elif flag == "--json":
            data.append(val())
            headers += [["Content-Type", "application/json"], ["Accept", "application/json"]]
        elif flag in ("-F", "--form", "--form-string"):
            k, _, v = val().partition("=")
            form.append({"key": k, "type": "file", "src": v[1:].split(";")[0]} if v.startswith("@") and flag != "--form-string" else {"key": k, "value": v, "type": "text"})
        elif flag in ("-u", "--user"):
            user, _, password = val().partition(":")
            basic = (user, password)
        elif flag == "--oauth2-bearer":
            bearer = val()
        elif flag in ("-A", "--user-agent"):
            headers.append(["User-Agent", val()])
        elif flag in ("-e", "--referer"):
            headers.append(["Referer", val()])
        elif flag in ("-b", "--cookie"):
            headers.append(["Cookie", val()])
        elif flag in ("-G", "--get"):
            get_mode = True
        elif flag in ("-I", "--head"):
            method = "HEAD"
        elif flag == "--url":
            url = val()
        elif flag in TAKES_ARG:
            val()
        elif tk.startswith("-"):
            pass  # -s, -L, -k, -v, --compressed…: no value
        elif not url:
            url = tk
        i += 1
    if not url:
        raise ValueError("No URL found in the cURL command.")
    userinfo = re.match(r"(?i)([a-z][a-z0-9+.-]*://)([^/@?#]*)@", url)
    if userinfo:
        user, _, password = userinfo.group(2).partition(":")
        basic = basic or (urllib.parse.unquote(user), urllib.parse.unquote(password))
        url = userinfo.group(1) + url[userinfo.end():]
    if bearer and not any(h[0].lower() == "authorization" for h in headers):
        headers.append(["Authorization", f"Bearer {bearer}"])
    if get_mode and data:
        url += ("&" if "?" in url else "?") + "&".join(data)
        data = []
    body = None
    if form:
        body = {"mode": "formdata", "formdata": form}
    elif data:
        joined = "&".join(data)
        ct = next((h for h in headers if h[0].lower() == "content-type"), None)
        try:
            body = {"mode": "raw", "raw": json.dumps(json.loads(joined), indent=2, ensure_ascii=False), "options": {"raw": {"language": "json"}}}
        except ValueError:
            if (not ct or "urlencoded" in ct[1].lower()) and re.fullmatch(r"[^=&\s]+=[^&]*(&[^=&\s]+=[^&]*)*", joined):
                body = {"mode": "urlencoded", "urlencoded": [{"key": urllib.parse.unquote_plus(k), "value": urllib.parse.unquote_plus(v)}
                                                             for k, _, v in (p.partition("=") for p in joined.split("&"))]}
                if ct:
                    headers.remove(ct)
            else:
                body = {"mode": "raw", "raw": joined, "options": {"raw": {"language": "text"}}}
    return {"method": method or ("POST" if data or form else "GET"), "url": url, "headers": headers, "basic": basic, "body": body}


class Secrets:
    """The credentials taken out of an imported request: each gets a variable name, and the request gets {{name}}."""

    def __init__(self):
        self.found = {}

    def name_for(self, label, value):
        words = [w for w in re.split(r"[^A-Za-z0-9]+", re.sub(r"(?i)^x[-_]", "", str(label))) if w] or ["secret"]
        base = words[0][0].lower() + words[0][1:] + "".join(w[0].upper() + w[1:] for w in words[1:])
        base = {"authorization": "token", "proxyAuthorization": "proxyToken"}.get(base, base)
        name, n = base, 1
        while name in self.found and self.found[name] != value:
            n += 1
            name = f"{base}{n}"
        self.found[name] = value
        return name

    def take(self, label, value):
        """value with its secret part replaced by a variable ("Bearer abc" → "Bearer {{token}}")."""
        value = str(value)
        if not value or PLACEHOLDER.fullmatch(value) or re.fullmatch(r"\s*{{[^{}]+}}\s*", value):
            return value
        scheme = re.match(r"(?i)\s*(Bearer|Basic|Token|Digest|ApiKey)\s+(?=\S)", value) if str(label).lower().endswith("authorization") else None
        secret = value[scheme.end():] if scheme else value
        return (f"{scheme.group(1)} " if scheme else "") + "{{" + self.name_for(label, secret) + "}}"

    def in_json(self, node):
        if isinstance(node, dict):
            for k, v in node.items():
                if isinstance(v, str) and masking.secret_name(k):
                    node[k] = self.take(k, v)
                else:
                    self.in_json(v)
        elif isinstance(node, list):
            for v in node:
                self.in_json(v)


def curl_to_item(cmd, name=None):
    """(the Postman item, the secrets taken out of it as {variable: value})."""
    p, s = parse_curl(cmd), Secrets()
    scheme, sep, rest = p["url"].partition("?")
    if sep:
        query, hash_sep, frag = rest.partition("#")
        pairs = []
        for pair in query.split("&"):
            k, eq, v = pair.partition("=")
            pairs.append(f"{k}={s.take(urllib.parse.unquote_plus(k), urllib.parse.unquote_plus(v))}" if eq and masking.secret_name(urllib.parse.unquote_plus(k)) else pair)
        p["url"] = scheme + "?" + "&".join(pairs) + hash_sep + frag
    request = {"method": p["method"], "header": [{"key": k, "value": s.take(k, v) if masking.secret_name(k) else v} for k, v in p["headers"]], "url": {"raw": p["url"]}}
    if p["basic"]:
        user, password = p["basic"]
        request["auth"] = {"type": "basic", "basic": [{"key": "username", "value": user, "type": "string"}, {"key": "password", "value": s.take("password", password), "type": "string"}]}
    body = p["body"]
    if body:
        for row in body.get("urlencoded") or body.get("formdata") or []:
            if row.get("type") != "file" and masking.secret_name(row["key"]):
                row["value"] = s.take(row["key"], row["value"])
        if body["mode"] == "raw" and body["options"]["raw"]["language"] == "json":
            doc = json.loads(body["raw"])
            s.in_json(doc)
            body["raw"] = json.dumps(doc, indent=2, ensure_ascii=False)
        request["body"] = body
    if not name:
        try:
            name = f"{p['method']} {urllib.parse.urlsplit(p['url'] if '://' in p['url'] else 'http://' + p['url']).path or '/'}"
        except ValueError:
            name = "Imported from cURL"
    return {"name": name, "request": request}, s.found


@tool("import_curl", "Save a cURL command as a request in a collection: method, URL, headers, body and sign-in are read from it. A token, password or key in the command is not "
      "written into the request: it is saved as a secret variable (on the collection, or in the environment you name) and the request uses {{its name}}.",
      input=obj(required=["collection", "curl"], collection=text("Collection name or id"), curl=text("The whole cURL command"),
                request=text("What to call it, or 'Folder / Name' (default: its method and path)"), environment=text("Put the secrets found in this environment instead of on the collection")),
      title="Import a cURL command", destructive=False, open_world=False)
def import_curl(ctx, a):
    meta, col = ctx.app.find_collection(a["collection"])
    parts = [x.strip() for x in str(a.get("request") or "").split("/") if x.strip()]
    item, found = curl_to_item(a["curl"], parts[-1] if parts else None)
    for value in found.values():
        ctx.hide(value)
    folder = _find_folder(col, " / ".join(parts[:-1]), create=True)
    if any(it.get("name") == item["name"] and "request" in it for it in folder.get("item") or []):
        raise ValueError(f"A request called {item['name']!r} is already there: give this one another name (request), or change that one with save_request.")
    env = _env_doc(ctx, a["environment"]) if a.get("environment") and found else None  # before anything is written: a wrong name changes nothing
    folder.setdefault("item", []).append(item)
    if env:
        doc_id, doc = env
        doc["values"] = [v for v in doc.get("values") or [] if v.get("key") not in found] + [{"key": k, "value": v, "type": "secret", "enabled": True} for k, v in found.items()]
        ctx.app.stores["environments"].put(doc_id, doc)
    elif found:
        col["variable"] = [v for v in col.get("variable") or [] if v.get("key") not in found] + [{"key": k, "value": v, "type": "secret"} for k, v in found.items()]
    _save(ctx, meta, col)
    req = item["request"]
    return {"collection": meta["name"], "request": " / ".join([*parts[:-1], item["name"]]), "method": req["method"], "url": req["url"]["raw"],
            "headers": [h["key"] for h in req["header"]], "body": (req.get("body") or {}).get("mode", "none"),
            "secretVariables": sorted(found), "savedIn": (env[1].get("name") if env else f"collection {meta['name']}") if found else None}


# ---------------------------------------------------------------- OpenAPI
def is_openapi(d):
    return isinstance(d, dict) and (isinstance(d.get("openapi"), str) or str(d.get("swagger")) == "2.0") and isinstance(d.get("paths"), dict)


def _js(v):
    """A value as text the way JavaScript's String() / JSON.stringify writes it."""
    if v is None or v is UNSET:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, (dict, list)):
        return json.dumps(v, separators=(",", ":"), ensure_ascii=False)
    return str(v)


def _pretty(v):
    return json.dumps(v, indent=2, ensure_ascii=False)


def _first_line(v):
    return str(v or "").split("\n")[0]


FORMATS = {"date-time": "2024-01-01T00:00:00Z", "date": "2024-01-01", "time": "12:00:00", "email": "user@example.com", "uuid": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
           "uri": "https://example.com", "url": "https://example.com", "hostname": "example.com", "ipv4": "192.0.2.1", "ipv6": "2001:db8::1", "byte": "U3dhZ2dlciByb2Nrcw==",
           "password": "password", "binary": ""}
HTTP_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")


def openapi_to_collection(spec):
    """OpenAPI 3.x or Swagger 2.0 → a Postman v2.1 collection: folders by tag, example bodies, auth as variables, and contract tests."""
    v2 = not spec.get("openapi")

    def is_obj(o):
        return isinstance(o, dict)

    def pointer(ref):
        if not isinstance(ref, str) or not ref.startswith("#/"):
            return None  # external files can't be followed
        cur = spec
        for part in ref[2:].split("/"):
            k = urllib.parse.unquote(part).replace("~1", "/").replace("~0", "~")
            if isinstance(cur, list) and k.isdigit() and int(k) < len(cur):
                cur = cur[int(k)]
            elif isinstance(cur, dict) and k in cur:
                cur = cur[k]
            else:
                return None
        return cur

    def deref(o):
        n = 0
        while is_obj(o) and isinstance(o.get("$ref"), str) and n < 20:
            o, n = pointer(o["$ref"]), n + 1
        return o if is_obj(o) else {}

    def sample(schema, stack=(), mode="request"):
        if len(stack) > 12:
            return UNSET
        ref = schema["$ref"] if is_obj(schema) and isinstance(schema.get("$ref"), str) else None
        if ref and ref in stack:
            return UNSET
        st = (*stack, ref)
        s = deref(schema)
        if "example" in s:
            return s["example"]
        if isinstance(s.get("examples"), list) and s["examples"]:
            return s["examples"][0]
        for k in ("const", "default"):
            if k in s:
                return s[k]
        if isinstance(s.get("enum"), list) and s["enum"]:
            return s["enum"][0]
        if isinstance(s.get("allOf"), list):
            parts = [sample(x, st, mode) for x in s["allOf"]]
            own = sample({k: v for k, v in s.items() if k != "allOf"}, st, mode) if is_obj(s.get("properties")) else UNSET
            if all(p is UNSET or is_obj(p) for p in [*parts, own]):
                merged = {}
                for p in [*parts, own]:
                    if is_obj(p):
                        merged.update(p)
                return merged
            return next((p for p in parts if p is not UNSET), UNSET)
        for k in ("oneOf", "anyOf"):
            if isinstance(s.get(k), list) and s[k]:
                return sample(s[k][0], st, mode)
        kind = next((x for x in s["type"] if x != "null"), None) if isinstance(s.get("type"), list) else s.get("type")
        if kind == "object" or (not kind and (is_obj(s.get("properties")) or is_obj(s.get("additionalProperties")))):
            o = {}
            for k, p in (s["properties"] if is_obj(s.get("properties")) else {}).items():
                pd = deref(p)
                if (mode == "request" and pd.get("readOnly")) or (mode == "response" and pd.get("writeOnly")):
                    continue
                v = sample(p, st, mode)
                if v is not UNSET:
                    o[str(k)] = v
            if not o and is_obj(s.get("additionalProperties")):
                v = sample(s["additionalProperties"], st, mode)
                if v is not UNSET:
                    o["key"] = v
            return o
        if kind == "array":
            v = sample(s.get("items"), st, mode)
            return [] if v is UNSET else [v]
        if kind in ("integer", "number"):
            low = s.get("minimum")
            return low if isinstance(low, (int, float)) and not isinstance(low, bool) else 0
        if kind == "boolean":
            return True
        if kind == "string" or (not kind and s.get("format")):
            return FORMATS.get(s.get("format"), "string")
        return UNSET

    def as_text(v):
        return ",".join(_js(x) for x in v) if isinstance(v, list) else _js(v)

    def param_value(p):
        if "example" in p:
            return _js(p["example"])
        if is_obj(p.get("examples")) and p["examples"]:
            e = deref(next(iter(p["examples"].values())))
            if "value" in e:
                return _js(e["value"])
        return as_text(sample(p if v2 else (p.get("schema") or {})))

    if v2:
        scheme = (spec["schemes"][0] if isinstance(spec.get("schemes"), list) and spec["schemes"] else None) or "https"
        base = f"{scheme}://{spec['host']}{spec.get('basePath') or ''}" if spec.get("host") else str(spec.get("basePath") or "")
    else:
        srv = spec["servers"][0] if isinstance(spec.get("servers"), list) and spec["servers"] and is_obj(spec["servers"][0]) else {"url": ""}

        def server_var(m):
            d = srv["variables"][m.group(1)].get("default") if is_obj(srv.get("variables")) and is_obj(srv["variables"].get(m.group(1))) else None
            return m.group(0) if d is None else _js(d)
        base = re.sub(r"{([^{}]+)}", server_var, str(srv.get("url") or ""))
    base = base.rstrip("/")
    if not re.match(r"(?i)[a-z][\w+.-]*://", base):
        base = "http://localhost" + ("/" if base and not base.startswith("/") else "") + base
    variables = [{"key": "baseUrl", "value": base}]

    def add_var(key):
        if not any(v["key"] == key for v in variables):
            variables.append({"key": key, "value": ""})

    schemes = (spec.get("securityDefinitions") if v2 else (spec.get("components") or {}).get("securitySchemes") if is_obj(spec.get("components")) else None) or {}

    def pair(o):
        return [{"key": k, "value": v, "type": "string"} for k, v in o.items()]

    def auth_for(security):
        if not isinstance(security, list):
            return None
        if not security or any(is_obj(r) and not r for r in security):
            return {"type": "noauth"}
        for req in security:
            for name in (req if is_obj(req) else {}):
                sc = deref(schemes.get(name) if is_obj(schemes) else None)
                kind, how = str(sc.get("type") or "").lower(), str(sc.get("scheme") or "").lower()
                if (kind == "http" and how == "bearer") or kind in ("oauth2", "openidconnect"):
                    add_var("bearerToken")
                    return {"type": "bearer", "bearer": pair({"token": "{{bearerToken}}"})}
                if (kind == "http" and how == "basic") or kind == "basic":
                    add_var("username")
                    add_var("password")
                    return {"type": "basic", "basic": pair({"username": "{{username}}", "password": "{{password}}"})}
                if kind == "apikey" and sc.get("in") in ("header", "query") and sc.get("name"):
                    add_var("apiKey")
                    return {"type": "apikey", "apikey": pair({"key": str(sc["name"]), "value": "{{apiKey}}", "in": sc["in"]})}
        return None

    col_auth = auth_for(spec.get("security"))

    def json_key(keys):
        return next((k for k in keys if "json" in k.lower()), None)

    def first_example(examples):
        return deref(next(iter(examples.values()))).get("value", UNSET) if is_obj(examples) and examples else UNSET

    def examples_for(responses, request):
        """The spec's documented responses as saved examples (what a mock server answers): its example, else one built from the schema."""
        out = []
        for code, raw in [(str(c), r) for c, r in responses.items() if re.fullmatch(r"\d{3}", str(c))][:8]:
            r, value, ct = deref(raw), UNSET, "application/json"
            if v2:
                if is_obj(r.get("examples")) and r["examples"]:
                    ct = json_key(r["examples"]) or next(iter(r["examples"]))
                    value = r["examples"][ct]
                if value is UNSET and r.get("schema"):
                    value = sample(r["schema"], (), "response")
            elif is_obj(r.get("content")) and r["content"]:
                ct = json_key(r["content"]) or next(iter(r["content"]))
                media = deref(r["content"][ct])
                if "example" in media:
                    value = media["example"]
                elif is_obj(media.get("examples")) and media["examples"]:
                    value = first_example(media["examples"])
                elif media.get("schema"):
                    value = sample(media["schema"], (), "response")
            if value is UNSET and not code.startswith("2"):
                continue
            if value is UNSET:
                body = ""
            elif isinstance(value, str) and ("json" not in str(ct).lower() or _is_json(value)):
                body = value  # a JSON example written as a string
            else:
                body = _pretty(value)
            label = _first_line(r.get("description")).strip()[:80]
            out.append({"name": f"{code} {label}" if label else code, "code": int(code), "header": [{"key": "Content-Type", "value": str(ct)}] if body else [], "body": body,
                        "originalRequest": request})
        return out

    def test_for(responses):
        codes = [str(c) for c in responses]
        exact = [int(c) for c in codes if re.fullmatch(r"\d{3}", c)]
        ranges = [int(c[0]) for c in codes if re.fullmatch(r"(?i)[1-5]XX", c)]
        lines = []
        if (exact or ranges) and "default" not in codes:
            cond = " || ".join(x for x in [f"{json.dumps(exact, separators=(',', ':'))}.includes(code)" if exact else "", *(f"(code >= {r}00 && code < {r + 1}00)" for r in ranges)] if x)
            label = ", ".join([*map(str, exact), *(f"{r}xx" for r in ranges)])
            lines += [f'pm.test("Status is one the spec documents ({label})", () => {{', "  const code = pm.response.code;", f'  pm.expect({cond}, "got " + code).to.be.true;', "});"]
        ok = next((c for c in exact if 200 <= c < 300), None)
        if ok:
            r = deref(next(v for k, v in responses.items() if str(k) == str(ok)))
            schema = r.get("schema") if v2 else None
            if not v2 and is_obj(r.get("content")):
                ct = json_key(r["content"])
                if ct:
                    schema = deref(r["content"][ct]).get("schema")
            s = deref(schema)
            required = [k for k in s["required"] if isinstance(k, str) and not (is_obj(s.get("properties")) and deref(s["properties"].get(k)).get("writeOnly"))] \
                if isinstance(s.get("required"), list) else []
            gap = [""] if lines else []
            if required:
                lines += [*gap, f"if (pm.response.code === {ok}) {{", f'  pm.test("{ok} body has the required fields", () => {{', "    const body = pm.response.json();",
                          *(f"    pm.expect(body).to.have.property({json.dumps(k, ensure_ascii=False)});" for k in required), "  });", "}"]
            elif s.get("type") == "array":
                lines += [*gap, f"if (pm.response.code === {ok}) {{", f'  pm.test("{ok} body is a list", () => {{', "    pm.expect(Array.isArray(pm.response.json())).to.be.true;", "  });", "}"]
        return [{"listen": "test", "script": {"type": "text/javascript", "exec": lines}}] if lines else None

    def pick_type(content):
        keys = [str(k) for k in content]
        for pattern in (r"^application/([\w.-]+\+)?json", r"x-www-form-urlencoded", r"multipart/form-data", r"xml", r"^text/", r"json"):
            hit = next((k for k in keys if re.search(pattern, k, re.I)), None)
            if hit:
                return hit
        return keys[0]

    def form_fields(schema, multipart=False):
        s = deref(schema)
        props = {}
        for x in s["allOf"] if isinstance(s.get("allOf"), list) else []:
            if is_obj(deref(x).get("properties")):
                props.update(deref(x)["properties"])
        if is_obj(s.get("properties")):
            props.update(s["properties"])
        required = s["required"] if isinstance(s.get("required"), list) else []
        rows = []
        for key, p in props.items():
            pd = deref(p)
            if pd.get("readOnly"):
                continue
            desc = {"description": str(pd["description"])} if pd.get("description") else {}
            if multipart and (pd.get("format") in ("binary", "base64") or (pd.get("type") == "array" and deref(pd.get("items")).get("format") == "binary")):
                rows.append({"key": str(key), "type": "file", "src": [], **desc})
            else:
                rows.append({"key": str(key), "value": as_text(sample(p)), "type": "text", **({} if key in required or not required else {"disabled": True}), **desc})
        return rows

    def untyped(rows):
        return [{k: v for k, v in r.items() if k != "type"} for r in rows]

    def raw_body(raw, language):
        return {"mode": "raw", "raw": raw, "options": {"raw": {"language": language}}}

    def body_for(op, params):
        if v2:
            b = next((p for p in params if p.get("in") == "body"), None)
            if b:
                ex = sample(b.get("schema") or {})
                return {"contentType": "application/json", "body": raw_body("" if ex is UNSET else _pretty(ex), "json")}
            form = [p for p in params if p.get("in") == "formData"]
            if not form:
                return None
            consumes = op["consumes"] if isinstance(op.get("consumes"), list) else spec["consumes"] if isinstance(spec.get("consumes"), list) else []
            multipart = any(p.get("type") == "file" for p in form) or any("multipart" in str(c).lower() for c in consumes)
            fields = [{"key": str(p["name"]), "type": "file", "src": []} if p.get("type") == "file" else
                      {"key": str(p["name"]), "value": param_value(p), "type": "text", **({} if p.get("required") else {"disabled": True}),
                       **({"description": str(p["description"])} if p.get("description") else {})} for p in form]
            return {"body": {"mode": "formdata", "formdata": fields}} if multipart else \
                {"contentType": "application/x-www-form-urlencoded", "body": {"mode": "urlencoded", "urlencoded": untyped(fields)}}
        rb = deref(op.get("requestBody"))
        if not is_obj(rb.get("content")) or not rb["content"]:
            return None
        ct = pick_type(rb["content"])
        media = deref(next(v for k, v in rb["content"].items() if str(k) == ct))
        ex = media.get("example", UNSET)
        if ex is UNSET:
            ex = first_example(media.get("examples"))
        if ex is UNSET:
            ex = sample(media.get("schema") or {})
        low = ct.lower()
        if "x-www-form-urlencoded" in low:
            return {"contentType": ct, "body": {"mode": "urlencoded", "urlencoded": untyped(form_fields(media.get("schema")))}}
        if "multipart/form-data" in low:
            return {"body": {"mode": "formdata", "formdata": form_fields(media.get("schema"), True)}}  # the client sets the boundary
        if "json" in low:
            return {"contentType": ct, "body": raw_body("" if ex is UNSET else _pretty(ex), "json")}
        if "xml" in low:
            return {"contentType": ct, "body": raw_body(ex if isinstance(ex, str) else "", "xml")}
        if re.search(r"octet-stream|^image/|^audio/|^video/|/pdf$|/zip$", low):
            return {"contentType": ct, "body": {"mode": "file", "file": {}}}
        return {"contentType": ct, "body": raw_body(ex if isinstance(ex, str) else "" if ex is UNSET else _pretty(ex), "text")}

    folders, loose, count = {}, [], 0
    for t in spec["tags"] if isinstance(spec.get("tags"), list) else []:
        if is_obj(t) and t.get("name") is not None and str(t["name"]) not in folders:
            folders[str(t["name"])] = {"desc": t.get("description"), "items": []}
    handled = re.compile(r"(?i)(accept|content-type|authorization)")

    def kv(p):
        return {"key": str(p["name"]), "value": param_value(p), **({} if p.get("required") else {"disabled": True}), **({"description": str(p["description"])} if p.get("description") else {})}

    def var_name(n):
        return re.sub(r"[^\w-]", "_", str(n), flags=re.A)

    for path, raw_item in spec["paths"].items():
        path_item = deref(raw_item)
        shared = path_item["parameters"] if isinstance(path_item.get("parameters"), list) else []
        for m in HTTP_METHODS:
            op = path_item.get(m)
            if not is_obj(op):
                continue
            by_key = {}  # operation parameters override path-level ones with the same name and location
            for p in [*shared, *(op["parameters"] if isinstance(op.get("parameters"), list) else [])]:
                d = deref(p)
                if d.get("name") is not None and d.get("in"):
                    by_key[f"{d['in']}:{d['name']}"] = d
            params = list(by_key.values())
            url_path = re.sub(r"{([^{}/]+)}", lambda mm: ":" + var_name(mm.group(1)), "/" + str(path).lstrip("/"))
            query = [kv(p) for p in params if p["in"] == "query"]
            header = [kv(p) for p in params if p["in"] == "header" and not handled.fullmatch(str(p["name"]))]
            qs = "&".join(f"{q['key']}={q['value']}" for q in query if not q.get("disabled"))
            path_vars = [{"key": var_name(p["name"]), "value": param_value(p), **({"description": str(p["description"])} if p.get("description") else {})} for p in params if p["in"] == "path"]
            url = {"raw": "{{baseUrl}}" + url_path + ("?" + qs if qs else ""), "host": ["{{baseUrl}}"], "path": [x for x in url_path.split("/") if x],
                   **({"query": query} if query else {}), **({"variable": path_vars} if path_vars else {})}
            b = body_for(op, params)
            if b and b.get("contentType"):
                header.insert(0, {"key": "Content-Type", "value": b["contentType"]})
            responses = _js_order(op["responses"]) if is_obj(op.get("responses")) else {}
            code_list = [f"- **{c}** {_first_line(deref(r).get('description'))}".rstrip() for c, r in responses.items()]
            summary, described = str(op.get("summary") or "").strip(), str(op.get("description") or "").strip()
            desc = "\n\n".join(x for x in ["**Deprecated.**" if op.get("deprecated") else "", described if described != summary else "",
                                           "Responses:\n" + "\n".join(code_list) if code_list else ""] if x)
            request = {"method": m.upper(), "header": header, "url": url}
            if b:
                request["body"] = b["body"]
            if desc:
                request["description"] = desc
            op_auth = auth_for(op.get("security"))
            if op_auth and op_auth != col_auth:
                request["auth"] = op_auth
            item = {"name": re.sub(r"\s+", " ", str(op.get("summary") or op.get("operationId") or f"{m.upper()} {path}")).strip()[:200], "request": request,
                    "response": examples_for(responses, request)}
            ev = test_for(responses)
            if ev:
                item["event"] = ev
            tag = str(op["tags"][0]) if isinstance(op.get("tags"), list) and op["tags"] else None
            if tag:
                folders.setdefault(tag, {"desc": None, "items": []})["items"].append(item)
            else:
                loose.append(item)
            count += 1
    if not count:
        raise ValueError('This OpenAPI spec has no operations under "paths".')
    info = spec["info"] if is_obj(spec.get("info")) else {}
    col = {"info": {"name": str(info.get("title") or "Imported API") + (f" {_js(info['version'])}" if info.get("version") else ""), "schema": SCHEMA_V21,
                    **({"description": str(info["description"])} if info.get("description") else {})},
           "item": [*({"name": name, **({"description": str(f["desc"])} if f["desc"] else {}), "item": f["items"]} for name, f in folders.items() if f["items"]), *loose],
           "variable": variables}
    if col_auth and col_auth["type"] != "noauth":
        col["auth"] = col_auth
    return col


def _js_order(d):
    """A mapping in the order JavaScript walks it: keys that are whole numbers first, ascending ("200" before "404" before "default")."""
    nums = sorted((k for k in d if re.fullmatch(r"0|[1-9][0-9]{0,8}", str(k))), key=lambda k: int(str(k)))
    return {**{k: d[k] for k in nums}, **{k: v for k, v in d.items() if k not in nums}}


def _is_json(t):
    try:
        json.loads(t)
        return True
    except ValueError:
        return False


def read_spec(source):
    """OpenAPI text (JSON or YAML) as a dict."""
    try:
        data = parse_spec_text(source)
    except RecursionError:
        raise ValueError("The spec is nested too deeply to read.") from None
    if not is_openapi(data):
        raise ValueError('That isn\'t an OpenAPI 3 or Swagger 2.0 spec (it needs "openapi" or "swagger": "2.0", and "paths").')
    return data


@tool("import_openapi", "Turn an OpenAPI 3 or Swagger 2.0 spec (JSON or YAML) into a new collection: a folder per tag, a request per operation with example parameters and bodies, "
      "the spec's responses as saved examples (a mock server can answer with them), and tests that check each response against the spec. Sign-in becomes variables "
      "({{bearerToken}}, {{apiKey}}…) for the user to fill in. Give the spec as text, or the path of a .json, .yaml or .yml file on this computer.",
      input=obj(spec=text("The spec, as JSON or YAML text"), file=text("Or: the path of the spec file (.json, .yaml, .yml)"), name=text("Name for the collection (default: the spec's title and version)")),
      title="Import an OpenAPI spec", destructive=False, open_world=False)
def import_openapi(ctx, a):
    if bool(a.get("spec")) == bool(a.get("file")):
        raise ValueError("Give the spec as text (spec), or the path of its file (file): one of the two.")
    if a.get("file"):
        path = Path(str(a["file"])).expanduser()
        if path.suffix.lower() not in (".json", ".yaml", ".yml"):
            raise ValueError("The spec file ends in .json, .yaml or .yml.")
        try:
            if path.stat().st_size > SPEC_LIMIT:
                raise ValueError("That file is larger than 20 MB.")
            source = path.read_text("utf-8-sig")
        except (OSError, UnicodeDecodeError):
            raise ValueError(f"Couldn't read {path.name} as text.") from None
        try:
            data = read_spec(source)
        except ValueError:  # nothing from a file that isn't a spec reaches the assistant, not even in an error
            raise ValueError(f"{path.name} isn't an OpenAPI 3 or Swagger 2.0 spec ApiMan can read.") from None
    else:
        data = read_spec(a["spec"])
    col = openapi_to_collection(data)
    if a.get("name") and str(a["name"]).strip():
        col["info"]["name"] = str(a["name"]).strip()
    if any(c["name"].lower() == col["info"]["name"].lower() for c in ctx.app.collections()):
        raise ValueError(f"A collection called {col['info']['name']!r} already exists: give this one another name (name).")
    layout = "v3" if StateStore(ctx.app.root).git_layout() else "json"
    doc_id = ctx.app.stores["collections"].create(col, None, layout)
    return {"id": doc_id, "name": col["info"]["name"], "requests": sum(1 for _ in walk(col["item"])), "folders": [it["name"] for it in col["item"] if "item" in it],
            "variables": [v["key"] for v in col["variable"]], "baseUrl": col["variable"][0]["value"],
            "next": "Set the variables that are empty with set_variable (secret: true for tokens and keys), then run_collection."}
