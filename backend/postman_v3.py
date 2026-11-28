"""Read and write Postman Collection v3 folders ("Native Git" layout).

A v3 collection is a folder with one YAML file per request; the rest of the app works
on the Postman v2.1 JSON model. This module translates between the two:

    is_collection_dir(path)            -> bool
    read_collection(path)              -> v2.1 dict
    write_collection(path, v21)        -> list of changed relative paths
                                          (ConflictError if a file changed on disk since read)
    read_environment(file) / write_environment(file, env)
    read_globals(file) / write_globals(file, env)
    environment_file_name(name)        -> "<sanitised>.environment.yaml"
    fingerprint(path) / list_files(path)
    gitignore_template() / gitignore_patterns()

Field-level format notes, with the evidence for each, live in docs/postman-v3-format.md.
Python standard library only. The YAML reader/writer covers the subset Postman emits and
refuses anything else with an error naming the file and line.
"""

import copy
import hashlib
import json
import os
import re
import secrets
import stat
import uuid

__all__ = [
    'FormatError', 'ConflictError', 'is_collection_dir', 'read_collection', 'write_collection',
    'read_environment', 'write_environment', 'read_globals', 'write_globals',
    'environment_file_name', 'fingerprint', 'list_files', 'gitignore_template', 'gitignore_patterns',
    'sanitize_name', 'derived_id', 'yaml_load', 'yaml_dump',
]

MAX_FILE_BYTES = 8 * 1024 * 1024   # one YAML file; real request files are a few KB
MAX_DEPTH = 64                     # YAML nesting
MAX_FILES = 50000                  # files walked in one collection folder
NAME_MAX = 64                      # Postman truncates file stems to 64 characters
PRIVATE = '_v3'                    # key carried on v2.1 objects; never written to YAML


class FormatError(ValueError):
    """Bad or unsupported input. `file` and `line` (1-based) say where, when known."""

    def __init__(self, msg, file=None, line=None):
        self.file, self.line = file, line
        where = ''
        if file:
            where = f'{file}:{line}: ' if line else f'{file}: '
        elif line:
            where = f'line {line}: '
        super().__init__(where + msg)


class ConflictError(FormatError):
    """write_collection found files changed on disk since read_collection; read again first."""


# ---------------------------------------------------------------------------------------
# YAML reader (block style subset)
# ---------------------------------------------------------------------------------------

_NULL_RE = re.compile(r'(?:~|[Nn]ull|NULL)?\Z')
_BOOL_RE = re.compile(r'(?:[Tt]rue|TRUE|[Ff]alse|FALSE)\Z')
_INT_RE = re.compile(r'[-+]?[0-9]+\Z')
_OCT_RE = re.compile(r'0o[0-7]+\Z')
_HEX_RE = re.compile(r'0x[0-9a-fA-F]+\Z')
_FLOAT_RES = (
    re.compile(r'[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)[eE][-+]?[0-9]+\Z'),
    re.compile(r'[-+]?(?:\.[0-9]+|[0-9]+\.[0-9]*)\Z'),
)
_SPECIAL_FLOAT = {'.inf': float('inf'), '+.inf': float('inf'), '-.inf': float('-inf'), '.nan': float('nan')}
_ESCAPES = {'0': '\0', 'a': '\a', 'b': '\b', 't': '\t', '\t': '\t', 'n': '\n', 'v': '\v', 'f': '\f',
            'r': '\r', 'e': '\x1b', ' ': ' ', '"': '"', '/': '/', '\\': '\\', 'N': '\x85',
            '_': '\xa0', 'L': ' ', 'P': ' '}
_HEX_LEN = {'x': 2, 'u': 4, 'U': 8}


def _resolve_plain(s):
    """Core-schema typing of a plain scalar (the schema Postman's `yaml` library uses)."""
    if _NULL_RE.match(s):
        return None
    if _BOOL_RE.match(s):
        return s[0] in 'tT'
    if _INT_RE.match(s):
        return int(s)
    if _OCT_RE.match(s):
        return int(s[2:], 8)
    if _HEX_RE.match(s):
        return int(s[2:], 16)
    if any(r.match(s) for r in _FLOAT_RES):
        return float(s)
    low = s.lower()
    if low in _SPECIAL_FLOAT and s in ('.inf', '+.inf', '-.inf', '.Inf', '+.Inf', '-.Inf', '.INF',
                                       '+.INF', '-.INF', '.nan', '.NaN', '.NAN'):
        return _SPECIAL_FLOAT[low]
    return s


class _Doc:
    """A parsed file: its value, plus what is needed to rewrite it with a minimal diff."""

    def __init__(self, value, text, chunks, tail, crlf, bom, final_newline):
        self.value = value
        self.text = text          # normalised text (LF, no BOM)
        self.chunks = chunks      # {key: (comment_lines, entry_lines)} for a root mapping
        self.tail = tail          # trailing comment/blank lines after the root mapping
        self.crlf, self.bom, self.final_newline = crlf, bom, final_newline


class _Parser:
    def __init__(self, text, file):
        self.file = file
        self.lines = text.split('\n')
        if self.lines and self.lines[-1] == '':
            self.lines.pop()
        self.orig = list(self.lines)    # compact sequences rewrite self.lines in place
        self.i = 0
        self.chunks = None

    # -- helpers -------------------------------------------------------------------------
    def err(self, msg, line=None):
        return FormatError(msg, self.file, (self.i if line is None else line) + 1)

    @staticmethod
    def _indent(line):
        return len(line) - len(line.lstrip(' '))

    def _is_blank(self, line):
        s = line.strip(' \t')
        return s == '' or s.startswith('#')

    def _skip_blank(self):
        while self.i < len(self.lines) and self._is_blank(self.lines[self.i]):
            self.i += 1

    def _check_indent_chars(self, idx):
        line = self.lines[idx]
        ind = self._indent(line)
        if ind < len(line) and line[ind] == '\t':
            raise self.err('tab used for indentation (YAML allows spaces only)', idx)

    # -- entry point ---------------------------------------------------------------------
    def parse(self):
        self._skip_blank()
        if self.i < len(self.lines) and self.lines[self.i].rstrip() in ('---',):
            self.i += 1
            self._skip_blank()
        if self.i >= len(self.lines):
            return None
        value = self.node(-1, 0, root=True)
        self._skip_blank()
        if self.i < len(self.lines):
            line = self.lines[self.i]
            if line.startswith('---') or line.startswith('...'):
                raise self.err('multiple YAML documents in one file are not supported')
            raise self.err('unexpected content (bad indentation?)')
        return value

    def node(self, parent, depth, root=False):
        """Parse the block node starting at the current (non-blank) line."""
        if depth > MAX_DEPTH:
            raise self.err(f'nesting deeper than {MAX_DEPTH} levels')
        self._skip_blank()
        if self.i >= len(self.lines):
            return None
        self._check_indent_chars(self.i)
        line = self.lines[self.i]
        col = self._indent(line)
        if col <= parent:
            return None
        rest = line[col:]
        if rest == '-' or rest.startswith('- ') or rest.startswith('-\t'):
            return self.sequence(col, depth)
        if self._find_key(line, col) is not None:
            return self.mapping(col, depth, root)
        return self.scalar_at(self.i, col, parent, depth)

    # -- keys ----------------------------------------------------------------------------
    def _find_key(self, line, col):
        """If `line[col:]` starts a `key:` entry, return (key, index after ':')."""
        c = line[col] if col < len(line) else ''
        if c in '"\'':
            try:
                key, end = self._quoted_single_line(line, col)
            except FormatError:
                return None
            j = end
            while j < len(line) and line[j] in ' \t':
                j += 1
            if j < len(line) and line[j] == ':' and (j + 1 == len(line) or line[j + 1] in ' \t'):
                return key, j + 1
            return None
        if c in '[{':
            return None
        if c in '?' and (col + 1 == len(line) or line[col + 1] in ' \t'):
            raise self.err('complex mapping keys (`? `) are not supported')
        j = col
        n = len(line)
        while j < n:
            ch = line[j]
            if ch == '#' and j > col and line[j - 1] in ' \t':
                return None
            if ch == ':' and (j + 1 == n or line[j + 1] in ' \t'):
                key = line[col:j].rstrip(' \t')
                if key == '':
                    return None
                return key, j + 1
            j += 1
        return None

    def _quoted_single_line(self, line, col):
        q = line[col]
        out = []
        j = col + 1
        n = len(line)
        while j < n:
            ch = line[j]
            if q == "'":
                if ch == "'":
                    if j + 1 < n and line[j + 1] == "'":
                        out.append("'")
                        j += 2
                        continue
                    return ''.join(out), j + 1
                out.append(ch)
                j += 1
            else:
                if ch == '"':
                    return ''.join(out), j + 1
                if ch == '\\':
                    s, j = self._escape(line, j)
                    out.append(s)
                    continue
                out.append(ch)
                j += 1
        raise self.err('unterminated quoted key')

    def _escape(self, line, j):
        if j + 1 >= len(line):
            raise self.err('dangling backslash')
        e = line[j + 1]
        if e in _ESCAPES:
            return _ESCAPES[e], j + 2
        if e in _HEX_LEN:
            h = line[j + 2:j + 2 + _HEX_LEN[e]]
            if len(h) != _HEX_LEN[e] or not all(c in '0123456789abcdefABCDEF' for c in h):
                raise self.err(f'bad \\{e} escape')
            cp = int(h, 16)
            if cp > 0x10FFFF or 0xD800 <= cp <= 0xDFFF:
                raise self.err(f'bad \\{e} escape')
            return chr(cp), j + 2 + len(h)
        raise self.err(f'unknown escape \\{e}')

    # -- collections ---------------------------------------------------------------------
    def mapping(self, col, depth, root=False):
        result = {}
        record = root and col == 0
        if record:
            self.chunks = {}
        prev_end = 0 if record else None
        key_lines = {}
        while True:
            self._skip_blank()
            if self.i >= len(self.lines):
                break
            self._check_indent_chars(self.i)
            line = self.lines[self.i]
            ind = self._indent(line)
            if ind < col:
                break
            if ind > col:
                raise self.err('unexpected indentation')
            rest = line[col:]
            if rest == '-' or rest.startswith('- '):
                break
            if col == 0 and (rest.startswith('---') or rest.startswith('...')):
                raise self.err('multiple YAML documents in one file are not supported')
            found = self._find_key(line, col)
            if found is None:
                raise self.err('expected a `key: value` entry')
            key, after = found
            if key in result:
                raise self.err(f'duplicate key {key!r} (first on line {key_lines[key] + 1})')
            key_lines[key] = self.i
            start = self.i
            result[key] = self.value_after(self.i, after, col, depth, allow_compact_seq=True)
            if record:
                end = self._entry_end(self.i)
                self.chunks[key] = (self.orig[prev_end:start], self.orig[start:end])
                prev_end = end
        if record:
            self.tail = self.orig[prev_end:]
        return result

    def _entry_end(self, i):
        """Index after the last non-blank line before `i` (trailing comments go to the next key)."""
        j = i
        while j > 0 and self._is_blank(self.lines[j - 1]):
            j -= 1
        return j

    def sequence(self, col, depth):
        result = []
        while True:
            self._skip_blank()
            if self.i >= len(self.lines):
                break
            self._check_indent_chars(self.i)
            line = self.lines[self.i]
            ind = self._indent(line)
            if ind < col:
                break
            if ind > col:
                raise self.err('unexpected indentation in sequence')
            rest = line[col:]
            if not (rest == '-' or rest.startswith('- ') or rest.startswith('-\t')):
                break
            j = col + 1
            while j < len(line) and line[j] in ' \t':
                j += 1
            if j >= len(line) or line[j] == '#':
                self.i += 1
                result.append(self.node(col, depth + 1))
                continue
            # Compact form ("- key: v", "- - x"): blank out the dash and re-read the line.
            if line[j] in '-' and (j + 1 == len(line) or line[j + 1] in ' \t') or \
                    self._find_key(line, j) is not None:
                if '\t' in line[col + 1:j]:
                    raise self.err('tab used for indentation (YAML allows spaces only)')
                self.lines[self.i] = ' ' * j + line[j:]
                result.append(self.node(col, depth + 1))
                continue
            result.append(self.value_after(self.i, j, col, depth, allow_compact_seq=False, inline=True))
        return result

    def value_after(self, idx, pos, parent, depth, allow_compact_seq, inline=False):
        """Parse the value that starts at line `idx`, column `pos` (after `key:` or `- `)."""
        line = self.lines[idx]
        j = pos
        while j < len(line) and line[j] in ' \t':
            j += 1
        if j >= len(line) or line[j] == '#':
            if j < len(line) and j > pos and line[j - 1] not in ' \t':
                raise self.err('a comment needs a space before `#`')
            self.i = idx + 1
            self._skip_blank()
            if self.i >= len(self.lines):
                return None
            self._check_indent_chars(self.i)
            nxt = self.lines[self.i]
            ind = self._indent(nxt)
            if ind > parent:
                return self.node(parent, depth + 1)
            rest = nxt[ind:]
            if allow_compact_seq and ind == parent and (rest == '-' or rest.startswith('- ')):
                return self.sequence(ind, depth + 1)
            return None
        return self.scalar_at(idx, j, parent, depth)

    # -- scalars -------------------------------------------------------------------------
    def scalar_at(self, idx, j, parent, depth):
        line = self.lines[idx]
        c = line[j]
        if c in '&*!':
            what = {'&': 'anchors', '*': 'aliases', '!': 'tags'}[c]
            raise self.err(f'YAML {what} are not supported', idx)
        if c in '|>':
            return self.block_scalar(idx, j, parent)
        if c in '"\'':
            return self.quoted(idx, j, parent)
        if c in '[{':
            val, end = self.flow(line, j, depth)
            self._after_value(line, end, idx)
            self.i = idx + 1
            return val
        if c == '%' or c == '@' or c == '`':
            raise self.err(f'a plain value cannot start with {c!r}', idx)
        return self.plain(idx, j, parent)

    def _after_value(self, line, end, idx):
        k = end
        while k < len(line) and line[k] in ' \t':
            k += 1
        if k < len(line):
            if line[k] != '#' or k == end:
                raise self.err('unexpected text after value', idx)

    def plain(self, idx, j, parent):
        line = self.lines[idx]
        text, stop = self._plain_line(line, j, idx)
        parts = [text]
        self.i = idx + 1
        if stop:            # ended by a comment: no continuation allowed
            return _resolve_plain(text)
        empties = 0
        multi = False
        while self.i < len(self.lines):
            nxt = self.lines[self.i]
            s = nxt.strip(' \t')
            if s == '':
                empties += 1
                self.i += 1
                continue
            ind = self._indent(nxt)
            if ind <= parent or s.startswith('#'):
                break
            self._check_indent_chars(self.i)
            if self._find_key(nxt, ind) is not None or s == '-' or s.startswith('- ') and ind <= parent + 1:
                raise self.err('bad indentation: mapping or sequence entry inside a multi-line plain value')
            t, stop = self._plain_line(nxt, ind, self.i)
            parts.append('\n' * empties if empties else ' ')
            parts.append(t)
            multi = True
            empties = 0
            self.i += 1
            if stop:
                break
        # trailing blank lines belong to whatever comes next
        k = self.i
        while k > idx + 1 and self.lines[k - 1].strip(' \t') == '':
            k -= 1
        self.i = k
        if not multi:
            return _resolve_plain(text)
        return ''.join(parts)

    def _plain_line(self, line, j, idx):
        n = len(line)
        k = j
        while k < n:
            ch = line[k]
            if ch == '#' and k > j and line[k - 1] in ' \t':
                return line[j:k].rstrip(' \t'), True
            if ch == ':' and (k + 1 == n or line[k + 1] in ' \t'):
                raise self.err('`: ` inside a plain value; quote the value', idx)
            k += 1
        return line[j:].rstrip(' \t'), False

    def quoted(self, idx, j, parent):
        q = self.lines[idx][j]
        buf = []           # pieces of the current line
        out = []
        li = idx
        k = j + 1
        pending_ws = ''
        while True:
            line = self.lines[li]
            n = len(line)
            while k < n:
                ch = line[k]
                if q == "'" and ch == "'":
                    if k + 1 < n and line[k + 1] == "'":
                        buf.append(pending_ws + "'")
                        pending_ws = ''
                        k += 2
                        continue
                    buf.append(pending_ws)
                    out.append(''.join(buf))
                    self._after_value(line, k + 1, li)
                    self.i = li + 1
                    return ''.join(out)
                if q == '"' and ch == '"':
                    buf.append(pending_ws)
                    out.append(''.join(buf))
                    self._after_value(line, k + 1, li)
                    self.i = li + 1
                    return ''.join(out)
                if q == '"' and ch == '\\':
                    if k + 1 == n:      # escaped line break: join without a space
                        buf.append(pending_ws)
                        pending_ws = ''
                        out.append(''.join(buf))
                        buf = []
                        li += 1
                        while li < len(self.lines) and self.lines[li].strip(' \t') == '':
                            out.append('\n')
                            li += 1
                        if li >= len(self.lines):
                            raise self.err('unterminated quoted string', idx)
                        k = self._cont_start(li, parent, idx)
                        break
                    s, k = self._escape(line, k)
                    buf.append(pending_ws + s)
                    pending_ws = ''
                    continue
                if ch in ' \t':
                    pending_ws += ch
                else:
                    buf.append(pending_ws + ch)
                    pending_ws = ''
                k += 1
            else:
                # line break inside the scalar: fold
                pending_ws = ''
                out.append(''.join(buf))
                buf = []
                empties = 0
                li += 1
                while li < len(self.lines) and self.lines[li].strip(' \t') == '':
                    empties += 1
                    li += 1
                if li >= len(self.lines):
                    raise self.err('unterminated quoted string', idx)
                out.append('\n' * empties if empties else ' ')
                k = self._cont_start(li, parent, idx)
                continue
            # escaped break handled: continue on the new line
            continue

    def _cont_start(self, li, parent, idx):
        line = self.lines[li]
        ind = self._indent(line)
        if ind <= parent and line.strip():
            raise self.err('continuation line of a quoted string is not indented', li)
        k = ind
        while k < len(line) and line[k] in ' \t':
            k += 1
        return k

    def block_scalar(self, idx, j, parent):
        line = self.lines[idx]
        style = line[j]
        k = j + 1
        chomp = ''
        explicit = 0
        for _ in range(2):
            if k < len(line) and line[k] in '+-' and not chomp:
                chomp = line[k]
                k += 1
            elif k < len(line) and line[k] in '123456789' and not explicit:
                explicit = int(line[k])
                k += 1
        rest = line[k:]
        if rest.strip(' \t') and not (rest[0] in ' \t' and rest.lstrip(' \t').startswith('#')):
            raise self.err('bad block scalar header', idx)
        li = idx + 1
        if explicit:
            indent = parent + explicit
        else:
            indent = 10 ** 9            # until a content line says otherwise: all lines are empty
            m = li
            while m < len(self.lines):
                s = self.lines[m]
                if s.strip(' ') != '':
                    ind = self._indent(s)
                    indent = ind if ind > parent else 10 ** 9    # no content lines at all
                    break
                m += 1
        content = []
        while li < len(self.lines):
            s = self.lines[li]
            if s.strip(' ') == '' and self._indent(s) <= indent:
                content.append('')
                li += 1
                continue
            ind = self._indent(s)
            if ind < indent:
                break
            content.append(s[indent:])
            li += 1
        self.i = li
        n_trail = 0
        while n_trail < len(content) and content[len(content) - 1 - n_trail] == '':
            n_trail += 1
        body = content[:len(content) - n_trail]
        if style == '|':
            text = '\n'.join(body)
        else:
            text = self._fold(body)
        if chomp == '-':
            result = text
        elif chomp == '+':
            result = text + ('\n' if body else '') + '\n' * n_trail
        else:
            result = text + '\n' if body else ''
        # give trailing blank lines back so the next key's chunk owns them
        k2 = self.i
        while k2 > idx + 1 and self.lines[k2 - 1].strip(' ') == '' and chomp != '+':
            k2 -= 1
        self.i = k2 if chomp != '+' else self.i
        return result

    @staticmethod
    def _fold(lines):
        out = []
        pending = 0
        prev_more = False
        first = True
        for ln in lines:
            if ln == '':
                pending += 1
                continue
            more = ln[0] in ' \t'
            if first:
                out.append('\n' * pending)
            elif pending == 0 and not more and not prev_more:
                out.append(' ')
            elif not more and not prev_more:
                out.append('\n' * pending)
            else:
                out.append('\n' * (pending + 1))
            out.append(ln)
            pending = 0
            prev_more = more
            first = False
        return ''.join(out)

    # -- flow collections (single line) ----------------------------------------------------
    def flow(self, line, j, depth):
        if depth > MAX_DEPTH:
            raise self.err(f'nesting deeper than {MAX_DEPTH} levels')
        open_ch = line[j]
        close = ']' if open_ch == '[' else '}'
        k = j + 1
        items = [] if open_ch == '[' else {}
        n = len(line)

        def skip(k):
            while k < n and line[k] in ' \t':
                k += 1
            return k

        k = skip(k)
        if k < n and line[k] == close:
            return items, k + 1
        while True:
            k = skip(k)
            if k >= n:
                raise self.err('flow collections spanning lines are not supported')
            val, k = self._flow_value(line, k, depth)
            k = skip(k)
            if open_ch == '{':
                if k < n and line[k] == ':':
                    k = skip(k + 1)
                    if k < n and line[k] in ',}':
                        v2 = None
                    else:
                        v2, k = self._flow_value(line, k, depth)
                        k = skip(k)
                else:
                    v2 = None
                key = val if isinstance(val, str) else json.dumps(val)
                if key in items:
                    raise self.err(f'duplicate key {key!r}')
                items[key] = v2
            else:
                items.append(val)
            if k < n and line[k] == ',':
                k = skip(k + 1)
                if k < n and line[k] == close:
                    return items, k + 1
                continue
            if k < n and line[k] == close:
                return items, k + 1
            raise self.err('flow collections spanning lines are not supported' if k >= n
                           else f'unexpected {line[k]!r} in flow collection')

    def _flow_value(self, line, k, depth):
        c = line[k]
        if c in '[{':
            return self.flow(line, k, depth + 1)
        if c in '"\'':
            return self._quoted_single_line(line, k)
        if c in '&*!':
            raise self.err('YAML anchors, aliases and tags are not supported')
        m = k
        while m < len(line) and line[m] not in ',[]{}':
            if line[m] == ':' and (m + 1 == len(line) or line[m + 1] in ' ,[]{}'):
                break
            if line[m] == '#' and line[m - 1] in ' \t':
                raise self.err('flow collections spanning lines are not supported')
            m += 1
        return _resolve_plain(line[k:m].strip(' \t')), m


def _decode(data, file):
    if len(data) > MAX_FILE_BYTES:
        raise FormatError(f'file is larger than {MAX_FILE_BYTES} bytes', file)
    bom = data.startswith(b'\xef\xbb\xbf')
    if bom:
        data = data[3:]
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError as e:
        raise FormatError(f'not UTF-8 ({e.reason} at byte {e.start})', file) from None
    crlf = '\r\n' in text
    text = text.replace('\r\n', '\n')
    if '\r' in text:
        text = text.replace('\r', '\n')
    for n, line in enumerate(text.split('\n'), 1):
        bad = re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f﻿]', line)
        if bad:
            raise FormatError(f'control character U+{ord(bad.group()):04X} in file', file, n)
    return text, crlf, bom


def _parse(data, file=None):
    """bytes or str -> _Doc."""
    if isinstance(data, str):
        data = data.encode('utf-8')
    text, crlf, bom = _decode(data, file)
    final_newline = text.endswith('\n') or text == ''
    p = _Parser(text, file)
    p.tail = []
    value = p.parse()
    return _Doc(value, text, p.chunks if isinstance(value, dict) else None, p.tail, crlf, bom, final_newline)


def yaml_load(data, file=None):
    """Parse YAML text (str or bytes) in the supported subset into plain Python values."""
    return _parse(data, file).value


# ---------------------------------------------------------------------------------------
# YAML writer: a port of the string/collection rules of the `yaml` npm package (2.x,
# defaults: indent 2, lineWidth 80, minContentWidth 20), which is what Postman writes with.
# ponytail: lengths count code points, JS counts UTF-16 units; folding of lines holding
# astral characters (emoji) can differ by a column from Postman's. Unchanged files keep
# their original text anyway.
# ---------------------------------------------------------------------------------------

_PLAIN_BAD = re.compile(r'^[\n\t ,[\]{}#&*!|>\'"%@`]|^[?-]\Z|^[?-][ \t]|[\n:][ \t]|[ \t]\n|[\n\t ]#|[\n\t :]\Z')
_DOC_MARKER = re.compile(r'^(%|---|\.\.\.)', re.M)
_FORCE_DOUBLE = re.compile('[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]')
_BLOCK_END_NL = re.compile(r'(?:^|(?<!\n))\n+(?!\n|\Z)')
_MORE_INDENTED = re.compile(r'(?:^|\n)([\t ].*)(?:([\n\t ]*)\n(?![\n\t ]))?')


def _implicit_type(s):
    if _NULL_RE.match(s) or _BOOL_RE.match(s) or _INT_RE.match(s) or _OCT_RE.match(s) or _HEX_RE.match(s):
        return True
    if any(r.match(s) for r in _FLOAT_RES):
        return True
    return re.match(r'(?:[-+]?\.(?:inf|Inf|INF)|\.nan|\.NaN|\.NAN)\Z', s) is not None


class _Ctx:
    __slots__ = ('indent', 'implicit_key', 'indent_at_start', 'in_flow', 'force_block_indent', 'opts',
                 'force_quote')

    def __init__(self, opts, indent=''):
        self.opts = opts
        self.indent = indent
        self.implicit_key = False
        self.indent_at_start = None
        self.in_flow = False
        self.force_block_indent = False
        self.force_quote = False

    def copy(self, **kw):
        c = _Ctx(self.opts, self.indent)
        c.implicit_key, c.indent_at_start = self.implicit_key, self.indent_at_start
        c.in_flow, c.force_block_indent = self.in_flow, self.force_block_indent
        c.force_quote = False
        for k, v in kw.items():
            setattr(c, k, v)
        return c


def _fold(text, indent, mode, indent_at_start, line_width, min_content=20, on_overflow=None):
    """Port of foldFlowLines."""
    if not line_width or line_width < 0:
        return text
    if line_width < min_content:
        min_content = 0
    end_step = max(1 + min_content, 1 + line_width - len(indent))
    if len(text) <= end_step:
        return text
    folds = []
    escaped = {}
    end = line_width - len(indent)
    if isinstance(indent_at_start, int):
        if indent_at_start > line_width - max(2, min_content):
            folds.append(0)
        else:
            end = line_width - indent_at_start
    split = None
    prev = None
    overflow = False
    i = -1
    esc_start = esc_end = -1
    n = len(text)
    if mode == 'block':
        i = _consume_more_indented(text, i, len(indent))
        if i != -1:
            end = i + end_step
    while True:
        i += 1
        if i >= n:
            break
        ch = text[i]
        if mode == 'quoted' and ch == '\\':
            esc_start = i
            nx = text[i + 1] if i + 1 < n else ''
            i += {'x': 3, 'u': 5, 'U': 9}.get(nx, 1)
            esc_end = i
        if ch == '\n':
            if mode == 'block':
                i = _consume_more_indented(text, i, len(indent))
            end = i + len(indent) + end_step
            split = None
        else:
            if ch == ' ' and prev and prev not in ' \n\t':
                nxt = text[i + 1] if i + 1 < n else ''
                if nxt and nxt not in ' \n\t':
                    split = i
            if i >= end:
                if split:
                    folds.append(split)
                    end = split + end_step
                    split = None
                elif mode == 'quoted':
                    while prev == ' ' or prev == '\t':
                        prev = ch
                        i += 1
                        ch = text[i] if i < n else ''
                        overflow = True
                    j = i - 2 if i > esc_end + 1 else esc_start - 1
                    if escaped.get(j):
                        return text
                    folds.append(j)
                    escaped[j] = True
                    end = j + end_step
                    split = None
                else:
                    overflow = True
        prev = ch
    if overflow and on_overflow:
        on_overflow()
    if not folds:
        return text
    res = text[:folds[0]]
    for k, fold in enumerate(folds):
        stop = folds[k + 1] if k + 1 < len(folds) and folds[k + 1] else n
        if fold == 0:
            res = '\n' + indent + text[0:stop]
        else:
            if mode == 'quoted' and escaped.get(fold):
                res += text[fold] + '\\'
            res += '\n' + indent + text[fold + 1:stop]
    return res


def _consume_more_indented(text, i, indent):
    end = i
    start = i + 1
    n = len(text)
    ch = text[start] if start < n else ''
    while ch == ' ' or ch == '\t':
        if i < start + indent:
            i += 1
            ch = text[i] if i < n else ''
        else:
            while True:
                i += 1
                ch = text[i] if i < n else ''
                if not ch or ch == '\n':
                    break
            end = i
            start = i + 1
            ch = text[start] if start < n else ''
    return end


def _fold_opts(ctx, is_block):
    return (len(ctx.indent) if is_block else ctx.indent_at_start), ctx.opts['line_width']


def _double_quoted(value, ctx):
    js = json.dumps(value, ensure_ascii=False)
    implicit = ctx.implicit_key
    indent = ctx.indent or ('  ' if _DOC_MARKER.search(value) else '')
    out = []
    start = 0
    i = 0
    n = len(js)
    escaped_at = -1     # index of a space already escaped by the line-break rule below
    while i < n:
        ch = js[i]
        if ch == ' ' and js[i + 1:i + 3] == '\\n':
            # The npm library adds a second backslash when this space starts a line (it
            # then reads back as a literal backslash); it is escaped once here.
            out.append(js[start:i] + (' ' if i == escaped_at else '\\ '))
            i += 1
            start = i
            ch = '\\'
        if ch == '\\':
            nx = js[i + 1] if i + 1 < n else ''
            if nx == 'u':
                out.append(js[start:i])
                code = js[i + 2:i + 6]
                special = {'0000': '\\0', '0007': '\\a', '000b': '\\v', '001b': '\\e',
                           '0085': '\\N', '00a0': '\\_', '2028': '\\L', '2029': '\\P'}
                if code in special:
                    out.append(special[code])
                elif code[:2] == '00':
                    out.append('\\x' + code[2:])
                else:
                    out.append(js[i:i + 6])
                i += 5
                start = i + 1
            elif nx == 'n':
                if implicit or js[i + 2:i + 3] == '"' or n < ctx.opts['dq_min_multiline']:
                    i += 1
                else:
                    out.append(js[start:i] + '\n\n')
                    while js[i + 2:i + 4] == '\\n' and js[i + 4:i + 5] != '"':
                        out.append('\n')
                        i += 2
                    out.append(indent)
                    if js[i + 2:i + 3] == ' ':
                        out.append('\\')
                        escaped_at = i + 2
                    i += 1
                    start = i + 1
            else:
                i += 1
        i += 1
    s = ''.join(out) + js[start:] if start else js
    if implicit:
        return s
    ias, lw = _fold_opts(ctx, False)
    return _fold(s, indent, 'quoted', ias, lw)


def _single_quoted(value, ctx):
    if ctx.opts['single_quote'] is False or (ctx.implicit_key and '\n' in value) or \
            re.search(r'[ \t]\n|\n[ \t]', value):
        return _double_quoted(value, ctx)
    indent = ctx.indent or ('  ' if _DOC_MARKER.search(value) else '')
    res = "'" + re.sub(r'\n+', lambda m: m.group(0) + '\n' + indent, value.replace("'", "''")) + "'"
    if ctx.implicit_key:
        return res
    ias, lw = _fold_opts(ctx, False)
    return _fold(res, indent, 'flow', ias, lw)


def _quoted(value, ctx):
    sq = ctx.opts['single_quote']
    if sq is False:
        return _double_quoted(value, ctx)
    has_d, has_s = '"' in value, "'" in value
    if has_d and not has_s:
        return _single_quoted(value, ctx)
    if has_s and not has_d:
        return _double_quoted(value, ctx)
    return _single_quoted(value, ctx) if sq else _double_quoted(value, ctx)


def _line_over(s, width, indent_len):
    if not width or width < 0:
        return False
    limit = width - indent_len
    n = len(s)
    if n <= limit:
        return False
    start = 0
    for i, ch in enumerate(s):
        if ch == '\n':
            if i - start > limit:
                return True
            start = i + 1
            if n - start <= limit:
                return False
    return True


def _block(value, ctx):
    lw = ctx.opts['line_width']
    if re.search(r'\n[\t ]+\Z', value) or (value.strip(' \t\n') == '' and value.strip('\n') != ''):
        # (the npm library writes whitespace-only text as a block whose only line is blank,
        # which YAML reads back as empty; such text is quoted here)
        return _quoted(value, ctx)
    indent = ctx.indent or ('  ' if ctx.force_block_indent or _DOC_MARKER.search(value) else '')
    literal = ctx.opts.get('literal') or not _line_over(value, lw, len(indent))
    if not value:
        return '|\n' if literal else '>\n'
    end_start = len(value)
    while end_start > 0 and value[end_start - 1] in '\n\t ':
        end_start -= 1
    end = value[end_start:]
    nl = end.find('\n')
    if nl == -1:
        chomp = '-'
    elif value == end or nl != len(end) - 1:
        chomp = '+'
    else:
        chomp = ''
    if end:
        value = value[:-len(end)]
        if end[-1] == '\n':
            end = end[:-1]
        end = _BLOCK_END_NL.sub(lambda m: m.group(0) + indent, end)
    start_with_space = False
    start_nl = -1
    se = 0
    while se < len(value):
        ch = value[se]
        if ch == ' ':
            start_with_space = True
        elif ch == '\n':
            start_nl = se
        else:
            break
        se += 1
    start = value[:start_nl + 1 if start_nl < se else se]
    if start:
        value = value[len(start):]
        start = re.sub(r'\n+', lambda m: m.group(0) + indent, start)
    header = (('2' if indent else '1') if start_with_space else '') + chomp
    # The npm library folds a first line that starts with spaces into the next one, which
    # changes the value; such text always stays literal here.
    if not literal and not start_with_space and value[:1] != '\t':
        fv = re.sub(r'\n+', lambda m: '\n' + m.group(0), value)
        fv = _MORE_INDENTED.sub(lambda m: m.group(1) + (m.group(2) or ''), fv)
        fv = re.sub(r'\n+', lambda m: m.group(0) + indent, fv)
        fallback = []
        body = _fold(start + fv + end, indent, 'block', len(ctx.indent), lw,
                     on_overflow=lambda: fallback.append(1))
        if not fallback:
            return '>' + header + '\n' + indent + body
    value = re.sub(r'\n+', lambda m: m.group(0) + indent, value)
    return '|' + header + '\n' + indent + start + value + end


def _plain(value, ctx):
    implicit, indent = ctx.implicit_key, ctx.indent
    if (implicit and '\n' in value) or (ctx.in_flow and re.search(r'[\[\]{},]', value)):
        return _quoted(value, ctx)
    if _PLAIN_BAD.search(value):
        if implicit or ctx.in_flow or '\n' not in value:
            return _quoted(value, ctx)
        return _block(value, ctx)
    if not implicit and not ctx.in_flow and '\n' in value:
        return _block(value, ctx)
    if _DOC_MARKER.search(value):
        if indent == '':
            ctx.force_block_indent = True
            return _block(value, ctx)
        if implicit and indent == '  ':
            return _quoted(value, ctx)
    s = re.sub(r'\n+', lambda m: m.group(0) + '\n' + indent, value)
    if _implicit_type(s):
        return _quoted(value, ctx)
    if implicit:
        return s
    ias, lw = _fold_opts(ctx, False)
    return _fold(s, indent, 'flow', ias, lw)


def _string(value, ctx):
    if _FORCE_DOUBLE.search(value):
        return _double_quoted(value, ctx)
    if ctx.force_quote and not ctx.implicit_key:
        if value == '':
            return "''" if ctx.opts['single_quote'] else '""'
        return _quoted(value, ctx)
    return _plain(value, ctx)


def _number(v):
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, int):
        return str(v)
    if v != v:
        return '.nan'
    if v in (float('inf'), float('-inf')):
        return '.inf' if v > 0 else '-.inf'
    if v == int(v) and abs(v) < 1e21:
        return '-0' if (v == 0 and str(v).startswith('-')) else str(int(v))
    r = repr(v)
    if 'e' in r:      # JS writes 1e+21 / 1e-7
        m, e = r.split('e')
        r = m + 'e' + ('+' if not e.startswith('-') else '') + e.lstrip('+')
    return r


def _node(v, ctx):
    if isinstance(v, dict):
        return _block_map(v, ctx)
    if isinstance(v, list):
        return _block_seq(v, ctx)
    if v is None:
        return 'null'
    if isinstance(v, (bool, int, float)):
        return _number(v)
    if isinstance(v, str):
        return _string(v, ctx)
    raise TypeError(f'cannot write {type(v).__name__} as YAML')


def _block_map(d, ctx):
    if not d:
        return '{}'
    lines = []
    for k, v in d.items():
        lines.append(_pair(str(k), v, ctx.copy(indent=ctx.indent)))
    return ('\n' + ctx.indent).join(lines)


def _block_seq(items, ctx):
    if not items:
        return '[]'
    ictx = ctx.copy(indent=ctx.indent + '  ')
    lines = ['- ' + _node(it, ictx.copy()) for it in items]
    return ('\n' + ctx.indent).join(lines)


def _pair(k, v, ctx):
    pctx = ctx.copy(implicit_key=True, indent=ctx.indent + '  ')
    s = _string_key(k, pctx) + ':'
    pctx.implicit_key = False
    if not isinstance(v, (dict, list)):
        pctx.indent_at_start = len(s) + 1
        pctx.force_quote = k in ctx.opts['quote_keys']
    vs = _node(v, pctx)
    if isinstance(v, (dict, list)) and v:
        ws = '\n' + pctx.indent
    elif vs == '' or vs[0] == '\n':
        ws = ''
    else:
        ws = ' '
    return s + ws + vs


def _string_key(k, ctx):
    if _FORCE_DOUBLE.search(k):
        return _double_quoted(k, ctx)
    return _plain(k, ctx)


def yaml_dump(value, single_quote=False, line_width=80, quote_keys=(), literal=False):
    """Write `value` as YAML the way Postman's serializer does (trailing newline included).

    single_quote: prefer 'single' quotes (environments, some collections) over "double".
    line_width: fold long lines at this width; 0 disables folding.
    quote_keys: string values of these keys are always quoted (environments quote `value`).
    literal: keep multi-line text in `|` blocks even when lines are long.
    The output is parsed back and must give the same value; if folding broke that, the
    text is written again without folding, and failing that an error is raised.
    """
    for lw, lit in ((line_width, literal), (0, True)):
        opts = {'single_quote': single_quote, 'line_width': lw, 'dq_min_multiline': 40,
                'quote_keys': frozenset(quote_keys), 'literal': lit}
        out = _node(value, _Ctx(opts)) + '\n'
        if _same(yaml_load(out), value):
            return out
    raise FormatError('internal error: YAML output does not read back to the same value')


def _same(a, b):
    """Equality that treats NaN as equal to itself and keeps bool distinct from int."""
    if isinstance(a, dict) and isinstance(b, dict):
        return list(a) == list(b) and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if isinstance(a, float) and isinstance(b, float) and a != a and b != b:
        return True
    return type(a) is type(b) and a == b if isinstance(a, bool) or isinstance(b, bool) else a == b


# ---------------------------------------------------------------------------------------
# Rewriting a file with the smallest diff
# ---------------------------------------------------------------------------------------

_STYLES = [dict(single_quote=sq, literal=lit, line_width=lw)
           for sq in (False, True) for lit in (False, True) for lw in (80, 0)]


def _style_for(doc, quote_keys=()):
    """The writer options whose output looks most like the existing file."""
    import difflib
    best, best_score = None, -1.0
    old = doc.text.split('\n')
    for st in _STYLES:
        try:
            out = yaml_dump(doc.value, quote_keys=quote_keys, **st)
        except FormatError:
            continue
        if out == doc.text or out == doc.text + '\n':
            return st
        score = difflib.SequenceMatcher(None, old, out.split('\n'), autojunk=False).ratio()
        if score > best_score:
            best, best_score = st, score
    return best or _STYLES[0]


def _render(value, old, new_style, quote_keys=()):
    """Text for `value`. `old` is the existing file's _Doc (or None).

    Unchanged value: the original bytes, untouched. Changed root mapping: entries whose value
    did not change keep their original text (and comments); changed entries are written in the
    style that best matches the file. New file: `new_style`.
    """
    if old is None:
        return yaml_dump(value, quote_keys=quote_keys, **new_style)
    if _same(old.value, value):
        return None
    style = _style_for(old, quote_keys) if old.value is not None else new_style
    text = None
    if old.chunks is not None and isinstance(value, dict):
        lines = []
        for k, v in value.items():
            if k in old.chunks:
                comments, entry = old.chunks[k]
                lines += comments
                if _same(old.value[k], v):
                    lines += entry
                    continue
            lines += yaml_dump({k: v}, quote_keys=quote_keys, **style).rstrip('\n').split('\n')
        lines += old.tail
        text = '\n'.join(lines) + '\n'
        try:
            if not _same(yaml_load(text), value):
                text = None
        except FormatError:
            text = None
    if text is None:
        text = yaml_dump(value, quote_keys=quote_keys, **style)
    if not old.final_newline:
        text = text[:-1]
    return text


def _encode(text, old):
    if old is not None and old.crlf:
        text = text.replace('\n', '\r\n')
    data = text.encode('utf-8')
    if old is not None and old.bom:
        data = b'\xef\xbb\xbf' + data
    return data


# ---------------------------------------------------------------------------------------
# Safe file system access
# ---------------------------------------------------------------------------------------

_WIN_RESERVED = {'con', 'prn', 'aux', 'nul'} | {f'com{i}' for i in range(1, 10)} | {f'lpt{i}' for i in range(1, 10)}


def _safe_rel(rel):
    """Validate a relative path from untrusted input; returns it in forward-slash form."""
    if not isinstance(rel, str):
        raise FormatError('path must be a string')
    rel = rel.replace('\\', '/')
    if rel == '':
        return ''
    parts = rel.split('/')
    if rel.startswith('/') or re.match(r'^[A-Za-z]:', rel) or any(p in ('', '.', '..') for p in parts):
        raise FormatError(f'unsafe path {rel!r}')
    return rel


def _abs(root, rel):
    return os.path.join(root, *rel.split('/')) if rel else root


def _check_no_symlinks(root, rel):
    """Refuse when the root or any existing component of root/rel is a symlink."""
    if os.path.islink(root):
        raise FormatError('collection folder is a symbolic link', root)
    cur = root
    for part in rel.split('/') if rel else []:
        cur = os.path.join(cur, part)
        if os.path.islink(cur):
            raise FormatError('refusing to follow a symbolic link', cur)
        if not os.path.lexists(cur):
            break


def _read_bytes(path):
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        raise FormatError('refusing to follow a symbolic link', path)
    if st.st_size > MAX_FILE_BYTES:
        raise FormatError(f'file is larger than {MAX_FILE_BYTES} bytes', path)
    with open(path, 'rb') as f:
        data = f.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise FormatError(f'file is larger than {MAX_FILE_BYTES} bytes', path)
    return data


def _makedirs(root, rel):
    _check_no_symlinks(root, rel)
    path = _abs(root, rel)
    if not os.path.isdir(path):
        os.makedirs(path, mode=0o700, exist_ok=True)


def _atomic_write(root, rel, data):
    """Write root/rel through a temp file + os.replace. New files are owner-only (0600)."""
    _check_no_symlinks(root, rel)
    path = _abs(root, rel)
    _makedirs(root, rel.rsplit('/', 1)[0] if '/' in rel else '')
    mode = 0o600
    if os.path.exists(path):
        mode = stat.S_IMODE(os.lstat(path).st_mode)
    d, base = os.path.split(path)
    tmp = os.path.join(d, f'.{base[:40]}.{secrets.token_hex(4)}.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if mode != 0o600:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------------------
# Names, ids, order
# ---------------------------------------------------------------------------------------

def sanitize_name(name, folder=False):
    """File/folder stem for an item name, following what Postman writes.

    Runs of / \\ : * ? " < > | (and control characters) become one '-'; trailing dots and
    spaces become '-'; the stem is cut to 64 characters. Inferred extras (no evidence either
    way): Windows reserved names (CON, NUL, COM1...) get a '-' appended; folder names that
    start with '.' get it replaced (hidden folders are skipped on read); empty -> 'Untitled'.
    """
    s = re.sub(r'[/\\:*?"<>|\x00-\x1f\x7f]+', '-', str(name))
    s = re.sub(r'[. ]+$', '-', s)
    s = s[:NAME_MAX]
    s = re.sub(r'[. ]+$', '-', s)
    if folder and s.startswith('.'):
        s = '-' + s[1:]
    if s.split('.')[0].lower() in _WIN_RESERVED:
        s = s + '-'
    return s or 'Untitled'


def _unique(stem, taken):
    cand, n = stem, 0
    while cand.lower() in taken:
        n += 1
        suffix = f'-{n}'
        cand = stem[:NAME_MAX - len(suffix)] + suffix if len(stem) + len(suffix) > NAME_MAX else stem + suffix
    taken.add(cand.lower())
    return cand


def derived_id(collection_dir_name, rel):
    """Stable id for an item that has none in its file: uuid5 of its path.

    The rule: uuid5(NAMESPACE_URL, "postman-v3:" + <collection folder name> + "/" + <path of the
    request file or folder relative to the collection folder, forward slashes>).
    """
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f'postman-v3:{collection_dir_name}/{rel}'))


def _assign_orders(old, unchanged):
    """New order values for siblings in their new sequence, changing as few as possible.

    Values that are already increasing (longest increasing run) are kept; the others are
    placed between their kept neighbours (integers when there is room, else fractions),
    new items at the end step by 1000.
    """
    n = len(old)
    if unchanged:       # same items in the same sequence as read: nothing to renumber
        return list(old)
    nums = [i for i in range(n) if isinstance(old[i], (int, float)) and not isinstance(old[i], bool)]
    # ponytail: O(n^2) longest increasing subsequence; sibling lists are small
    best = {}
    for a, i in enumerate(nums):
        best[i] = (1, None)
        for j in nums[:a]:
            if old[j] < old[i] and best[j][0] + 1 > best[i][0]:
                best[i] = (best[j][0] + 1, j)
    keep = set()
    if best:
        i = max(best, key=lambda k: (best[k][0], -k))
        while i is not None:
            keep.add(i)
            i = best[i][1]
    out = [old[i] if i in keep else None for i in range(n)]
    i = 0
    while i < n:
        if out[i] is not None:
            i += 1
            continue
        j = i
        while j < n and out[j] is None:
            j += 1
        lo = out[i - 1] if i > 0 else None
        hi = out[j] if j < n else None
        k = j - i
        if hi is None:
            base = lo if lo is not None else 0
            vals = [_num(base + 1000 * (m + 1)) for m in range(k)]
        else:
            lo2 = lo if lo is not None else min(0, hi - 1000 * (k + 1))
            vals = [lo2 + (hi - lo2) * (m + 1) // (k + 1) for m in range(k)] \
                if isinstance(lo2, int) and isinstance(hi, int) else None
            if not vals or len(set(vals)) < k or vals[0] <= lo2 or vals[-1] >= hi:
                vals = [_num(lo2 + (hi - lo2) * (m + 1) / (k + 1)) for m in range(k)]
        out[i:j] = vals
        i = j
    return out


def _num(x):
    return int(x) if isinstance(x, float) and x == int(x) else x


# ---------------------------------------------------------------------------------------
# v3 <-> v2.1 field mapping
# ---------------------------------------------------------------------------------------

SCHEMA_V21 = 'https://schema.getpostman.com/json/collection/v2.1.0/collection.json'
_REQ_RE = re.compile(r'^(.+)\.request\.ya?ml$', re.I)
_EX_RE = re.compile(r'^(.+)\.example\.ya?ml$', re.I)
_DEF_NAMES = ('definition.yaml', 'definition.yml')
_RAW_TYPES = ('json', 'text', 'xml', 'html', 'javascript')

REQUEST_KEYS = ['$kind', 'id', 'name', 'description', 'url', 'method', 'headers', 'pathVariables',
                'queryParams', 'body', 'auth', 'scripts', 'settings', 'examples', 'order']
DEFINITION_KEYS = ['$kind', 'id', 'name', 'description', 'variables', 'auth', 'scripts', 'order']
EXAMPLE_KEYS = ['$kind', 'id', 'name', 'request', 'response', 'order']


def _s(v):
    """Scalar -> string the way JavaScript's String() would (for values Postman wants as text)."""
    if v is None:
        return ''
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, float):
        return _number(v)
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def _desc(v):
    if isinstance(v, dict):
        v = v.get('content')
    return v if isinstance(v, str) else None


def _kv_read(v, null_value=''):
    """v3 key/value collection (map or list form) -> v2.1 list of {key, value, ...}."""
    out = []
    if isinstance(v, dict):
        for k, val in v.items():
            out.append({'key': k, 'value': null_value if val is None else _s(val)})
    elif isinstance(v, list):
        for e in v:
            if not isinstance(e, dict):
                continue
            d = {'key': _s(e.get('key'))}
            for k, val in e.items():
                if k == 'key':
                    continue
                if k == 'value':
                    d['value'] = null_value if val is None else _s(val)
                elif k == 'disabled':
                    if val is True:
                        d['disabled'] = True
                elif k == 'description':
                    if _desc(val) is not None:
                        d['description'] = _desc(val)
                else:
                    d[k] = val
            d.setdefault('value', null_value)
            out.append(d)
    return out


_V21_ONLY = {'type'}       # v2.1 header/query entries carry type: "text"; v3 has no such field


def _kv_write(entries, orig, skip=_V21_ONLY, keep_none=False):
    """v2.1 list -> v3 map (when every entry is a plain key/value) or list form."""
    if isinstance(entries, str):
        entries = _parse_header_text(entries)
    lst = []
    for e in entries or []:
        if not isinstance(e, dict):
            continue
        d = {'key': _s(e.get('key'))}
        val = e.get('value')
        d['value'] = val if (keep_none and val is None) else _s(val) if not isinstance(val, str) else val
        if _desc(e.get('description')) is not None:
            d['description'] = _desc(e['description'])
        if e.get('disabled') is True:
            d['disabled'] = True
        for k, v in e.items():
            if k not in d and k not in ('key', 'value', 'description', 'disabled') and k not in skip:
                d[k] = v
        lst.append(d)
    keys = [d['key'] for d in lst]
    collapsible = all(set(d) <= {'key', 'value'} and isinstance(d['value'], str) for d in lst) \
        and len(set(keys)) == len(keys)
    if collapsible and not isinstance(orig, list):
        return {d['key']: d['value'] for d in lst}
    return _like_orig(lst, orig)


def _like_orig(lst, orig):
    """Give list entries the key order of the original entry with the same key."""
    if not isinstance(orig, list):
        return lst
    pool = [e for e in orig if isinstance(e, dict)]
    out = []
    for d in lst:
        m = next((e for e in pool if e.get('key') == d.get('key')), None)
        if m is not None:
            pool.remove(m)
            d = _merge_order(d, list(m), list(m))
        out.append(d)
    return out


def _parse_header_text(text):
    out = []
    for line in str(text).split('\n'):
        if ':' in line:
            k, v = line.split(':', 1)
            out.append({'key': k.strip(), 'value': v.strip()})
    return out


def _query_of(raw):
    if '?' not in raw:
        return []
    q = raw.split('?', 1)[1].split('#', 1)[0]
    out = []
    for part in q.split('&'):
        if part == '':
            continue
        k, eq, v = part.partition('=')
        out.append({'key': k, 'value': v if eq else None})
    return out


# Each group maps some top-level v3 keys to part of the v2.1 item. read(doc) gives the v2.1
# part; get(item) takes it from a v2.1 item; put(item, part) stores it; build(part, orig)
# gives the v3 keys. On write, a group whose v2.1 view did not change keeps its original
# v3 values untouched, so fields this mapping does not model survive.

def _read_url(doc):
    raw = doc.get('url')
    raw = '' if raw is None else _s(raw)
    qp = _kv_read(doc.get('queryParams'), null_value=None)
    pv = _kv_read(doc.get('pathVariables'))
    if not pv and qp == ([] if 'queryParams' not in doc else _query_of(raw)) and not (
            'queryParams' in doc and not qp and _query_of(raw)):
        return raw
    url = {'raw': raw}
    if qp:
        url['query'] = qp
    if pv:
        url['variable'] = pv
    return url


def _build_url(url, orig):
    if isinstance(url, dict):
        raw = url.get('raw')
        if not isinstance(raw, str):
            raw = _url_from_parts(url)
        query, variables = url.get('query'), url.get('variable')
    else:
        raw, query, variables = ('' if url is None else _s(url)), None, None
    out = {'url': raw}
    if query is None and _query_of(raw) and ('queryParams' in orig or not orig):
        query = _query_of(raw)
    if query:
        out['queryParams'] = _kv_write(query, orig.get('queryParams'), keep_none=True)
    if variables:
        out['pathVariables'] = _kv_write(variables, orig.get('pathVariables'))
    return out


def _url_from_parts(u):
    host = u.get('host')
    host = '.'.join(host) if isinstance(host, list) else (host or '')
    path = u.get('path')
    path = '/'.join(_s(p) for p in path) if isinstance(path, list) else (path or '')
    raw = (u.get('protocol') + '://' if u.get('protocol') else '') + host
    if u.get('port'):
        raw += ':' + _s(u['port'])
    if path:
        raw += '/' + path.lstrip('/')
    q = [e for e in u.get('query') or [] if isinstance(e, dict) and not e.get('disabled')]
    if q:
        raw += '?' + '&'.join(_s(e.get('key')) + ('' if e.get('value') is None else '=' + _s(e.get('value'))) for e in q)
    return raw


def _read_body(doc):
    b = doc.get('body')
    if not isinstance(b, dict) or not isinstance(b.get('type'), str):
        return None
    t, c = b['type'], b.get('content')
    if t == 'none':
        return None
    if t == 'urlencoded':
        return {'mode': 'urlencoded', 'urlencoded': _kv_read(c)}
    if t == 'formdata':
        items = []
        for e in c if isinstance(c, list) else _kv_read(c):
            if isinstance(e, dict):
                d = {k: v for k, v in e.items() if not (k == 'disabled' and v is not True)}
                d['key'] = _s(e.get('key'))
                d.setdefault('type', 'text')
                if d['type'] != 'file' and 'value' in d:
                    d['value'] = _s(d['value'])
                if 'description' in d:
                    d['description'] = _desc(d['description']) or ''
                items.append(d)
        return {'mode': 'formdata', 'formdata': items}
    if t == 'graphql':
        c = c if isinstance(c, dict) else {}
        g = {'query': _s(c.get('query'))}
        if 'variables' in c:
            g['variables'] = _s(c.get('variables'))
        return {'mode': 'graphql', 'graphql': g}
    if t == 'file':
        src = c.get('src') if isinstance(c, dict) else None
        return {'mode': 'file', 'file': {'src': src}}
    lang = t if t in _RAW_TYPES else 'text'
    return {'mode': 'raw', 'raw': c if isinstance(c, str) else _s(c), 'options': {'raw': {'language': lang}}}


def _build_body(body, orig):
    if not isinstance(body, dict):
        return {}
    mode = body.get('mode')
    if mode == 'raw':
        opts = body.get('options') if isinstance(body.get('options'), dict) else {}
        raw_opts = opts.get('raw') if isinstance(opts.get('raw'), dict) else {}
        lang = raw_opts.get('language')
        t = lang if lang in _RAW_TYPES else 'text'
        return {'body': {'type': t, 'content': _s(body.get('raw'))}}
    if mode == 'urlencoded':
        oc = orig.get('body', {}).get('content') if isinstance(orig.get('body'), dict) else None
        return {'body': {'type': 'urlencoded', 'content': _kv_write(body.get('urlencoded'), oc)}}
    if mode == 'formdata':
        items = []
        for e in body.get('formdata') or []:
            if not isinstance(e, dict):
                continue
            d = {'key': _s(e.get('key')), 'type': 'file' if e.get('type') == 'file' else 'text'}
            if d['type'] == 'file':
                d['src'] = e.get('src', [])
            else:
                d['value'] = _s(e.get('value'))
            for k, v in e.items():
                if k in ('key', 'type', 'value', 'src', 'disabled'):
                    continue
                d[k] = _desc(v) if k == 'description' else v
            if e.get('disabled') is True:
                d['disabled'] = True
            items.append(d)
        return {'body': {'type': 'formdata', 'content': items}}
    if mode == 'graphql':
        g = body.get('graphql') if isinstance(body.get('graphql'), dict) else {}
        c = {'query': _s(g.get('query'))}
        if g.get('variables') not in (None, ''):
            c['variables'] = g['variables'] if isinstance(g['variables'], str) else json.dumps(g['variables'])
        return {'body': {'type': 'graphql', 'content': c}}
    if mode == 'file':
        f = body.get('file') if isinstance(body.get('file'), dict) else {}
        return {'body': {'type': 'file', 'content': {'src': f.get('src')}}}
    return {}


def _cred_type(v):
    return 'boolean' if isinstance(v, bool) else 'string' if isinstance(v, str) else 'any'


def _read_auth(doc):
    a = doc.get('auth')
    if isinstance(a, list):
        a = next((e for e in a if isinstance(e, dict) and isinstance(e.get('type'), str)), None)
    if not isinstance(a, dict) or not isinstance(a.get('type'), str) or a['type'] == 'inherit':
        return None
    t = a['type']
    if t == 'noauth':
        return {'type': 'noauth'}
    creds = a.get('credentials')
    entries = []
    if isinstance(creds, dict):
        entries = [{'key': k, 'value': v, 'type': _cred_type(v)} for k, v in creds.items()]
    elif isinstance(creds, list):
        entries = [{'key': _s(e.get('key')), 'value': e.get('value'), 'type': _cred_type(e.get('value'))}
                   for e in creds if isinstance(e, dict)]
    return {'type': t, t: entries}


def _build_auth(auth, orig):
    if not isinstance(auth, dict) or not isinstance(auth.get('type'), str):
        return {}
    t = auth['type']
    if t == 'noauth':
        single = {'type': 'noauth'}
    else:
        raw = auth.get(t)
        creds = {}
        if isinstance(raw, list):
            for e in raw:
                if isinstance(e, dict) and 'key' in e:
                    creds[_s(e['key'])] = e.get('value')
        elif isinstance(raw, dict):
            creds = dict(raw)
        single = {'type': t, 'credentials': creds}
    o = orig.get('auth')
    if isinstance(o, list):        # collection/folder auth profiles: update the first one
        new = [dict(e) if isinstance(e, dict) else e for e in o]
        idx = next((i for i, e in enumerate(new) if isinstance(e, dict) and isinstance(e.get('type'), str)), None)
        if idx is None:
            new.insert(0, single)
        else:
            new[idx].update(single)
            if 'credentials' not in single:
                new[idx].pop('credentials', None)
        return {'auth': new}
    if isinstance(o, dict) and o.get('type') == t:
        merged = dict(o)
        merged.update(single)
        return {'auth': merged}
    return {'auth': single}


_LISTEN = {'beforeRequest': 'prerequest', 'http:beforeRequest': 'prerequest',
           'afterResponse': 'test', 'http:afterResponse': 'test'}


def _read_scripts(doc):
    s = doc.get('scripts')
    events = []
    for e in s if isinstance(s, list) else []:
        if not isinstance(e, dict) or e.get('type') not in _LISTEN:
            continue
        script = {'type': 'text/javascript', 'exec': _s(e.get('code')).split('\n')}
        if 'packages' in e:
            script['packages'] = e['packages']
        events.append({'listen': _LISTEN[e['type']], 'script': script})
    return events


def _build_scripts(events, orig, folder):
    old = orig.get('scripts') if isinstance(orig.get('scripts'), list) else []
    old_known = [e for e in old if isinstance(e, dict) and e.get('type') in _LISTEN]
    out = []
    used = set()
    for ev in events or []:
        if not isinstance(ev, dict) or ev.get('listen') not in ('prerequest', 'test'):
            continue
        sc = ev.get('script') if isinstance(ev.get('script'), dict) else {}
        exe = sc.get('exec')
        code = '\n'.join(_s(x) for x in exe) if isinstance(exe, list) else _s(exe)
        match = next((i for i, e in enumerate(old_known)
                      if i not in used and _LISTEN[e['type']] == ev['listen']), None)
        if match is not None:
            used.add(match)
            d = dict(old_known[match])
        else:
            base = 'beforeRequest' if ev['listen'] == 'prerequest' else 'afterResponse'
            d = {'type': ('http:' + base) if folder else base}
        d['code'] = code
        d.setdefault('language', 'text/javascript')
        if 'packages' in sc:
            d['packages'] = sc['packages']
        else:
            d.pop('packages', None)
        out.append(d)
    out += [e for e in old if not (isinstance(e, dict) and e.get('type') in _LISTEN)]
    return {'scripts': out} if out else {}


def _read_settings(doc):
    s = doc.get('settings')
    if not isinstance(s, dict):
        return None
    out = dict(s)
    if isinstance(out.get('disabledSystemHeaders'), list):
        out['disabledSystemHeaders'] = {_s(h): True for h in out['disabledSystemHeaders']}
    return out


def _build_settings(ppb, orig):
    if not isinstance(ppb, dict):
        return {}
    out = dict(ppb)
    if isinstance(out.get('disabledSystemHeaders'), dict):
        out['disabledSystemHeaders'] = [k for k, v in out['disabledSystemHeaders'].items() if v]
    return {'settings': out}


def _read_vars(doc):
    v = doc.get('variables')
    out = []
    if isinstance(v, dict):
        out = [{'key': k, 'value': _s(val)} for k, val in v.items()]
    elif isinstance(v, list):
        for e in v:
            if not isinstance(e, dict):
                continue
            d = {'key': _s(e.get('key')), 'value': '' if e.get('secret') is True else _s(e.get('value'))}
            if e.get('secret') is True:
                d['type'] = 'secret'
            elif isinstance(e.get('type'), str):
                d['type'] = e['type']
            if e.get('disabled') is True:
                d['disabled'] = True
            if _desc(e.get('description')) is not None:
                d['description'] = _desc(e['description'])
            out.append(d)
    return out


def _build_vars(variables, orig):
    o = orig.get('variables')
    old = {e.get('key'): e for e in o if isinstance(e, dict)} if isinstance(o, list) else {}
    lst = []
    for e in variables or []:
        if not isinstance(e, dict):
            continue
        key = _s(e.get('key'))
        prev = old.get(key, {})
        d = {'key': key}
        if e.get('type') == 'secret':
            d['secret'] = True            # secret values never go into the file
        else:
            d['value'] = _s(e.get('value'))
            if isinstance(e.get('type'), str) and 'type' in prev:
                d['type'] = e['type']
        if _desc(e.get('description')) is not None:
            d['description'] = _desc(e['description'])
        if e.get('disabled') is True:
            d['disabled'] = True
        elif 'disabled' in prev:
            d['disabled'] = False
        lst.append(d)
    if not lst:
        return {}
    keys = [d['key'] for d in lst]
    if not isinstance(o, list) and all(set(d) == {'key', 'value'} for d in lst) and len(set(keys)) == len(keys):
        return {'variables': {d['key']: d['value'] for d in lst}}
    return {'variables': lst}


def _desc_group(key='description'):
    return dict(keys=[key], read=lambda doc: _desc(doc.get(key)),
                build=lambda v, orig: {key: v} if isinstance(v, str) else {})


def _req_get(item, *path):
    cur = item
    for p in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(p)
    return cur


REQUEST_GROUPS = {
    'url': dict(keys=['url', 'queryParams', 'pathVariables'], read=_read_url, build=_build_url,
                get=lambda it: _req_get(it, 'request', 'url')),
    'method': dict(keys=['method'], read=lambda d: (_s(d.get('method')) or 'GET').upper(),
                   build=lambda v, o: {'method': (v or 'GET').upper()},
                   get=lambda it: _req_get(it, 'request', 'method') or 'GET'),
    'headers': dict(keys=['headers'], read=lambda d: _kv_read(d.get('headers')),
                    build=lambda v, o: {'headers': _kv_write(v, o.get('headers'))} if v else {},
                    get=lambda it: _req_get(it, 'request', 'header') or []),
    'body': dict(keys=['body'], read=_read_body, build=_build_body,
                 get=lambda it: _req_get(it, 'request', 'body')),
    'auth': dict(keys=['auth'], read=_read_auth, build=_build_auth,
                 get=lambda it: _req_get(it, 'request', 'auth')),
    'scripts': dict(keys=['scripts'], read=_read_scripts,
                    build=lambda v, o: _build_scripts(v, o, folder=False),
                    get=lambda it: it.get('event') or []),
    'settings': dict(keys=['settings'], read=_read_settings, build=_build_settings,
                     get=lambda it: it.get('protocolProfileBehavior')),
    'description': dict(_desc_group(), get=lambda it: _desc(_req_get(it, 'request', 'description'))),
}

FOLDER_GROUPS = {
    'description': dict(_desc_group(), get=lambda it: _desc(it.get('description'))),
    'auth': dict(keys=['auth'], read=_read_auth, build=_build_auth, get=lambda it: it.get('auth')),
    'scripts': dict(keys=['scripts'], read=_read_scripts,
                    build=lambda v, o: _build_scripts(v, o, folder=True), get=lambda it: it.get('event') or []),
}

ROOT_GROUPS = dict(FOLDER_GROUPS)
ROOT_GROUPS['description'] = dict(_desc_group(), get=lambda c: _desc(_req_get(c, 'info', 'description')))
ROOT_GROUPS['variables'] = dict(keys=['variables'], read=_read_vars, build=_build_vars,
                                get=lambda c: c.get('variable') or [])


def _read_response(doc):
    r = doc.get('response') if isinstance(doc.get('response'), dict) else {}
    body = r.get('body')
    lang = body.get('type') if isinstance(body, dict) else None
    content = body.get('content') if isinstance(body, dict) else body
    out = {'status': _s(r.get('statusText')), 'code': r.get('statusCode'),
           '_postman_previewlanguage': lang if isinstance(lang, str) else 'text',
           'header': _kv_read(r.get('headers')), 'body': None if content is None else _s(content)}
    return out


def _build_response(resp, orig):
    r = dict(orig.get('response')) if isinstance(orig.get('response'), dict) else {}
    code = resp.get('code')
    if code is not None:
        r['statusCode'] = code
    else:
        r.pop('statusCode', None)
    if resp.get('status'):
        r['statusText'] = resp['status']
    else:
        r.pop('statusText', None)
    if resp.get('header'):
        r['headers'] = _kv_write(resp['header'], r.get('headers'))
    else:
        r.pop('headers', None)
    if resp.get('body') is not None:
        lang = resp.get('_postman_previewlanguage')
        r['body'] = {'type': lang if isinstance(lang, str) and lang else 'text', 'content': _s(resp['body'])}
    else:
        r.pop('body', None)
    old = list(orig.get('response')) if isinstance(orig.get('response'), dict) else []
    return {'response': _merge_order(r, old, ['statusCode', 'statusText', 'headers', 'body'])}


def _read_example_request(doc):
    r = doc.get('request') if isinstance(doc.get('request'), dict) else {}
    out = {'method': (_s(r.get('method')) or 'GET').upper(), 'url': _read_url(r), 'header': _kv_read(r.get('headers'))}
    body = _read_body(r)
    if body is not None:
        out['body'] = body
    return out


def _build_example_request(req, orig):
    o = orig.get('request') if isinstance(orig.get('request'), dict) else {}
    req = req if isinstance(req, dict) else {}
    r = dict(o)
    for k in ('url', 'queryParams', 'pathVariables', 'headers', 'body'):
        r.pop(k, None)
    r.update(_build_url(req.get('url'), o))
    r['method'] = (_s(req.get('method')) or 'GET').upper()
    if req.get('header'):
        r['headers'] = _kv_write(req['header'], o.get('headers'))
    r.update(_build_body(req.get('body'), o))
    return {'request': _merge_order(r, list(o), ['url', 'method', 'headers', 'pathVariables', 'queryParams', 'body'])}


def _example_get_request(ex):
    req = ex.get('originalRequest')
    if not isinstance(req, dict):
        return {'method': 'GET', 'url': '', 'header': []}
    out = {'method': (_s(req.get('method')) or 'GET').upper(), 'url': req.get('url', ''),
           'header': req.get('header') or []}
    if req.get('body') is not None:
        out['body'] = req['body']
    return out


EXAMPLE_GROUPS = {
    'request': dict(keys=['request'], read=_read_example_request, build=_build_example_request,
                    get=_example_get_request),
    'response': dict(keys=['response'], read=_read_response, build=_build_response,
                     get=lambda ex: {'status': _s(ex.get('status')), 'code': ex.get('code'),
                                     '_postman_previewlanguage': ex.get('_postman_previewlanguage') or 'text',
                                     'header': ex.get('header') or [],
                                     'body': None if ex.get('body') is None else _s(ex.get('body'))}),
}


def _merge_order(d, existing, canon):
    order = [k for k in existing if k in d]
    for k in d:
        if k in order:
            continue
        ci = canon.index(k) if k in canon else len(canon)
        pos = 0
        for n, ok in enumerate(order):
            oi = canon.index(ok) if ok in canon else -1
            if oi <= ci:
                pos = n + 1
        order.insert(pos, k)
    return {k: d[k] for k in order}


def _apply_groups(groups, obj, orig, default, canon, extra=None):
    """Build a v3 doc for a v2.1 object. `orig` is the file's parsed value at read time (None
    for a new item): groups whose v2.1 view did not change keep their original values."""
    fresh = not isinstance(orig, dict)
    base = dict(default) if fresh else orig
    doc = dict(base)
    for g in groups.values():
        part = g['get'](obj)
        built = g['build'](part, base)
        if not fresh and _same(_norm(g['read'](orig)), _norm(g['read'](built))):
            continue
        for k in g['keys']:
            doc.pop(k, None)
        doc.update(built)
    for k, v in (extra or {}).items():
        if v is None:
            doc.pop(k, None)
        else:
            doc[k] = v
    return _merge_order(doc, list(base), canon)


def _norm(v):
    """JSON round trip so tuples/ints/floats compare the way they will be written."""
    return json.loads(json.dumps(v, sort_keys=True, default=str))


def _put_groups(groups, doc, target, setters):
    for name, g in groups.items():
        val = g['read'](doc)
        setters[name](target, val)


def _set_path(*path, drop_empty=True):
    def setter(obj, val):
        if val is None or (drop_empty and val == []):
            return
        cur = obj
        for p in path[:-1]:
            cur = cur.setdefault(p, {})
        cur[path[-1]] = val
    return setter


_REQ_SETTERS = {
    'url': _set_path('request', 'url', drop_empty=False),
    'method': _set_path('request', 'method'),
    'headers': _set_path('request', 'header', drop_empty=False),
    'body': _set_path('request', 'body'),
    'auth': _set_path('request', 'auth'),
    'scripts': _set_path('event'),
    'settings': _set_path('protocolProfileBehavior'),
    'description': _set_path('request', 'description'),
}
_FOLDER_SETTERS = {'description': _set_path('description'), 'auth': _set_path('auth'), 'scripts': _set_path('event')}
_ROOT_SETTERS = {'description': _set_path('info', 'description'), 'auth': _set_path('auth'),
                 'scripts': _set_path('event'), 'variables': _set_path('variable')}


# ---------------------------------------------------------------------------------------
# Reading a collection folder
# ---------------------------------------------------------------------------------------

def _find_def(root, rel_dir):
    for n in _DEF_NAMES:
        rel = (rel_dir + '/' if rel_dir else '') + '.resources/' + n
        if os.path.lexists(_abs(root, rel)):
            return rel
    return None


def is_collection_dir(path):
    """True for a folder laid out as a v3 collection (a .resources/definition.yaml, or
    request files at most a few folders down)."""
    if not os.path.isdir(path) or os.path.islink(path):
        return False
    if _find_def(path, ''):
        return True
    seen = 0
    for dp, dn, fn in os.walk(path):
        dn[:] = [d for d in dn if not d.startswith('.')]
        if any(_REQ_RE.match(f) for f in fn):
            return True
        seen += 1
        if seen > 200 or dp[len(path):].count(os.sep) > 4:
            break
    return False


class _Reader:
    def __init__(self, root):
        self.root = root
        self.name = os.path.basename(os.path.normpath(root))
        self.files = {}         # rel -> sha256 of the bytes read (the manifest)
        self.count = 0

    def load(self, rel):
        self.count += 1
        if self.count > MAX_FILES:
            raise FormatError(f'more than {MAX_FILES} files', self.root)
        data = _read_bytes(_abs(self.root, rel))
        doc = _parse(data, rel)
        self.files[rel] = hashlib.sha256(data).hexdigest()
        return doc

    def listdir(self, rel):
        path = _abs(self.root, rel)
        out = []
        for e in sorted(os.listdir(path)):
            p = os.path.join(path, e)
            if os.path.islink(p):
                raise FormatError('refusing to follow a symbolic link', p)
            out.append((e, os.path.isdir(p)))
        return out

    def folder(self, rel, depth):
        if depth > MAX_DEPTH:
            raise FormatError('folders nested too deeply', _abs(self.root, rel))
        drel = _find_def(self.root, rel)
        ddoc = self.load(drel).value if drel else None
        if ddoc is not None and not isinstance(ddoc, dict):
            raise FormatError('definition must be a mapping', drel)
        ddoc = ddoc or {}
        children = []
        for e, is_dir in self.listdir(rel):
            if e.startswith('.'):
                continue
            crel = (rel + '/' if rel else '') + e
            if is_dir:
                children.append(self.folder(crel, depth + 1))
                continue
            m = _REQ_RE.match(e)
            if not m:
                continue
            doc = self.load(crel).value
            if not isinstance(doc, dict) or doc.get('$kind') != 'http-request':
                self.files.pop(crel, None)     # other kinds are not ours: never touched
                continue
            children.append(self.request(crel, m.group(1), doc))
        children.sort(key=_sort_key)
        dirname = rel.rsplit('/', 1)[-1] if rel else self.name
        name = ddoc['name'] if isinstance(ddoc.get('name'), str) else dirname
        node = {'name': name, 'item': children}
        node['id'] = _s(ddoc['id']) if 'id' in ddoc else derived_id(self.name, rel)
        _put_groups(ROOT_GROUPS if rel == '' else FOLDER_GROUPS, ddoc, node,
                    _ROOT_SETTERS if rel == '' else _FOLDER_SETTERS)
        node[PRIVATE] = {'path': rel, 'def': drel, 'doc': ddoc if drel else None, 'name': name}
        return node

    def request(self, rel, stem, doc):
        name = doc['name'] if isinstance(doc.get('name'), str) else stem
        item = {'id': _s(doc['id']) if 'id' in doc else derived_id(self.name, rel), 'name': name}
        _put_groups(REQUEST_GROUPS, doc, item, _REQ_SETTERS)
        item['request'].setdefault('method', 'GET')
        responses = []
        ex_dir = _examples_dir(rel, stem, doc)
        if ex_dir and os.path.isdir(_abs(self.root, ex_dir)):
            for e, is_dir in self.listdir(ex_dir):
                m = _EX_RE.match(e)
                if is_dir or not m:
                    continue
                erel = ex_dir + '/' + e
                edoc = self.load(erel).value
                if not isinstance(edoc, dict) or edoc.get('$kind') != 'http-example':
                    self.files.pop(erel, None)
                    continue
                responses.append(self.example(erel, m.group(1), edoc))
            responses.sort(key=_sort_key)
        item['response'] = responses
        item[PRIVATE] = {'path': rel, 'doc': doc, 'name': name}
        return item

    def example(self, rel, stem, doc):
        name = doc['name'] if isinstance(doc.get('name'), str) else stem
        ex = {'name': name}
        if 'id' in doc:
            ex['id'] = _s(doc['id'])
        ex['originalRequest'] = _read_example_request(doc)
        ex.update(_read_response(doc))
        ex[PRIVATE] = {'path': rel, 'doc': doc, 'name': name}
        return ex


def _examples_dir(rel, stem, doc):
    """Where a request's examples live (its `examples:` path, else the default)."""
    base = rel.rsplit('/', 1)[0] if '/' in rel else ''
    default = (base + '/' if base else '') + '.resources/' + stem + '.resources/examples'
    ex = doc.get('examples')
    if not isinstance(ex, str) or not ex.strip():
        return default
    parts = [p for p in ex.replace('\\', '/').split('/') if p not in ('', '.')]
    out = base.split('/') if base else []
    for p in parts:
        if p == '..':
            if not out:
                raise FormatError(f'examples path {ex!r} leaves the collection folder', rel)
            out.pop()
        else:
            out.append(p)
    return '/'.join(out)


def _order_of(obj):
    doc = _priv(obj).get('doc')
    o = doc.get('order') if isinstance(doc, dict) else None
    return o if isinstance(o, (int, float)) and not isinstance(o, bool) else None


def _sort_key(node):
    doc = _priv(node).get('doc') or {}
    o = doc.get('order')
    num = isinstance(o, (int, float)) and not isinstance(o, bool)
    path = _priv(node).get('path') or ''
    return (0 if num else 1, o if num else 0, path.lower())


def read_collection(path):
    """Read a v3 collection folder into a Postman v2.1 collection dict.

    Every folder, request and example carries a private `_v3` entry (its file path, the parsed
    file and its name at read time) and the root carries the manifest of files read; keep them
    on the objects so write_collection can match renames and keep what v2.1 cannot express.
    """
    root = os.path.abspath(path)
    if os.path.islink(root):
        raise FormatError('collection folder is a symbolic link', root)
    if not os.path.isdir(root):
        raise FormatError('not a folder', root)
    r = _Reader(root)
    top = r.folder('', 0)
    priv = top.pop(PRIVATE)
    info = {'_postman_id': derived_id(r.name, ''), 'name': top.pop('name'), 'schema': SCHEMA_V21}
    top.pop('id', None)
    if 'info' in top:
        info.update(top.pop('info'))
    coll = {'info': info}
    coll.update(top)
    priv['files'] = r.files
    coll[PRIVATE] = priv
    return coll


# ---------------------------------------------------------------------------------------
# Writing a collection folder
# ---------------------------------------------------------------------------------------

class _Node:
    __slots__ = ('kind', 'obj', 'old', 'new', 'doc', 'parent', 'stem', 'children', 'order', 'ex_dir_old')

    def __init__(self, kind, obj, parent):
        self.kind, self.obj, self.parent = kind, obj, parent
        self.old = None
        self.new = None
        self.doc = None
        self.stem = None
        self.children = []
        self.order = None
        self.ex_dir_old = None


def _priv(obj):
    p = obj.get(PRIVATE) if isinstance(obj, dict) else None
    return p if isinstance(p, dict) else {}


class _Writer:
    def __init__(self, root, coll):
        self.root = root
        self.name = os.path.basename(os.path.normpath(root))
        self.coll = coll = copy.deepcopy(coll)      # private entries get filled in below
        priv = _priv(coll)
        files = priv.get('files')
        self.manifest = dict(files) if isinstance(files, dict) else None
        self.disk = {}           # rel -> bytes for owned files currently on disk
        self.docs = {}           # rel -> _Doc
        self.changed = []

    # -- disk state --------------------------------------------------------------------
    def scan(self):
        """Owned files on disk now: definitions, http-request files and http-example files."""
        if not os.path.isdir(self.root):
            return
        count = 0
        for dp, dn, fn in os.walk(self.root):
            rel_dir = os.path.relpath(dp, self.root).replace(os.sep, '/')
            rel_dir = '' if rel_dir == '.' else rel_dir
            for d in list(dn):
                if os.path.islink(os.path.join(dp, d)):
                    dn.remove(d)
            dn[:] = [d for d in dn if d != '.git']
            for f in fn:
                count += 1
                if count > MAX_FILES:
                    raise FormatError(f'more than {MAX_FILES} files', self.root)
                rel = (rel_dir + '/' if rel_dir else '') + f
                in_res = '/.resources/' in '/' + rel_dir + '/' or rel_dir.endswith('.resources') or \
                    rel_dir.split('/')[-1] == '.resources'
                kind = None
                if f in _DEF_NAMES and rel_dir.split('/')[-1] == '.resources':
                    kind = 'collection'
                elif _REQ_RE.match(f) and not in_res:
                    kind = 'http-request'
                elif _EX_RE.match(f) and in_res:
                    kind = 'http-example'
                if not kind or os.path.islink(os.path.join(dp, f)):
                    continue
                try:
                    data = _read_bytes(os.path.join(dp, f))
                    doc = _parse(data, rel)
                except FormatError:
                    continue          # unreadable: not ours to touch
                if kind != 'collection' and not (isinstance(doc.value, dict) and doc.value.get('$kind') == kind):
                    continue
                self.disk[rel] = data
                self.docs[rel] = doc

    def hydrate(self, obj, is_root=False, depth=0):
        """Objects whose private entry lost its parsed file (or has only a path) get it back
        from the file on disk, so a caller that keeps just `path` still gets minimal diffs."""
        if depth > MAX_DEPTH or not isinstance(obj, dict):
            return
        priv = obj.get(PRIVATE)
        if is_root and not isinstance(priv, dict) and os.path.isdir(self.root):
            priv = obj[PRIVATE] = {'path': ''}
        if isinstance(priv, dict) and isinstance(priv.get('path'), str):
            rel = _safe_rel(priv['path'])
            folder = is_root or isinstance(obj.get('item'), list)
            if folder and 'def' not in priv:
                priv['def'] = next((d for d in ((rel + '/' if rel else '') + '.resources/' + n for n in _DEF_NAMES)
                                    if d in self.docs), None)
            src = priv.get('def') if folder else rel
            if not isinstance(priv.get('doc'), dict) and isinstance(src, str) and src in self.docs:
                v = self.docs[src].value
                priv['doc'] = v if isinstance(v, dict) else None
            if 'name' not in priv and not is_root:
                doc = priv.get('doc') if isinstance(priv.get('doc'), dict) else {}
                base = rel.rsplit('/', 1)[-1]
                m = _REQ_RE.match(base) or _EX_RE.match(base)
                stem = m.group(1) if (m and not folder) else base
                priv['name'] = doc['name'] if isinstance(doc.get('name'), str) else stem
        for it in obj.get('item') or [] if isinstance(obj.get('item'), list) else []:
            self.hydrate(it, False, depth + 1)
        for r in obj.get('response') or [] if isinstance(obj.get('response'), list) else []:
            self.hydrate(r, False, depth + 1)

    def adopt(self, node):
        """Items with no recorded path (a plain v2.1 dict written over an existing folder) take
        over the file or folder of the same name in their parent, so saving again is a no-op."""
        if node.old is None or node.old != node.new:
            return
        claimed = {c.old for c in node.children if c.old}
        base = (node.old + '/' if node.old else '')
        for c in node.children:
            if c.old is not None:
                continue
            stem = sanitize_name(_s(c.obj.get('name')) or 'Untitled', folder=c.kind == 'folder')
            rel = base + (stem if c.kind == 'folder' else stem + '.request.yaml')
            if rel in claimed:
                continue
            if c.kind == 'folder':
                ok = os.path.isdir(_abs(self.root, rel)) and not os.path.islink(_abs(self.root, rel))
            else:
                ok = rel in self.disk and (self.manifest is None or rel in self.manifest)
            if ok:
                claimed.add(rel)
                c.old = rel
                c.obj[PRIVATE] = {'path': rel}
                self.hydrate(c.obj)

    def adopt_example(self, ex_dir, stem, r, claimed):
        rel = ex_dir + '/' + stem + '.example.yaml'
        if rel in self.disk and rel not in claimed and (self.manifest is None or rel in self.manifest):
            r[PRIVATE] = {'path': rel}
            self.hydrate(r)
            return rel
        return None

    def taken_names(self, rel_dir, owned_moving):
        """Lower-cased names in a directory that new items must not use."""
        path = _abs(self.root, rel_dir)
        taken = {'.resources'}
        if os.path.isdir(path):
            for e in os.listdir(path):
                rel = (rel_dir + '/' if rel_dir else '') + e
                if rel in owned_moving:
                    continue
                if os.path.isdir(os.path.join(path, e)):
                    taken.add(e.lower())
                else:
                    m = _REQ_RE.match(e)
                    if m and rel in self.disk and (self.manifest is None or rel in self.manifest):
                        continue            # our request files: free unless kept by an item
                    if m:
                        taken.add(m.group(1).lower() + '\0req')
        return taken

    # -- planning ------------------------------------------------------------------------
    def plan(self):
        root = _Node('folder', self.coll, None)
        root.old, root.new = '', ''
        self.all = [root]
        self.shared_ex = set()
        self.build(root)
        self.folder_moves = {}
        seen = set()
        for n in self.all:              # examples folders used by several requests never move
            if n.kind == 'request' and n.old:
                ex, _ = self.own_examples(n)
                if ex in seen:
                    self.shared_ex.add(ex)
                seen.add(ex)
        self.place(root)
        self.folder_moves = {n.old: n.new for n in self.all
                             if n.kind == 'folder' and n.parent is not None and n.old is not None and n.old != n.new}
        return root

    def build(self, node, depth=0):
        if depth > MAX_DEPTH:
            raise FormatError('folders nested too deeply')
        items = node.obj.get('item') if isinstance(node.obj.get('item'), list) else []
        for it in items:
            if not isinstance(it, dict):
                continue
            kind = 'folder' if isinstance(it.get('item'), list) else 'request'
            ch = _Node(kind, it, node)
            p = _priv(it).get('path')
            if isinstance(p, str) and p:
                p = _safe_rel(p)
                ch.old = p
            node.children.append(ch)
            self.all.append(ch)
            if kind == 'folder':
                self.build(ch, depth + 1)

    def place(self, node):
        """Decide file names for the children of `node` (new path of node already known)."""
        rel_dir = node.new
        self.adopt(node)
        owned_old = {c.old for c in node.children if c.old}
        taken = self.taken_names(rel_dir, owned_old)
        # pass 1: keep the existing name when the item was not renamed and stays in its folder
        for c in node.children:
            name = _s(c.obj.get('name')) or 'Untitled'
            priv = _priv(c.obj)
            old_parent = c.old.rsplit('/', 1)[0] if c.old and '/' in c.old else ''
            same_parent = c.old is not None and old_parent == node.old
            if same_parent and priv.get('name') == name:
                base = c.old.rsplit('/', 1)[-1]
                stem = base if c.kind == 'folder' else _REQ_RE.match(base).group(1) if _REQ_RE.match(base) else None
                if stem:
                    key = stem.lower() if c.kind == 'folder' else stem.lower() + '\0req'
                    if key not in taken:
                        taken.add(key)
                        c.stem = stem
        # pass 2: everything else gets a fresh unique name
        for c in node.children:
            if c.stem is None:
                name = _s(c.obj.get('name')) or 'Untitled'
                stem = sanitize_name(name, folder=c.kind == 'folder')
                if c.kind == 'folder':
                    c.stem = _unique(stem, taken)
                else:
                    reqtaken = {t[:-4] for t in taken if t.endswith('\0req')}
                    c.stem = _unique(stem, reqtaken)
                    taken.add(c.stem.lower() + '\0req')
            c.new = (rel_dir + '/' if rel_dir else '') + (c.stem if c.kind == 'folder' else c.stem + '.request.yaml')
        olds = [_order_of(c.obj) if c.old and (c.old.rsplit('/', 1)[0] if '/' in c.old else '') == node.old
                else None for c in node.children]
        unchanged_seq = all(o is not None or not _order_of(c.obj) for c, o in zip(node.children, olds)) and \
            all(c.old and (c.old.rsplit('/', 1)[0] if '/' in c.old else '') == node.old for c in node.children) and \
            [c.obj for c in node.children] == sorted((c.obj for c in node.children), key=_sort_key) and \
            node.children == sorted(node.children, key=lambda c: (_sort_key(c.obj)[:2], c.new.lower()))
        for c, o in zip(node.children, _assign_orders(olds, unchanged_seq)):
            c.order = o
        for c in node.children:
            if c.kind == 'folder':
                self.place(c)

    # -- documents -------------------------------------------------------------------------
    def folder_doc(self, node):
        obj = node.obj
        priv = _priv(obj)
        orig = priv.get('doc') if isinstance(priv.get('doc'), dict) else None
        is_root = node.parent is None
        if is_root:
            name = _s(_req_get(obj, 'info', 'name'))
            dirname = self.name
        else:
            name = _s(obj.get('name'))
            dirname = node.stem
        base = orig or {'$kind': 'collection'}
        extra = {}
        if name and (name != dirname or 'name' in base):
            extra['name'] = name
        elif 'name' in base:
            extra['name'] = None
        if not is_root:
            extra['order'] = node.order
        doc = _apply_groups(ROOT_GROUPS if is_root else FOLDER_GROUPS, obj, orig,
                            {'$kind': 'collection'}, DEFINITION_KEYS, extra)
        if orig is None and priv and priv.get('def') is None and set(doc) <= {'$kind'} and (
                node.children or node.old is None or
                not any(k.startswith(node.old + '/') for k in self.disk)):
            # A folder read without a definition stays without one, unless its last request
            # is going away (then the definition keeps the emptied folder under version control).
            return None
        return doc

    def request_doc(self, node):
        obj = node.obj
        orig = _priv(obj).get('doc') if isinstance(_priv(obj).get('doc'), dict) else None
        base = orig or {'$kind': 'http-request'}
        name = _s(obj.get('name')) or 'Untitled'
        extra = {'name': name if (name != node.stem or 'name' in base) else None, 'order': node.order}
        responses = obj.get('response') if isinstance(obj.get('response'), list) else []
        responses = [r for r in responses if isinstance(r, dict)]
        if responses:
            extra['examples'] = self.examples_value(node, base)
        elif not (node.old and self.implied(node.old) == node.new and self.dangling_examples(node)):
            extra['examples'] = None    # (an `examples:` pointing at nothing is left as it was)
        return _apply_groups(REQUEST_GROUPS, obj, orig, {'$kind': 'http-request'}, REQUEST_KEYS, extra)

    def own_examples(self, node):
        """(old examples dir, whether it is the request's own default dir) for an existing item."""
        m = _REQ_RE.match(node.old.rsplit('/', 1)[-1]) if node.old else None
        if not m:
            return None, False
        orig = _priv(node.obj).get('doc')
        orig = orig if isinstance(orig, dict) else {}
        old_ex = _examples_dir(node.old, m.group(1), orig)
        own = old_ex == _examples_dir(node.old, m.group(1), {}) and old_ex not in self.shared_ex
        return old_ex, own

    def dangling_examples(self, node):
        old_ex, _ = self.own_examples(node)
        return old_ex is not None and not any(k.startswith(old_ex + '/') for k in self.disk)

    def examples_value(self, node, base):
        """The `examples:` value: unchanged unless the request moved; a dir shared with other
        requests (seen in real files) stays where it is and is pointed at."""
        default = './.resources/' + node.stem + '.resources/examples'
        old_val = base.get('examples')
        if old_val is not None and not isinstance(old_val, str):
            return old_val              # not a path (seen in other tools' files): not ours
        old_ex, own = self.own_examples(node)
        if old_ex is None:
            return default
        if self.implied(node.old) == node.new:
            return old_val              # (absent stays absent: Postman finds the default dir)
        if own:
            return default
        here = node.new.rsplit('/', 1)[0] if '/' in node.new else ''
        rel = os.path.relpath('/' + self.implied(old_ex), '/' + here).replace(os.sep, '/')
        return rel if rel.startswith('..') else './' + rel

    def example_docs(self, node, ex_dir):
        """[(rel, doc)] for the request's examples, plus old->new paths for renamed ones."""
        out = []
        responses = [r for r in (node.obj.get('response') or []) if isinstance(r, dict)]
        taken = set()
        olds = []
        plans = []
        # keep names of examples that were not renamed
        claimed = {_priv(r).get('path') for r in responses}
        for r in responses:
            if not isinstance(_priv(r).get('path'), str) and node.old == node.new:
                got = self.adopt_example(ex_dir, sanitize_name(_s(r.get('name')) or 'Untitled'), r, claimed)
                claimed.add(got)
            priv = _priv(r)
            old = priv.get('path')
            old = _safe_rel(old) if isinstance(old, str) and old else None
            name = _s(r.get('name')) or 'Untitled'
            stem = None
            if old and priv.get('name') == name:
                m = _EX_RE.match(old.rsplit('/', 1)[-1])
                if m and m.group(1).lower() not in taken:
                    stem = m.group(1)
                    taken.add(stem.lower())
            plans.append([r, old, name, stem])
            orig = priv.get('doc') if isinstance(priv.get('doc'), dict) else None
            o = (orig or {}).get('order')
            olds.append(o if isinstance(o, (int, float)) and not isinstance(o, bool) else None)
        for p in plans:
            if p[3] is None:
                p[3] = _unique(sanitize_name(p[2]), taken)
        unchanged = all(p[1] for p in plans) and \
            [p[0] for p in plans] == sorted((p[0] for p in plans), key=_sort_key)
        orders = _assign_orders(olds, unchanged)
        for (r, old, name, stem), order in zip(plans, orders):
            priv = _priv(r)
            orig = priv.get('doc') if isinstance(priv.get('doc'), dict) else None
            base = orig or {'$kind': 'http-example'}
            extra = {'name': name if (name != stem or 'name' in base) else None, 'order': order}
            if 'id' in r and ('id' in base):
                extra['id'] = _s(r['id'])
            doc = _apply_groups(EXAMPLE_GROUPS, r, orig, {'$kind': 'http-example'}, EXAMPLE_KEYS, extra)
            out.append((ex_dir + '/' + stem + '.example.yaml', old, doc))
        return out

    # -- execution -------------------------------------------------------------------------
    def run(self):
        if os.path.islink(self.root):
            raise FormatError('collection folder is a symbolic link', self.root)
        self.scan()
        if self.manifest is None and os.path.isdir(self.root):
            # No record of what the caller read: own exactly what read_collection would read.
            try:
                r = _Reader(self.root)
                r.folder('', 0)
                self.manifest = r.files
            except FormatError:
                self.manifest = {}
        self.hydrate(self.coll, True)
        self.plan()
        folder_moves = self.folder_moves
        implied = self.implied

        writes = []           # (new_rel, old_rel or None, doc, value at read time or None)
        moves = []            # (old_rel, new_rel)
        for old, new in folder_moves.items():
            if implied(old) != new:
                moves.append((old, new))
        for n in self.all:
            priv = _priv(n.obj)
            orig = priv.get('doc') if isinstance(priv.get('doc'), dict) else None
            if n.kind == 'folder':
                doc = self.folder_doc(n)
                drel_old = priv.get('def')
                if doc is not None:
                    dname = drel_old.rsplit('/', 1)[-1] if isinstance(drel_old, str) and drel_old else 'definition.yaml'
                    dname = dname if dname in _DEF_NAMES else 'definition.yaml'
                    new_def = (n.new + '/' if n.new else '') + '.resources/' + dname
                    old_def = _safe_rel(drel_old) if isinstance(drel_old, str) and drel_old else None
                    writes.append((new_def, old_def, doc, orig))
                continue
            doc = self.request_doc(n)
            writes.append((n.new, n.old, doc, orig))
            if n.old and implied(n.old) != n.new:
                moves.append((n.old, n.new))
            old_ex, own = self.own_examples(n)
            new_ex = _examples_dir(n.new, n.stem, doc)
            if old_ex and own and implied(old_ex) != new_ex:
                # move the whole "<name>.resources" folder when both use the default layout
                po, pn = old_ex.rsplit('/', 1)[0], new_ex.rsplit('/', 1)[0]
                if old_ex.endswith('.resources/examples') and new_ex.endswith('.resources/examples') and \
                        implied(po) != pn:
                    moves.append((po, pn))
                else:
                    moves.append((old_ex, new_ex))
            for erel, eold, edoc in self.example_docs(n, new_ex):
                eorig = None
                for r in n.obj.get('response') or []:
                    if isinstance(r, dict) and _priv(r).get('path') == eold:
                        eorig = _priv(r).get('doc') if isinstance(_priv(r).get('doc'), dict) else None
                if eold:
                    via = implied(eold)
                    if old_ex and eold.startswith(old_ex + '/'):
                        via = new_ex + eold[len(old_ex):]
                    if via != erel:
                        moves.append((eold, erel))
                writes.append((erel, eold, edoc, eorig))
        self.check_conflicts(writes)
        self.do_moves(moves)
        self.do_deletes({w[0] for w in writes})
        for rel, old, doc, orig in writes:
            if orig is not None and old is not None and _same(doc, orig) and \
                    (old == rel or not os.path.lexists(_abs(self.root, old))):
                continue          # nothing new to say about this file; leave whatever is there
            self.write_doc(rel, doc)
        return self.changed

    def implied(self, rel):
        """Where `rel` ends up through folder renames alone (deepest moved ancestor wins)."""
        best = None
        for old in self.folder_moves:
            if rel.startswith(old + '/') and (best is None or len(old) > len(best)):
                best = old
        return self.folder_moves[best] + rel[len(best):] if best else rel

    def check_conflicts(self, writes):
        """Refuse to overwrite a file that changed on disk since it was read, unless our version
        of it is unchanged too (then it is left alone)."""
        if self.manifest is None:
            return
        bad = []
        for rel, old, doc, orig in writes:
            if old is None or old not in self.manifest or old not in self.disk:
                continue
            if self.manifest[old] == hashlib.sha256(self.disk[old]).hexdigest():
                continue
            if orig is not None and _same(doc, orig) and old == rel:
                continue
            if _same(self.docs[old].value, doc):
                continue
            bad.append(old)
        if bad:
            raise ConflictError('changed on disk since it was read: ' + ', '.join(sorted(bad)), self.root)

    def do_moves(self, moves):
        """Move folders/files to their new names via temporary names (handles swaps, case-only
        renames and moves into renamed folders). Paths are resolved through earlier moves."""
        if not moves:
            return
        done = []    # (old_prefix, current) mappings applied so far

        def current(rel):
            for old, cur in done:
                if rel == old or rel.startswith(old + '/'):
                    rel = cur + rel[len(old):]
            return rel

        token = secrets.token_hex(4)
        staged = []
        # phase A: deepest first, into temporary names at the root
        seen = set()
        for i, (old, new) in enumerate(sorted(moves, key=lambda m: -m[0].count('/'))):
            if old in seen:
                continue            # (an examples folder shared by several requests moves once)
            seen.add(old)
            cur = current(old)
            src = _abs(self.root, cur)
            if not os.path.lexists(src):
                continue
            _check_no_symlinks(self.root, cur)
            tmp = f'.mv-{token}-{i}'
            os.replace(src, _abs(self.root, tmp))
            done.append((cur, tmp))
            staged.append((old, new, tmp))
        # phase B: shallowest first, into place
        for old, new, tmp in sorted(staged, key=lambda m: m[1].count('/')):
            dst = new
            _makedirs(self.root, dst.rsplit('/', 1)[0] if '/' in dst else '')
            _check_no_symlinks(self.root, dst)
            target = _abs(self.root, dst)
            if os.path.lexists(target):
                if os.path.isdir(target) and not os.listdir(target):
                    os.rmdir(target)                  # an empty leftover folder
                elif os.path.isdir(target) or not any(current(k) == dst for k in self.disk):
                    raise FormatError(f'cannot move {old!r} to {new!r}: the target exists', self.root)
            os.replace(_abs(self.root, tmp), _abs(self.root, dst))
            done.append((tmp, dst))
            self.changed.append(dst)
        # docs/disk keyed by old paths: re-key through the moves
        self.disk = {current(k): v for k, v in self.disk.items()}
        self.docs = {current(k): v for k, v in self.docs.items()}
        if self.manifest is not None:
            self.moved_manifest = {current(k): v for k, v in self.manifest.items()}

    def do_deletes(self, new_paths):
        manifest = getattr(self, 'moved_manifest', self.manifest)
        dirs = set()
        for rel, data in list(self.disk.items()):
            if rel in new_paths:
                continue
            if manifest is not None:
                h = manifest.get(rel)
                if h is None or h != hashlib.sha256(data).hexdigest():
                    continue        # not read by the caller, or changed since: leave it
            _check_no_symlinks(self.root, rel)
            os.unlink(_abs(self.root, rel))
            self.changed.append(rel)
            del self.disk[rel]
            dirs.add(rel.rsplit('/', 1)[0] if '/' in rel else '')
        for d in sorted(dirs, key=lambda x: -x.count('/')):
            while d:
                try:
                    os.rmdir(_abs(self.root, d))
                except OSError:
                    break
                d = d.rsplit('/', 1)[0] if '/' in d else ''

    def write_doc(self, rel, value):
        old = self.docs.get(rel)
        text = _render(value, old, dict(single_quote=False, literal=False, line_width=80))
        if text is None:
            return
        data = _encode(text, old)
        if self.disk.get(rel) == data:
            return
        _atomic_write(self.root, rel, data)
        self.changed.append(rel)


def write_collection(path, coll):
    """Write a v2.1 collection dict as a v3 folder at `path`; returns changed relative paths.

    Only files whose content changes are rewritten (temp file + os.replace); renamed items move
    their file; files of deleted items are removed when they were part of what read_collection
    returned and are unchanged on disk since; files this module does not own are never touched.
    """
    if not isinstance(coll, dict) or not isinstance(coll.get('info'), dict):
        raise FormatError('not a v2.1 collection (missing info)')
    root = os.path.abspath(path)
    parent = os.path.dirname(root)
    if os.path.islink(root):
        raise FormatError('collection folder is a symbolic link', root)
    if not os.path.isdir(root):
        if not os.path.isdir(parent):
            raise FormatError('parent folder does not exist', parent)
        os.mkdir(root, 0o700)
    w = _Writer(root, coll)
    changed = w.run()
    return sorted(set(changed))


# ---------------------------------------------------------------------------------------
# Environments and globals
# ---------------------------------------------------------------------------------------

_ENV_NEW_STYLE = dict(single_quote=True, literal=False, line_width=0)
ENV_VALUE_KEYS = ['key', 'value', 'enabled', 'type', 'description', 'secret']


def _env_values_read(doc):
    out = []
    for e in doc.get('values') or [] if isinstance(doc.get('values'), (list, type(None))) else []:
        if not isinstance(e, dict):
            continue
        secret = e.get('secret') is True or e.get('type') == 'secret'
        d = {'key': _s(e.get('key')), 'value': '' if e.get('secret') is True else _s(e.get('value')),
             'enabled': e.get('enabled') is not False,
             'type': 'secret' if secret else (e['type'] if isinstance(e.get('type'), str) else 'default')}
        if _desc(e.get('description')) is not None:
            d['description'] = _desc(e['description'])
        out.append(d)
    return out


def _env_values_build(values, orig):
    o = orig.get('values') if isinstance(orig.get('values'), list) else []
    old = {}
    for e in o:
        if isinstance(e, dict):
            old.setdefault(_s(e.get('key')), e)
    out = []
    for v in values or []:
        if not isinstance(v, dict):
            continue
        key = _s(v.get('key'))
        prev = old.get(key, {})
        d = {k: val for k, val in prev.items() if k not in ('key', 'value', 'enabled', 'type', 'description', 'secret')}
        d['key'] = key
        if v.get('type') == 'secret':
            if 'enabled' in prev or 'enabled' in v:
                d['enabled'] = v.get('enabled') is not False
            d['secret'] = True               # secret values are never written to the file
        else:
            d['value'] = _s(v.get('value'))
            d['enabled'] = v.get('enabled') is not False
            t = v.get('type')
            if isinstance(t, str) and ('type' in prev or t != 'default'):
                d['type'] = t
        if _desc(v.get('description')) is not None:
            d['description'] = _desc(v['description'])
        out.append(_merge_order(d, list(prev), ENV_VALUE_KEYS))
    return out


def _read_env_file(path, default_name):
    path = os.path.abspath(path)
    data = _read_bytes(path)
    if data.lstrip().startswith(b'{'):
        try:
            env = json.loads(data.decode('utf-8-sig'))
        except ValueError as e:
            raise FormatError(f'bad JSON: {e}', path) from None
        if not isinstance(env, dict):
            raise FormatError('environment must be an object', path)
        env = copy.deepcopy(env)
        env[PRIVATE] = {'json': True}
        return env
    doc = _parse(data, path).value
    if doc is None:
        doc = {}
    if not isinstance(doc, dict):
        raise FormatError('environment must be a mapping', path)
    env = {'name': doc['name'] if isinstance(doc.get('name'), str) else default_name,
           'values': _env_values_read(doc)}
    env[PRIVATE] = {'doc': doc}
    return env


def _write_env_file(path, env, default_name):
    if not isinstance(env, dict):
        raise FormatError('environment must be an object')
    path = os.path.abspath(path)
    d, base = os.path.split(path)
    if not os.path.isdir(d):
        raise FormatError('folder does not exist', d)
    old = None
    old_bytes = None
    if os.path.lexists(path):
        old_bytes = _read_bytes(path)
        if old_bytes.lstrip().startswith(b'{'):     # a JSON export under this name stays JSON
            clean = {k: v for k, v in env.items() if k != PRIVATE}
            try:
                if json.loads(old_bytes.decode('utf-8-sig')) == clean:
                    return False
            except ValueError:
                pass
            _atomic_write(d, base, (json.dumps(clean, indent=2, ensure_ascii=False) + '\n').encode('utf-8'))
            return True
        old = _parse(old_bytes, path)
    orig = old.value if old is not None and isinstance(old.value, dict) else {}
    doc = dict(orig) if orig else {}
    name = _s(env.get('name')) or default_name
    if name != default_name or 'name' in doc or not orig:
        doc['name'] = name
    values = env.get('values') if isinstance(env.get('values'), list) else []
    built = _env_values_build(values, orig)
    if not (orig and _same(_norm(_env_values_read(orig)), _norm(_env_values_read({'values': built})))):
        doc['values'] = built
    doc = _merge_order(doc, list(orig), ['$kind', 'name', 'color', 'values'])
    text = _render(doc, old, _ENV_NEW_STYLE, quote_keys=('value',))
    if text is None:
        return False
    data = _encode(text, old)
    if data == old_bytes:
        return False
    _atomic_write(d, base, data)
    return True


def environment_file_name(name):
    """File name for an environment: '<sanitised name>.environment.yaml'."""
    return sanitize_name(name) + '.environment.yaml'


def read_environment(path):
    """Read a `*.environment.yaml` file into the Postman environment JSON shape
    ({name, values: [{key, value, enabled, type}]}). Secret values are not in the file:
    they come back as type 'secret' with an empty value."""
    base = os.path.basename(path)
    stem = re.sub(r'(\.environment)?\.ya?ml$', '', base, flags=re.I)
    return _read_env_file(path, stem)


def write_environment(path, env):
    """Write an environment dict to `path` with the smallest diff. Values of type 'secret' are
    written as `secret: true` without the value (keep secret values outside the folder).
    Returns True when the file changed."""
    base = os.path.basename(path)
    stem = re.sub(r'(\.environment)?\.ya?ml$', '', base, flags=re.I)
    return _write_env_file(path, env, stem)


def read_globals(path):
    """Read `globals/workspace.globals.yaml` (same shape as an environment)."""
    return _read_env_file(path, 'Globals')


def write_globals(path, env):
    """Write globals (same rules as write_environment). Returns True when the file changed."""
    return _write_env_file(path, env, 'Globals')


# ---------------------------------------------------------------------------------------
# Change detection, data-folder .gitignore
# ---------------------------------------------------------------------------------------

def list_files(path):
    """Sorted relative paths (forward slashes) of every file under `path`, skipping .git.
    Symbolic links are listed but not followed."""
    root = os.path.abspath(path)
    out = []
    for dp, dn, fn in os.walk(root):
        dn[:] = sorted(d for d in dn if d != '.git' and not os.path.islink(os.path.join(dp, d)))
        rel = os.path.relpath(dp, root).replace(os.sep, '/')
        for f in fn:
            out.append(f if rel == '.' else rel + '/' + f)
        if len(out) > MAX_FILES:
            raise FormatError(f'more than {MAX_FILES} files', root)
    return sorted(out)


def fingerprint(path):
    """A short string that changes when any file under `path` is added, removed, resized or
    modified (by size and mtime; no file contents are read). Cheap enough to poll."""
    root = os.path.abspath(path)
    h = hashlib.sha256()
    if not os.path.isdir(root):
        return ''
    for rel in list_files(root):
        try:
            st = os.lstat(_abs(root, rel))
        except OSError:
            continue
        h.update(f'{rel}\0{st.st_size}\0{st.st_mtime_ns}\n'.encode('utf-8', 'surrogatepass'))
    return h.hexdigest()[:32]


# The data folder's .gitignore, in one place: gitrepo.init appends the patterns a repository's file lacks.
GITIGNORE = (
    ('Local app state (open tabs, history, secret values): never commit', ('.apiman/',)),
    ('Files holding secrets', ('*.secret.*',)),
    ('Python virtual environments and caches', ('.venv*/', 'venv/', '__pycache__/')),
    ('Dependencies, editor and OS clutter', ('node_modules/', '.DS_Store', 'Thumbs.db')),
)


def gitignore_patterns():
    """Every pattern of GITIGNORE, in order."""
    return [p for _, pats in GITIGNORE for p in pats]


def gitignore_template():
    """.gitignore content for a data folder that holds v3 collections."""
    return '\n'.join('# ' + c + '\n' + ''.join(p + '\n' for p in pats) for c, pats in GITIGNORE)
