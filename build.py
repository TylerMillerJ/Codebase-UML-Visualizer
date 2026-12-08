import re, pathlib
src = pathlib.Path(__file__).parent / 'src'
parsers = (src / 'parsers.py').read_text()
server = (src / 'server.py').read_text()
ui = (src / 'ui.html').read_text()
assert "'''" not in ui
server = server.replace("from parsers import LANG_BY_EXT, parse_source  # (removed by build.py)\n", "")
server = server.replace("UI_HTML = None  # filled in by build.py; in development ui.html is read from disk", "UI_HTML = r'''" + ui + "'''")
head = '''#!/usr/bin/env python3
"""
CodeMap - live, interactive UML / call-graph view of a code folder.

    python codemap.py path/to/your/project

Opens http://127.0.0.1:8765 . Needs only Python 3.8+ (no installs).
Supports: Python, JavaScript, TypeScript, C, C++, C#, Java, Go, Rust.
"""
'''
parsers = parsers.replace('import ast\n', '', 1)
out = head + 'import ast\n' + parsers + '\n\n' + server
out = re.sub(r'\n(import argparse\n)', r'\n\1', out)
(pathlib.Path(__file__).parent / 'codemap.py').write_text(out)
print('built codemap.py', len(out), 'bytes')
