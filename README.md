# Codebase UML Visualizer

Since AI is coding many projects at rapid paces which is hard to consume, and second, very large codebases can be difficult to learn for new programmers on the project, here is a visualization tool I am working on to help track and visual codebases, changes over time, visualize relationships and dependencies with support for Python, JavaScript, TypeScript (incl. JSX/TSX), C, C++, C#, Java, Go, Rust.

A live, interactive UML and call-graph view of your codebase. It sits next to your editor and redraws every time you save.

![Whole codebase: every file as a frame, with structs, classes and functions as UML boxes and lines for calls, creation, params, fields and inheritance](docs/overview.png)

![Selecting a method highlights what it calls and what calls it; the side panel shows its signature, callers, data types and source](docs/detail.png)

- **Functions and methods** are boxes that show their parameters and return types.
- **Structs, classes, enums, interfaces and traits** are UML boxes. Each one lists its fields (with types) and its methods.
- **Connectors** between boxes:
  - blue: *calls*
  - green dashed: *creates*
  - amber dotted: *takes param / returns*
  - purple with a diamond: *has field of type*
  - cyan with a hollow arrow: *extends / implements*
- **Whole-codebase screen:** each file is a frame. Zoom out and you get one combined line per pair of connected files. Anything with no connections is dashed and labelled *not connected*. **Hide unconnected** filters those out.
- **Live:** save a file and new functions, calls, fields and structs flash green. New lines draw themselves in, and removed ones fade out in red. Every change is listed in the **Live edits** tab. If you save code with a syntax error, the file's frame turns red and the last good version stays on screen.
- **Click** any box to see what it calls, what calls it, the data it creates, takes or returns, unresolved library calls, and its source.
- **▶ Trace what it runs / ◀ Trace who runs it** animates the whole call chain.
- **Double-click** a box to jump to that line in VS Code.

Languages: Python, JavaScript, TypeScript (incl. JSX/TSX), C, C++, C#, Java, Go, Rust.

## Run it

You only need Python 3.8+. There's nothing to install.

```bash
python codemap.py path/to/your/project
```

It prints an address (`http://127.0.0.1:8765/`) and opens it in your browser.

### Put it beside VS Code

1. `Ctrl+Shift+P` (`Cmd+Shift+P` on Mac) → **Simple Browser: Show** → paste `http://127.0.0.1:8765/`
2. Drag that tab to the right half of the editor.
3. Optional: turn on **File → Auto Save** so the diagram updates while you type, without pressing save.

For **double-click → open in VS Code** to work, the `code` command must be on your PATH. On Mac, run `Ctrl/Cmd+Shift+P` → *Shell Command: Install 'code' command in PATH*. The Windows installer adds it automatically. To use a different editor, set `CODEMAP_EDITOR`, e.g. `CODEMAP_EDITOR="cursor -g {file}:{line}"`.

### Start it automatically with the project (optional)

Put `codemap.py` somewhere and add this to your project's `.vscode/tasks.json`:

```json
{
  "version": "2.0.0",
  "tasks": [{
    "label": "CodeMap",
    "type": "shell",
    "command": "python /path/to/codemap.py ${workspaceFolder} --no-browser",
    "isBackground": true,
    "runOptions": { "runOn": "folderOpen" },
    "problemMatcher": []
  }]
}
```

## Options

| flag | what it does |
|---|---|
| `--port 9000` | use another port (it picks the next free one automatically if busy) |
| `--no-browser` | don't open a browser window |
| `--ignore generated` | skip a folder or file name (repeatable) |
| `--interval 0.2` | how often to check for saves, in seconds (default 0.4) |

It already skips `node_modules`, `.git`, `venv`, `build`, `dist`, `target`, `bin`, `obj`, hidden folders, `*.min.js`, `*.d.ts`, and files over 600 KB.

## Controls

| | |
|---|---|
| drag background | pan |
| mouse wheel / pinch | zoom (zoom far out for the whole-codebase overview, click a file to dive in) |
| drag a box header | move that box (remembered per project) |
| drag a file's title bar | move the whole file |
| double-click file title | collapse / expand that file |
| `/` | search |
| `F` | fit everything |
| `Esc` | clear selection / stop trace |
| chips in the top bar | show/hide each kind of connector |
| **Re-layout** | forget dragged positions |

## How it works and its limits

`codemap.py` polls your folder about twice a second. When a file changes it re-parses only that file, rebuilds the graph, and pushes an update to the page over Server-Sent Events. Everything stays on your computer: the server only listens on `127.0.0.1`.

Python files are parsed with Python's real `ast` module. The other languages use a fast, error-tolerant scanner. It understands braces, comments, strings and declarations, so half-typed code never crashes it, but it isn't a full compiler. That means:

- Calls are matched **by name, within the same language**. For `self.x()` / `this.x()`, `Type::x()`, fields with declared types, and parameters with declared types, the match is exact. When a call is on a local variable of unknown type (`thing.save()`) and exactly one method in your code has that name, it's linked as a **guess**. Guesses are drawn fainter and marked `?` in the side panel.
- Calls into libraries (`print`, `fmt.Println`, `console.log`) aren't drawn. They're listed under *Library / unresolved calls*.
- The diagram is built from your source code, not from running the program, so it shows every call path that exists in the code. It can't show which ones a particular run used.
- C/C++ macros and heavy template metaprogramming can confuse the scanner.

## Files

- `codemap.py`: the whole app, a single file. This is the only file you need.
- `src/`: the same code split up for editing (`parsers.py`, `server.py`, `ui.html`). `python build.py` bundles it back into `codemap.py`.
- `docs/`: the screenshots used in this README.
