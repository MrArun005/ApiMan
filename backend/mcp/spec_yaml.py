"""YAML as API specs write it: mappings, sequences, quoted/plain/flow scalars, | and > blocks, << merges.

A Python port of js/yaml.js, so a spec imported through MCP reads the same as one imported in the page. (The YAML
reader in postman_v3.py is a different one on purpose: it keeps Postman's own files byte-for-byte, and doesn't take
what specs use, such as flow collections over several lines.)
"""
import re

ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", "b": "\b", "f": "\f", "e": "\x1b", "_": "\u00a0", "N": "\u0085"}
MISSING = object()


class YamlError(ValueError):
    pass


def parse_spec_text(text):
    """JSON, or the YAML that API specs use."""
    import json
    t = str(text).lstrip("\ufeff")
    if re.match(r"\s*[\[{]", t):
        try:
            return json.loads(t)
        except ValueError:
            pass  # flow-style YAML
    return parse_yaml(t)


def _indent(line):
    return len(line) - len(line.lstrip(" "))


def _blank(line):
    return not line.strip()


def _is_item(t):
    return t == "-" or (t.startswith("-") and t[1].isspace())


def _quote_end(t):
    """End index of the quoted string starting at t[0], or -1 when it isn't closed."""
    q, j = t[0], 1
    while j < len(t):
        if q == '"' and t[j] == "\\":
            j += 1
        elif t[j] == q:
            if q == "'" and t[j + 1:j + 2] == q:
                j += 1
            else:
                return j
        j += 1
    return -1


def _strip_comment(s):
    q, k = None, 0
    while k < len(s):
        c = s[k]
        if q:
            if q == '"' and c == "\\":
                k += 1
            elif c == q:
                if q == "'" and s[k + 1:k + 2] == "'":
                    k += 1
                else:
                    q = None
        elif c in "\"'" and (k == 0 or s[k - 1].isspace() or s[k - 1] in "[{,:-"):
            q = c
        elif c == "#" and (k == 0 or s[k - 1].isspace()):
            return s[:k].rstrip()
        k += 1
    return s.rstrip()


def _unquote(s):
    if s[0] == "'":
        return s[1:-1].replace("''", "'")

    def esc(m):
        e = m.group(1)
        if e[0] in "xuU" and len(e) > 1:
            try:
                return chr(int(e[1:], 16))
            except (ValueError, OverflowError):
                return e
        return ESCAPES.get(e, e)
    return re.sub(r"\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|[\s\S])", esc, s[1:-1])


def _plain(s):
    s = s.strip()
    if s in ("", "~") or s.lower() == "null":
        return None
    if s.lower() in ("true", "false"):
        return s.lower() == "true"
    if re.fullmatch(r"[-+]?[0-9]+", s):
        n = int(s)
        return n if abs(n) <= 2 ** 53 - 1 else s
    if re.fullmatch(r"0x[0-9a-fA-F]+", s):
        return int(s, 16)
    if re.fullmatch(r"[-+]?([0-9]+\.[0-9]*|\.[0-9]+|[0-9]+)([eE][-+]?[0-9]+)?", s):
        n = float(s)
        return int(n) if n.is_integer() and abs(n) < 2 ** 53 else n
    if re.fullmatch(r"(?i)[-+]?\.inf|\.nan", s):
        return None  # JSON has no infinity or NaN: the page's reader ends up with null as well
    return s


def _balanced(s):
    d, q, k = 0, None, 0
    while k < len(s):
        c = s[k]
        if q:
            if q == '"' and c == "\\":
                k += 1
            elif c == q:
                q = None
        elif c in "\"'":
            q = c
        elif c in "[{":
            d += 1
        elif c in "]}":
            d -= 1
        k += 1
    return d <= 0 and not q


def _split_key(t):
    """(key, the rest of the line) when t is "key: value"."""
    if t[:1] in ("'", '"'):
        e = _quote_end(t)
        if e < 0:
            return None
        m = re.match(r"\s*:(\s+|$)", t[e + 1:])
        return (_unquote(t[:e + 1]), t[e + 1 + m.end():]) if m else None
    if t[:1] in ("[", "{") or _is_item(t):
        return None
    m = re.match(r"(.*?):(\s+|$)", t)
    return (m.group(1).strip(), t[m.end():]) if m else None


def parse_yaml(src):
    lines = re.sub(r"\r\n?", "\n", str(src)).split("\n")
    i = 0

    def fail(msg):
        raise YamlError(f"YAML line {i + 1}: {msg}")

    def ignorable(line):
        return bool(re.fullmatch(r"\s*(#.*)?", line) or re.fullmatch(r"(---|\.\.\.)(\s.*)?", line) or line.startswith("%"))

    def skip():
        nonlocal i
        while i < len(lines) and ignorable(lines[i]):
            i += 1

    def flow(s):
        """Flow collections: [a, b], {k: v}, nested, with quoted or plain scalars."""
        p = 0

        def ws():
            nonlocal p
            while p < len(s) and s[p].isspace():
                p += 1

        def scalar(stops):
            nonlocal p
            ws()
            if s[p:p + 1] in ("'", '"'):
                e = _quote_end(s[p:])
                if e < 0:
                    fail("unclosed quote")
                out = _unquote(s[p:p + e + 1])
                p += e + 1
                return out
            j = p
            while j < len(s) and s[j] not in stops and not (s[j] == ":" and (j + 1 >= len(s) or s[j + 1].isspace() or s[j + 1] in ",]}")):
                j += 1
            out = _plain(s[p:j])
            p = j
            return out

        def value():
            nonlocal p
            ws()
            if s[p:p + 1] == "[":
                p += 1
                arr = []
                while True:
                    ws()
                    if s[p:p + 1] == "]":
                        p += 1
                        return arr
                    if p >= len(s):
                        fail("unclosed [")
                    arr.append(value())
                    ws()
                    if s[p:p + 1] == ",":
                        p += 1
                    elif s[p:p + 1] != "]":
                        fail("expected , or ]")
            if s[p:p + 1] == "{":
                p += 1
                obj = {}
                while True:
                    ws()
                    if s[p:p + 1] == "}":
                        p += 1
                        return obj
                    if p >= len(s):
                        fail("unclosed {")
                    k = scalar(",}")
                    ws()
                    v = None
                    if s[p:p + 1] == ":":
                        p += 1
                        v = value()
                    obj[_key(k)] = v
                    ws()
                    if s[p:p + 1] == ",":
                        p += 1
                    elif s[p:p + 1] != "}":
                        fail("expected , or }")
            return scalar(",]}")

        v = value()
        ws()
        if p < len(s):
            fail(f'unexpected "{s[p:p + 10]}"')
        return v

    def block_scalar(header, ind):
        nonlocal i
        m = re.fullmatch(r"([|>])([+-]?)([0-9]?)([+-]?)", header)
        style, chomp, explicit = m.group(1), m.group(2) or m.group(4), int(m.group(3) or 0)
        raw = []
        while i < len(lines) and (_blank(lines[i]) or _indent(lines[i]) > ind):
            raw.append(lines[i])
            i += 1
        bi = ind + explicit if explicit else 0
        if not bi:
            first = next((x for x in raw if not _blank(x)), None)
            bi = _indent(first) if first is not None else ind + 1
        body = [x[bi:] for x in raw]
        trailing = 0
        while body and not body[-1].strip():
            body.pop()
            trailing += 1
        if not body:
            return ""
        if style == "|":
            out = "\n".join(body)
        else:
            out = body[0]
            for k in range(1, len(body)):
                line, prev = body[k], body[k - 1]
                if line == "":
                    out += "\n"
                elif prev == "" or line[0].isspace() or prev[0].isspace():
                    out += ("" if prev == "" else "\n") + line
                else:
                    out += " " + line
        if chomp == "-":
            return out
        return out + "\n" * (trailing + 1 if chomp == "+" else 1)

    def inline_value(rest, ind):
        """A scalar that began on the line just consumed, continuing over deeper-indented lines. MISSING when there is none."""
        nonlocal i
        for _ in range(2):
            rest = re.sub(r"^(&\S+|!\S*)\s*", "", rest)
        if re.fullmatch(r"\*\S+", rest):
            fail("YAML aliases (*name) aren't supported; save the spec as JSON instead.")
        if re.fullmatch(r"[|>][+-]?[0-9]?[+-]?", rest):
            return block_scalar(rest, ind)
        if rest == "":
            return MISSING
        text = rest
        quoted, flowy = text[0] in "\"'", text[0] in "[{"

        def is_open():
            return (quoted and _quote_end(text) < 0) or (flowy and not _balanced(text))

        while i < len(lines) and (_blank(lines[i]) or _indent(lines[i]) > ind):
            if (quoted or flowy) and not is_open():
                break
            nxt = lines[i].strip()
            if quoted:
                text += "\n" + nxt  # folded below
                i += 1
                continue
            if not is_open() and nxt.startswith("#"):
                break
            if nxt == "":
                j = i
                while j < len(lines) and _blank(lines[j]):
                    j += 1
                if j >= len(lines) or _indent(lines[j]) <= ind:
                    break  # trailing blanks end the scalar
                text += "\n"
                i = j
                continue
            text += ("" if text.endswith("\n") else " ") + (nxt if is_open() else _strip_comment(nxt))
            i += 1
        if is_open():
            fail("unclosed quote or bracket")
        if quoted:
            e = _quote_end(text)
            if text[e + 1:].strip():
                fail(f'unexpected text after a quoted value: "{text[e + 1:e + 21].strip()}"')
            # line folding: one line break becomes a space, each blank line a newline
            return _unquote(re.sub(r"[ \t]*\n((?:[ \t]*\n)*)[ \t]*", lambda m: "\n" * m.group(1).count("\n") if m.group(1) else " ", text[:e + 1]))
        if flowy:
            return flow(text)
        return _plain(re.sub(r" ?\n ?", "\n", text))

    def node(min_indent):
        nonlocal i
        skip()
        if i >= len(lines):
            return None
        ind = _indent(lines[i])
        if ind < min_indent:
            return None
        t = _strip_comment(lines[i][ind:])
        if _is_item(t):
            return seq(ind)
        if _split_key(t):
            return mapping(ind)
        i += 1
        v = inline_value(t, ind - 1)
        return None if v is MISSING else v

    def after_key(rest, ind):
        v = inline_value(rest, ind)
        if v is not MISSING:
            return v
        skip()
        if i >= len(lines):
            return None
        ni = _indent(lines[i])
        if ni > ind:
            return node(ind + 1)
        if ni == ind and _is_item(lines[i][ind:]):
            return seq(ind)
        return None

    def mapping(ind):
        nonlocal i
        obj = {}
        while True:
            skip()
            if i >= len(lines):
                break
            li = _indent(lines[i])
            if li < ind:
                break
            if li > ind:
                fail("unexpected indentation")
            t = _strip_comment(lines[i][ind:])
            if _is_item(t):
                break
            kv = _split_key(t)
            if not kv:
                fail(f'expected "key: value", got "{t[:40]}"')
            i += 1
            v = after_key(kv[1], ind)
            if kv[0] == "<<" and isinstance(v, (dict, list)):
                for part in v if isinstance(v, list) else [v]:
                    if isinstance(part, dict):
                        obj.update(part)
            else:
                obj[kv[0]] = v
        return obj

    def seq(ind):
        nonlocal i
        arr = []
        while True:
            skip()
            if i >= len(lines) or _indent(lines[i]) != ind:
                break
            t = _strip_comment(lines[i][ind:])
            if not _is_item(t):
                break
            after = t[1:]
            pad = len(after) - len(after.lstrip())
            item = after[pad:]
            if item == "":
                i += 1
                skip()
                arr.append(node(ind + 1) if i < len(lines) and _indent(lines[i]) > ind else None)
            elif _is_item(item) or _split_key(item):
                lines[i] = " " * (ind + 1 + pad) + item  # "- key: v" opens a mapping at the item's column
                arr.append(node(ind + 1))
            else:
                i += 1
                v = inline_value(item, ind)
                arr.append(None if v is MISSING else v)
        return arr

    out = node(0)
    skip()
    if i < len(lines):
        fail("unexpected content (check the indentation)")
    return out


def _key(k):
    """A flow mapping's key as JavaScript's String() writes it, so both readers give the same names."""
    if k is None:
        return "null"
    if isinstance(k, bool):
        return "true" if k else "false"
    return str(k)
