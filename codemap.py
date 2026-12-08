#!/usr/bin/env python3
"""
CodeMap - live, interactive UML / call-graph view of a code folder.

    python codemap.py path/to/your/project

Opens http://127.0.0.1:8765 . Needs only Python 3.8+ (no installs).
Supports: Python, JavaScript, TypeScript, C, C++, C#, Java, Go, Rust.
"""
import ast
# ---------------------------------------------------------------------------
# Parsers: turn one source file into functions, types (structs/classes/...),
# fields, method declarations, call sites and object creations.
# Python uses the real `ast` module. The brace languages (C, C++, C#, Java,
# Go, Rust, JavaScript, TypeScript) use a comment/string stripper plus a
# brace-block scanner, so half-typed code never crashes the parser.
# ---------------------------------------------------------------------------
import bisect
import re

LANG_BY_EXT = {
    '.py': 'python', '.pyw': 'python',
    '.js': 'js', '.jsx': 'js', '.mjs': 'js', '.cjs': 'js',
    '.ts': 'ts', '.tsx': 'ts', '.mts': 'ts', '.cts': 'ts',
    '.c': 'cpp', '.h': 'cpp', '.cpp': 'cpp', '.cc': 'cpp', '.cxx': 'cpp',
    '.hpp': 'cpp', '.hh': 'cpp', '.hxx': 'cpp', '.ino': 'cpp',
    '.go': 'go', '.rs': 'rust', '.java': 'java', '.cs': 'csharp',
}

KEYWORDS = set('''
if else for while do switch case default break continue return goto try catch finally throw throws
sizeof typeof alignof decltype offsetof function func fn new delete await yield in of instanceof
elif and or not is lambda with as assert pass raise del global nonlocal import from
super this self cls match loop unsafe defer go select using lock foreach fixed synchronized checked
unchecked static_assert typeid noexcept operator template typename namespace struct class union enum
interface record trait impl mod use extern where let var const val static void
print_r isset empty list array echo
'''.split())

CALL_SKIP = KEYWORDS - {'print_r'}

IDENT = r'[A-Za-z_$][\w$]*'


def _empty_result(lang):
    return {'lang': lang, 'error': None, 'types': [], 'functions': [], 'module_calls': [], 'module_line': 0}


def parse_source(src, lang):
    if lang == 'python':
        return parse_python(src)
    return BraceParser(src, lang).run()


# ============================== PYTHON =====================================

def _py_last_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Call):
        return _py_last_name(node.func)
    if isinstance(node, ast.Subscript):
        return _py_last_name(node.value)
    return None


def _py_calls(node):
    """Calls inside `node`, not descending into nested def/class."""
    calls = []
    stack = list(ast.iter_child_nodes(node))
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Name):
                calls.append({'name': f.id, 'recv': None, 'line': n.lineno})
            elif isinstance(f, ast.Attribute):
                calls.append({'name': f.attr, 'recv': _py_last_name(f.value), 'line': n.lineno})
        stack.extend(ast.iter_child_nodes(n))
    calls.sort(key=lambda c: c['line'])
    return calls


def _unparse(node):
    try:
        return ast.unparse(node) if node is not None else ''
    except Exception:
        return ''


def parse_python(src):
    res = _empty_result('python')
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        res['error'] = {'line': e.lineno or 0, 'msg': e.msg or 'syntax error'}
        return res
    types_by_name = {}

    def add_field(owner, name, typ):
        t = types_by_name.get(owner)
        if t is None:
            return
        if any(f['name'] == name for f in t['fields']):
            if typ:
                for f in t['fields']:
                    if f['name'] == name and not f['type']:
                        f['type'] = typ
            return
        t['fields'].append({'name': name, 'type': typ})

    def visit(body, owner):
        for n in body:
            if isinstance(n, ast.ClassDef):
                bases = [b for b in (_py_last_name(x) for x in n.bases) if b]
                decos = [_py_last_name(d) for d in n.decorator_list]
                kind = 'class'
                if 'dataclass' in decos or 'NamedTuple' in bases or 'TypedDict' in bases or 'BaseModel' in bases:
                    kind = 'struct'
                if any(b in ('Enum', 'IntEnum', 'StrEnum', 'Flag', 'IntFlag') for b in bases):
                    kind = 'enum'
                if 'Protocol' in bases or 'ABC' in bases:
                    kind = 'interface'
                t = {'name': n.name, 'kind': kind, 'line': n.lineno, 'endLine': n.end_lineno,
                     'fields': [], 'methods': [], 'bases': [b for b in bases if b not in ('object', 'ABC', 'Protocol', 'Enum', 'IntEnum', 'StrEnum', 'Flag', 'IntFlag', 'NamedTuple', 'TypedDict', 'BaseModel', 'Generic')]}
                res['types'].append(t)
                types_by_name[n.name] = t
                for s in n.body:
                    if isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name):
                        t['fields'].append({'name': s.target.id, 'type': _unparse(s.annotation)})
                    elif isinstance(s, ast.Assign):
                        for tg in s.targets:
                            if isinstance(tg, ast.Name):
                                typ = _py_last_name(s.value.func) if isinstance(s.value, ast.Call) else ''
                                t['fields'].append({'name': tg.id, 'type': '' if kind == 'enum' else (typ or '')})
                visit(n.body, n.name)
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                args = n.args
                params = _unparse(args)
                if owner and args.args and args.args[0].arg in ('self', 'cls'):
                    params = re.sub(r'^(self|cls)\s*(:\s*[^,]+)?,?\s*', '', params)
                f = {'name': n.name, 'owner': owner, 'line': n.lineno, 'endLine': n.end_lineno,
                     'params': params, 'returns': _unparse(n.returns),
                     'async': isinstance(n, ast.AsyncFunctionDef),
                     'calls': _py_calls(n), 'creates': []}
                res['functions'].append(f)
                if owner:
                    for s in ast.walk(n):
                        tgts, ann, val = [], None, None
                        if isinstance(s, ast.Assign):
                            tgts, val = s.targets, s.value
                        elif isinstance(s, ast.AnnAssign):
                            tgts, ann, val = [s.target], s.annotation, s.value
                        for tg in tgts:
                            if isinstance(tg, ast.Attribute) and isinstance(tg.value, ast.Name) and tg.value.id == 'self':
                                typ = _unparse(ann) if ann is not None else (
                                    _py_last_name(val.func) if isinstance(val, ast.Call) else '')
                                add_field(owner, tg.attr, typ or '')
                # nested functions / classes become their own nodes
                visit([s for s in n.body if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))], None)

    visit(tree.body, None)
    mod_calls = []
    for s in tree.body:
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(s, ast.Expr) and isinstance(s.value, ast.Call):
            mod_calls.extend(_py_calls(ast.Module(body=[s], type_ignores=[])))
        else:
            mod_calls.extend(_py_calls(s))
    mod_calls.sort(key=lambda c: c['line'])
    res['module_calls'] = mod_calls
    res['module_line'] = mod_calls[0]['line'] if mod_calls else 0
    return res


# ============================ BRACE LANGUAGES ==============================

def clean_source(src, lang):
    """Blank out comments, strings, char literals, preprocessor lines and
    annotations, keeping every newline so offsets map to the same lines."""
    out = list(src)
    n = len(src)
    i = 0
    smask = bytearray(n)

    def blank(a, b, is_str=False):
        for k in range(a, min(b, n)):
            if out[k] != '\n':
                out[k] = ' '
            if is_str:
                smask[k] = 1

    line_start = True
    while i < n:
        c = src[i]
        if c == '\n':
            line_start = True
            i += 1
            continue
        if c in ' \t\r':
            i += 1
            continue
        two = src[i:i + 2]
        if two == '//':
            j = src.find('\n', i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
            continue
        if two == '/*':
            j = src.find('*/', i + 2)
            j = n if j < 0 else j + 2
            blank(i, j)
            i = j
            continue
        if lang in ('js', 'ts') and c == '/' and two not in ('//', '/*') and _regex_ok(out, i):
            j = i + 1
            in_cls = False
            while j < n and src[j] != '\n':
                ch = src[j]
                if ch == '\\':
                    j += 2
                    continue
                if ch == '[':
                    in_cls = True
                elif ch == ']':
                    in_cls = False
                elif ch == '/' and not in_cls:
                    break
                j += 1
            if j < n and src[j] == '/':
                blank(i, j + 1, True)
                line_start = False
                i = j + 1
                continue
        if lang == 'cpp' and c == '#' and line_start:
            j = i
            while True:
                e = src.find('\n', j)
                if e < 0:
                    e = n
                    break
                if src[e - 1:e] == '\\' or src[e - 2:e] == '\\\r':
                    j = e + 1
                    continue
                break
            blank(i, e)
            i = e
            continue
        if lang == 'csharp' and c == '#' and line_start:
            j = src.find('\n', i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
            continue
        line_start = False
        if lang == 'rust' and (two == '#[' or src[i:i + 3] == '#!['):
            j = src.find('[', i)
            depth = 0
            while j < n:
                if src[j] == '[':
                    depth += 1
                elif src[j] == ']':
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            blank(i, j + 1)
            i = j + 1
            continue
        if lang in ('java', 'ts', 'js') and c == '@' and i + 1 < n and (src[i + 1].isalpha() or src[i + 1] == '_'):
            j = i + 1
            while j < n and (src[j].isalnum() or src[j] in '_.'):
                j += 1
            k = j
            while k < n and src[k] in ' \t':
                k += 1
            if k < n and src[k] == '(' and not (src[i + 1:j] == 'interface'):
                depth = 0
                while k < n:
                    if src[k] == '(':
                        depth += 1
                    elif src[k] == ')':
                        depth -= 1
                        if depth == 0:
                            break
                    k += 1
                j = k + 1
            if src[i + 1:j].strip() == 'interface':  # Java @interface
                i = j
                continue
            blank(i, j)
            i = j
            continue
        if lang == 'rust' and c == "'":
            m = re.match(r"'(?:\\(?:x[0-9a-fA-F]{2}|u\{[0-9a-fA-F]+\}|.)|[^'\\\n])'", src[i:i + 12])
            if m:
                blank(i, i + m.end())
                i += m.end()
                continue
            i += 1
            continue
        if c in '"`' or c == "'":
            q = c
            multiline = (q == '`') or lang == 'rust'
            j = i + 1
            if lang == 'csharp' and i > 0 and src[i - 1] == '@':
                # verbatim string: "" is an escaped quote
                while j < n:
                    if src[j] == '"':
                        if src[j + 1:j + 2] == '"':
                            j += 2
                            continue
                        break
                    j += 1
            else:
                while j < n and src[j] != q:
                    if src[j] == '\\':
                        j += 2
                        continue
                    if src[j] == '\n' and not multiline:
                        break
                    j += 1
            blank(i, j + 1, True)
            i = j + 1
            continue
        i += 1
    clean_source.last_mask = smask
    return ''.join(out)


def _regex_ok(out, i):
    """Is a '/' at i the start of a JS regex literal (not division)?"""
    k = i - 1
    while k >= 0 and out[k] in ' \t\r\n':
        k -= 1
    if k < 0:
        return True
    ch = out[k]
    if ch in '(,=:[!&|?{};+-*%<>~^':
        return True
    if ch.isalnum() or ch in '_$':
        e = k + 1
        while k >= 0 and (out[k].isalnum() or out[k] in '_$'):
            k -= 1
        return ''.join(out[k + 1:e]) in ('return', 'typeof', 'case', 'in', 'of', 'new', 'delete', 'void', 'throw', 'else', 'do', 'yield', 'await')
    return False


def match_paren(s, i, open_ch='(', close_ch=')'):
    """s[i] == open_ch; return index of the matching close (or -1)."""
    depth = 0
    for k in range(i, len(s)):
        ch = s[k]
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return k
    return -1


def split_top(s, seps=',', also_newline=False):
    """Split at separators that are not inside (), [], {}, <>."""
    parts, depth, cur = [], 0, []
    for ch in s:
        if ch in '([{<':
            depth += 1
        elif ch in ')]}>':
            depth = max(0, depth - 1)
        if depth == 0 and (ch in seps or (also_newline and ch == '\n')):
            parts.append(''.join(cur))
            cur = []
            continue
        cur.append(ch)
    parts.append(''.join(cur))
    return parts


def norm(s):
    return re.sub(r'\s+', ' ', s).strip()


def strip_generics(s):
    out, depth = [], 0
    for ch in s:
        if ch == '<':
            depth += 1
            continue
        if ch == '>' and depth:
            depth -= 1
            continue
        if depth == 0:
            out.append(ch)
    return ''.join(out)


def last_ident(s):
    s = strip_generics(s)
    ids = re.findall(r'[A-Za-z_]\w*', s)
    ids = [x for x in ids if x not in ('dyn', 'impl', 'mut', 'const', 'struct', 'class', 'public', 'private', 'protected', 'virtual')]
    return ids[-1] if ids else None


MODIFIERS = set('''public private protected internal static virtual inline extern constexpr consteval constinit
explicit friend override abstract async final synchronized native unsafe sealed partial readonly
volatile transient default export declare mutable register thread_local new strictfp'''.split())


class BraceParser:
    def __init__(self, src, lang):
        self.src = src
        self.lang = lang
        self.text = clean_source(src, lang)
        self.smask = clean_source.last_mask
        self.nl = [i for i, ch in enumerate(self.text) if ch == '\n']
        self.ctxs = []      # every block context
        self.types = []
        self.funcs = []

    def line_of(self, off):
        return bisect.bisect_right(self.nl, off - 1) + 1 if off > 0 else 1

    # ---------------------------------------------------------------- scan
    def run(self):
        res = _empty_result(self.lang)
        try:
            self.scan()
            self.collect_calls(res)
            self.fill_fields_from_constructors()
        except RecursionError:
            res['error'] = {'line': 0, 'msg': 'file too deeply nested'}
        res['types'] = [self.export_type(t) for t in self.types if t.get('name')]
        res['functions'] = [self.export_fn(f) for f in self.funcs]
        res['types'] += self.extra_types()
        return res

    def scan(self):
        t = self.text
        root = {'kind': 'root', 'name': None, 'members': [], 'open': -1, 'close': len(t)}
        stack = [root]
        seg = 0
        for i, ch in enumerate(t):
            if ch == '{':
                parent = stack[-1]
                ctx = self.classify(seg, i, parent)
                ctx['open'] = i
                ctx['parent'] = parent
                ctx.setdefault('members', [])
                stack.append(ctx)
                self.ctxs.append(ctx)
                seg = i + 1
            elif ch == '}':
                if len(stack) > 1:
                    ctx = stack.pop()
                    if seg < i and t[seg:i].strip():
                        ctx['members'].append((seg, i))
                    ctx['close'] = i
                    self.finish(ctx)
                seg = i + 1
            elif ch == ';':
                stack[-1]['members'].append((seg, i))
                seg = i + 1
        while len(stack) > 1:            # unbalanced braces while typing
            ctx = stack.pop()
            ctx['close'] = len(t)
            self.finish(ctx)
        if seg < len(t) and t[seg:].strip():
            root['members'].append((seg, len(t)))
        self.root = root
        for a, b in root['members']:
            self.arrow_one_liner(a, b, root)
        self.go_named = []
        if self.lang == 'go':
            for a, b in root['members']:
                off = a
                for ln in t[a:b].split('\n'):
                    m = re.match(r'^\s*(?:type\s+)?([A-Za-z_]\w*)(?:\[[^\]]*\])?\s+(?!=)((?:\[|\*|map\b|func\b|chan\b|[A-Za-z_])[^=]*)$', ln)
                    if m and (ln.lstrip().startswith('type ') or self._in_type_group(off)) and m.group(2).strip() not in ('struct', 'interface'):
                        self.go_named.append({'name': m.group(1), 'kind': 'type', 'line': self.line_of(off + len(ln) - len(ln.lstrip())),
                                              'endLine': self.line_of(off), 'fields': [{'name': '=', 'type': norm(m.group(2))}],
                                              'methods': [], 'bases': []})
                    off += len(ln) + 1

    def finish(self, ctx):
        if ctx['kind'] == 'type' and not ctx.get('name') and ctx.get('typedef'):
            m = re.match(r'\s*\**\s*([A-Za-z_]\w*)', self.text[ctx['close'] + 1:ctx['close'] + 200])
            if m:
                ctx['name'] = m.group(1)
        if ctx['kind'] in ('fn', 'block') and self.lang in ('js', 'ts'):
            for a, b in ctx['members']:
                self.arrow_one_liner(a, b, ctx)

    # ------------------------------------------------------------ classify
    def header_bounds(self, seg, i, parent):
        """Return (start, end) offsets of the header for the block at i."""
        t = self.text
        start = seg
        if self.lang in ('go', 'js', 'ts'):
            # statements may end with a newline: keep only the last logical line
            depth = 0
            k = i - 1
            while k >= seg:
                ch = t[k]
                if ch in ')]':
                    depth += 1
                elif ch in '([':
                    depth -= 1
                    if depth < 0:
                        break
                elif ch == '\n' and depth == 0 and t[k + 1:i].strip():
                    nxt = t[k + 1:i].lstrip()
                    li = k - 1
                    while li >= seg and t[li].isspace() and not self.smask[li]:
                        li -= 1
                    ends_value = li >= seg and self.smask[li]
                    prev = t[seg:li + 1]
                    # continuation lines (".then", "extends", operators) stay joined
                    if not re.match(r'^(\.|\?|:|=>|extends\b|implements\b|&&|\|\|)', nxt) and (ends_value or not re.search(r'(=>|[=,(:&|+\-*/<]|\bextends|\bimplements)$', prev)):
                        break
                k -= 1
            start = k + 1
            if start > seg and t[seg:start].strip():
                parent['members'].append((seg, start))
        if parent.get('kind') == 'obj':
            # object literal: only text after the last top-level comma
            h = t[start:i].replace('=>', '__')
            depth = 0
            for k in range(len(h) - 1, -1, -1):
                ch = h[k]
                if ch in ')]}>':
                    depth += 1
                elif ch in '([{<':
                    depth -= 1
                elif ch == ',' and depth == 0:
                    start = start + k + 1
                    break
        while start < i and t[start].isspace():
            start += 1
        return start, i

    def classify(self, seg, i, parent):
        hs, he = self.header_bounds(seg, i, parent)
        h = norm(self.text[hs:he])
        ctx = {'kind': 'block', 'hstart': hs, 'hend': he, 'members': []}
        pk = parent['kind']
        decl_ok = pk in ('root', 'ns', 'type', 'impl', 'obj')
        if self.lang in ('js', 'ts', 'rust') and pk in ('fn', 'block'):
            decl_ok = True
        if not h:
            if pk == 'type' and self.lang == 'csharp':
                return ctx
            return ctx
        lang = self.lang
        if lang in ('cpp', 'java', 'csharp'):
            r = self.classify_clike(h, parent, decl_ok)
        elif lang == 'go':
            r = self.classify_go(h, parent, decl_ok)
        elif lang == 'rust':
            r = self.classify_rust(h, parent, decl_ok)
        else:
            r = self.classify_js(h, parent, decl_ok)
        if r:
            ctx.update(r)
        ctx['line'] = self.line_of(hs)
        if ctx['kind'] == 'type':
            self.types.append(ctx)
        elif ctx['kind'] == 'fn':
            self.funcs.append(ctx)
        elif ctx['kind'] == 'field' and parent['kind'] == 'type':
            parent.setdefault('extra_fields', []).append(ctx['field'])
        return ctx

    # C / C++ / Java / C# -------------------------------------------------
    def classify_clike(self, h, parent, decl_ok):
        if not decl_ok:
            return None
        lang = self.lang
        h = re.sub(r'^(\s*\[\[?[^\]]*\]\]?\s*)+', '', h)          # C# [Attr] / C++ [[attr]]
        h = re.sub(r'^(?:(?:public|private|protected|signals|slots|Q_SLOTS|internal)\s*:(?!:)\s*)+', '', h)
        if lang == 'cpp':
            m = re.match(r'^template\s*<', h)
            if m:
                e = match_paren(h, m.end() - 1, '<', '>')
                if e > 0:
                    h = h[e + 1:].strip()
            if re.match(r'^(inline\s+)?namespace\b', h) or h == 'extern' or re.match(r'^extern\s*$', h):
                return {'kind': 'ns', 'name': None}
        if lang == 'csharp' and re.match(r'^namespace\b', h):
            return {'kind': 'ns', 'name': None}
        tm = None
        for m in re.finditer(r'\b(class|struct|union|enum(?:\s+(?:class|struct))?|interface|record(?:\s+(?:class|struct))?)\b\s*((?:[A-Z_][A-Z0-9_]*\s+)*)([A-Za-z_]\w*)?', h):
            pre = h[:m.start()]
            if pre.count('<') > pre.count('>') or pre.count('(') > pre.count(')'):
                continue
            tm = m
            break
        has_paren = '(' in h
        if tm and (not has_paren or lang in ('java', 'csharp') or h.find('(') > tm.end()):
            if lang == 'cpp' and has_paren and not re.search(r'\b(class|struct|union|enum)\s+\w+\s*(final\s*)?(:[^:]|$)', h):
                pass  # e.g. "struct Foo* make(int x)" -> function, fall through
            else:
                kw = tm.group(1).split()[0]
                name = tm.group(3)
                rest = h[tm.end():]
                bases = []
                if lang == 'java':
                    for grp in re.findall(r'\b(?:extends|implements)\s+([^{]+?)(?=\s+implements\b|$)', rest):
                        bases += [last_ident(b) for b in split_top(grp)]
                else:
                    rest2 = re.sub(r'^\s*(<[^:]*>)?\s*(\([^)]*\))?\s*(final|sealed)?\s*', '', rest)
                    if rest2.startswith(':') and not rest2.startswith('::'):
                        for b in split_top(rest2[1:]):
                            b = re.sub(r'\b(public|private|protected|virtual)\b', '', b)
                            b = re.sub(r'\bwhere\b.*', '', b)
                            li = last_ident(b)
                            if li:
                                bases.append(li)
                if name in ('final', 'sealed'):
                    name = None
                rec_fields = []
                if kw == 'record':
                    rm = re.match(r'^\s*(?:<[^>]*>)?\s*\((.*?)\)', rest)
                    if rm:
                        for comp in split_top(rm.group(1)):
                            fm = re.match(r'^\s*(.*?)\s*([A-Za-z_]\w*)\s*$', comp)
                            if fm and fm.group(1):
                                rec_fields.append({'name': fm.group(2), 'type': fm.group(1)})
                kind = {'interface': 'interface', 'record': 'struct'}.get(kw, kw)
                return {'kind': 'type', 'name': name, 'tkind': kind, 'bases': [b for b in bases if b],
                        'typedef': h.startswith('typedef'), 'extra_fields': rec_fields}
        fn = self.clike_fn(h, parent)
        if fn:
            fn['kind'] = 'fn'
            return fn
        if parent['kind'] == 'type' and not has_paren and h not in ('else', 'try', 'do', 'finally', 'static', 'unsafe', 'checked') and not h.endswith('='):
            f = self.parse_field_clike(h)
            if f:
                return {'kind': 'field', 'field': f[0]}
        return None

    def clike_fn(self, h, parent, allow_decl_tail=False):
        lang = self.lang
        h = re.sub(r'^(\s*\[\[?[^\]]*\]\]?\s*)+', '', h)
        h = re.sub(r'^(?:(?:public|private|protected|signals|slots|internal)\s*:(?!:)\s*)+', '', h)
        h = re.sub(r'^template\s*<[^()]*?>\s*', '', h)
        for m in re.finditer(r'((?:[A-Za-z_]\w*\s*(?:<[^()]*?>)?\s*::\s*)*(?:~\s*)?[A-Za-z_]\w*|operator\s*(?:\(\)|[^\s(]+))\s*(?:<[^()]*?>\s*)?\(', h):
            pre = h[:m.start()]
            if pre.count('(') != pre.count(')'):
                continue
            if pre.count('<') > pre.count('>') + pre.count('->'):
                continue
            name_full = re.sub(r'\s+', '', m.group(1))
            simple = name_full.split('::')[-1]
            if simple in KEYWORDS and not name_full.startswith('operator'):
                return None
            open_i = m.end() - 1
            close_i = match_paren(h, open_i)
            if close_i < 0:
                return None
            params = h[open_i + 1:close_i].strip()
            tail = h[close_i + 1:].strip()
            prefix = pre.strip()
            if '=' in prefix.replace('==', '') or re.search(r'\b(return|else|new|throw|case|goto|if|while|for)\b', prefix):
                return None
            returns = ''
            # C++ ctor init list / C# base(...) call
            mm = re.match(r'^:(?!:)', tail)
            if mm:
                tail = ''
            mm = re.search(r'->\s*(.+)$', tail)
            if mm:
                returns = mm.group(1).strip()
                tail = tail[:mm.start()]
            tail = re.sub(r'\bthrows\s+[\w.,\s<>]+', '', tail)
            tail = re.sub(r'\bwhere\b.*$', '', tail)
            tail = re.sub(r'\bnoexcept\s*(\([^)]*\))?', '', tail)
            tail = re.sub(r'\b(const|override|final|volatile|mutable|&&|&)\b', '', tail).replace('&', '')
            if allow_decl_tail:
                tail = re.sub(r'=\s*(0|default|delete)\s*$', '', tail)
            if tail.strip():
                return None
            if not prefix and parent['kind'] in ('root', 'ns') and '::' not in name_full:
                return None
            owner = None
            if '::' in name_full:
                parts = name_full.split('::')
                owner = strip_generics(parts[-2]) if len(parts) >= 2 else None
                name = parts[-1]
            else:
                name = name_full
                if parent['kind'] in ('type', 'impl'):
                    owner = parent.get('name')
            words = [w for w in prefix.split() if w not in MODIFIERS]
            if not returns:
                returns = ' '.join(words).strip()
                returns = re.sub(r'^<[^>]*>\s*', '', returns)
            return {'name': name, 'owner': owner, 'params': params, 'returns': returns}
        return None

    def parse_field_clike(self, s):
        s = re.sub(r'^(?:(?:public|private|protected|internal)\s*:(?!:)\s*)+', '', s.strip())
        s = re.sub(r'^\[[^\]]*\]\s*', '', s)
        if not s or re.match(r'^(using|typedef|friend|static_assert|template|enum|struct|class|return|case|default)\b', s):
            return []
        if re.search(r'\(\s*\*\s*\w+\s*\)', s):
            m = re.search(r'\(\s*\*\s*(\w+)\s*\)', s)
            return [{'name': m.group(1), 'type': 'fn pointer'}]
        s = re.split(r'(?<![=!<>])=(?!=)', s, maxsplit=1)[0].strip()
        if '(' in s:
            return []
        s = re.sub(r'\{\s*get\b.*$', '', s)
        out = []
        parts = split_top(s)
        first = re.sub(r'\s*=.*$', '', parts[0]).strip()
        first = re.sub(r':\s*\d+\s*$', '', first)
        m = re.match(r'^(.*?)([A-Za-z_]\w*)\s*((?:\[[^\]]*\])*)$', first)
        if not m:
            return []
        typ = ' '.join(w for w in m.group(1).split() if w not in MODIFIERS).strip()
        if not typ or typ in ('return', 'goto', 'else', 'delete', 'throw'):
            return []
        base_type = typ.rstrip('*& ')
        out.append({'name': m.group(2), 'type': (typ + m.group(3)).strip()})
        for p in parts[1:]:
            p = re.sub(r'\s*=.*$', '', p).strip()
            m2 = re.match(r'^([*&\s]*)([A-Za-z_]\w*)\s*((?:\[[^\]]*\])*)$', p)
            if m2:
                out.append({'name': m2.group(2), 'type': (base_type + m2.group(1).strip() + m2.group(3)).strip()})
        return out

    # Go -------------------------------------------------------------------
    def classify_go(self, h, parent, decl_ok):
        if parent['kind'] not in ('root', 'type'):
            return None
        m = re.match(r'^func\s*(\(([^)]*)\))?\s*([A-Za-z_]\w*)\s*(\[[^\]]*\])?\s*\(', h)
        if m and parent['kind'] == 'root':
            open_i = m.end() - 1
            close_i = match_paren(h, open_i)
            params = h[open_i + 1:close_i].strip() if close_i > 0 else ''
            returns = h[close_i + 1:].strip() if close_i > 0 else ''
            if returns.startswith('(') and returns.endswith(')'):
                returns = returns[1:-1].strip()
            owner, self_name = None, None
            if m.group(2):
                recv = re.sub(r'\[.*?\]', '', m.group(2))
                owner = last_ident(recv.replace('*', ' '))
                toks = recv.replace('*', ' ').split()
                if len(toks) == 2:
                    self_name = toks[0]
            return {'kind': 'fn', 'name': m.group(3), 'owner': owner, 'params': params, 'returns': returns,
                    'selfName': self_name}
        m = re.match(r'^(?:type\s+)?([A-Za-z_]\w*)(?:\[[^\]]*\])?\s+(struct|interface)$', h)
        if m and (parent['kind'] == 'root'):
            return {'kind': 'type', 'name': m.group(1), 'tkind': m.group(2), 'bases': []}
        if parent['kind'] == 'type':
            return {'kind': 'field', 'field': self.parse_field_go(h) or {'name': h, 'type': ''}}
        return None

    def parse_field_go(self, s):
        s = s.strip()
        m = re.match(r'^([A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*)\s+(.+)$', s)
        if m:
            return {'name': m.group(1).replace(' ', ''), 'type': m.group(2).strip()}
        return None

    # Rust -----------------------------------------------------------------
    def classify_rust(self, h, parent, decl_ok):
        if not decl_ok:
            return None
        h2 = re.sub(r'^pub(\s*\([^)]*\))?\s+', '', h)
        if re.match(r'^mod\s+\w+$', h2) or h2 == 'extern' or h2.startswith('extern '):
            return {'kind': 'ns', 'name': None}
        if re.match(r'^(unsafe\s+)?impl\b', h2):
            rest = re.sub(r'^(unsafe\s+)?impl\s*', '', h2)
            if rest.startswith('<'):
                e = match_paren(rest, 0, '<', '>')
                rest = rest[e + 1:].strip() if e > 0 else rest
            rest = re.sub(r'\bwhere\b.*$', '', rest).strip()
            trait = None
            mm = re.match(r'^(.*?)\s+for\s+(.+)$', rest)
            if mm:
                trait, typ = last_ident(mm.group(1)), mm.group(2)
            else:
                typ = rest
            owner = last_ident(re.sub(r'<.*', '', typ).split('::')[-1]) if typ else None
            return {'kind': 'impl', 'name': owner, 'trait': trait}
        m = re.match(r'^(?:unsafe\s+)?(struct|enum|union|trait)\s+([A-Za-z_]\w*)(.*)$', h2)
        if m:
            bases = []
            rest = re.sub(r'\bwhere\b.*$', '', m.group(3))
            rest = re.sub(r'^\s*<.*?>', '', rest)
            if m.group(1) == 'trait' and rest.strip().startswith(':'):
                bases = [last_ident(b) for b in rest.strip()[1:].split('+') if last_ident(b)]
            tk = 'trait' if m.group(1) == 'trait' else m.group(1)
            return {'kind': 'type', 'name': m.group(2), 'tkind': tk, 'bases': bases}
        m = re.search(r'(?:^|\s)fn\s+([A-Za-z_]\w*)\s*(<[^(]*?>)?\s*\(', h2)
        if m and '=' not in h2[:m.start()]:
            open_i = m.end() - 1
            close_i = match_paren(h2, open_i)
            params = h2[open_i + 1:close_i].strip() if close_i > 0 else ''
            tail = h2[close_i + 1:].strip() if close_i > 0 else ''
            tail = re.sub(r'\bwhere\b.*$', '', tail).strip()
            returns = re.sub(r'^->\s*', '', tail).strip()
            params = re.sub(r'^&?\s*(\'\w+\s+)?(mut\s+)?self\s*,?\s*', '', params)
            owner = parent.get('name') if parent['kind'] in ('impl', 'type') else None
            return {'kind': 'fn', 'name': m.group(1), 'owner': owner, 'params': params, 'returns': returns,
                    'trait': parent.get('trait')}
        return None

    # JS / TS ----------------------------------------------------------------
    def classify_js(self, h, parent, decl_ok):
        pk = parent['kind']
        if not decl_ok:
            return None
        if re.match(r'^(export\s+)?(declare\s+)?(namespace|module)\s+[\w.$]+$', h):
            return {'kind': 'ns', 'name': None}
        m = re.match(r'^(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?class(?:\s+(' + IDENT + r'))?(?:\s*<.*?>)?(?:\s+extends\s+([\w$.]+)(?:\s*<.*?>)?(?:\(.*\))?)?(?:\s+implements\s+(.+))?$', h)
        if m and pk in ('root', 'ns', 'type', 'fn'):
            bases = []
            if m.group(2):
                bases.append(m.group(2).split('.')[-1])
            if m.group(3):
                bases += [last_ident(b) for b in split_top(m.group(3)) if last_ident(b)]
            return {'kind': 'type', 'name': m.group(1) or 'default', 'tkind': 'class', 'bases': bases}
        m = re.match(r'^(?:export\s+)?(?:declare\s+)?interface\s+(' + IDENT + r')(?:\s*<.*?>)?(?:\s+extends\s+(.+))?$', h)
        if m:
            bases = [last_ident(b) for b in split_top(m.group(2) or '') if last_ident(b)]
            return {'kind': 'type', 'name': m.group(1), 'tkind': 'interface', 'bases': bases}
        m = re.match(r'^(?:export\s+)?(?:declare\s+)?(?:const\s+)?enum\s+(' + IDENT + r')$', h)
        if m:
            return {'kind': 'type', 'name': m.group(1), 'tkind': 'enum', 'bases': []}
        m = re.match(r'^(?:export\s+)?(?:declare\s+)?type\s+(' + IDENT + r')(?:\s*<.*?>)?\s*=$', h)
        if m:
            return {'kind': 'type', 'name': m.group(1), 'tkind': 'type', 'bases': []}
        if pk in ('type',) and parent.get('tkind') in ('interface', 'type'):
            return None
        fn = self.js_fn(h, parent)
        if fn:
            fn['kind'] = 'fn'
            return fn
        if pk in ('root', 'ns'):
            m = re.match(r'^(?:export\s+)?(?:const|let|var)\s+(' + IDENT + r')\s*(?::[^=]+)?=$', h)
            if m:
                return {'kind': 'obj', 'name': m.group(1)}
            if re.match(r'^(?:export\s+default|module\.exports\s*=)$', h):
                return {'kind': 'obj', 'name': None}
        if pk == 'type' and parent.get('tkind') == 'class':
            m = re.match(r'^(?:(?:public|private|protected|static|readonly|declare|override)\s+)*#?(' + IDENT + r')\??!?\s*(?::\s*([^=]+?))?\s*=$', h)
            if m:
                return {'kind': 'field', 'field': {'name': m.group(1), 'type': (m.group(2) or '').strip()}}
        return None

    def js_fn(self, h, parent):
        pk = parent['kind']

        def finish(name, owner, open_i, hh, arrow):
            close_i = match_paren(hh, open_i)
            if close_i < 0:
                return None
            params = hh[open_i + 1:close_i].strip()
            tail = hh[close_i + 1:].strip()
            returns = ''
            if arrow:
                if not tail.endswith('=>'):
                    return None
                tail = tail[:-2].strip()
            if tail.startswith(':'):
                returns = tail[1:].strip()
                tail = ''
            if tail:
                return None
            return {'name': name, 'owner': owner, 'params': params, 'returns': returns}

        # function foo(...) / export default async function* foo(...)
        m = re.match(r'^(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:async\s+)?function\s*\*?\s*(' + IDENT + r')?\s*(?:<.*?>)?\s*\(', h)
        if m:
            name = m.group(1)
            if not name:
                if pk == 'fn':
                    return None
                name = 'default'
            return finish(name, parent.get('name') if pk in ('obj',) else None, m.end() - 1, h, False)
        # const foo = (...) => / const foo = function(...) / a.b.c = function(...)
        m = re.match(r'^(?:export\s+)?(?:(?:const|let|var)\s+)?([\w$.]+)\s*(?::[^=()]+)?=\s*(?:async\s+)?(?:function\s*\*?\s*(?:' + IDENT + r')?\s*)?(?:<[^()]*?>\s*)?(\(|' + IDENT + r'\s*=>)', h)
        if m:
            lhs = m.group(1).split('.')
            name = lhs[-1]
            owner = None
            if len(lhs) >= 2:
                owner = lhs[-3] if lhs[-2] == 'prototype' and len(lhs) >= 3 else lhs[-2]
                if owner in ('exports', 'module', 'this', 'window'):
                    owner = None
            if pk == 'type' and len(lhs) == 1:
                owner = parent.get('name')
            is_arrow = 'function' not in h[m.start(2) - 12 if m.start(2) >= 12 else 0:m.start(2)] or h.rstrip().endswith('=>')
            if m.group(2) != '(':
                return {'name': name, 'owner': owner, 'params': m.group(2).replace('=>', '').strip(), 'returns': ''}
            r = finish(name, owner, m.end() - 1, h, h.rstrip().endswith('=>'))
            if r:
                return r
        # class field arrow: private handle = async (e) =>
        m = re.match(r'^(?:(?:public|private|protected|static|readonly|override)\s+)*(' + IDENT + r')\s*(?::[^=]+)?=\s*(?:async\s+)?\(', h)
        if m and pk == 'type':
            return finish(m.group(1), parent.get('name'), m.end() - 1, h, True)
        # obj key: function(...) / key: (...) =>
        m = re.match(r'^[\'"]?(' + IDENT + r')[\'"]?\s*:\s*(?:async\s+)?(?:function\s*\*?\s*(?:' + IDENT + r')?\s*)?\(', h)
        if m and pk == 'obj':
            return finish(m.group(1), parent.get('name'), m.end() - 1, h, h.rstrip().endswith('=>'))
        # method shorthand inside class / object literal
        if pk in ('type', 'obj'):
            m = re.match(r'^(?:(?:public|private|protected|static|async|readonly|override|abstract|get|set)\s+)*\*?\s*(#?' + IDENT + r')\s*\??\s*(?:<.*?>)?\s*\(', h)
            if m and m.group(1) not in KEYWORDS:
                return finish(m.group(1).lstrip('#'), parent.get('name'), m.end() - 1, h, False)
        return None

    def arrow_one_liner(self, a, b, parent):
        if self.lang not in ('js', 'ts'):
            return
        s = self.text[a:b]
        lead = len(s) - len(s.lstrip())
        m = re.match(r'^(?:export\s+)?(?:const|let|var)\s+(' + IDENT + r')\s*(?::[^=]+)?=\s*(?:async\s+)?(?:\(([^)]*)\)|(' + IDENT + r'))\s*(?::\s*[^=]+)?=>', s.lstrip())
        if not m:
            return
        start = a + lead
        b = a + len(s.rstrip())
        self.funcs.append({'kind': 'fn', 'name': m.group(1), 'owner': None,
                           'params': norm(m.group(2) or m.group(3) or ''), 'returns': '',
                           'hstart': start, 'hend': start + m.end(), 'open': start + m.end(), 'close': b,
                           'line': self.line_of(start), 'parent': parent, 'members': []})

    # ---------------------------------------------------------------- calls
    CALL_RE = re.compile(r'(?:([A-Za-z_$][\w$]*)\s*(?:\.|->|::|\?\.)\s*)?(#?[A-Za-z_$][\w$]*)\s*(?:::\s*<[^()]*?>|<[\w\s,.:\[\]*&?]*>)?\s*\(')
    NEW_RE = re.compile(r'\bnew\s+([A-Za-z_][\w.:]*)')
    LIT_RE = re.compile(r'\b([A-Z][\w]*)\s*\{')

    def collect_calls(self, res):
        t = self.text
        excl = []  # header ranges of functions/types: definitions, not calls
        for c in self.ctxs:
            if c['kind'] in ('fn', 'type', 'impl'):
                excl.append((c['hstart'], c['hend']))
        for f in self.funcs:
            excl.append((f['hstart'], f['hend']))
        excl.sort()
        ex_starts = [e[0] for e in excl]

        def excluded(p):
            k = bisect.bisect_right(ex_starts, p) - 1
            for j in range(k, max(-1, k - 4), -1):
                if excl[j][0] <= p < excl[j][1]:
                    return True
            return False

        events = []
        for m in self.CALL_RE.finditer(t):
            name = m.group(2)
            if m.group(1):
                if name in ('if', 'for', 'while', 'switch', 'return', 'catch'):
                    continue
            elif name in CALL_SKIP or name.lstrip('#') in CALL_SKIP:
                continue
            p = m.start(2)
            if excluded(p):
                continue
            before = t[max(0, m.start() - 8):m.start()]
            if re.search(r'\bnew\s+$', before):
                continue  # handled by NEW_RE
            if re.search(r'\b(fn|func|function|def)\s+$', before):
                continue
            events.append((p, 'call', {'name': name.lstrip('#'), 'recv': m.group(1), 'line': self.line_of(p)}))
        for m in self.NEW_RE.finditer(t):
            nm = re.split(r'[.:]+', m.group(1))[-1]
            if not excluded(m.start()):
                events.append((m.start(), 'new', nm))
        if self.lang in ('go', 'rust', 'cpp', 'csharp'):
            for m in self.LIT_RE.finditer(t):
                if not excluded(m.start()):
                    events.append((m.start(), 'new', m.group(1)))
        events.sort(key=lambda e: e[0])

        fs = sorted(self.funcs, key=lambda f: (f['open'], -f['close']))
        for f in fs:
            f['calls'], f['creates'] = [], []
        type_ranges = [(c['open'], c['close']) for c in self.ctxs if c['kind'] in ('type', 'impl')]
        k, stack = 0, []
        for p, kind, data in events:
            while k < len(fs) and fs[k]['open'] <= p:
                while stack and stack[-1]['close'] < fs[k]['open']:
                    stack.pop()
                stack.append(fs[k])
                k += 1
            while stack and stack[-1]['close'] < p:
                stack.pop()
            owner = stack[-1] if stack else None
            if owner is not None:
                if kind == 'call':
                    owner['calls'].append(data)
                elif data not in owner['creates']:
                    owner['creates'].append(data)
            elif self.lang in ('js', 'ts'):
                if any(a <= p <= b for a, b in type_ranges):
                    continue
                if kind == 'call':
                    res['module_calls'].append(data)
                else:
                    res['module_calls'].append({'name': data, 'recv': None, 'line': self.line_of(p), 'new': True})
        if res['module_calls']:
            res['module_line'] = res['module_calls'][0]['line']

    def fill_fields_from_constructors(self):
        if self.lang not in ('js', 'ts'):
            return
        by_name = {t.get('name'): t for t in self.types if t.get('name')}
        for f in self.funcs:
            t = by_name.get(f.get('owner'))
            if not t:
                continue
            body = self.text[f['open']:f['close']]
            for m in re.finditer(r'\bthis\.(#?[A-Za-z_$][\w$]*)\s*=(?![=>])\s*(?:new\s+([A-Za-z_$][\w$]*))?', body):
                t.setdefault('extra_fields', [])
                nm = m.group(1).lstrip('#')
                if not any(x['name'] == nm for x in t['extra_fields']):
                    t['extra_fields'].append({'name': nm, 'type': m.group(2) or ''})

    # --------------------------------------------------------------- export
    def member_texts(self, ctx):
        out = []
        for a, b in ctx['members']:
            out.append(self.text[a:b])
        return out

    def export_type(self, ctx):
        lang = self.lang
        tk = ctx.get('tkind', 'class')
        fields, methods = [], []
        segs = self.member_texts(ctx)
        if tk == 'enum':
            raw = self.text[ctx['open'] + 1:ctx.get('close', ctx['open'])]
            out_chars, depth = [], 0
            for ch in raw:
                if ch == '{':
                    depth += 1
                    continue
                if ch == '}':
                    depth = max(0, depth - 1)
                    continue
                if depth == 0:
                    out_chars.append(ch)
            body = ''.join(out_chars)
            if lang in ('java', 'cpp', 'csharp'):
                body = body.split(';')[0]
            for part in split_top(body):
                mm = re.match(r'\s*([A-Za-z_$][\w$]*)\s*(.*)$', part, re.S)
                if mm:
                    rest = norm(mm.group(2))
                    rest = re.sub(r'^=\s*', '= ', rest)
                    fields.append({'name': mm.group(1), 'type': rest})
        else:
            for seg in segs:
                if lang == 'go':
                    parts = seg.split('\n')
                elif lang == 'rust':
                    parts = split_top(seg) if tk != 'trait' else [seg]
                elif lang in ('ts', 'js'):
                    parts = split_top(seg, seps=',' if tk in ('interface', 'type') else '', also_newline=True)
                else:
                    parts = [seg]
                for p in parts:
                    p = norm(p)
                    if not p:
                        continue
                    self.member_to_type(p, tk, fields, methods, ctx)
        for f in ctx.get('extra_fields', []):
            if f and not any(x['name'] == f['name'] for x in fields):
                fields.append(f)
        return {'name': ctx['name'], 'kind': tk, 'line': ctx['line'], 'endLine': self.line_of(ctx.get('close', ctx['open'])),
                'fields': fields, 'methods': methods, 'bases': ctx.get('bases', [])}

    def member_to_type(self, p, tk, fields, methods, ctx):
        lang = self.lang
        if lang == 'go':
            if tk == 'interface':
                mm = re.match(r'^([A-Za-z_]\w*)\s*\((.*)$', p)
                if mm:
                    methods.append({'name': mm.group(1), 'sig': p[len(mm.group(1)):], 'line': 0})
                elif re.match(r'^[\w.]+$', p):
                    ctx.setdefault('bases', []).append(p.split('.')[-1])
                return
            f = self.parse_field_go(p)
            if f:
                fields.append(f)
            elif re.match(r'^\*?[\w.]+$', p):
                ctx.setdefault('bases', []).append(p.lstrip('*').split('.')[-1])
            return
        if lang == 'rust':
            mm = re.search(r'\bfn\s+([A-Za-z_]\w*)', p)
            if mm:
                sig = p[mm.end():]
                sig = re.sub(r'^\s*(<.*?>)?', '', sig)
                methods.append({'name': mm.group(1), 'sig': sig, 'line': 0})
                return
            mm = re.match(r'^(?:pub(?:\s*\([^)]*\))?\s+)?([A-Za-z_]\w*)\s*:\s*(.+)$', p)
            if mm:
                fields.append({'name': mm.group(1), 'type': mm.group(2)})
            return
        if lang in ('ts', 'js'):
            if re.match(r'^(import|export|return|const|let|var|if|for|while|await|throw)\b', p):
                return
            mm = re.match(r'^(?:(?:public|private|protected|static|readonly|declare|override|abstract)\s+)*#?([A-Za-z_$][\w$]*)\??!?\s*:\s*(.+?)\s*(=.*)?$', p)
            if mm:
                fields.append({'name': mm.group(1), 'type': mm.group(2)})
                return
            mm = re.match(r'^(?:(?:public|private|protected|static|readonly|abstract|async)\s+)*([A-Za-z_$][\w$]*)\??\s*(?:<.*?>)?\s*\((.*)\)\s*(?::\s*(.+))?$', p)
            if mm and mm.group(1) not in KEYWORDS:
                methods.append({'name': mm.group(1), 'sig': '(' + mm.group(2) + ')' + (': ' + mm.group(3) if mm.group(3) else ''), 'line': 0})
                return
            mm = re.match(r'^(?:(?:public|private|protected|static|readonly|declare|override)\s+)*#?([A-Za-z_$][\w$]*)\s*=\s*(?:new\s+([A-Za-z_$][\w$]*))?', p)
            if mm:
                fields.append({'name': mm.group(1), 'type': mm.group(2) or ''})
            return
        # C / C++ / Java / C#
        pre_init = re.split(r'(?<![=!<>])=(?!=)', p, maxsplit=1)[0]
        if '(' in pre_init and not re.search(r'\(\s*\*\s*\w+\s*\)', p):
            fn = self.clike_fn(p, ctx, allow_decl_tail=True)
            if fn:
                sig = '(' + fn['params'] + ')' + (' → ' + fn['returns'] if fn['returns'] else '')
                methods.append({'name': fn['name'], 'sig': sig, 'line': 0})
            return
        for f in self.parse_field_clike(p):
            fields.append(f)

    def export_fn(self, f):
        return {'name': f['name'], 'owner': f.get('owner'), 'line': f['line'],
                'endLine': self.line_of(f.get('close', f['open'])),
                'params': norm(f.get('params', '')), 'returns': norm(f.get('returns', '')),
                'calls': f.get('calls', []), 'creates': f.get('creates', []), 'trait': f.get('trait'),
                'selfName': f.get('selfName')}

    def _in_type_group(self, off):
        k = self.text.rfind('type', 0, off)
        if k < 0:
            return False
        seg = self.text[k:off]
        return re.match(r'type\s*\(', seg) is not None and ')' not in seg

    def extra_types(self):
        out = list(getattr(self, 'go_named', []))
        if self.lang == 'rust':
            for m in re.finditer(r'\b(?:pub(?:\s*\([^)]*\))?\s+)?struct\s+([A-Za-z_]\w*)\s*(?:<[^>]*>)?\s*(\(([^)]*)\))?\s*;', self.text):
                fields = []
                if m.group(3):
                    for k, part in enumerate(split_top(m.group(3))):
                        part = re.sub(r'^\s*pub(\s*\([^)]*\))?\s+', '', part).strip()
                        if part:
                            fields.append({'name': str(k), 'type': part})
                out.append({'name': m.group(1), 'kind': 'struct', 'line': self.line_of(m.start()),
                            'endLine': self.line_of(m.end()), 'fields': fields, 'methods': [], 'bases': []})
        return out


# ---------------------------------------------------------------------------
# Project watcher + graph builder + local web server
# ---------------------------------------------------------------------------
import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


UI_HTML = r'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CodeMap</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 16 16%22%3E%3Crect x=%221%22 y=%221%22 width=%226%22 height=%225%22 rx=%221%22 fill=%22%237aa2f7%22/%3E%3Crect x=%229%22 y=%2210%22 width=%226%22 height=%225%22 rx=%221%22 fill=%22%239ece6a%22/%3E%3Cpath d=%22M7 3.5C11 3.5 8 12.5 9 12.5%22 stroke=%22%23bb9af7%22 fill=%22none%22/%3E%3C/svg%3E">
<style>
:root{
  --bg:#14161c; --bg2:#1b1e26; --panel:#1e222b; --line:#2c313c; --text:#d7dae0; --muted:#8a90a0; --faint:#5b6170;
  --frame:#181b22; --frameLine:#343a47; --frameTitle:#222632;
  --node:#232733; --nodeLine:#3a4050; --row:#c9ccd4; --ty:#8fb0d8; --sig:#8a90a0;
  --call:#7aa2f7; --creates:#9ece6a; --param:#e0af68; --returns:#ff9e64; --has:#bb9af7; --extends:#7dcfff;
  --struct:#1f6f68; --class:#304c8c; --enum:#6b3fa0; --iface:#8a6420; --alias:#4a5060; --fn:#2c3242; --module:#3a3a44;
  --new:#9ece6a; --changed:#e0af68; --removed:#f7768e; --sel:#ffd866;
  --mono: ui-monospace, "SF Mono", Menlo, Consolas, "Liberation Mono", monospace;
}
@media (prefers-color-scheme: light){
  :root{
    --bg:#f4f5f8; --bg2:#eceef3; --panel:#ffffff; --line:#d9dce4; --text:#22252c; --muted:#5f6573; --faint:#9aa0ad;
    --frame:#fbfbfd; --frameLine:#c9cdd8; --frameTitle:#eef0f5;
    --node:#ffffff; --nodeLine:#c3c8d4; --row:#2b2f38; --ty:#2f5f9e; --sig:#6b7180;
    --call:#3b6fe0; --creates:#3f9a2c; --param:#b07a12; --returns:#d0661c; --has:#8248d8; --extends:#1590b8;
    --struct:#1f8a80; --class:#3a62b8; --enum:#7d4cc0; --iface:#b07d1c; --alias:#6c7383; --fn:#e8ebf2; --module:#e4e4ea;
    --sel:#d49a00;
  }
}
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:var(--bg);color:var(--text);font:13px/1.4 system-ui,-apple-system,"Segoe UI",sans-serif;overflow:hidden}
button{font:inherit;color:var(--text);background:var(--bg2);border:1px solid var(--line);border-radius:6px;padding:4px 9px;cursor:pointer;white-space:nowrap}
button:hover{border-color:var(--muted)}
button.on{background:color-mix(in srgb,var(--call) 22%,var(--bg2));border-color:var(--call)}
#bar{height:44px;display:flex;align-items:center;gap:10px;padding:0 10px;border-bottom:1px solid var(--line);background:var(--panel);position:relative;z-index:5}
.brand{display:flex;align-items:center;gap:7px;min-width:0}
.brand b{font-size:14px}
#rootName{color:var(--muted);max-width:180px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.dot{width:9px;height:9px;border-radius:50%;background:var(--faint);flex:none}
.dot.live{background:#3fb950;box-shadow:0 0 0 0 #3fb95088;animation:pulse 2s infinite}
.dot.down{background:var(--removed)}
@keyframes pulse{0%{box-shadow:0 0 0 0 #3fb95070}70%{box-shadow:0 0 0 7px #3fb95000}100%{box-shadow:0 0 0 0 #3fb95000}}
.search{position:relative;flex:0 1 260px;min-width:120px}
.search input{width:100%;font:inherit;color:var(--text);background:var(--bg2);border:1px solid var(--line);border-radius:6px;padding:5px 9px;outline:none}
.search input:focus{border-color:var(--call)}
#results{position:absolute;top:32px;left:0;right:0;background:var(--panel);border:1px solid var(--line);border-radius:6px;display:none;max-height:360px;overflow:auto;box-shadow:0 8px 24px #0006}
#results div{padding:5px 9px;cursor:pointer;display:flex;gap:8px;justify-content:space-between}
#results div:hover,#results div.act{background:var(--bg2)}
#results small{color:var(--muted);font-family:var(--mono);font-size:11px}
.chips{display:flex;gap:4px;flex-wrap:nowrap;overflow:hidden}
.chip{display:flex;align-items:center;gap:5px;padding:3px 7px;font-size:12px}
.chip i{display:inline-block;width:16px;height:0;border-top:2px solid currentColor}
.chip.off{opacity:.4}
.chip.off i{border-top-style:dotted}
.tools{display:flex;gap:5px;margin-left:auto}
main{position:absolute;top:44px;left:0;right:0;bottom:0;display:flex}
#stage{position:relative;flex:1;overflow:hidden;cursor:grab}
#stage.panning{cursor:grabbing}
#svgB,#edges,#svg{position:absolute;left:0;top:0;width:100%;height:100%;display:block;user-select:none}
#edges,#svg{pointer-events:none}
#svgB,#svg{transform-origin:0 0;will-change:transform}
#svg .node{pointer-events:auto}
#side{width:340px;flex:none;border-left:1px solid var(--line);background:var(--panel);display:flex;flex-direction:column;min-height:0}
#side.hidden{display:none}
.tabs{display:flex;border-bottom:1px solid var(--line)}
.tabs button{flex:1;border:0;border-radius:0;background:transparent;padding:9px 0;color:var(--muted)}
.tabs button.act{color:var(--text);box-shadow:inset 0 -2px 0 var(--call)}
.tabs .badge{background:var(--call);color:#fff;border-radius:8px;padding:0 5px;font-size:10px;margin-left:3px}
.pane{flex:1;overflow:auto;padding:12px;display:none}
.pane.act{display:block}
.pane h3{margin:14px 0 6px;font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted)}
.pane h3:first-child{margin-top:0}
.sig{font-family:var(--mono);font-size:12px;background:var(--bg2);border:1px solid var(--line);border-radius:6px;padding:8px;word-break:break-word}
.kbadge{display:inline-block;font-size:10px;text-transform:uppercase;letter-spacing:.05em;padding:1px 6px;border-radius:4px;color:#fff;margin-right:6px;vertical-align:2px}
.dname{font-size:16px;font-weight:600;font-family:var(--mono);word-break:break-all}
.loc{color:var(--call);cursor:pointer;font-family:var(--mono);font-size:12px}
.loc:hover{text-decoration:underline}
.list div{font-family:var(--mono);font-size:12px;padding:3px 6px;border-radius:4px;cursor:pointer;display:flex;justify-content:space-between;gap:8px}
.list div:hover{background:var(--bg2)}
.list small{color:var(--muted)}
.list .q{color:var(--param)}
.ext{display:flex;flex-wrap:wrap;gap:4px}
.ext span{font-family:var(--mono);font-size:11px;background:var(--bg2);border:1px solid var(--line);border-radius:4px;padding:1px 5px;color:var(--muted)}
.btnrow{display:flex;gap:6px;flex-wrap:wrap;margin:10px 0}
pre.src{font-family:var(--mono);font-size:11.5px;background:var(--bg2);border:1px solid var(--line);border-radius:6px;padding:8px 0;overflow:auto;margin:0;max-height:420px}
pre.src span.ln{display:inline-block;width:38px;text-align:right;padding-right:10px;color:var(--faint);user-select:none}
.empty{color:var(--muted);padding:20px 4px;line-height:1.6}
.act-item{border-bottom:1px solid var(--line);padding:6px 2px}
.act-item .t{color:var(--faint);font-size:11px;font-family:var(--mono)}
.act-item .f{color:var(--muted);font-size:11px;font-family:var(--mono);margin-left:6px}
.act-item div.m{font-family:var(--mono);font-size:12px;cursor:pointer;padding:1px 0}
.act-item div.m:hover{text-decoration:underline}
.m.add{color:var(--new)} .m.del{color:var(--removed)} .m.chg{color:var(--changed)} .m.err{color:var(--removed)}
.frow{display:flex;align-items:center;gap:6px;padding:4px 4px;border-radius:4px;cursor:pointer;font-family:var(--mono);font-size:12px}
.frow:hover{background:var(--bg2)}
.frow .p{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;direction:rtl;text-align:left}
.frow small{color:var(--muted)}
.lang{font-size:10px;padding:0 4px;border-radius:3px;background:var(--bg2);border:1px solid var(--line);color:var(--muted)}
.frow .e{color:var(--removed)}
#mini{position:absolute;left:10px;bottom:10px;width:220px;height:150px;background:color-mix(in srgb,var(--panel) 88%,transparent);border:1px solid var(--line);border-radius:8px;cursor:crosshair}
#stats{position:absolute;right:10px;bottom:8px;color:var(--muted);font-size:11.5px;background:color-mix(in srgb,var(--panel) 80%,transparent);padding:3px 8px;border-radius:6px;pointer-events:none}
#toast{position:absolute;left:50%;top:12px;transform:translateX(-50%);background:var(--panel);border:1px solid var(--line);padding:7px 12px;border-radius:8px;box-shadow:0 6px 20px #0005;display:none;max-width:80%}
#loading{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:var(--muted);font-size:14px}

/* ---------- SVG ---------- */
.frame .fbox{fill:var(--frame);stroke:var(--frameLine);stroke-width:1.2}
.frame .fhead{fill:var(--frameTitle);cursor:move}
.frame .ftitle{fill:var(--text);font:600 12.5px var(--mono);pointer-events:none}
.frame .fmeta{fill:var(--muted);font:11px var(--mono);pointer-events:none}
.frame .ferr{fill:var(--removed);font:11px var(--mono);pointer-events:none}
.frame.err .fbox{stroke:var(--removed);stroke-dasharray:6 4}
.frame .fbig{display:none;fill:var(--text);font:700 34px var(--mono);pointer-events:none;opacity:.85}
.frame.collapsed .fbox{fill:var(--frameTitle)}
.frame .chint{fill:var(--muted);font:11.5px var(--mono);pointer-events:none}
.node{cursor:pointer}
.node .box{fill:var(--node);stroke:var(--nodeLine);stroke-width:1.2}
.node .head{stroke:none}
.node .stereo{fill:#ffffffb0;font:italic 10.5px var(--mono);text-anchor:middle;pointer-events:none}
.node .title{fill:#fff;font:700 13px var(--mono);text-anchor:middle;pointer-events:none}
.node.fn .stereo,.node.module .stereo{fill:var(--muted)}
.node.fn .title,.node.module .title{fill:var(--text)}
.node .row{fill:var(--row);font:12px var(--mono);pointer-events:none}
.node .row .ty{fill:var(--ty)} .node .row .sg{fill:var(--sig)}
.node .row.more{fill:var(--muted);font-style:italic}
.node .sep{stroke:var(--nodeLine)}
.node .rowbg{fill:transparent}
.node .mrow:hover .rowbg{fill:color-mix(in srgb,var(--call) 18%,transparent)}
.node .mrow.hlrow .rowbg{fill:color-mix(in srgb,var(--sel) 24%,transparent)}
.node.t-struct .head{fill:var(--struct)} .node.t-class .head{fill:var(--class)} .node.t-record .head{fill:var(--struct)}
.node.t-enum .head{fill:var(--enum)} .node.t-interface .head,.node.t-trait .head{fill:var(--iface)}
.node.t-type .head,.node.t-union .head{fill:var(--alias)}
.node.fn .head{fill:var(--fn)} .node.module .head{fill:var(--module)}
.node.fn .accent{fill:var(--call)} .node.module .accent{fill:var(--muted)}
.node.iso .box{stroke-dasharray:5 4;stroke:var(--faint)}
.node.iso{opacity:.6}
.node .isotag{fill:var(--faint);font:10px var(--mono);pointer-events:none}
.node.sel .box{stroke:var(--sel);stroke-width:2.5}
#stage.focus .node:not(.hl){opacity:.13}
#stage.focus .frame:not(.hl) .fbox{opacity:.5}
.node.traced .box{stroke:var(--sel);stroke-width:2.2;animation:tpop .5s ease-out both}
@keyframes tpop{0%{stroke-width:6}100%{stroke-width:2.2}}
.node.is-new .box{animation:glowNew 3.5s ease-out}
.node.is-changed .box{animation:glowChg 3.5s ease-out}
.mrow.is-new .rowbg{animation:rowNew 3.5s ease-out}
@keyframes glowNew{0%{stroke:var(--new);stroke-width:5}100%{stroke-width:1.2}}
@keyframes glowChg{0%{stroke:var(--changed);stroke-width:5}100%{stroke-width:1.2}}
@keyframes rowNew{0%{fill:color-mix(in srgb,var(--new) 45%,transparent)}100%{fill:transparent}}
.ghost{animation:fadeOut 2.6s ease-in forwards;pointer-events:none}
.ghost rect{fill:none;stroke:var(--removed);stroke-width:2;stroke-dasharray:6 4}
.ghost text{fill:var(--removed);font:12px var(--mono)}
@keyframes fadeOut{0%{opacity:1}100%{opacity:0}}
#stage.lod .row,#stage.lod .stereo,#stage.lod .isotag,#stage.lod .sep{display:none}
#stage.lod2 .title,#stage.lod2 .ftitle,#stage.lod2 .fmeta,#stage.lod2 .ferr,#stage.lod2 .chint{display:none}
#stage.lod2 .frame .fbig{display:block}
#stage.lod2 .frame{cursor:zoom-in}
@media (max-width: 860px){
  .chips{display:none}
  #side{position:absolute;right:0;top:0;bottom:0;z-index:4;box-shadow:-8px 0 24px #0005}
  #btnRelayout{display:none}
}
@media (max-width: 620px){ .tools button.opt{display:none} #rootName{display:none} }
</style>
</head>
<body>
<header id="bar">
  <div class="brand"><span id="live" class="dot" title="connection"></span><b>CodeMap</b><span id="rootName"></span></div>
  <div class="search"><input id="q" placeholder="Search…  ( / )" autocomplete="off" spellcheck="false"><div id="results"></div></div>
  <div class="chips" id="chips"></div>
  <div class="tools">
    <button id="btnFit" title="Fit whole codebase (F)">Fit</button>
    <button id="btnCollapse" class="opt" title="Collapse / expand every file box">Collapse all</button>
    <button id="btnIso" class="opt" title="Hide functions & types with no connections">Hide unconnected</button>
    <button id="btnFollow" class="on opt" title="Jump to code you just edited">Follow edits</button>
    <button id="btnRelayout" title="Throw away dragged positions and lay out again">Re-layout</button>
    <button id="btnSide" title="Show / hide side panel">☰</button>
  </div>
</header>
<main>
  <div id="stage">
    <svg id="svgB" xmlns="http://www.w3.org/2000/svg"><g id="vpB"><g id="gFrames"></g></g></svg>
    <canvas id="edges"></canvas>
    <svg id="svg" xmlns="http://www.w3.org/2000/svg"><defs id="defs"></defs><g id="vp"><g id="gNodes"></g><g id="gGhost"></g></g></svg>
    <canvas id="mini"></canvas>
    <div id="stats"></div>
    <div id="toast"></div>
    <div id="loading">Connecting to CodeMap server…</div>
  </div>
  <aside id="side">
    <div class="tabs"><button data-tab="details" class="act">Details</button><button data-tab="activity">Live edits <span id="actBadge" class="badge" style="display:none">0</span></button><button data-tab="files">Files</button></div>
    <div class="pane act" id="p-details"><div class="empty">Click any function, method, struct or class to see what it calls, what calls it, its fields and its source.<br><br><b>Mouse:</b> drag background to pan · wheel to zoom · drag a box header to move it · drag a file's title bar to move the file · double-click a box to open it in VS Code · double-click a file title to collapse it.<br><br><b>Keys:</b> <code>/</code> search · <code>F</code> fit · <code>Esc</code> clear.</div></div>
    <div class="pane" id="p-activity"><div class="empty" id="actEmpty">Edit and save a file in your project. Every function, call, struct and field you add or remove shows up here and flashes on the diagram.</div><div id="actList"></div></div>
    <div class="pane" id="p-files"></div>
  </aside>
</main>
<script>
'use strict';
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const svg = $('#svg'), svgB = $('#svgB'), vp = $('#vp'), vpB = $('#vpB'), stage = $('#stage');

// ---------------- constants ----------------
const ROW = 18, HEAD = 40, PADX = 12, GAPX = 80, GAPY = 26, FPAD = 26, FTITLE = 32, MAXCOLH = 980;
const MAXFIELDS = 14, MAXMETHODS = 28;
const KINDS = [
  ['call', 'calls'], ['creates', 'creates'], ['param', 'param type'], ['returns', 'returns'],
  ['has', 'field / has-a'], ['extends', 'inherits / implements']];
const CW = (() => { const c = document.createElement('canvas').getContext('2d'); c.font = '12px ui-monospace, "SF Mono", Menlo, Consolas, "Liberation Mono", monospace'; return c.measureText('MMMMMMMMMM').width / 10; })();

// ---------------- state ----------------
let G = null;                    // graph from server
const N = new Map();             // id -> node
let byFile = new Map();          // file -> top-level items
let edgesOf = new Map();         // top id -> [edge]
let iso = new Set();             // unconnected top ids
let geom = new Map();            // top id -> {x,y,w,h,rows,frows,collapsed}
let frames = new Map();          // file -> {x,y,w,h,rel:{id:{x,y}}}
let F = {call: true, creates: true, param: true, returns: true, has: true, extends: true};
let hideIso = false, follow = true;
let view = {x: 30, y: 30, k: 1};
let sel = null, hover = null, trace = null;
let lastEdgePaths = new Map();   // edge key -> d (for ghosts)
let actCount = 0;
let L = {frames: {}, offsets: {}, collapsed: {}};
let layoutKey = null;

// ---------------- helpers ----------------
const topOf = id => { const n = N.get(id); return n && n.owner && N.has(n.owner) ? n.owner : id; };
const short = (s, n) => (s = String(s ?? '')).length > n ? s.slice(0, Math.max(1, n - 1)) + '…' : s;
const dirname = p => p.includes('/') ? p.slice(0, p.lastIndexOf('/')) : '';
const basename = p => p.slice(p.lastIndexOf('/') + 1);
const label = n => n.kind === 'type' ? n.name : (n.ownerName ? n.ownerName + '.' : '') + n.name;
const tkindLabel = n => n.kind === 'type' ? n.tkind : n.kind === 'module' ? 'module' : (n.owner || n.ownerName ? 'method' : 'function');
const kindColor = n => {
  const v = n.kind === 'fn' ? '--call' : n.kind === 'module' ? '--muted' :
    ({struct: '--struct', class: '--class', enum: '--enum', interface: '--iface', trait: '--iface', type: '--alias', union: '--alias', record: '--struct'})[n.tkind] || '--class';
  return getComputedStyle(document.documentElement).getPropertyValue(v);
};
function toast(msg, ms = 3200) { const t = $('#toast'); t.textContent = msg; t.style.display = 'block'; clearTimeout(toast.h); toast.h = setTimeout(() => t.style.display = 'none', ms); }
function saveLayout() { clearTimeout(saveLayout.h); saveLayout.h = setTimeout(() => { try { localStorage.setItem(layoutKey, JSON.stringify(L)); } catch (e) {} }, 300); }
function loadLayout() { try { const s = localStorage.getItem(layoutKey); if (s) { const o = JSON.parse(s); L = {frames: o.frames || {}, offsets: o.offsets || {}, collapsed: o.collapsed || {}}; } } catch (e) {} }

// ---------------- markers ----------------
(function makeDefs() {
  let d = '';
  for (const [k] of KINDS) {
    const col = `var(--${k})`;
    if (k === 'extends') d += `<marker id="m-${k}" viewBox="0 0 12 12" refX="11" refY="6" markerWidth="13" markerHeight="13" orient="auto-start-reverse" markerUnits="userSpaceOnUse"><path d="M1,1 L11,6 L1,11 Z" fill="var(--bg)" stroke="${col}" stroke-width="1.4"/></marker>`;
    else d += `<marker id="m-${k}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="9" markerHeight="9" orient="auto-start-reverse" markerUnits="userSpaceOnUse"><path d="M0,0 L10,5 L0,10 Z" fill="${col}"/></marker>`;
  }
  d += `<marker id="m-diamond" viewBox="0 0 14 10" refX="1" refY="5" markerWidth="14" markerHeight="10" orient="auto" markerUnits="userSpaceOnUse"><path d="M1,5 L7,1 L13,5 L7,9 Z" fill="var(--has)"/></marker>`;
  $('#defs').innerHTML = d;
  $('#chips').innerHTML = KINDS.map(([k, t]) => `<button class="chip" data-k="${k}" style="color:var(--${k})" title="show/hide ${t} lines"><i></i><span style="color:var(--text)">${t}</span></button>`).join('');
})();

// ---------------- indexing ----------------
function index() {
  N.clear(); byFile = new Map(); edgesOf = new Map(); iso = new Set();
  for (const f of G.files) byFile.set(f.path, []);
  for (const n of G.nodes) N.set(n.id, n);
  for (const n of G.nodes) {
    if (n.kind === 'fn' && n.owner && N.has(n.owner)) continue;
    if (!byFile.has(n.file)) byFile.set(n.file, []);
    byFile.get(n.file).push(n);
  }
  for (const e of G.edges) {
    const a = topOf(e.from), b = topOf(e.to);
    for (const t of new Set([a, b])) { if (!edgesOf.has(t)) edgesOf.set(t, []); edgesOf.get(t).push(e); }
  }
  for (const items of byFile.values()) for (const n of items) {
    const es = edgesOf.get(n.id) || [];
    if (!es.some(e => topOf(e.from) !== topOf(e.to))) iso.add(n.id);
  }
}

// ---------------- measuring ----------------
function measure(n) {
  if (n.kind === 'type') {
    const fields = n.fields.slice(0, MAXFIELDS), methods = n.methods.slice(0, MAXMETHODS);
    let maxc = Math.max(n.name.length * 1.1 + 2, n.tkind.length + 4);
    for (const f of fields) maxc = Math.max(maxc, f.name.length + (f.type ? f.type.length + 2 : 0));
    for (const m of methods) maxc = Math.max(maxc, m.name.length + (m.sig || '').length);
    const w = Math.min(440, Math.max(170, maxc * CW + PADX * 2 + 6));
    let y = HEAD + 4; const rows = {}, frows = {};
    for (const f of fields) { frows[f.name] = y + ROW / 2; y += ROW; }
    if (n.fields.length > MAXFIELDS) y += ROW;
    if (n.fields.length || n.tkind === 'struct') y += 8;
    for (const m of methods) { if (m.fn) rows[m.fn] = y + ROW / 2; y += ROW; }
    if (n.methods.length > MAXMETHODS) y += ROW;
    return {w, h: Math.max(y + 6, HEAD + 14), rows, frows};
  }
  if (n.kind === 'module') return {w: 190, h: HEAD + ROW + 8, rows: {}, frows: {}};
  const p = '(' + (n.params || '') + ')', r = n.returns ? '→ ' + n.returns : '';
  const maxc = Math.max(n.name.length * 1.1 + 2, Math.min(p.length, 48), Math.min(r.length, 48), 12);
  const w = Math.min(420, Math.max(150, maxc * CW + PADX * 2 + 8));
  return {w, h: HEAD + ROW * (r ? 2 : 1) + 10, rows: {}, frows: {}};
}

// ---------------- layout ----------------
function visibleItems(file) { return (byFile.get(file) || []).filter(n => !(hideIso && iso.has(n.id))); }

function layoutFile(file) {
  const items = visibleItems(file).slice().sort((a, b) => a.line - b.line);
  const fr = {w: 0, h: 0, rel: {}, sizes: {}, count: items.length};
  const collapsed = !!L.collapsed[file];
  const meta = fileMeta(file);
  if (collapsed || !items.length) {
    fr.w = Math.max(240, file.length * 7.6 + 40, meta.length * 6.8 + 40);
    fr.h = items.length ? 74 : 60;
    fr.collapsed = collapsed && items.length > 0;
    for (const n of items) fr.sizes[n.id] = measure(n);
    return fr;
  }
  const idx = new Map(items.map((n, i) => [n.id, i]));
  const ed = [];
  for (const n of items) for (const e of edgesOf.get(n.id) || []) {
    const a = idx.get(topOf(e.from)), b = idx.get(topOf(e.to));
    if (a !== undefined && b !== undefined && a !== b && topOf(e.from) === n.id) ed.push([a, b]);
  }
  const layer = new Array(items.length).fill(0);
  for (let it = 0; it < Math.min(items.length + 1, 14); it++) {
    let ch = false;
    for (const [a, b] of ed) if (layer[b] < layer[a] + 1 && layer[a] < 5) { layer[b] = layer[a] + 1; ch = true; }
    if (!ch) break;
  }
  const cols = [];
  items.forEach((n, i) => { (cols[layer[i]] = cols[layer[i]] || []).push(n); });
  let area = 0;
  for (const n of items) { const s = measure(n); fr.sizes[n.id] = s; area += (s.w + GAPX) * (s.h + GAPY); }
  const colH = Math.max(MAXCOLH, Math.sqrt(area) * 1.05);
  let x = FPAD;
  for (const col of cols) {
    if (!col) continue;
    let y = FTITLE + FPAD, cw = 0;
    for (const n of col) {
      const s = fr.sizes[n.id];
      if (y + s.h > colH && y > FTITLE + FPAD) { x += cw + GAPX * 0.6; y = FTITLE + FPAD; cw = 0; }
      fr.rel[n.id] = {x, y}; y += s.h + GAPY; cw = Math.max(cw, s.w);
    }
    x += cw + GAPX;
  }
  let maxX = Math.max(260, file.length * 7.6 + 40, meta.length * 6.8 + 60), maxY = FTITLE + 40;
  for (const n of items) {
    const o = L.offsets[n.id]; if (o) fr.rel[n.id] = {x: Math.max(FPAD / 2, o.x), y: Math.max(FTITLE + 6, o.y)};
    const r = fr.rel[n.id], s = fr.sizes[n.id];
    maxX = Math.max(maxX, r.x + s.w + FPAD); maxY = Math.max(maxY, r.y + s.h + FPAD);
  }
  fr.w = maxX; fr.h = maxY;
  return fr;
}

function fileMeta(file) {
  const items = byFile.get(file) || [];
  let nf = 0, nt = 0;
  for (const n of items) { if (n.kind === 'type') { nt++; nf += n.methods.filter(m => m.fn).length; } else if (n.kind === 'fn') nf++; }
  return `${nf} fn · ${nt} type${nt === 1 ? '' : 's'}`;
}

function layoutAll(opts = {}) {
  frames = new Map();
  const files = G.files.map(f => f.path).filter(p => !(hideIso && !visibleItems(p).length));
  for (const p of files) frames.set(p, layoutFile(p));
  const missing = files.filter(p => !L.frames[p]);
  if (missing.length === files.length) {
    let area = 0; for (const fr of frames.values()) area += (fr.w + 60) * (fr.h + 60);
    const rowW = Math.max(1700, Math.sqrt(area) * 1.6);
    let x = 0, y = 0, rowH = 0;
    for (const p of files) {
      const fr = frames.get(p);
      if (x > 0 && x + fr.w > rowW) { x = 0; y += rowH + 60; rowH = 0; }
      L.frames[p] = {x, y}; x += fr.w + 60; rowH = Math.max(rowH, fr.h);
    }
  } else if (missing.length) {
    let maxY = 0;
    for (const p of files) if (L.frames[p]) maxY = Math.max(maxY, L.frames[p].y + frames.get(p).h);
    let x = 0;
    for (const p of missing) { L.frames[p] = {x, y: maxY + 80}; x += frames.get(p).w + 60; }
  }
  for (const p of files) Object.assign(frames.get(p), L.frames[p]);
  resolveOverlaps(opts.pinned);
  geom = new Map();
  for (const [p, fr] of frames) {
    for (const n of visibleItems(p)) {
      const s = fr.sizes[n.id];
      if (fr.collapsed) { geom.set(n.id, {x: fr.x, y: fr.y, w: fr.w, h: fr.h, rows: {}, frows: {}, collapsed: true, file: p}); continue; }
      const r = fr.rel[n.id]; if (!r) continue;
      geom.set(n.id, {x: fr.x + r.x, y: fr.y + r.y, w: s.w, h: s.h, rows: s.rows, frows: s.frows, file: p});
    }
  }
  buildEdges();
  saveLayout();
}

function resolveOverlaps(pinned) {
  const arr = [...frames.entries()];
  const G2 = 40;
  for (let pass = 0; pass < 60; pass++) {
    let moved = false;
    arr.sort((a, b) => (a[0] === pinned ? -1 : b[0] === pinned ? 1 : (a[1].y - b[1].y) || (a[1].x - b[1].x)));
    for (let i = 0; i < arr.length; i++) for (let j = i + 1; j < arr.length; j++) {
      const A = arr[i][1], B = arr[j][1];
      if (A.x < B.x + B.w + G2 && B.x < A.x + A.w + G2 && A.y < B.y + B.h + G2 && B.y < A.y + A.h + G2) {
        const pushR = A.x + A.w + G2 - B.x, pushD = A.y + A.h + G2 - B.y;
        if (pushR < pushD) B.x += pushR; else B.y += pushD;
        L.frames[arr[j][0]] = {x: B.x, y: B.y}; moved = true;
      }
    }
    if (!moved) break;
  }
}

// ---------------- anchors & paths ----------------
function anchor(id, side, e) {
  const top = topOf(id), g = geom.get(top);
  if (!g) return null;
  let y;
  if (g.collapsed) y = g.y + g.h / 2;
  else if (top !== id && g.rows[id] != null) y = g.y + g.rows[id];
  else if (e && e.kind === 'has' && side === 'out' && g.frows[e.label] != null) y = g.y + g.frows[e.label];
  else y = g.y + Math.min(g.h / 2, HEAD / 2 + 2);
  return {x: side === 'out' ? g.x + g.w : g.x, y, g};
}
function curve(a, b, self) {
  if (self) return {a, c1: {x: a.x + 46, y: a.y - 6}, c2: {x: a.x + 46, y: a.y + 26}, b: {x: a.x + 2, y: a.y + 14}};
  const dx = b.x - a.x;
  const c = dx > 40 ? Math.max(36, dx * 0.45) : 70 + Math.min(260, Math.abs(b.y - a.y) * 0.25 + Math.abs(dx) * 0.2);
  return {a, c1: {x: a.x + c, y: a.y}, c2: {x: b.x - c, y: b.y}, b};
}
const curveD = c => `M${c.a.x},${c.a.y} C${c.c1.x},${c.c1.y} ${c.c2.x},${c.c2.y} ${c.b.x},${c.b.y}`;
function curveBB(c, pad = 12) {
  const xs = [c.a.x, c.c1.x, c.c2.x, c.b.x], ys = [c.a.y, c.c1.y, c.c2.y, c.b.y];
  return [Math.min(...xs) - pad, Math.min(...ys) - pad, Math.max(...xs) + pad, Math.max(...ys) + pad];
}

// ---------------- render ----------------
// ---------------- edges: every drawable edge, computed once per layout ----------------
let renderedEdges = [];   // [{e, d, ta, tb, bb:[x0,y0,x1,y1], lab}]
let fileEdges = [];       // overview mode: one line per pair of connected files
const lodLevel = k => k < 0.2 ? 2 : k < 0.45 ? 1 : 0;
const hit = (a, b) => a[0] < b[2] && a[2] > b[0] && a[1] < b[3] && a[3] > b[1];
const VERB = {call: 'calls', creates: 'creates', param: 'takes param', returns: 'returns', has: 'has field', extends: 'extends / implements'};
function buildEdges() {
  renderedEdges = [];
  const seen = new Set(), fe = new Map();
  for (const e of G.edges) {
    if (!F[e.kind]) continue;
    const ta = topOf(e.from), tb = topOf(e.to);
    const ga = geom.get(ta), gb = geom.get(tb);
    if (!ga || !gb) continue;
    if (ga.file !== gb.file) {
      const k = ga.file + '\n' + gb.file;
      const o = fe.get(k) || {a: ga.file, b: gb.file, count: 0, kinds: {}};
      o.count++; o.kinds[e.kind] = (o.kinds[e.kind] || 0) + 1; fe.set(k, o);
    }
    if (ga.collapsed && gb.collapsed && ga.file === gb.file) continue;
    const key = (ga.collapsed || gb.collapsed) ? `${e.kind}|${ga.collapsed ? ga.file : e.from}|${gb.collapsed ? gb.file : e.to}` : e.id;
    if (seen.has(key)) continue; seen.add(key);
    const self = e.from === e.to;
    const a = anchor(e.from, 'out', e);
    let b = anchor(e.to, 'in', e);
    if (!a || !b) continue;
    let cv;
    if (ta === tb && !self && !ga.collapsed) {
      // call between two methods of the same class: bracket loop on the right edge
      b = anchor(e.to, 'out', e);
      const bulge = 34 + Math.min(80, Math.abs(b.y - a.y) * 0.18);
      cv = {a, c1: {x: a.x + bulge, y: a.y}, c2: {x: b.x + bulge, y: b.y}, b: {x: b.x + 2, y: b.y}};
    } else cv = curve(a, b, self);
    const lab = (e.kind !== 'call' && e.kind !== 'has' && !ga.collapsed && !gb.collapsed && Math.abs(b.x - a.x) > 140) ? {x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 - 5} : null;
    renderedEdges.push({e, kind: e.kind, ...cv, d: curveD(cv), ta, tb, bb: curveBB(cv), lab});
  }
  fileEdges = [];
  for (const o of fe.values()) {
    const A = frames.get(o.a), B = frames.get(o.b); if (!A || !B) continue;
    const a = {x: A.x + A.w, y: A.y + A.h / 2}, b = {x: B.x, y: B.y + B.h / 2};
    const kind = Object.entries(o.kinds).sort((p, q) => q[1] - p[1])[0][0];
    const cv = curve(a, b, false);
    fileEdges.push({...o, kind, ...cv, d: curveD(cv), bb: curveBB(cv)});
  }
}

// ---------------- render (only what is on screen) ----------------
let lastR = null, renderQueued = false;
function viewRect(m) {
  const W = stage.clientWidth, H = stage.clientHeight, w = W / view.k, h = H / view.k, x0 = -view.x / view.k, y0 = -view.y / view.k;
  return [x0 - w * m, y0 - h * m, x0 + w * (1 + m), y0 + h * (1 + m)];
}
function scheduleRender() { if (renderQueued) return; renderQueued = true; requestAnimationFrame(() => { renderQueued = false; render(); }); }
function render() {
  if (!G) return;
  const lod = lodLevel(view.k), vr = viewRect(lod === 0 ? 0.6 : lod === 1 ? 0.3 : 0.1);
  lastR = {vr, k: view.k, lod};
  let fh = '', nh = '', eh = '';
  const fileInfo = new Map(G.files.map(f => [f.path, f]));
  for (const [p, fr] of frames) {
    if (!hit([fr.x, fr.y, fr.x + fr.w, fr.y + fr.h], vr)) continue;
    const fmeta = fileInfo.get(p), err = fmeta && fmeta.error;
    let over = '';
    if (lod === 2 && !fr.collapsed) {
      let pt = '', pf = '';
      for (const n of visibleItems(p)) {
        const g = geom.get(n.id); if (!g) continue;
        const r = `M${g.x - fr.x},${g.y - fr.y}h${g.w}v${g.h}h${-g.w}z`;
        if (n.kind === 'type') pt += r; else pf += r;
      }
      over = `<path d="${pt}" fill="var(--class)" opacity=".8"/><path d="${pf}" fill="var(--nodeLine)"/>`;
    }
    fh += `<g class="frame${fr.collapsed ? ' collapsed' : ''}${err ? ' err' : ''}" data-file="${esc(p)}" transform="translate(${fr.x},${fr.y})">
      <rect class="fbox" width="${fr.w}" height="${fr.h}" rx="10"/>
      <path class="fhead" d="M0,10 a10,10 0 0 1 10,-10 h${fr.w - 20} a10,10 0 0 1 10,10 v${FTITLE - 10} h-${fr.w} z"/>
      <text class="ftitle" x="12" y="20">${esc(short(p, Math.floor((fr.w - 24) / 7.6)))}</text>
      <text class="fmeta" x="${fr.w - 12}" y="${FTITLE + 16}" text-anchor="end">${esc(fileMeta(p))}${fmeta ? ' · ' + fmeta.lang : ''}</text>
      ${err ? `<text class="ferr" x="12" y="${fr.h - 9}">⚠ line ${err.line}: ${esc(short(err.msg, 40))} — showing last good version</text>` : ''}
      ${fr.collapsed ? `<text class="chint" x="12" y="${FTITLE + 34}">double-click title to expand</text>` : ''}
      ${!fr.count && !fr.collapsed ? `<text class="chint" x="12" y="${FTITLE + 18}">no functions or types</text>` : ''}
      ${over}<text class="fbig" x="${fr.w / 2}" y="${Math.min(fr.h / 2 + 12, 70)}" text-anchor="middle">${esc(short(basename(p), 22))}</text>
    </g>`;
    if (fr.collapsed || lod === 2) continue;
    for (const n of visibleItems(p)) {
      const g = geom.get(n.id);
      if (g && hit([g.x, g.y, g.x + g.w, g.y + g.h + 14], vr)) nh += nodeSVG(n, lod === 1);
    }
  }
  $('#gFrames').innerHTML = fh;
  $('#gNodes').innerHTML = nh;
  applyView(true);
  applyFocus();
  stats();
}

function nodeSVG(n, compact) {
  const g = geom.get(n.id); if (!g) return '';
  const {x, y, w, h} = g;
  const cls = n.kind === 'type' ? `node t-${n.tkind}` : `node ${n.kind}`;
  const maxc = Math.floor((w - PADX * 2) / CW);
  let s = `<g class="${cls}${iso.has(n.id) ? ' iso' : ''}${sel && topOf(sel) === n.id ? ' sel' : ''}" data-id="${esc(n.id)}" transform="translate(${x},${y})">`;
  s += `<rect class="box" width="${w}" height="${h}" rx="7"/>`;
  s += `<path class="head" d="M0,7 a7,7 0 0 1 7,-7 h${w - 14} a7,7 0 0 1 7,7 v${HEAD - 7} h-${w} z"/>`;
  if (compact) {
    const t = n.kind === 'module' ? 'top-level code' : n.name;
    return s + `<text class="title" x="${w / 2}" y="27" style="font-size:${Math.min(26, Math.max(13, w / Math.max(4, t.length) * 1.5)).toFixed(0)}px">${esc(short(t, maxc))}</text></g>`;
  }
  if (n.kind === 'type') {
    s += `<text class="stereo" x="${w / 2}" y="15">«${esc(n.tkind)}»</text><text class="title" x="${w / 2}" y="32">${esc(short(n.name, maxc))}</text>`;
    let yy = HEAD + 4;
    for (const f of n.fields.slice(0, MAXFIELDS)) {
      const nm = f.name, ty = f.type ? (n.tkind === 'enum' ? ' ' + f.type : ': ' + f.type) : '';
      const room = Math.max(4, maxc - nm.length);
      s += `<text class="row" x="${PADX}" y="${yy + 13}">${esc(nm)}<tspan class="ty">${esc(short(ty, room))}</tspan></text>`;
      yy += ROW;
    }
    if (n.fields.length > MAXFIELDS) { s += `<text class="row more" x="${PADX}" y="${yy + 13}">+ ${n.fields.length - MAXFIELDS} more fields</text>`; yy += ROW; }
    if (n.fields.length || n.tkind === 'struct') { s += `<line class="sep" x1="0" x2="${w}" y1="${yy + 4}" y2="${yy + 4}"/>`; yy += 8; }
    for (const m of n.methods.slice(0, MAXMETHODS)) {
      const room = Math.max(4, maxc - m.name.length);
      const fnn = m.fn && N.get(m.fn);
      const hl = sel && m.fn === sel ? ' hlrow' : '';
      s += `<g class="mrow${hl}"${m.fn ? ` data-id="${esc(m.fn)}"` : ''}><rect class="rowbg" x="2" y="${yy}" width="${w - 4}" height="${ROW}" rx="3"/>`;
      s += `<text class="row" x="${PADX}" y="${yy + 13}"${fnn ? '' : ' opacity=".55"'}>${esc(m.name)}<tspan class="sg">${esc(short(m.sig, room))}</tspan></text></g>`;
      yy += ROW;
    }
    if (n.methods.length > MAXMETHODS) s += `<text class="row more" x="${PADX}" y="${yy + 13}">+ ${n.methods.length - MAXMETHODS} more methods</text>`;
  } else if (n.kind === 'module') {
    s += `<rect class="accent" x="0" y="8" width="3" height="${HEAD - 16}"/>`;
    s += `<text class="stereo" x="${w / 2}" y="15">«module»</text><text class="title" x="${w / 2}" y="32">top-level code</text>`;
    const nc = (edgesOf.get(n.id) || []).filter(e => e.from === n.id).length;
    s += `<text class="row" x="${PADX}" y="${HEAD + 15}">runs ${nc} call${nc === 1 ? '' : 's'} on load</text>`;
  } else {
    s += `<rect class="accent" x="0" y="8" width="3" height="${HEAD - 16}"/>`;
    s += `<text class="stereo" x="${w / 2}" y="15">«${n.ownerName ? esc(short(n.ownerName, 20)) + '::method' : 'function'}»</text><text class="title" x="${w / 2}" y="32">${esc(short(n.name, maxc))}</text>`;
    s += `<text class="row" x="${PADX}" y="${HEAD + 15}"><tspan class="sg">(</tspan>${esc(short(n.params || '', maxc - 2))}<tspan class="sg">)</tspan></text>`;
    if (n.returns) s += `<text class="row" x="${PADX}" y="${HEAD + 15 + ROW}"><tspan class="sg">→ </tspan><tspan class="ty">${esc(short(n.returns, maxc - 2))}</tspan></text>`;
  }
  if (iso.has(n.id)) s += `<text class="isotag" x="${w}" y="${h + 12}" text-anchor="end">not connected</text>`;
  return s + '</g>';
}

// ---------------- focus / hover / trace ----------------
function neighbors(id) {
  const top = topOf(id), nodes = new Set([top]), edges = new Set();
  renderedEdges.forEach((r, i) => {
    const e = r.e;
    const match = top === id ? (r.ta === top || r.tb === top) : (e.from === id || e.to === id);
    if (match) { edges.add(i); nodes.add(r.ta); nodes.add(r.tb); }
  });
  return {nodes, edges};
}
function applyFocus() {
  stage.querySelectorAll('.hl').forEach(el => el.classList.remove('hl'));
  stage.querySelectorAll('.traced').forEach(el => { el.classList.remove('traced'); el.style.animationDelay = ''; });
  let set = null;
  if (trace) set = trace;
  else if (hover) set = neighbors(hover);
  else if (sel && N.has(sel)) set = neighbors(sel);
  focusSet = set && lastR && lastR.lod < 2 ? set : null;
  stage.classList.toggle('focus', !!focusSet);
  requestEdges();
  if (!set) return;
  const files = new Set();
  for (const id of set.nodes) {
    const el = $('#gNodes').querySelector(`.node[data-id="${CSS.escape(id)}"]`);
    if (el) { el.classList.add('hl'); if (trace && trace.depth.has(id)) { el.classList.add('traced'); el.style.animationDelay = (trace.depth.get(id) * 0.45) + 's'; } }
    const g = geom.get(id); if (g) files.add(g.file);
  }
  for (const f of files) { const fr = $('#gFrames').querySelector(`.frame[data-file="${CSS.escape(f)}"]`); if (fr) fr.classList.add('hl'); }
}
function startTrace(id, dir) {
  const depth = new Map([[topOf(id), 0]]), edges = new Set(), nodes = new Set([topOf(id)]);
  let frontier = new Set([id]); const seenFn = new Set([id]);
  for (let d = 1; d <= 8 && frontier.size; d++) {
    const next = new Set();
    renderedEdges.forEach((r, i) => {
      const e = r.e; if (e.kind !== 'call' && e.kind !== 'creates') return;
      const from = dir === 'down' ? e.from : e.to, to = dir === 'down' ? e.to : e.from;
      if (frontier.has(from)) {
        edges.add(i); nodes.add(topOf(to));
        if (!depth.has(topOf(to))) depth.set(topOf(to), d);
        if (!seenFn.has(to)) { seenFn.add(to); next.add(to); }
      }
    });
    frontier = next;
  }
  trace = {nodes, edges, depth};
  applyFocus();
  toast(`${dir === 'down' ? 'Everything ' + label(N.get(id)) + ' runs' : 'Everything that leads to ' + label(N.get(id))}: ${nodes.size - 1} item(s) highlighted. Esc to stop.`);
}

// ---------------- canvas edge drawing ----------------
const ecv = $('#edges'), ectx = ecv.getContext('2d');
let COL = {}, focusSet = null, edgeRaf = 0;
const edgeFx = new Map(); let ghostEdges = [];
const DASH = {creates: [7, 4], param: [2, 4], returns: [2, 4]};
function readColors() {
  const cs = getComputedStyle(document.documentElement);
  for (const k of ['call', 'creates', 'param', 'returns', 'has', 'extends', 'removed', 'bg', 'muted', 'frame']) COL[k] = cs.getPropertyValue('--' + k).trim();
}
readColors();
matchMedia('(prefers-color-scheme: light)').addEventListener('change', () => { readColors(); requestEdges(); });
function requestEdges() { if (edgeRaf) return; edgeRaf = requestAnimationFrame(t => { edgeRaf = 0; drawEdges(t); }); }
function curveLen(r) {
  let L = 0, px = r.a.x, py = r.a.y;
  for (let i = 1; i <= 24; i++) {
    const t = i / 24, u = 1 - t;
    const x = u * u * u * r.a.x + 3 * u * u * t * r.c1.x + 3 * u * t * t * r.c2.x + t * t * t * r.b.x;
    const y = u * u * u * r.a.y + 3 * u * u * t * r.c1.y + 3 * u * t * t * r.c2.y + t * t * t * r.b.y;
    L += Math.hypot(x - px, y - py); px = x; py = y;
  }
  return L;
}
function arrowHead(r, kind, size) {
  const ang = Math.atan2(r.b.y - r.c2.y, r.b.x - r.c2.x);
  const c = ectx;
  c.save(); c.translate(r.b.x, r.b.y); c.rotate(ang);
  c.beginPath();
  if (kind === 'extends') { c.moveTo(0, 0); c.lineTo(-size * 1.25, -size * 0.6); c.lineTo(-size * 1.25, size * 0.6); c.closePath(); c.fillStyle = COL.bg; c.fill(); c.lineWidth = Math.max(1.3, size / 7); c.stroke(); }
  else { c.moveTo(0, 0); c.lineTo(-size, -size * 0.5); c.lineTo(-size, size * 0.5); c.closePath(); c.fill(); }
  c.restore();
  if (kind === 'has') {
    const a2 = Math.atan2(r.c1.y - r.a.y, r.c1.x - r.a.x);
    c.save(); c.translate(r.a.x, r.a.y); c.rotate(a2);
    c.beginPath(); c.moveTo(0, 0); c.lineTo(size * 0.7, -size * 0.45); c.lineTo(size * 1.4, 0); c.lineTo(size * 0.7, size * 0.45); c.closePath(); c.fill();
    c.restore();
  }
}
function drawEdges(now = performance.now()) {
  const dpr = window.devicePixelRatio || 1, W = stage.clientWidth, H = stage.clientHeight;
  if (ecv.width !== Math.round(W * dpr) || ecv.height !== Math.round(H * dpr)) { ecv.width = Math.round(W * dpr); ecv.height = Math.round(H * dpr); }
  const c = ectx;
  c.setTransform(1, 0, 0, 1, 0, 0); c.clearRect(0, 0, ecv.width, ecv.height);
  if (!G || !lastR) return;
  const k = view.k, px = 1 / k, overview = lodLevel(k) === 2 && lastR.lod === 2;
  c.setTransform(dpr * k, 0, 0, dpr * k, dpr * view.x, dpr * view.y);
  c.lineCap = 'round';
  const vr = viewRect(0.02);
  const list = overview ? fileEdges : renderedEdges;
  const focus = overview ? null : focusSet;
  let anim = false;
  for (let pass = 0; pass < 2; pass++) {
    for (let i = 0; i < list.length; i++) {
      const r = list[i];
      const hl = !!(focus && focus.edges.has(i));
      if ((pass === 0) === hl) continue;
      const fx = overview ? null : edgeFx.get(r.e.id);
      if (!hit(r.bb, vr)) { if (fx && now - fx.t0 > 1100) edgeFx.delete(r.e.id); continue; }
      const kind = r.kind, e = r.e;
      let alpha = overview ? 0.6 : e.guess ? 0.45 : 0.78;
      let w = overview ? 2 + Math.log2(r.count) * 1.6 : 1.4 + Math.min(Math.log2(e.count), 3) * 0.5;
      if (focus) { alpha = hl ? 1 : 0.05; if (hl) w += 1; }
      w = Math.max(w, 1.1 * px);
      let dash = overview ? [] : (DASH[kind] || (e.guess ? [4, 4] : [])), off = 0;
      if (trace && hl) { dash = [9, 7]; off = -((now / 1000) * 26) % 16; anim = true; }
      if (fx) {
        const p = (now - fx.t0) / 1100;
        if (p >= 1) edgeFx.delete(e.id);
        else { const L = r.len || (r.len = curveLen(r)); dash = [L, L]; off = L * Math.pow(1 - p, 3); alpha = 1; w += 1.4; anim = true; }
      }
      c.globalAlpha = alpha; c.strokeStyle = COL[kind]; c.fillStyle = COL[kind]; c.lineWidth = w;
      c.setLineDash(dash); c.lineDashOffset = off;
      c.stroke(r.p || (r.p = new Path2D(r.d)));
      c.setLineDash([]);
      if (!fx || now - fx.t0 > 900) arrowHead(r, kind, Math.max(9, 7 * px, w * 2.6));
      if (r.lab && lastR.lod === 0 && (!focus || hl)) { c.font = '10.5px ui-monospace, Menlo, Consolas, monospace'; c.textAlign = 'center'; c.fillStyle = COL.muted; c.fillText('«' + kind + '»', r.lab.x, r.lab.y); }
    }
  }
  if (ghostEdges.length) {
    ghostEdges = ghostEdges.filter(g => now - g.t0 < 2600);
    for (const g of ghostEdges) { c.globalAlpha = 1 - (now - g.t0) / 2600; c.strokeStyle = COL.removed; c.lineWidth = Math.max(2.4, 2 * px); c.setLineDash([6, 4]); c.stroke(g.p); }
    c.setLineDash([]);
    if (ghostEdges.length) anim = true;
  }
  c.globalAlpha = 1;
  if (anim) requestEdges();
}

// ---------------- view ----------------
let vc = {x: 0, y: 0, k: 1}, commitTimer = null;
function commitView() {
  clearTimeout(commitTimer); commitTimer = null;
  vc = {...view};
  const tf = `translate(${view.x},${view.y}) scale(${view.k})`;
  vp.setAttribute('transform', tf); vpB.setAttribute('transform', tf);
  svg.style.transform = ''; svgB.style.transform = '';
  stage.classList.toggle('lod', view.k < 0.45);
  stage.classList.toggle('lod2', view.k < 0.2);
}
function applyView(fromRender) {
  if (fromRender || !G) { commitView(); drawMini(); requestEdges(); return; }
  // while panning / zooming, move the already-painted SVG layers with a cheap CSS transform
  const s = view.k / vc.k;
  const css = `translate(${view.x - vc.x * s}px, ${view.y - vc.y * s}px) scale(${s})`;
  svg.style.transform = css; svgB.style.transform = css;
  drawMini(); requestEdges();
  clearTimeout(commitTimer);
  commitTimer = setTimeout(() => {
    commitView();
    const v = viewRect(0), r = lastR;
    if (!r || lodLevel(view.k) !== r.lod || v[0] < r.vr[0] || v[1] < r.vr[1] || v[2] > r.vr[2] || v[3] > r.vr[3] || view.k / r.k > 1.8 || view.k / r.k < 0.55) render();
  }, 160);
}
function worldBBox() {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const fr of frames.values()) { x0 = Math.min(x0, fr.x); y0 = Math.min(y0, fr.y); x1 = Math.max(x1, fr.x + fr.w); y1 = Math.max(y1, fr.y + fr.h); }
  return isFinite(x0) ? {x0, y0, x1, y1} : {x0: 0, y0: 0, x1: 100, y1: 100};
}
function fit() {
  const b = worldBBox(), W = stage.clientWidth, H = stage.clientHeight;
  const k = Math.max(0.03, Math.min(1.3, Math.min(W / (b.x1 - b.x0 + 80), H / (b.y1 - b.y0 + 80))));
  animateView({k, x: (W - (b.x1 - b.x0) * k) / 2 - b.x0 * k, y: (H - (b.y1 - b.y0) * k) / 2 - b.y0 * k});
}
function animateView(to, ms = 380) {
  const from = {...view}, t0 = performance.now();
  cancelAnimationFrame(animateView.r);
  const step = t => {
    const p = Math.min(1, (t - t0) / ms), q = 1 - Math.pow(1 - p, 3);
    view = {x: from.x + (to.x - from.x) * q, y: from.y + (to.y - from.y) * q, k: from.k + (to.k - from.k) * q};
    applyView();
    if (p < 1) animateView.r = requestAnimationFrame(step);
  };
  animateView.r = requestAnimationFrame(step);
}
function centerOn(id, minK = 0.85) {
  const g = geom.get(topOf(id)); if (!g) return;
  const W = stage.clientWidth, H = stage.clientHeight;
  const k = Math.max(view.k, minK);
  let cy = g.y + g.h / 2;
  if (topOf(id) !== id && g.rows[id] != null) cy = g.y + g.rows[id];
  animateView({k, x: W / 2 - (g.x + g.w / 2) * k, y: H / 2 - cy * k});
}
function isVisible(id) {
  const g = geom.get(topOf(id)); if (!g) return false;
  const W = stage.clientWidth, H = stage.clientHeight;
  const sx = g.x * view.k + view.x, sy = g.y * view.k + view.y;
  return sx > 0 && sy > 0 && sx + g.w * view.k < W && sy + Math.min(g.h, 200) * view.k < H && view.k > 0.35;
}
function zoomToFrame(p) {
  const fr = frames.get(p); if (!fr) return;
  const W = stage.clientWidth, H = stage.clientHeight;
  const k = Math.min(1, Math.max(0.5, Math.min(W / (fr.w + 80), H / (fr.h + 80))));
  animateView({k, x: W / 2 - (fr.x + fr.w / 2) * k, y: H / 2 - (fr.y + Math.min(fr.h, H / k) / 2) * k});
}
function toWorld(cx, cy) { const r = stage.getBoundingClientRect(); return {x: (cx - r.left - view.x) / view.k, y: (cy - r.top - view.y) / view.k}; }

// ---------------- minimap ----------------
function drawMini() {
  const c = $('#mini'); if (!frames.size) return;
  const dpr = window.devicePixelRatio || 1, W = c.clientWidth, H = c.clientHeight;
  if (c.width !== W * dpr) { c.width = W * dpr; c.height = H * dpr; }
  const ctx = c.getContext('2d'); ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, W, H);
  const b = worldBBox(), s = Math.min((W - 12) / (b.x1 - b.x0), (H - 12) / (b.y1 - b.y0));
  const ox = 6 - b.x0 * s + ((W - 12) - (b.x1 - b.x0) * s) / 2, oy = 6 - b.y0 * s + ((H - 12) - (b.y1 - b.y0) * s) / 2;
  drawMini.t = {s, ox, oy};
  const css = getComputedStyle(document.documentElement);
  const errFiles = new Set(G.files.filter(f => f.error).map(f => f.path));
  for (const [p, fr] of frames) {
    ctx.fillStyle = errFiles.has(p) ? css.getPropertyValue('--removed') : css.getPropertyValue('--frameLine');
    ctx.fillRect(ox + fr.x * s, oy + fr.y * s, Math.max(2, fr.w * s), Math.max(2, fr.h * s));
  }
  ctx.fillStyle = css.getPropertyValue('--call');
  for (const [id, g] of geom) { if (sel && topOf(sel) === id) { ctx.fillStyle = css.getPropertyValue('--sel'); ctx.fillRect(ox + g.x * s - 1, oy + g.y * s - 1, Math.max(3, g.w * s) + 2, Math.max(3, g.h * s) + 2); } }
  const vx = -view.x / view.k, vy = -view.y / view.k, vw = stage.clientWidth / view.k, vh = stage.clientHeight / view.k;
  ctx.strokeStyle = css.getPropertyValue('--sel'); ctx.lineWidth = 1.5;
  ctx.strokeRect(ox + vx * s, oy + vy * s, vw * s, vh * s);
}
function miniJump(ev) {
  const t = drawMini.t; if (!t) return;
  const r = $('#mini').getBoundingClientRect();
  const wx = (ev.clientX - r.left - t.ox) / t.s, wy = (ev.clientY - r.top - t.oy) / t.s;
  view.x = stage.clientWidth / 2 - wx * view.k; view.y = stage.clientHeight / 2 - wy * view.k; applyView();
}
$('#mini').addEventListener('pointerdown', ev => { ev.stopPropagation(); miniJump(ev); const mv = e => miniJump(e); const up = () => { removeEventListener('pointermove', mv); removeEventListener('pointerup', up); }; addEventListener('pointermove', mv); addEventListener('pointerup', up); });

// ---------------- stats ----------------
function stats() {
  let nf = 0, nt = 0;
  for (const n of G.nodes) { if (n.kind === 'fn') nf++; else if (n.kind === 'type') nt++; }
  const errs = G.files.filter(f => f.error).length;
  $('#stats').innerHTML = `${G.files.length} files · ${nf} functions · ${nt} types · ${G.edges.length} links · ${iso.size} not connected${errs ? ` · <span style="color:var(--removed)">${errs} parse error${errs > 1 ? 's' : ''}</span>` : ''}`;
}

// ---------------- pointer interaction ----------------
let drag = null;
stage.addEventListener('pointerdown', ev => {
  if (ev.button !== 0 || ev.target.closest('#mini')) return;
  const t = ev.target;
  const nodeEl = t.closest('.node'), rowEl = t.closest('.mrow[data-id]'), headEl = t.closest('.fhead'), frameEl = t.closest('.frame');
  drag = {sx: ev.clientX, sy: ev.clientY, moved: false, vx: view.x, vy: view.y};
  if (nodeEl) {
    const id = nodeEl.dataset.id, g = geom.get(id), fr = frames.get(g.file);
    drag.type = 'node'; drag.id = id; drag.click = rowEl ? rowEl.dataset.id : id; drag.file = g.file;
    drag.rx = g.x - fr.x; drag.ry = g.y - fr.y;
  } else if (headEl && frameEl) {
    const p = frameEl.dataset.file, fr = frames.get(p);
    drag.type = 'frame'; drag.file = p; drag.fx = fr.x; drag.fy = fr.y;
  } else { drag.type = 'pan'; drag.frameClick = frameEl ? frameEl.dataset.file : null; stage.classList.add('panning'); }
  stage.setPointerCapture(ev.pointerId);
});
stage.addEventListener('pointermove', ev => {
  if (!drag) {
    const nodeEl = ev.target.closest('.node');
    const rowEl = ev.target.closest('.mrow[data-id]');
    const h = rowEl ? rowEl.dataset.id : nodeEl ? nodeEl.dataset.id : null;
    if (h !== hover && !trace) { hover = h; applyFocus(); }
    return;
  }
  const dx = ev.clientX - drag.sx, dy = ev.clientY - drag.sy;
  if (!drag.moved && Math.hypot(dx, dy) < 4) return;
  drag.moved = true;
  if (drag.type === 'pan') { view.x = drag.vx + dx; view.y = drag.vy + dy; applyView(); return; }
  if (drag.type === 'node') { L.offsets[drag.id] = {x: drag.rx + dx / view.k, y: drag.ry + dy / view.k}; scheduleRelayout(drag.file); return; }
  if (drag.type === 'frame') { L.frames[drag.file] = {x: drag.fx + dx / view.k, y: drag.fy + dy / view.k}; scheduleRelayout(null, true); }
});
stage.addEventListener('pointerup', ev => {
  if (!drag) return;
  const d = drag; drag = null; stage.classList.remove('panning');
  if (d.moved) { if (d.type === 'frame' || d.type === 'node') { layoutAll({pinned: d.file}); render(); } return; }
  if (d.type === 'node') select(d.click);
  else if (d.type === 'pan') {
    if (d.frameClick && lastR && lastR.lod === 2) { zoomToFrame(d.frameClick); return; }
    if (trace) { trace = null; applyFocus(); } else if (sel) select(null);
  }
});
stage.addEventListener('pointerleave', () => { if (hover && !drag) { hover = null; applyFocus(); } });
stage.addEventListener('dblclick', ev => {
  const nodeEl = ev.target.closest('.node'), rowEl = ev.target.closest('.mrow[data-id]'), frameEl = ev.target.closest('.frame');
  if (nodeEl) { openEditor(rowEl ? rowEl.dataset.id : nodeEl.dataset.id); return; }
  if (frameEl) { const p = frameEl.dataset.file; L.collapsed[p] = !L.collapsed[p]; layoutAll({pinned: p}); render(); }
});
stage.addEventListener('wheel', ev => {
  ev.preventDefault();
  const r = stage.getBoundingClientRect(), mx = ev.clientX - r.left, my = ev.clientY - r.top;
  const f = Math.exp(-ev.deltaY * (ev.ctrlKey ? 0.01 : 0.0018));
  const k = Math.max(0.02, Math.min(3, view.k * f));
  view.x = mx - (mx - view.x) * (k / view.k); view.y = my - (my - view.y) * (k / view.k); view.k = k;
  applyView();
}, {passive: false});
let rl = null;
function scheduleRelayout(file, framesOnly) {
  if (rl) return;
  rl = requestAnimationFrame(() => { rl = null; layoutAll({pinned: file}); render(); });
}
addEventListener('resize', () => { drawMini(); requestEdges(); scheduleRender(); });

// ---------------- selection & details ----------------
function select(id) {
  sel = id; trace = null;
  stage.querySelectorAll('.node.sel').forEach(el => el.classList.remove('sel'));
  stage.querySelectorAll('.mrow.hlrow').forEach(el => el.classList.remove('hlrow'));
  if (id && N.has(id)) {
    const el = $('#gNodes').querySelector(`.node[data-id="${CSS.escape(topOf(id))}"]`); if (el) el.classList.add('sel');
    const row = $('#gNodes').querySelector(`.mrow[data-id="${CSS.escape(id)}"]`); if (row) row.classList.add('hlrow');
    showTab('details');
  }
  applyFocus(); drawMini(); details();
}
function itemLink(id, extra = '', q = false) {
  const n = N.get(id); if (!n) return '';
  return `<div data-go="${esc(id)}"><span>${q ? '<span class="q" title="matched by name only">? </span>' : ''}${esc(label(n))}</span><small>${extra}</small></div>`;
}
function details() {
  const p = $('#p-details');
  const n = sel && N.get(sel);
  if (!n) { if (!p.querySelector('.empty')) p.innerHTML = '<div class="empty">Click a box to see its details.</div>'; return; }
  const out = G.edges.filter(e => e.from === n.id), inn = G.edges.filter(e => e.to === n.id);
  let h = `<div><span class="kbadge" style="background:${kindColor(n)}">${esc(tkindLabel(n))}</span><span class="dname">${esc(label(n))}</span></div>`;
  h += `<div style="margin:6px 0 10px"><span class="loc" data-open="${esc(n.id)}">${esc(n.file)}:${n.line}</span>${n.endLine > n.line ? `<small style="color:var(--muted)"> – ${n.endLine}</small>` : ''}</div>`;
  if (n.kind === 'type') {
    if (n.bases.length) h += `<h3>Extends / implements</h3><div class="sig">${n.bases.map(esc).join(', ')}</div>`;
    h += `<h3>${n.tkind === 'enum' ? 'Values' : 'Fields'} (${n.fields.length})</h3>`;
    h += n.fields.length ? `<div class="sig">${n.fields.map(f => `${esc(f.name)}${f.type ? `<span style="color:var(--ty)">${n.tkind === 'enum' ? ' ' : ': '}${esc(f.type)}</span>` : ''}`).join('<br>')}</div>` : '<div class="empty" style="padding:0">none found</div>';
    h += `<h3>Methods (${n.methods.length})</h3><div class="list">${n.methods.map(m => m.fn ? itemLink(m.fn, esc(short(m.sig, 30))) : `<div><span style="opacity:.6">${esc(m.name)}</span><small>declared only</small></div>`).join('') || '<div class="empty" style="padding:0">none</div>'}</div>`;
    const used = inn.filter(e => e.kind !== 'extends');
    if (used.length) h += `<h3>Used by (${used.length})</h3><div class="list">${used.map(e => itemLink(e.from, e.kind === 'has' ? 'field ' + esc(e.label) : e.kind)).join('')}</div>`;
    const sub = inn.filter(e => e.kind === 'extends');
    if (sub.length) h += `<h3>Subtypes</h3><div class="list">${sub.map(e => itemLink(e.from, 'extends')).join('')}</div>`;
    const hasOut = out.filter(e => e.kind === 'has');
    if (hasOut.length) h += `<h3>Contains</h3><div class="list">${hasOut.map(e => itemLink(e.to, 'field ' + esc(e.label))).join('')}</div>`;
  } else {
    if (n.kind === 'fn') h += `<div class="sig">${esc(label(n))}(<span style="color:var(--row)">${esc(n.params)}</span>)${n.returns ? ` <span style="color:var(--muted)">→</span> <span style="color:var(--ty)">${esc(n.returns)}</span>` : ''}</div>`;
    h += `<div class="btnrow"><button data-trace="down">▶ Trace what it runs</button><button data-trace="up">◀ Trace who runs it</button><button data-open="${esc(n.id)}">Open in VS Code</button></div>`;
    const calls = out.filter(e => e.kind === 'call');
    h += `<h3>Calls (${calls.length})</h3><div class="list">${calls.map(e => itemLink(e.to, (e.count > 1 ? '×' + e.count + ' ' : '') + 'line ' + e.lines.join(', '), e.guess)).join('') || '<div class="empty" style="padding:0">no calls into your code</div>'}</div>`;
    const by = inn.filter(e => e.kind === 'call');
    h += `<h3>Called by (${by.length})</h3><div class="list">${by.map(e => itemLink(e.from, (e.count > 1 ? '×' + e.count : ''), e.guess)).join('') || '<div class="empty" style="padding:0">nothing calls this' + (n.kind === 'fn' ? ' (entry point, callback, or unused)' : '') + '</div>'}</div>`;
    const data = out.filter(e => e.kind !== 'call');
    if (data.length) h += `<h3>Data: creates / takes / returns</h3><div class="list">${data.map(e => itemLink(e.to, e.kind)).join('')}</div>`;
    if (n.external && n.external.length) h += `<h3>Library / unresolved calls</h3><div class="ext">${n.external.map(([nm, c]) => `<span>${esc(nm)}${c > 1 ? ' ×' + c : ''}</span>`).join('')}</div>`;
  }
  h += `<h3>Source</h3><pre class="src" id="srcBox">loading…</pre>`;
  p.innerHTML = h;
  const end = n.kind === 'module' ? n.line + 20 : Math.min(n.endLine || n.line + 30, n.line + 120);
  fetch(`/source?file=${encodeURIComponent(n.file)}&start=${n.line}&end=${end}`).then(r => r.json()).then(j => {
    const box = $('#srcBox'); if (!box || sel !== n.id) return;
    box.innerHTML = (j.lines || []).map((l, i) => `<span class="ln">${j.start + i}</span>${esc(l)}`).join('\n') || '(empty)';
  }).catch(() => {});
}
$('#side').addEventListener('click', ev => {
  const go = ev.target.closest('[data-go]'); if (go) { select(go.dataset.go); centerOn(go.dataset.go); return; }
  const op = ev.target.closest('[data-open]'); if (op) { openEditor(op.dataset.open); return; }
  const tr = ev.target.closest('[data-trace]'); if (tr && sel) { startTrace(sel, tr.dataset.trace); return; }
  const fl = ev.target.closest('[data-file]');
  if (fl) { zoomToFrame(fl.dataset.file); return; }
  const cf = ev.target.closest('[data-collapse]'); if (cf) { const p = cf.dataset.collapse; L.collapsed[p] = !L.collapsed[p]; layoutAll({pinned: p}); render(); filesPane(); }
});
function openEditor(id) {
  const n = N.get(id); if (!n) return;
  fetch(`/open?file=${encodeURIComponent(n.file)}&line=${n.line}`).then(r => r.json()).then(j => {
    if (j.ok) toast(`Opened ${n.file}:${n.line}`);
    else { toast('Could not run the "code" command — trying the vscode:// link. (In VS Code: Ctrl+Shift+P → "Shell Command: Install \'code\' command in PATH")', 6000); location.href = `vscode://file/${j.path || n.file}:${n.line}`; }
  });
}
function showTab(t) {
  document.querySelectorAll('.tabs button').forEach(b => b.classList.toggle('act', b.dataset.tab === t));
  document.querySelectorAll('.pane').forEach(p => p.classList.toggle('act', p.id === 'p-' + t));
  if (t === 'activity') { actCount = 0; $('#actBadge').style.display = 'none'; }
  if (t === 'files') filesPane();
}
document.querySelectorAll('.tabs button').forEach(b => b.onclick = () => showTab(b.dataset.tab));
function filesPane() {
  const rows = G.files.map(f => {
    const items = byFile.get(f.path) || [];
    const conn = items.filter(n => !iso.has(n.id)).length;
    return `<div class="frow" data-file="${esc(f.path)}"><span class="lang">${esc(f.lang)}</span><span class="p" title="${esc(f.path)}">${esc(f.path)}</span>${f.error ? `<span class="e" title="${esc(f.error.msg)}">⚠ ${f.error.line}</span>` : ''}<small>${conn}/${items.length}</small><button data-collapse="${esc(f.path)}" title="collapse/expand" style="padding:0 6px">${L.collapsed[f.path] ? '+' : '−'}</button></div>`;
  });
  $('#p-files').innerHTML = `<h3>${G.files.length} files · connected/total items</h3>` + rows.join('');
}

// ---------------- search ----------------
let resIdx = 0, resList = [];
$('#q').addEventListener('input', () => {
  const q = $('#q').value.trim().toLowerCase(); const box = $('#results');
  if (!q) { box.style.display = 'none'; return; }
  resList = G.nodes.filter(n => n.kind !== 'module' && label(n).toLowerCase().includes(q))
    .sort((a, b) => (a.name.toLowerCase().startsWith(q) ? 0 : 1) - (b.name.toLowerCase().startsWith(q) ? 0 : 1) || a.name.length - b.name.length).slice(0, 14);
  resIdx = 0;
  box.innerHTML = resList.map((n, i) => `<div data-i="${i}" class="${i === 0 ? 'act' : ''}"><span>${esc(label(n))}</span><small>${esc(tkindLabel(n))} · ${esc(basename(n.file))}</small></div>`).join('') || '<div><small>no matches</small></div>';
  box.style.display = 'block';
});
$('#q').addEventListener('keydown', ev => {
  if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') { resIdx = Math.max(0, Math.min(resList.length - 1, resIdx + (ev.key === 'ArrowDown' ? 1 : -1))); $('#results').querySelectorAll('[data-i]').forEach((d, i) => d.classList.toggle('act', i === resIdx)); ev.preventDefault(); }
  if (ev.key === 'Enter' && resList[resIdx]) pick(resList[resIdx].id);
  if (ev.key === 'Escape') { $('#q').value = ''; $('#results').style.display = 'none'; $('#q').blur(); }
});
$('#results').addEventListener('mousedown', ev => { const d = ev.target.closest('[data-i]'); if (d) pick(resList[+d.dataset.i].id); });
$('#q').addEventListener('blur', () => setTimeout(() => $('#results').style.display = 'none', 150));
function pick(id) {
  $('#results').style.display = 'none'; $('#q').blur();
  const top = topOf(id), g = geom.get(top);
  if (g && g.collapsed) { L.collapsed[g.file] = false; layoutAll({pinned: g.file}); render(); }
  if (!geom.get(top) && hideIso) { hideIso = false; $('#btnIso').classList.remove('on'); layoutAll(); render(); }
  select(id); centerOn(id, 1);
}

// ---------------- toolbar ----------------
$('#chips').addEventListener('click', ev => { const c = ev.target.closest('.chip'); if (!c) return; F[c.dataset.k] = !F[c.dataset.k]; c.classList.toggle('off', !F[c.dataset.k]); buildEdges(); render(); });
$('#btnFit').onclick = fit;
$('#btnCollapse').onclick = () => {
  const any = G.files.some(f => !L.collapsed[f.path] && (byFile.get(f.path) || []).length);
  for (const f of G.files) L.collapsed[f.path] = any;
  $('#btnCollapse').textContent = any ? 'Expand all' : 'Collapse all';
  layoutAll(); render(); setTimeout(fit, 30);
};
$('#btnIso').onclick = () => { hideIso = !hideIso; $('#btnIso').classList.toggle('on', hideIso); layoutAll(); render(); };
$('#btnFollow').onclick = () => { follow = !follow; $('#btnFollow').classList.toggle('on', follow); };
$('#btnRelayout').onclick = () => { L = {frames: {}, offsets: {}, collapsed: L.collapsed}; layoutAll(); render(); fit(); };
$('#btnSide').onclick = () => { $('#side').classList.toggle('hidden'); setTimeout(() => { drawMini(); requestEdges(); scheduleRender(); }, 10); };
addEventListener('keydown', ev => {
  if (ev.target.tagName === 'INPUT') return;
  if (ev.key === '/') { ev.preventDefault(); $('#q').focus(); }
  else if (ev.key === 'f' || ev.key === 'F') fit();
  else if (ev.key === 'Escape') { if (trace) { trace = null; applyFocus(); } else select(null); }
});
if (innerWidth < 860) $('#side').classList.add('hidden');

// ---------------- live updates ----------------
function sigOf(n) {
  if (n.kind === 'type') return JSON.stringify([n.tkind, n.fields, n.methods.map(m => m.name + m.sig), n.bases]);
  return JSON.stringify([n.params, n.returns, n.owner]);
}
function diffGraphs(prev, next) {
  const pn = new Map(prev.nodes.map(n => [n.id, n])), nn = new Map(next.nodes.map(n => [n.id, n]));
  const pe = new Map(prev.edges.map(e => [e.id, e])), ne = new Map(next.edges.map(e => [e.id, e]));
  const added = [], removed = [], changed = [], eAdd = [], eDel = [];
  for (const [id, n] of nn) { if (!pn.has(id)) added.push(n); else if (sigOf(pn.get(id)) !== sigOf(n)) changed.push(n); }
  for (const [id, n] of pn) if (!nn.has(id)) removed.push(n);
  for (const [id, e] of ne) if (!pe.has(id)) eAdd.push(e);
  for (const [id, e] of pe) if (!ne.has(id)) eDel.push(e);
  return {added, removed, changed, eAdd, eDel, pn};
}
function logActivity(d, changedFiles) {
  const msgs = [];
  const nm = (id, map) => { const n = N.get(id) || (map && map.get(id)); return n ? label(n) : id.split(':').pop(); };
  for (const n of d.added) msgs.push(['add', `+ ${tkindLabel(n)} ${label(n)}${n.kind === 'fn' ? '(' + short(n.params, 30) + ')' : ''}`, n.id, n.file]);
  for (const n of d.removed) msgs.push(['del', `− ${tkindLabel(n)} ${label(n)}`, null, n.file]);
  for (const n of d.changed) msgs.push(['chg', `~ ${tkindLabel(n)} ${label(n)} ${n.kind === 'type' ? 'members changed' : 'signature changed'}`, n.id, n.file]);
  const kindWord = {call: 'call', creates: 'creates', param: 'param', returns: 'returns', has: 'field', extends: 'extends'};
  for (const e of d.eAdd) msgs.push(['add', `+ ${kindWord[e.kind]}  ${nm(e.from)} → ${nm(e.to)}`, e.from, (N.get(e.from) || {}).file]);
  for (const e of d.eDel) msgs.push(['del', `− ${kindWord[e.kind]}  ${nm(e.from, d.pn)} → ${nm(e.to, d.pn)}`, N.has(e.from) ? e.from : null, (d.pn.get(e.from) || {}).file]);
  for (const f of G.files) if (f.error && changedFiles.includes(f.path)) msgs.push(['err', `⚠ ${f.path} line ${f.error.line}: ${f.error.msg} (showing last good version)`, null, f.path]);
  if (!msgs.length) return;
  $('#actEmpty').style.display = 'none';
  const t = new Date().toLocaleTimeString();
  const files = [...new Set(changedFiles)].slice(0, 3).join(', ');
  const div = document.createElement('div'); div.className = 'act-item';
  div.innerHTML = `<span class="t">${t}</span><span class="f">${esc(files)}</span>` + msgs.slice(0, 40).map(([c, m, id]) => `<div class="m ${c}"${id ? ` data-go="${esc(id)}"` : ''}>${esc(m)}</div>`).join('') + (msgs.length > 40 ? `<div class="m">… ${msgs.length - 40} more</div>` : '');
  const list = $('#actList'); list.prepend(div);
  while (list.children.length > 80) list.lastChild.remove();
  if (!$('#p-activity').classList.contains('act')) { actCount += msgs.length; $('#actBadge').textContent = actCount; $('#actBadge').style.display = ''; }
}
function ghosts(d, oldGeom) {
  let h = '';
  for (const n of d.removed) {
    const g = oldGeom.get(n.id);
    if (g && !g.collapsed) h += `<g class="ghost"><rect x="${g.x}" y="${g.y}" width="${g.w}" height="${g.h}" rx="7"/><text x="${g.x + 8}" y="${g.y - 6}">removed ${esc(label(n))}</text></g>`;
  }
  const now = performance.now();
  for (const e of d.eDel) { const dd = lastEdgePaths.get(e.id); if (dd) ghostEdges.push({p: new Path2D(dd), t0: now}); }
  requestEdges();
  if (h) { const g = $('#gGhost'); g.insertAdjacentHTML('beforeend', h); setTimeout(() => { g.querySelectorAll('.ghost').forEach(x => { if (x.getAnimations().every(a => a.playState === 'finished')) x.remove(); }); }, 2800); }
}
function highlightNew(d) {
  for (const n of [...d.added, ...d.changed]) {
    const isRow = n.owner && N.has(n.owner);
    const el = isRow ? $('#gNodes').querySelector(`.mrow[data-id="${CSS.escape(n.id)}"]`) : $('#gNodes').querySelector(`.node[data-id="${CSS.escape(n.id)}"]`);
    if (el) el.classList.add(d.added.includes(n) ? 'is-new' : 'is-changed');
    if (isRow && d.added.includes(n)) { const p = $('#gNodes').querySelector(`.node[data-id="${CSS.escape(n.owner)}"]`); if (p) p.classList.add('is-changed'); }
  }
  const now = performance.now();
  for (const e of d.eAdd) edgeFx.set(e.id, {t0: now});
  requestEdges();
  setTimeout(() => $('#gNodes').querySelectorAll('.is-new,.is-changed').forEach(el => el.classList.remove('is-new', 'is-changed')), 3800);
}
async function loadGraph(changedFiles = []) {
  const g = await fetch('/graph', {cache: 'no-store'}).then(r => r.json());
  const prev = G, oldGeom = geom;
  lastEdgePaths = new Map(renderedEdges.map(r => [r.e.id, r.d]));
  G = g;
  if (!layoutKey) {
    layoutKey = 'codemap:' + g.root; loadLayout();
    $('#rootName').textContent = g.rootName; $('#rootName').title = g.root; document.title = 'CodeMap · ' + g.rootName;
    if (G.nodes.length > 1500 && !Object.keys(L.collapsed).length) for (const f of G.files) L.collapsed[f.path] = true;
  }
  index();
  if (sel && !N.has(sel)) sel = null;
  layoutAll();
  render();
  $('#loading').style.display = 'none';
  if (!prev) { if (!Object.keys(JSON.parse(localStorage.getItem(layoutKey + ':view') || '{}')).length) fit(); else { view = JSON.parse(localStorage.getItem(layoutKey + ':view')); applyView(); } return; }
  const d = diffGraphs(prev, g);
  ghosts(d, oldGeom);
  highlightNew(d);
  logActivity(d, changedFiles);
  if (sel) details();
  if ($('#p-files').classList.contains('act')) filesPane();
  const focus = d.added.find(n => n.kind !== 'module') || d.changed[0] || (d.eAdd[0] && N.get(d.eAdd[0].from));
  if (follow && focus && geom.get(topOf(focus.id)) && !isVisible(focus.id)) centerOn(focus.id, Math.max(0.7, view.k));
}
setInterval(() => { if (layoutKey) try { localStorage.setItem(layoutKey + ':view', JSON.stringify(view)); } catch (e) {} }, 2000);

function connect() {
  const es = new EventSource('/events');
  let version = -1;
  es.addEventListener('graph', ev => {
    const d = JSON.parse(ev.data);
    $('#live').className = 'dot live';
    if (d.version !== version) { const first = version === -1 && !G; version = d.version; loadGraph(first ? [] : d.changed).catch(err => toast('Could not load graph: ' + err)); }
  });
  es.onopen = () => { $('#live').className = 'dot live'; $('#live').title = 'live — watching your files'; };
  es.onerror = () => { $('#live').className = 'dot down'; $('#live').title = 'disconnected — is codemap.py still running?'; if (!G) $('#loading').textContent = 'Waiting for the CodeMap server… (run: python codemap.py <your-project-folder>)'; };
}
connect();
</script>
</body>
</html>
'''

DEFAULT_IGNORE = {
    '.git', '.hg', '.svn', 'node_modules', '__pycache__', '.venv', 'venv', 'env', '.env',
    'dist', 'build', 'target', 'out', 'bin', 'obj', '.idea', '.vscode', '.next', '.nuxt',
    'vendor', 'coverage', '.mypy_cache', '.pytest_cache', '.tox', '.gradle', 'Pods',
    'DerivedData', '.cache', '.parcel-cache', '.turbo', 'cmake-build-debug', 'cmake-build-release',
}
MAX_FILE_BYTES = 600_000
IDENT_RE = __import__('re').compile(r'[A-Za-z_]\w*')
LANG_GROUP = {'ts': 'js'}


# ============================== GRAPH ======================================

TEST_RE = __import__('re').compile(r'(^|/)(tests?|__tests__|spec)/|_test\.\w+$|(^|/)test_[^/]*$|\.(test|spec)\.\w+$')


def is_test(path):
    return bool(TEST_RE.search(path))


def split_params(s):
    out, depth, cur = [], 0, []
    for ch in s:
        if ch in '([{<':
            depth += 1
        elif ch in ')]}>':
            depth = max(0, depth - 1)
        if ch == ',' and depth == 0:
            out.append(''.join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append(''.join(cur))
    return out


def build_graph(files):
    """files: rel_path -> {'lang','parsed','error'} -> JSON-able graph."""
    type_by_name = defaultdict(list)
    nodes = {}
    order = []

    def add(node):
        nodes[node['id']] = node
        order.append(node['id'])

    for rel in sorted(files):
        pf = files[rel]['parsed']
        if not pf:
            continue
        seen = defaultdict(int)
        for t in pf['types']:
            nid = 'T:%s:%s' % (rel, t['name'])
            seen[nid] += 1
            if seen[nid] > 1:
                nid += '#%d' % seen[nid]
            node = {'id': nid, 'kind': 'type', 'tkind': t['kind'], 'name': t['name'], 'file': rel,
                    'line': t['line'], 'endLine': t['endLine'],
                    'fields': [dict(f) for f in t['fields']][:200],
                    'methods': [{'name': m['name'], 'sig': m['sig'], 'fn': None} for m in t['methods']][:300],
                    'bases': list(dict.fromkeys(b for b in t['bases'] if b))}
            add(node)
            type_by_name[t['name']].append(node)

    def find_type(name, rel):
        cands = type_by_name.get(name)
        if not cands:
            return None
        if len(cands) == 1:
            return cands[0]
        for c in cands:
            if c['file'] == rel:
                return c
        d = os.path.dirname(rel)
        for c in cands:
            if os.path.dirname(c['file']) == d:
                return c
        return cands[0]

    fns_by_name = defaultdict(list)
    fn_nodes = []
    for rel in sorted(files):
        pf = files[rel]['parsed']
        if not pf:
            continue
        seen = defaultdict(int)
        for f in pf['functions']:
            owner = find_type(f['owner'], rel) if f.get('owner') else None
            nid = 'F:%s:%s%s' % (rel, (f['owner'] + '.') if f.get('owner') else '', f['name'])
            seen[nid] += 1
            if seen[nid] > 1:
                nid += '#%d' % seen[nid]
            node = {'id': nid, 'kind': 'fn', 'name': f['name'], 'ownerName': f.get('owner'),
                    'lang': LANG_GROUP.get(files[rel]['lang'], files[rel]['lang']), '_self': f.get('selfName'),
                    'owner': owner['id'] if owner else None, 'file': rel, 'line': f['line'],
                    'endLine': f['endLine'], 'params': f['params'], 'returns': f['returns'],
                    '_calls': f['calls'], '_creates': f['creates'], 'external': []}
            if owner:
                sig = '(' + f['params'] + ')' + ((' → ' + f['returns']) if f['returns'] else '')
                slot = next((m for m in owner['methods'] if m['name'] == f['name'] and m['fn'] is None), None)
                if slot:
                    slot['fn'] = nid
                    slot['sig'] = sig
                else:
                    owner['methods'].append({'name': f['name'], 'sig': sig, 'fn': nid})
                if f.get('trait') and f['trait'] not in owner['bases']:
                    owner['bases'].append(f['trait'])
            add(node)
            fns_by_name[f['name']].append(node)
            fn_nodes.append(node)
        if pf.get('module_calls'):
            node = {'id': 'M:' + rel, 'kind': 'module', 'name': '(top-level code)', 'file': rel,
                    'lang': LANG_GROUP.get(files[rel]['lang'], files[rel]['lang']), '_self': None,
                    'line': pf.get('module_line') or 1, 'endLine': pf.get('module_line') or 1,
                    'ownerName': None, 'owner': None, 'params': '', 'returns': '',
                    '_calls': pf['module_calls'], '_creates': [], 'external': []}
            add(node)
            fn_nodes.append(node)

    edges = {}

    def edge(kind, a, b, line=None, label=None, guess=False):
        key = '%s|%s|%s' % (kind, a, b)
        e = edges.get(key)
        if e is None:
            e = edges[key] = {'id': key, 'kind': kind, 'from': a, 'to': b, 'count': 0, 'lines': [],
                              'label': label or '', 'guess': guess}
        e['count'] += 1
        if line and len(e['lines']) < 20:
            e['lines'].append(line)
        if not guess:
            e['guess'] = False

    def type_of(node):
        return nodes.get(node['owner']) if node.get('owner') else None

    def ancestors(t, depth=0):
        out = []
        if not t or depth > 6:
            return out
        for b in t['bases']:
            bt = find_type(b, t['file'])
            if bt and bt is not t:
                out.append(bt)
                out += ancestors(bt, depth + 1)
        return out

    def closest(cands, rel):
        same = [c for c in cands if c['file'] == rel]
        if same:
            return same
        d = os.path.dirname(rel)
        same_dir = [c for c in cands if os.path.dirname(c['file']) == d]
        return same_dir or cands

    def resolve(c, caller):
        name, recv = c['name'], c.get('recv')
        cands = [x for x in fns_by_name.get(name, ()) if x['lang'] == caller['lang']]
        if not cands:
            return [], False
        rel = caller['file']
        my_type = type_of(caller)
        if recv and recv == caller.get('_self'):
            recv = 'self'
        if recv in ('self', 'this', 'cls', 'super', 'Self', 'base', 'me'):
            chain = ([my_type] if my_type and recv not in ('super', 'base') else []) + ancestors(my_type)
            for t in chain:
                hit = [x for x in cands if x['owner'] == t['id']]
                if hit:
                    return hit[:1], False
            own = [x for x in cands if x['ownerName'] and caller['ownerName'] and x['ownerName'] == caller['ownerName']]
            if own:
                return own[:1], False
            m = [x for x in cands if x['ownerName'] and x['id'] != caller['id']]
            return (m, True) if len(m) == 1 else ([], False)
        if recv:
            by_owner = [x for x in cands if x['ownerName'] == recv]
            if by_owner:
                return closest(by_owner, rel)[:1], False
            if recv in type_by_name:
                return [], False
            # recv is a parameter: use its declared type
            for seg in split_params(caller.get('params') or ''):
                if __import__('re').search(r'(?<![\w.])' + __import__('re').escape(recv) + r'\b', seg):
                    for ident in IDENT_RE.findall(seg):
                        if ident != recv:
                            hit = [x for x in cands if x['ownerName'] == ident]
                            if hit:
                                return hit[:1], False
            if my_type:  # recv is a field of my class -> its declared type
                for fld in my_type['fields']:
                    if fld['name'] in (recv, recv.lstrip('_'), '_' + recv):
                        for ident in IDENT_RE.findall(fld['type']):
                            hit = [x for x in cands if x['ownerName'] == ident]
                            if hit:
                                return hit[:1], False
            frees = [x for x in cands if not x['ownerName']]
            pkg = [x for x in frees if os.path.basename(os.path.dirname(x['file'])) == recv]
            if pkg:
                return pkg[:1], False
            methods = [x for x in cands if x['ownerName'] and x['id'] != caller['id']
                       and (is_test(x['file']) <= is_test(rel))]
            if len(methods) == 1:
                return methods, True       # unique method name: likely, but a guess
            return [], False
        frees = [x for x in cands if not x['ownerName'] or
                 (x['lang'] == 'js' and x['owner'] is None and x['file'] == rel)]
        if frees:
            best = closest(frees, rel)
            if len(best) <= 3:
                return best, len(best) > 1
            return [], False
        if caller['ownerName']:
            own = [x for x in cands if x['ownerName'] == caller['ownerName']]
            if own:
                return own[:1], False
            for t in ancestors(my_type):
                hit = [x for x in cands if x['owner'] == t['id']]
                if hit:
                    return hit[:1], False
        return [], False

    for fn in fn_nodes:
        rel = fn['file']
        ext = {}
        for c in fn['_calls']:
            if c.get('new'):
                t = find_type(c['name'], rel)
                if t:
                    edge('creates', fn['id'], t['id'], c['line'], 'creates')
                continue
            targets, guess = resolve(c, fn)
            if targets:
                for tg in targets:
                    edge('call', fn['id'], tg['id'], c['line'], guess=guess)
                continue
            t = find_type(c['name'], rel) if c['name'][:1].isupper() or c['name'] in type_by_name else None
            rv = c.get('recv')
            if t and (not rv or (rv[:1].islower() and rv not in ('self', 'this', 'cls'))):
                edge('creates', fn['id'], t['id'], c['line'], 'creates')
                continue
            label = (c['recv'] + '.' if c.get('recv') else '') + c['name']
            ext[label] = ext.get(label, 0) + 1
        for nm in fn['_creates']:
            t = find_type(nm, rel)
            if t:
                edge('creates', fn['id'], t['id'], None, 'creates')
        fn['external'] = sorted(ext.items(), key=lambda kv: -kv[1])[:40]
        if fn['kind'] == 'fn':
            own = type_of(fn)
            for kind, text in (('param', fn['params']), ('returns', fn['returns'])):
                for ident in set(IDENT_RE.findall(text or '')):
                    if ident == 'Self' and own:
                        t = own
                    else:
                        t = find_type(ident, rel)
                    if t and not (own and t['id'] == own['id'] and kind == 'param'):
                        edge(kind, fn['id'], t['id'], None, kind)
        del fn['_calls'], fn['_creates'], fn['_self']

    for nid in order:
        t = nodes[nid]
        if t['kind'] != 'type':
            continue
        for b in t['bases']:
            bt = find_type(b, t['file'])
            if bt and bt['id'] != t['id']:
                edge('extends', t['id'], bt['id'], None, 'extends')
        if t['tkind'] == 'enum':
            continue
        for fld in t['fields']:
            for ident in set(IDENT_RE.findall(fld['type'] or '')):
                ft = find_type(ident, t['file'])
                if ft and ft['id'] != t['id']:
                    edge('has', t['id'], ft['id'], None, fld['name'])

    file_list = []
    for rel in sorted(files):
        fs = files[rel]
        file_list.append({'path': rel, 'lang': fs['lang'], 'error': fs['error'], 'lines': fs.get('nlines', 0)})
    return {'nodes': [nodes[i] for i in order], 'edges': list(edges.values()), 'files': file_list}


# ============================== WATCHER ====================================

class Project:
    def __init__(self, root, ignore, interval):
        self.root = os.path.abspath(root)
        self.ignore = set(DEFAULT_IGNORE) | set(ignore or [])
        self.interval = interval
        self.files = {}
        self.version = 0
        self.graph_bytes = b'{}'
        self.changed = []
        self.cond = threading.Condition()
        self.lock = threading.Lock()

    def walk(self):
        found = {}
        stack = [self.root]
        while stack:
            d = stack.pop()
            try:
                it = os.scandir(d)
            except OSError:
                continue
            with it:
                for e in it:
                    name = e.name
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if name in self.ignore or (name.startswith('.') and name not in ('.github',)):
                                continue
                            stack.append(e.path)
                            continue
                        ext = os.path.splitext(name)[1].lower()
                        lang = LANG_BY_EXT.get(ext)
                        if not lang or name.endswith(('.min.js', '.d.ts', '.bundle.js')) or name in self.ignore:
                            continue
                        st = e.stat()
                        if st.st_size > MAX_FILE_BYTES:
                            continue
                        rel = os.path.relpath(e.path, self.root).replace(os.sep, '/')
                        found[rel] = (st.st_mtime_ns, st.st_size, lang)
                    except OSError:
                        continue
        return found

    def refresh(self):
        current = self.walk()
        changed = []
        for rel, (mt, sz, lang) in current.items():
            old = self.files.get(rel)
            if old and old['mtime'] == mt and old['size'] == sz:
                continue
            try:
                with open(os.path.join(self.root, rel), 'r', encoding='utf-8', errors='replace') as fh:
                    src = fh.read()
            except OSError:
                continue
            try:
                parsed = parse_source(src, lang)
            except Exception as ex:  # never let one file kill the watcher
                parsed = {'lang': lang, 'error': {'line': 0, 'msg': 'parser crashed: %s' % ex},
                          'types': [], 'functions': [], 'module_calls': []}
            err = parsed.get('error')
            if err and old and old.get('parsed') and not (not old['parsed']['types'] and not old['parsed']['functions']):
                keep = old['parsed']          # keep the last good version while you type
            else:
                keep = parsed
            self.files[rel] = {'mtime': mt, 'size': sz, 'lang': lang, 'parsed': keep, 'error': err,
                               'nlines': src.count('\n') + 1}
            changed.append(rel)
        for rel in list(self.files):
            if rel not in current:
                del self.files[rel]
                changed.append(rel)
        if changed or self.version == 0:
            g = build_graph(self.files)
            g['version'] = self.version + 1
            g['root'] = self.root
            g['rootName'] = os.path.basename(self.root.rstrip('/\\')) or self.root
            g['changed'] = changed if self.version > 0 else []
            data = json.dumps(g, separators=(',', ':')).encode()
            with self.cond:
                self.graph_bytes = data
                self.version += 1
                self.changed = changed
                self.cond.notify_all()
            return changed
        return []

    def loop(self):
        while True:
            time.sleep(self.interval)
            try:
                ch = self.refresh()
                if ch:
                    print('  updated: ' + ', '.join(ch[:6]) + (' …' if len(ch) > 6 else ''), flush=True)
            except Exception as ex:
                print('  watcher error:', ex, file=sys.stderr, flush=True)

    def safe_path(self, rel):
        p = os.path.realpath(os.path.join(self.root, rel))
        root = os.path.realpath(self.root)
        if p != root and not p.startswith(root + os.sep):
            return None
        return p


# ============================== HTTP =======================================

def load_ui():
    if UI_HTML is not None:
        return UI_HTML
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'ui.html'), encoding='utf-8') as fh:
        return fh.read()


def open_in_editor(path, line):
    tmpl = os.environ.get('CODEMAP_EDITOR')
    if tmpl:
        cmd = tmpl.replace('{file}', path).replace('{line}', str(line))
        subprocess.Popen(cmd, shell=True)
        return True, cmd
    for exe in ('code', 'code-insiders', 'cursor', 'codium'):
        found = shutil.which(exe)
        if found:
            subprocess.Popen([found, '-g', '%s:%s' % (path, line)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, exe
    return False, 'VS Code "code" command not found on PATH'


def make_handler(project):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *a):
            pass

        def send_bytes(self, data, ctype, status=200):
            self.send_response(status)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(data)

        def send_json(self, obj, status=200):
            self.send_bytes(json.dumps(obj).encode(), 'application/json', status)

        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path in ('/', '/index.html'):
                return self.send_bytes(load_ui().encode('utf-8'), 'text/html; charset=utf-8')
            if u.path == '/graph':
                with project.cond:
                    data = project.graph_bytes
                return self.send_bytes(data, 'application/json')
            if u.path == '/events':
                return self.events()
            if u.path == '/source':
                p = project.safe_path(q.get('file', ''))
                if not p or not os.path.isfile(p):
                    return self.send_json({'error': 'not found'}, 404)
                start = max(1, int(q.get('start', 1)))
                end = min(start + 400, int(q.get('end', start + 40)))
                with open(p, encoding='utf-8', errors='replace') as fh:
                    lines = fh.read().split('\n')
                return self.send_json({'start': start, 'lines': lines[start - 1:end]})
            if u.path == '/open':
                p = project.safe_path(q.get('file', ''))
                if not p:
                    return self.send_json({'ok': False, 'msg': 'bad path'}, 400)
                ok, msg = open_in_editor(p, int(q.get('line', 1)))
                return self.send_json({'ok': ok, 'msg': msg, 'path': p})
            self.send_json({'error': 'not found'}, 404)

        def events(self):
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Connection', 'keep-alive')
            self.end_headers()
            last = -1
            try:
                while True:
                    with project.cond:
                        project.cond.wait_for(lambda: project.version != last, timeout=15)
                        v, changed = project.version, list(project.changed)
                    if v != last:
                        payload = json.dumps({'version': v, 'changed': changed})
                        self.wfile.write(('event: graph\ndata: %s\n\n' % payload).encode())
                        last = v
                    else:
                        self.wfile.write(b': ping\n\n')
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                return

    return Handler


def main(argv=None):
    ap = argparse.ArgumentParser(prog='codemap', description='Live interactive UML / call-graph view of a code folder.')
    ap.add_argument('folder', nargs='?', default='.', help='project folder to watch (default: current folder)')
    ap.add_argument('--port', type=int, default=8765)
    ap.add_argument('--no-browser', action='store_true', help='do not open a browser window')
    ap.add_argument('--ignore', action='append', default=[], help='extra folder/file name to skip (repeatable)')
    ap.add_argument('--interval', type=float, default=0.4, help='seconds between file checks (default 0.4)')
    args = ap.parse_args(argv)

    if not os.path.isdir(args.folder):
        print('Not a folder: %s' % args.folder, file=sys.stderr)
        return 2
    project = Project(args.folder, args.ignore, args.interval)
    t0 = time.time()
    project.refresh()
    nfiles = len(project.files)
    nf = sum(len(f['parsed']['functions']) for f in project.files.values() if f['parsed'])
    nt = sum(len(f['parsed']['types']) for f in project.files.values() if f['parsed'])

    server = None
    for port in range(args.port, args.port + 20):
        try:
            server = ThreadingHTTPServer(('127.0.0.1', port), make_handler(project))
            break
        except OSError:
            continue
    if server is None:
        print('No free port found near %d' % args.port, file=sys.stderr)
        return 1
    server.daemon_threads = True
    url = 'http://127.0.0.1:%d/' % server.server_address[1]
    threading.Thread(target=project.loop, daemon=True).start()
    print('')
    print('  CodeMap is watching  %s' % project.root)
    print('  %d files · %d functions · %d types   (scanned in %.2fs)' % (nfiles, nf, nt, time.time() - t0))
    print('')
    print('  Open:  %s' % url)
    print('  In VS Code: Ctrl+Shift+P (Cmd+Shift+P on Mac) -> "Simple Browser: Show" -> paste the address above')
    print('  Stop with Ctrl+C')
    print('', flush=True)
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        print('\n  stopped.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
