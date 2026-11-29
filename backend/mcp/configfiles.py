"""Editing another program's config file without disturbing it: JSON and JSONC (comments, trailing commas) and TOML
are changed as text, at the one entry that is ours, so the user's other servers, comments and formatting stay byte
for byte. Every edit is checked by parsing the result: everything but our entry must be what it was, or nothing is
written. Files are written atomically, keep their mode, are backed up once, and a link that leads outside the
expected folder is refused. Used by clients.py.
"""
import json
import os
import re
import shutil
import stat
import tempfile
import tomllib
from pathlib import Path

BACKUP_SUFFIX = ".apiman-backup"  # the file as it was before ApiMan first changed it
MAX_CONFIG = 8 * 1024 * 1024


class ConfigError(ValueError):
    """The file can't be changed safely; the message says why and is shown to the user."""


# ---------------------------------------------------------------- JSONC, parsed with positions
class Node:
    __slots__ = ("kind", "start", "end", "value", "members")

    def __init__(self, kind, start, end, value, members=None):
        self.kind, self.start, self.end, self.value, self.members = kind, start, end, value, members


class _Jsonc:
    NUMBER = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?")
    STRING = re.compile(r'"(?:[^"\\\x00-\x1f]|\\.)*"')

    def __init__(self, text):
        self.t, self.extras = text, False  # extras: comments or trailing commas, which plain JSON doesn't have

    def skip(self, i):
        t = self.t
        while i < len(t):
            if t[i] in " \t\r\n﻿":
                i += 1
            elif t.startswith("//", i):
                self.extras = True
                j = t.find("\n", i)
                i = len(t) if j < 0 else j
            elif t.startswith("/*", i):
                self.extras = True
                j = t.find("*/", i + 2)
                if j < 0:
                    raise ValueError("an unfinished /* comment")
                i = j + 2
            else:
                break
        return i

    def value(self, i, depth=0):
        t = self.t
        i = self.skip(i)
        if i >= len(t) or depth > 200:
            raise ValueError("it ends too early" if i >= len(t) else "it is nested too deeply")
        c = t[i]
        if c == "{":
            members, out, j = [], {}, self.skip(i + 1)
            while True:
                if j < len(t) and t[j] == "}":
                    return Node("object", i, j + 1, out, members)
                m = self.STRING.match(t, j)
                if not m:
                    raise ValueError(f"a name is expected at character {j}")
                key = json.loads(m.group())
                k = self.skip(m.end())
                if k >= len(t) or t[k] != ":":
                    raise ValueError(f"':' is expected at character {k}")
                node = self.value(k + 1, depth + 1)
                members.append((key, j, node))
                out[key] = node.value
                j = self.skip(node.end)
                if j < len(t) and t[j] == ",":
                    j = self.skip(j + 1)
                    if j < len(t) and t[j] == "}":
                        self.extras = True
                elif j >= len(t) or t[j] != "}":
                    raise ValueError(f"',' or '}}' is expected at character {j}")
        if c == "[":
            out, j = [], self.skip(i + 1)
            while True:
                if j < len(t) and t[j] == "]":
                    return Node("array", i, j + 1, out)
                node = self.value(j, depth + 1)
                out.append(node.value)
                j = self.skip(node.end)
                if j < len(t) and t[j] == ",":
                    j = self.skip(j + 1)
                    if j < len(t) and t[j] == "]":
                        self.extras = True
                elif j >= len(t) or t[j] != "]":
                    raise ValueError(f"',' or ']' is expected at character {j}")
        m = self.STRING.match(t, i)
        if m:
            return Node("string", i, m.end(), json.loads(m.group()))
        for word, val in (("true", True), ("false", False), ("null", None)):
            if t.startswith(word, i):
                return Node("literal", i, i + len(word), val)
        m = self.NUMBER.match(t, i)
        if m:
            return Node("number", i, m.end(), json.loads(m.group()))
        raise ValueError(f"unexpected {c!r} at character {i}")


def parse_jsonc(text):
    """(root node, whether the text has comments or trailing commas). An empty file is an empty object."""
    p = _Jsonc(text)
    if p.skip(0) >= len(text):
        return Node("object", 0, 0, {}, []), p.extras
    root = p.value(0)
    if p.skip(root.end) < len(text):
        raise ValueError(f"text after the end at character {p.skip(root.end)}")
    return root, p.extras


def _unit(text):
    m = re.search(r"\n([ \t]+)\S", text)
    return m.group(1) if m and len(m.group(1)) <= 8 else "  "


def _line_indent(text, pos):
    start = text.rfind("\n", 0, pos) + 1
    m = re.match(r"[ \t]*", text[start:pos])
    return m.group() if m else ""


def _dump(value, unit, indent):
    return json.dumps(value, indent=unit, ensure_ascii=False).replace("\n", "\n" + indent)


def _insert(text, obj, key, value, unit):
    """text with "key": value added as the last member of the object node."""
    if obj.members:
        first_key = obj.members[0][1]
        own_line = text[text.rfind("\n", 0, first_key) + 1:first_key].strip() == ""
        indent = _line_indent(text, first_key) if own_line else _line_indent(text, obj.start) + unit
        last = obj.members[-1][2]
        after = _Jsonc(text).skip(last.end)
        member = f'{json.dumps(key, ensure_ascii=False)}: {_dump(value, unit, indent)}'
        if text[after] == ",":  # a trailing comma (JSONC): keep the style
            return text[:after + 1] + f"\n{indent}{member}," + text[after + 1:]
        return text[:last.end] + f",\n{indent}{member}" + text[last.end:]
    outer = _line_indent(text, obj.start)
    indent = outer + unit
    return text[:obj.start] + "{\n" + indent + f'{json.dumps(key, ensure_ascii=False)}: {_dump(value, unit, indent)}\n{outer}}}' + text[obj.end:]


def jsonc_set(text, path, value):
    """text with the value at path (a list of object keys) set; unchanged text when it already is that value."""
    if not text.strip():
        for k in reversed(path):
            value = {k: value}
        return json.dumps(value, indent=2, ensure_ascii=False) + "\n"
    root, extras = parse_jsonc(text)
    if root.kind != "object":
        raise ConfigError("the file is not a JSON object")
    before = root.value
    unit, node, new = _unit(text), root, None
    for i, key in enumerate(path):
        hit = next((m for m in node.members if m[0] == key), None)
        if hit is None:
            rest = value
            for k in reversed(path[i + 1:]):
                rest = {k: rest}
            new = _insert(text, node, key, rest, unit)
            break
        node = hit[2]
        if i < len(path) - 1 and node.kind != "object":
            raise ConfigError(f'"{key}" in the file is not an object')
    else:
        if node.value == value:
            return text
        new = text[:node.start] + _dump(value, unit, _line_indent(text, node.start)) + text[node.end:]
    want = _with(before, path, value)
    return _checked(text, new, want, extras)


def jsonc_remove(text, path):
    """text without the member at path; unchanged text when it isn't there."""
    if not text.strip():
        return text
    root, extras = parse_jsonc(text)
    if root.kind != "object":
        raise ConfigError("the file is not a JSON object")
    node, hit = root, None
    for i, key in enumerate(path):
        hit = next((m for m in node.members if m[0] == key), None) if node.kind == "object" else None
        if hit is None:
            return text
        parent, node = node, hit[2]
    index = parent.members.index(hit)
    start, end = hit[1], hit[2].end
    after = _Jsonc(text).skip(end)
    if len(parent.members) == 1 and not (after < len(text) and text[after] == ","):
        start, end = parent.start + 1, parent.end - 1    # the only member: an empty object is left
    elif after < len(text) and text[after] == ",":      # our comma goes with us, and the lines we were on
        end = after + 1
        line_start = text.rfind("\n", 0, start) + 1
        if text[line_start:start].strip() == "":
            start = line_start
            m = re.match(r"[ \t]*\r?\n", text[end:])
            if m:
                end += m.end()
    else:                                                # the last member: the comma before us goes
        start = parent.members[index - 1][2].end
    new = text[:start] + text[end:]
    return _checked(text, new, _without(root.value, path), extras)


def _with(doc, path, value):
    out = dict(doc)
    cur = out
    for k in path[:-1]:
        cur[k] = dict(cur.get(k) or {})
        cur = cur[k]
    cur[path[-1]] = value
    return out


def _without(doc, path):
    out = dict(doc)
    cur = out
    for k in path[:-1]:
        if not isinstance(cur.get(k), dict):
            return out
        cur[k] = dict(cur[k])
        cur = cur[k]
    cur.pop(path[-1], None)
    return out


def _checked(old, new, want, extras):
    """new, if it parses to exactly what was intended. A plain JSON file is rewritten whole when the careful edit
    failed; a file with comments is left alone instead."""
    try:
        if parse_jsonc(new)[0].value == want:
            return new
    except ValueError:
        pass
    if extras:
        raise ConfigError("the file has comments ApiMan could not edit around")
    return json.dumps(want, indent=_unit(old), ensure_ascii=False) + ("\n" if old.endswith("\n") or not old else "")


def jsonc_get(text, path):
    cur = parse_jsonc(text)[0].value
    for k in path:
        if not isinstance(cur, dict) or k not in cur:
            return None
        cur = cur[k]
    return cur


# ---------------------------------------------------------------- TOML: one [table.key] block
def _toml_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)  # a JSON string is a valid TOML basic string
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{_toml_key(k)} = {_toml_value(x)}" for k, x in v.items()) + " }"
    raise ConfigError(f"a {type(v).__name__} can't be written to TOML")


def _toml_key(k):
    return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else json.dumps(k, ensure_ascii=False)


def _toml_block(table, key, entry):
    return f"[{table}.{_toml_key(key)}]\n" + "".join(f"{_toml_key(k)} = {_toml_value(v)}\n" for k, v in entry.items())


def _toml_span(text, table, key):
    """(start, end) of the lines that are [table.key] and its sub-tables, or None."""
    head = re.compile(r"^[ \t]*\[\[?[ \t]*(.+?)[ \t]*\]\]?[ \t]*(?:#.*)?$", re.M)
    ours = re.compile(rf'{re.escape(table)}[ \t]*\.[ \t]*(?:{re.escape(key)}|"{re.escape(key)}"|\'{re.escape(key)}\')(?:[ \t]*\..*)?$')
    start = end = None
    for m in head.finditer(text):
        if ours.fullmatch(m.group(1)):
            if start is None:
                start = m.start()
            end = None
        elif start is not None and end is None:
            end = m.start()
            break
    if start is None:
        return None
    return start, len(text) if end is None else end


def _toml_parse(text):
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"the file is not valid TOML ({e})") from None


def toml_get(text, table, key):
    doc = _toml_parse(text)
    servers = doc.get(table)
    return servers.get(key) if isinstance(servers, dict) and isinstance(servers.get(key), dict) else None


def toml_set(text, table, key, entry):
    doc = _toml_parse(text)
    if isinstance(doc.get(table), dict) and doc[table].get(key) == entry:
        return text
    span = _toml_span(text, table, key)
    block = _toml_block(table, key, entry)
    if span:
        tail = text[span[1]:]
        new = text[:span[0]] + block + ("\n" if tail and not tail.startswith("\n") else "") + tail
    elif isinstance(doc.get(table), dict) and key in doc[table]:
        raise ConfigError(f"{table}.{key} is written in a form ApiMan doesn't edit (an inline table)")
    else:
        new = text + ("" if not text or text.endswith("\n") else "\n") + ("\n" if text.strip() else "") + block
    want = {**doc, table: {**(doc.get(table) if isinstance(doc.get(table), dict) else {}), key: entry}}
    if _toml_parse(new) != want:
        raise ConfigError("the file could not be edited without changing something else in it")
    return new


def toml_remove(text, table, key):
    doc = _toml_parse(text)
    if not (isinstance(doc.get(table), dict) and key in doc[table]):
        return text
    span = _toml_span(text, table, key)
    if not span:
        raise ConfigError(f"{table}.{key} is written in a form ApiMan doesn't edit (an inline table)")
    head = text[:span[0]]
    new = (head.rstrip("\n") + "\n" if head.strip() else "") + ("\n" if head.strip() and text[span[1]:].strip() else "") + text[span[1]:]
    rest = {k: v for k, v in doc[table].items() if k != key}
    want = {**doc, table: rest}
    got = _toml_parse(new)
    if not rest and table not in got:  # the table existed only through our block
        want = {k: v for k, v in doc.items() if k != table}
    if got != want:
        raise ConfigError("the file could not be edited without changing something else in it")
    return new


# ---------------------------------------------------------------- reading and writing the file itself
def real_target(path, base):
    """Where a write to path really lands. A link (the file, or a folder above it) that leads outside base, the
    folder the app's configuration is expected under, is refused."""
    path, base = Path(path), Path(base)
    real = Path(os.path.realpath(path))
    real_base = Path(os.path.realpath(base))
    if real != real_base and real_base not in real.parents:
        raise ConfigError(f"{path} is a link that leads outside {base} (to {real}): ApiMan won't write there. Edit that file yourself.")
    return real


def read(path, base):
    """The file's text ("" when it doesn't exist yet)."""
    real = real_target(path, base)
    try:
        if real.stat().st_size > MAX_CONFIG:
            raise ConfigError(f"{path} is too large to edit")
        return real.read_text("utf-8")
    except FileNotFoundError:
        return ""
    except IsADirectoryError:
        raise ConfigError(f"{path} is a folder") from None
    except UnicodeDecodeError:
        raise ConfigError(f"{path} is not UTF-8 text") from None


def write(path, base, text):
    """Writes text to path: the original is copied to <name>.apiman-backup the first time, the new file replaces the
    old in one step, and it keeps the old one's mode (a new file is owner-only). Returns the backup's path or None."""
    real = real_target(path, base)
    real.parent.mkdir(parents=True, exist_ok=True)
    real_target(path, base)  # the folders just made didn't change where it lands
    backup, mode = None, 0o600
    if real.exists():
        mode = stat.S_IMODE(real.stat().st_mode)
        backup = real.with_name(real.name + BACKUP_SUFFIX)
        if not backup.exists():
            shutil.copy2(real, backup)
    fd, tmp = tempfile.mkstemp(dir=real.parent, prefix=f".{real.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        if os.name == "posix":
            os.chmod(tmp, mode)
        os.replace(tmp, real)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return str(backup) if backup else None
