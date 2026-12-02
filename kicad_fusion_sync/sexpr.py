"""Small, non-executing S-expression reader with source spans for surgical edits."""
from dataclasses import dataclass
import json
import re


@dataclass
class Node:
    values: list
    start: int
    end: int

    @property
    def kind(self):
        return self.values[0] if self.values else ""

    def children(self, kind=None):
        return [v for v in self.values if isinstance(v, Node) and (kind is None or v.kind == kind)]

    def child(self, kind):
        return next(iter(self.children(kind)), None)

    def atoms(self):
        return [v for v in self.values if not isinstance(v, Node)]

    def get(self, kind, default=None):
        n = self.child(kind)
        return n.atoms()[1:] if n else default


_TOKEN = re.compile(r'[()]|"(?:\\.|[^"\\])*"|;[^\n]*|[^\s();]+')
_UNESCAPE = re.compile(r'\\(["\\])')


def parse(text):
    # Board files run to tens of megabytes, so this loop only visits real tokens;
    # whatever lies between two tokens must be whitespace.
    stack, roots = [], []
    pos = 0
    values = None
    for m in _TOKEN.finditer(text):
        start = m.start()
        if start != pos and not text[pos:start].isspace():
            raise ValueError("Invalid S-expression near byte %d" % pos)
        pos = m.end()
        s = m.group()
        if s == '(':
            n = Node([], start, 0)
            (values if stack else roots).append(n)
            stack.append(n)
            values = n.values
        elif s == ')':
            if not stack:
                raise ValueError("Unbalanced closing parenthesis")
            stack.pop().end = pos
            values = stack[-1].values if stack else None
        elif s[0] == ';':
            continue
        else:
            if not stack:
                raise ValueError("Unexpected atom outside expression")
            if s[0] == '"':
                if len(s) < 2 or s[-1] != '"':
                    raise ValueError("Unterminated string")
                # KiCad strings use escaped quotes and backslashes; avoid interpreting arbitrary escapes.
                s = s[1:-1]
                if '\\' in s:
                    s = _UNESCAPE.sub(r'\1', s)
            values.append(s)
    if pos != len(text) and not text[pos:].isspace():
        raise ValueError("Invalid S-expression near byte %d" % pos)
    if stack or len(roots) != 1:
        raise ValueError("Unbalanced or incomplete S-expression")
    return roots[0]


def canonical(n):
    return [canonical(v) if isinstance(v, Node) else v for v in n.values]


def patch(text, edits):
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


def quote(value):
    return json.dumps(str(value), ensure_ascii=False)
