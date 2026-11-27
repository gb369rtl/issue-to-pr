"""Every changed Python file must compile and import, and must not call an API that does not exist.

Run by the runner inside the sandbox, with the repository's own Python (so the
check sees the same modules the tests do), not by the agent:

    python import_check.py < spec.json

The spec is {"root": "/workspace", "files": [{"path": "pkg/mod.py", "added": [12, 13]}]}.
For each file it:

1. compiles it, and reports a syntax error with its line;
2. finds the module name the file is imported under (the shortest dotted name
   whose spec points at this very file) and imports it, reporting the
   exception and the line where it was raised;
3. reads the bytecode of every function in the file and, on the lines the
   patch added, reports a global name that is neither defined in the imported
   module nor a builtin ("name 'x' is not defined" when that line runs), and
   an attribute that an imported module does not have ("module 'json' has no
   attribute 'loadz'"), which is how a call to an API that does not exist
   looks in code the tests never reach.

It prints one line, "ITP-IMPORT-CHECK <json>". Standard library only, and
written for every Python 3 a repository might use.
"""

import builtins
import dis
import importlib
import importlib.util
import io
import json
import os
import sys
import traceback
import types
import warnings

MARK = "ITP-IMPORT-CHECK "
ATTR_OPS = ("LOAD_ATTR", "LOAD_METHOD")
SKIP_OPS = ("EXTENDED_ARG", "CACHE", "NOP")


def line_numbers(code):
    """Each instruction with its source line, across the bytecode formats of Python 3.6 to 3.15."""
    current = None
    for ins in dis.get_instructions(code):
        line = None
        positions = getattr(ins, "positions", None)
        if positions is not None and positions.lineno is not None:
            line = positions.lineno
        else:
            start = getattr(ins, "line_number", None)
            if start is None and isinstance(ins.starts_line, int) and not isinstance(ins.starts_line, bool):
                start = ins.starts_line
            if start:
                current = start
            line = current
        yield ins, line


def code_objects(code):
    yield code
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            for inner in code_objects(const):
                yield inner


def module_name(root, path):
    """The dotted name this file is imported under, or None, and any error raised while looking."""
    target = os.path.realpath(os.path.join(root, path))
    parts = path[:-3].split("/") if path.endswith(".py") else path.split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    error = None
    for start in range(len(parts) - 1, -1, -1):
        name = ".".join(parts[start:])
        if not name:
            continue
        try:
            spec = importlib.util.find_spec(name)
        except ModuleNotFoundError:
            continue
        except BaseException as exc:  # a parent package failed to import
            error = error or exc
            continue
        origin = getattr(spec, "origin", None) if spec else None
        if origin and os.path.realpath(origin) == target:
            return name, None
    return None, error


def where(exc, root, path):
    """The line in the repository where an exception was raised, preferring the checked file itself."""
    if isinstance(exc, SyntaxError) and exc.filename:
        return exc.lineno, os.path.relpath(exc.filename, root) if os.path.isabs(exc.filename) else exc.filename
    frames = traceback.extract_tb(exc.__traceback__)
    target = os.path.realpath(os.path.join(root, path))
    inside = [f for f in frames if os.path.realpath(f.filename).startswith(os.path.realpath(root) + os.sep)]
    mine = [f for f in inside if os.path.realpath(f.filename) == target]
    frame = (mine or inside or frames or [None])[-1]
    if frame is None:
        return None, path
    return frame.lineno, os.path.relpath(os.path.realpath(frame.filename), os.path.realpath(root))


def has_attribute(module, attr):
    """True or False, as the module answers it (a module __getattr__ included); None if it answers with an error."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            getattr(module, attr)
        except AttributeError:
            return False
        except Exception:
            return None
    return True


def static_problems(code, module, added):
    """Undefined globals and missing module attributes on the added lines of the file's functions."""
    problems = []
    defined = set(vars(module)) | set(dir(builtins))
    stored_attrs = set()
    every = list(code_objects(code))
    for co in every:
        for ins in dis.get_instructions(co):
            if ins.opname in ("STORE_GLOBAL", "DELETE_GLOBAL"):
                defined.add(ins.argval)
            elif ins.opname == "STORE_ATTR":
                stored_attrs.add(ins.argval)
    for co in every:
        if co.co_name == "__annotate__":  # deferred annotations (3.14+) may name what exists only for type checkers
            continue
        instructions = list(line_numbers(co))
        for i, (ins, line) in enumerate(instructions):
            if ins.opname != "LOAD_GLOBAL" or line not in added:
                continue
            name = ins.argval
            if name not in defined:
                problems.append({"kind": "name", "line": line, "message": "name '%s' is not defined" % name})
                continue
            obj = vars(module).get(name)
            chain = name
            j = i + 1
            while isinstance(obj, types.ModuleType) and j < len(instructions):
                nxt, nxt_line = instructions[j]
                if nxt.opname in SKIP_OPS:
                    j += 1
                    continue
                if nxt.opname not in ATTR_OPS:
                    break
                attr = nxt.argval
                if attr in stored_attrs:
                    break
                found = has_attribute(obj, attr)
                if found is None:  # the module's own __getattr__ raised something else: do not guess
                    break
                if not found:
                    problems.append({"kind": "attribute", "line": nxt_line or line,
                                     "message": "%s.%s does not exist: module '%s' has no attribute '%s'"
                                                % (chain, attr, obj.__name__, attr)})
                    break
                obj = getattr(obj, attr)
                chain += "." + attr
                j += 1
    return problems


def check_file(root, entry):
    path = entry["path"]
    added = set(entry.get("added") or [])
    result = {"path": path, "module": None, "imported": False, "problems": []}
    try:
        with open(os.path.join(root, path), "rb") as fh:
            source = fh.read()
    except OSError as exc:
        result["problems"].append({"kind": "missing", "line": None, "message": str(exc)})
        return result
    try:
        code = compile(source, path, "exec", dont_inherit=True)
    except SyntaxError as exc:
        result["problems"].append({"kind": "syntax", "line": exc.lineno, "message": "SyntaxError: %s" % exc.msg})
        return result
    name, error = module_name(root, path)
    if name is None:
        if error is not None:
            line, file = where(error, root, path)
            result["problems"].append({"kind": "import", "line": line, "file": file,
                                       "message": "%s: %s" % (type(error).__name__, error)})
        return result
    result["module"] = name
    try:
        module = importlib.import_module(name)
    except BaseException as exc:
        line, file = where(exc, root, path)
        result["problems"].append({"kind": "import", "line": line, "file": file,
                                   "message": "%s: %s" % (type(exc).__name__, exc)})
        return result
    result["imported"] = True
    if added:
        result["problems"] += static_problems(code, module, added)
    return result


def main():
    spec = json.loads(sys.stdin.read())
    root = os.path.realpath(spec["root"])
    os.chdir(root)
    # Import the repository's modules, never this script's neighbours.
    here = os.path.dirname(os.path.realpath(__file__))
    sys.path[:] = [root] + [p for p in sys.path if p and os.path.realpath(p) != here]
    sys.dont_write_bytecode = True
    real_stdout = sys.stdout
    sys.stdout = io.StringIO()  # a module that prints at import must not corrupt the report
    try:
        files = [check_file(root, entry) for entry in spec.get("files", [])]
    finally:
        sys.stdout = real_stdout
    report = {"python": "%d.%d.%d" % sys.version_info[:3], "files": files}
    real_stdout.write(MARK + json.dumps(report) + "\n")
    real_stdout.flush()


if __name__ == "__main__":
    main()
