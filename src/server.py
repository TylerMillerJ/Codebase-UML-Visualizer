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

from parsers import LANG_BY_EXT, parse_source  # (removed by build.py)

UI_HTML = None  # filled in by build.py; in development ui.html is read from disk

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
