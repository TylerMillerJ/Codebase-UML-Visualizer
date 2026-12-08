# ---------------------------------------------------------------------------
# Parsers: turn one source file into functions, types (structs/classes/...),
# fields, method declarations, call sites and object creations.
# Python uses the real `ast` module. The brace languages (C, C++, C#, Java,
# Go, Rust, JavaScript, TypeScript) use a comment/string stripper plus a
# brace-block scanner, so half-typed code never crashes the parser.
# ---------------------------------------------------------------------------
import ast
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
