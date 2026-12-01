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


def parse(text):
    stack, roots = [], []
    token = re.compile(r'\s+|;[^\n]*|[()]|"(?:\\.|[^"\\])*"|[^\s();]+')
    pos = 0
    for m in token.finditer(text):
        if m.start() != pos:
            raise ValueError("Invalid S-expression near byte %d" % pos)
        pos = m.end()
        s = m.group()
        if s.isspace() or s.startswith(';'):
            continue
        if s == '(':
            n = Node([], m.start(), 0)
            (stack[-1].values if stack else roots).append(n)
            stack.append(n)
        elif s == ')':
            if not stack:
                raise ValueError("Unbalanced closing parenthesis")
            stack.pop().end = m.end()
        else:
            if not stack:
                raise ValueError("Unexpected atom outside expression")
            if s.startswith('"'):
                if not s.endswith('"') or len(s) < 2:
                    raise ValueError("Unterminated string")
                # KiCad strings use escaped quotes and backslashes; avoid interpreting arbitrary escapes.
                s = re.sub(r'\\(["\\])', r'\1', s[1:-1])
            stack[-1].values.append(s)
    if stack or len(roots) != 1 or pos != len(text):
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
