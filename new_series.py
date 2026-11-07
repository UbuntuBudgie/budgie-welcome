#!/usr/bin/env python3
"""
new_series.py - roll budgie-welcome forward to a new Ubuntu series.

Mirrors what commit ba04884 ("Add stonking config") did by hand:

  * budgie-welcome        : add the new codename to the app_code_names set
  * data/config/*.json    : wherever the previous series has a key
                            ("stonking": [...]), clone that block under the
                            new codename, placed straight after the old one
  * everything else       : any remaining mention of the old codename / old
                            version is listed so you can review it by hand
                            (snap/snapcraft.yaml, packages.json, ...)

JSON is edited as TEXT, not re-serialised, so the existing formatting
(`"key" : value`, indentation, key order) is preserved and the git diff
contains only the added blocks.

Examples
--------
  # preview only
  python3 new_series.py --old stonking --new tenacious --old-version 26.10 --new-version 27.04 --dry-run

  # apply, from the repo root
  python3 new_series.py --old stonking --new tenacious --old-version 26.10 --new-version 27.04

It is idempotent: re-running when the new codename is already present does
nothing.
"""

import argparse
import difflib
import os
import re
import sys

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "dist", "build"}
MAIN_SCRIPT = "budgie-welcome"
JSON_DIR = os.path.join("data", "config")


# --------------------------------------------------------------------------
# JSON handling (text based, string-aware)
# --------------------------------------------------------------------------

class _Frame:
    """One JSON object or array while scanning."""

    def __init__(self, kind):
        self.kind = kind          # '{' or '['
        self.keys = set()         # keys seen directly in this object
        self.clones = []          # (key_start, value_start, value_end)


def _skip_ws(text, i):
    while i < len(text) and text[i] in " \t\r\n":
        i += 1
    return i


def _read_string(text, i):
    """text[i] == '"'. Return (decoded-ish value, index after closing quote)."""
    j = i + 1
    while j < len(text):
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if c == '"':
            return text[i + 1:j], j + 1
        j += 1
    raise ValueError("unterminated string in JSON text")


def _value_end(text, i):
    """Return the index just past the JSON value that starts at text[i]."""
    c = text[i]
    if c == '"':
        return _read_string(text, i)[1]
    if c in "{[":
        depth = 0
        j = i
        while j < len(text):
            ch = text[j]
            if ch == '"':
                j = _read_string(text, j)[1]
                continue
            if ch in "{[":
                depth += 1
            elif ch in "}]":
                depth -= 1
                if depth == 0:
                    return j + 1
            j += 1
        raise ValueError("unbalanced brackets in JSON text")
    # number / true / false / null
    j = i
    while j < len(text) and text[j] not in ",}] \t\r\n":
        j += 1
    return j


def clone_codename_keys(text, old, new):
    """
    Return (new_text, n_clones, warnings).

    For every object that has key `old` but not key `new`, insert a copy of
    the `old` entry (renamed to `new`) immediately after it.
    """
    stack = []
    finished = []   # frames that have clone candidates, collected on close
    warnings = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == '"':
            start = i
            s, i = _read_string(text, i)
            after = _skip_ws(text, i)
            is_key = (stack and stack[-1].kind == "{"
                      and after < n and text[after] == ":")
            if is_key:
                frame = stack[-1]
                frame.keys.add(s)
                vstart = _skip_ws(text, after + 1)
                if s == old:
                    vend = _value_end(text, vstart)
                    frame.clones.append((start, after, vstart, vend))
            continue
        if c in "{[":
            stack.append(_Frame(c))
        elif c in "}]":
            frame = stack.pop()
            if frame.clones:
                finished.append(frame)
        i += 1

    inserts = []
    for frame in finished:
        if new in frame.keys:
            continue
        for key_start, colon, vstart, vend in frame.clones:
            line_start = text.rfind("\n", 0, key_start) + 1
            indent = text[line_start:key_start]
            multiline = indent.strip() == ""   # key is first thing on its line
            sep = "\n" + indent if multiline else " "
            between = text[key_start + len(old) + 2:vstart]  # e.g. ' : '
            value = text[vstart:vend]
            if re.search(r'"%s"' % re.escape(old), value):
                warnings.append(
                    "cloned block for '%s' still mentions '%s' - check it"
                    % (new, old))
            block = '%s,%s"%s"%s%s' % ("", sep, new, between, value)
            inserts.append((vend, "," + block[1:]))

    # apply back-to-front so earlier offsets stay valid
    for pos, snippet in sorted(inserts, key=lambda t: t[0], reverse=True):
        text = text[:pos] + snippet + text[pos:]
    return text, len(inserts), warnings


# --------------------------------------------------------------------------
# budgie-welcome (python) handling
# --------------------------------------------------------------------------

_SET_RE = re.compile(r"(app_code_names\s*=\s*\{)([^}]*)(\})", re.S)


def add_to_code_names(text, new):
    m = _SET_RE.search(text)
    if not m:
        return text, False, "app_code_names set not found"
    body = m.group(2)
    items = list(re.finditer(r"""(['"])(\w+)\1""", body))
    if not items:
        return text, False, "app_code_names set is empty / unparseable"
    if any(it.group(2) == new for it in items):
        return text, False, None
    last = items[-1]
    q = last.group(1)
    new_body = body[:last.end()] + ", %s%s%s" % (q, new, q) + body[last.end():]
    return text[:m.start(2)] + new_body + text[m.end(2):], True, None


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def write(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(data)


def show_diff(path, before, after):
    sys.stdout.writelines(difflib.unified_diff(
        before.splitlines(True), after.splitlines(True),
        "a/" + path, "b/" + path))


def iter_text_files(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            path = os.path.join(dirpath, name)
            try:
                yield path, read(path)
            except (UnicodeDecodeError, OSError):
                continue


def main():
    ap = argparse.ArgumentParser(
        description="Roll budgie-welcome config forward to a new Ubuntu series.")
    ap.add_argument("--old", required=True, help="previous codename, e.g. stonking")
    ap.add_argument("--new", required=True, help="new codename, e.g. tenacious")
    ap.add_argument("--old-version", help="previous version, e.g. 26.10 (review report only)")
    ap.add_argument("--new-version", help="new version, e.g. 27.04 (review report only)")
    ap.add_argument("--repo", default=".", help="repo root (default: cwd)")
    ap.add_argument("--dry-run", action="store_true", help="show diffs, write nothing")
    args = ap.parse_args()

    old, new = args.old.lower(), args.new.lower()
    root = os.path.abspath(args.repo)
    if not os.path.isfile(os.path.join(root, MAIN_SCRIPT)):
        sys.exit("error: %s not found in %s - run from the repo root or use --repo"
                 % (MAIN_SCRIPT, root))

    touched = set()
    problems = []

    # 1. main script ---------------------------------------------------------
    path = os.path.join(root, MAIN_SCRIPT)
    before = read(path)
    after, changed, err = add_to_code_names(before, new)
    if err:
        problems.append("%s: %s" % (MAIN_SCRIPT, err))
    if changed:
        print("== %s: added '%s' to app_code_names" % (MAIN_SCRIPT, new))
        if args.dry_run:
            show_diff(MAIN_SCRIPT, before, after)
        else:
            write(path, after)
        touched.add(path)

    # 2. JSON configs --------------------------------------------------------
    cfg_dir = os.path.join(root, JSON_DIR)
    if os.path.isdir(cfg_dir):
        for name in sorted(os.listdir(cfg_dir)):
            if not name.endswith(".json"):
                continue
            path = os.path.join(cfg_dir, name)
            rel = os.path.relpath(path, root)
            before = read(path)
            try:
                after, count, warns = clone_codename_keys(before, old, new)
            except ValueError as exc:
                problems.append("%s: %s" % (rel, exc))
                continue
            for w in warns:
                problems.append("%s: %s" % (rel, w))
            if count:
                print("== %s: cloned '%s' -> '%s' (%d block%s)"
                      % (rel, old, new, count, "" if count == 1 else "s"))
                if args.dry_run:
                    show_diff(rel, before, after)
                else:
                    write(path, after)
                touched.add(path)
            elif old not in before:
                print("-- %s: no '%s' entry, left alone" % (rel, old))
            else:
                print("-- %s: already has '%s' (or '%s' is not a key), left alone"
                      % (rel, new, old))
    else:
        problems.append("%s not found" % JSON_DIR)

    # 3. review report -------------------------------------------------------
    needles = [old]
    if args.old_version:
        needles.append(args.old_version)
    hits = []
    for path, content in iter_text_files(root):
        if path in touched or os.path.abspath(path) == os.path.abspath(__file__):
            continue
        for lineno, line in enumerate(content.splitlines(), 1):
            if any(nd in line for nd in needles) and new not in line:
                hits.append((os.path.relpath(path, root), lineno, line.strip()))

    if hits:
        print("\n== Review manually (mentions of %s not handled automatically):"
              % " / ".join(needles))
        for rel, lineno, line in hits:
            print("  %s:%d: %s" % (rel, lineno, line[:110]))
    if problems:
        print("\n== Warnings:")
        for p in problems:
            print("  " + p)

    if args.dry_run:
        print("\n(dry run - nothing written)")
    elif not touched:
        print("\nNothing to change.")
    if args.new_version:
        print("\nNew series: %s (%s)" % (new, args.new_version))


if __name__ == "__main__":
    main()
