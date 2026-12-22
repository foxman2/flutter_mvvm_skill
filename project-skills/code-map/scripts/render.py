#!/usr/bin/env python3
"""Render a project map into the bundled canvas. Run from the project root."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
from functools import lru_cache
from pathlib import Path


TEMPLATE = Path(__file__).resolve().parents[1] / "templates/canvas.html"
DESIGN = Path("docs/code-map/modules.json")
CACHE = Path(".code-map")
VIEW = CACHE / "canvas.html"
INDEX = CACHE / "cache/index.json"
LIMIT = 1_000_000


def local(path):
    return (not path.is_absolute() and ".." not in path.parts
            and not any(p.is_symlink() for p in (path, *path.parents)))


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL)


def snapshot(scope):
    """Key both the presentation and its inputs, including uncommitted files."""
    try:
        if git("rev-parse", "--show-prefix").strip():
            raise ValueError("Run from the project root")
        head = git("rev-parse", "--verify", "HEAD").strip()
        branch = git("branch", "--show-current").decode().strip()
        version = "本地 " + (branch or "HEAD") + " · " + head[:7].decode()
    except (OSError, subprocess.CalledProcessError):
        return "本地工作树", None, None
    paths = git("--literal-pathspecs", "ls-files", "-z", "--cached", "--others",
                "--exclude-standard", "--", *scope).split(b"\0")
    files = {Path(os.fsdecode(p)) for p in paths if p}
    digest = hashlib.sha256(head + branch.encode())
    for path in [Path(__file__), TEMPLATE, DESIGN, *sorted(files)]:
        if path in files and (CACHE in path.parents or not local(path) or not path.is_file()):
            continue
        part = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                part.update(block)
        digest.update(os.fsencode(path.name if path.is_absolute() else path) + b"\0" + part.digest())
    try:
        ignored = git("check-ignore", "--no-index", "--",
                      VIEW.as_posix(), INDEX.as_posix(), DESIGN.as_posix())
        cacheable = (set(ignored.splitlines()) == {VIEW.as_posix().encode(), INDEX.as_posix().encode()}
                     and local(VIEW) and local(INDEX) and not git("ls-files", "--", CACHE.as_posix()))
    except subprocess.CalledProcessError:
        cacheable = False
    return version, files, digest.hexdigest() if cacheable else None


def manifest(key, data):
    return json.dumps({"input": key, "canvas": hashlib.sha256(data).hexdigest()}, sort_keys=True).encode()


def cached(key):
    if key and VIEW.is_file() and INDEX.is_file() and VIEW.stat().st_size < LIMIT:
        data = VIEW.read_bytes()
        if data and INDEX.read_bytes() == manifest(key, data):
            return data
    return None


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fp:
        fp.write(data)
    os.replace(fp.name, path)


def locate(lines, symbol):
    """Prefer declarations. A #focus narrows a long declaration to a token."""
    qualified, _, focus = symbol.partition("#")
    start, stop = 0, len(lines)
    for token in qualified.split("."):
        word = re.compile(r"(?<!\w)" + re.escape(token) + r"(?!\w)")
        matches = [i for i in range(start, stop) if word.search(lines[i])]
        if not matches:
            return None

        def rank(i):
            before = lines[i][:word.search(lines[i]).start()].strip()
            if re.search(r"\b(class|enum|interface|struct|extension|def|function|func|get)\s*$", before):
                return 0
            if before and re.fullmatch(r"[\w<>,? \[\]]+", before) and before not in ("return", "await"):
                return 1
            return 2

        start = min(matches, key=rank)
        # Do not resolve a missing member against the next top-level type.
        if re.search(r"\b(class|enum|interface|struct|extension)\s+$",
                     lines[start][:word.search(lines[start]).start()]):
            stop = next((i for i in range(start + 1, stop)
                         if re.match(r"^(?:\w+ )*(?:class|enum|interface|struct|extension) ", lines[i])), stop)
    if focus:
        word = re.compile(r"(?<!\w)" + re.escape(focus) + r"(?!\w)")
        indent = len(lines[start]) - len(lines[start].lstrip())
        for i in range(start, stop):
            text = lines[i].lstrip()
            if i > start and text and len(lines[i]) - len(text) <= indent:
                # A multiline signature can close at the declaration's indentation.
                if not text.startswith((")", "})", "])", "{")):
                    break
            if word.search(text):
                return i
        return None
    return start


class Map:
    def __init__(self, design, files):
        self.design = design
        self.files = files
        self.missing = []
        self.leaves = 0

    @lru_cache(maxsize=None)
    def read(self, name):
        path = Path(name)
        if (not local(path) or not path.is_file() or CACHE in path.parents
                or (self.files is not None and path not in self.files)):
            return None
        if path.stat().st_size > 2_000_000:
            return []
        try:
            return path.read_text(encoding="utf-8").splitlines()
        except UnicodeDecodeError:
            return []

    def snippet(self, name, symbol):
        lines = self.read(name)
        if lines is not None and not symbol:
            return [name, None, []]
        start = locate(lines, symbol) if lines else None
        if start is None:
            self.missing.append(f"{name} {symbol}")
            return [f"{name} · {symbol} · 待核实", None, []]
        excerpt = textwrap.dedent("\n".join(lines[start:start + 10])).rstrip()
        return [name, start + 1, excerpt.splitlines()]

    def sources(self, entries, refs):
        if not refs:
            return [self.snippet(path, symbol) for path, symbols in entries.items()
                    for symbol in symbols or [""]]
        result = []
        for ref in refs:
            paths = [path for path, symbols in entries.items() if ref.split("#")[0] in symbols]
            if len(paths) == 1:
                result.append(self.snippet(paths[0], ref))
            else:
                self.missing.append(ref)
                result.append([ref + " · 待核实", None, []])
        return result

    def node(self, item, inherited=None):
        if isinstance(item, str):
            item = {"name": item}
        node = {k: item[k] for k in ("name", "role", "label", "icon", "shared") if k in item}
        entries = item.get("entries", inherited or {})
        children = (item.get("groups") or item.get("features") or item.get("children"))
        if children:
            node["children"] = [self.node(child, entries) for child in children]
            if any(child.get("groupOnly") for child in node["children"]):
                node["groupSources"] = self.sources(entries, [])
        else:
            self.leaves += 1
            refs = item.get("refs", [])
            if not refs and "entries" not in item and inherited:
                node.update(groupOnly=True, label="分组入口")
            else:
                node["sources"] = self.sources(entries, refs)
                node.setdefault("label", (refs or [s for syms in entries.values() for s in syms]
                                           or list(entries) or ["源码待核实"])[0].split("#")[0])
        return node

    def flow_catalog(self, tree, startup):
        # A flow is rendered once and shared by all of its target branches.
        if self.design.get("flow"):
            raise ValueError("Move the single flow into flows and specify its targets before rendering")
        flows = self.design.get("flows", [])
        if not flows:
            return None
        catalog = {"name": "主要调用流程", "catalog": True, "children": []}
        names = set()
        for i, spec in enumerate(flows):
            name = spec["name"]
            if not name or name in names or not spec.get("children") or not spec.get("targets"):
                raise ValueError(f"Expected a unique flow with targets and steps: {name}")
            names.add(name)
            steps = set()
            for step in spec["children"]:
                title = step["name"]
                if not title or title in steps or not any(step.get("entries", {}).values()):
                    raise ValueError(f"Expected distinct steps with source anchors: {name}")
                steps.add(title)
            chain = self.node(spec)
            for path in spec["targets"]:
                if not isinstance(path, list) or not path:
                    raise ValueError(f"Expected a feature path in {name}")
                choices = tree["children"] + ([startup] if startup else [])
                for part in path:
                    matches = [node for node in choices if node["name"] == part]
                    if len(matches) != 1:
                        raise ValueError(f"Missing or ambiguous flow target in {name}: {path}")
                    node = matches[0]
                    choices = node.get("children", [])
                node.setdefault("flowIds", []).append(i)
            chain["category"] = spec["targets"][0][0]
            catalog["children"].append(chain)

        def connect(node, inherited):
            # Inherit direct associations only. A sibling's flows never propagate down.
            direct = inherited.union(node.get("flowIds", []))
            visible = direct.copy()
            for child in node.get("children", []):
                visible.update(connect(child, direct))
            if visible:
                node["flowIds"] = sorted(visible)
            return visible

        for root in tree["children"] + ([startup] if startup else []):
            connect(root, set())
        return catalog

    def data(self, version):
        spec = self.design
        modules = spec["modules"]
        tree = {"name": spec["name"], "role": spec.get("role", ""),
                "children": [self.node(m) for m in modules]}
        counts = f"{sum(len(m['groups']) for m in modules)} 个分组 · {self.leaves} 个细分功能"
        stages = []
        for name, value in spec.get("entryPoints", {}).items():
            if isinstance(value, list):
                value = {"label": Path(value[0]).name, "entries": {p: [] for p in value}}
            stages.append(self.node(dict(value, name=name)))
        startup = {"name": "应用入口", "shared": True, "children": stages} if stages else None
        flow = self.flow_catalog(tree, startup)
        return dict(tree=tree, startup=startup, flow=flow, related=spec.get("related", {}),
                    counts=counts, version=version, revision=version.split(" · ")[-1])


def render(design, version, files):
    model = Map(design, files)
    payload = json.dumps(model.data(version), ensure_ascii=False, separators=(",", ":"))
    for ref in model.missing:
        print("待核实", ref, file=sys.stderr)
    # Embed JSON as data only. Never interpolate project strings into markup.
    payload = payload.replace("<", r"\u003c").replace("\\\\", r"\u005c").replace(r'\"', r"\u0022")
    template = TEMPLATE.read_text(encoding="utf-8")
    if template.count("__CODE_MAP_DATA__") != 1:
        raise ValueError("Invalid canvas template")
    data = template.replace("__CODE_MAP_DATA__", payload).encode()
    if len(data) >= LIMIT:
        raise ValueError("Canvas exceeds the inline size limit")
    return data, not model.missing


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="New absolute output path outside the project")
    parser.add_argument("--cache", action="store_true", help="Save a validated full canvas on miss")
    args = parser.parse_args()
    if (not args.out.is_absolute() or args.out.exists() or args.out.is_symlink()
            or args.out.resolve().is_relative_to(Path.cwd())):
        parser.error("Use a new absolute output path outside the project")
    if not local(DESIGN) or not DESIGN.is_file():
        parser.error(f"Missing or unsafe {DESIGN}")
    raw = DESIGN.read_bytes()
    design = json.loads(raw)
    scope = design.get("scope", [])
    if not isinstance(scope, list) or any(not p or not local(Path(p)) for p in scope):
        parser.error("Invalid scope")
    version, files, key = snapshot(scope) if scope else ("本地工作树", None, None)
    data = cached(key)
    result = "HIT"
    if data is None:
        data, verified = render(design, version, files)
        result = "MISS"
        if args.cache and key and verified:
            if snapshot(scope)[2] != key or DESIGN.read_bytes() != raw:
                parser.error("Inputs changed while rendering. Run again.")
            atomic_write(VIEW, data)
            atomic_write(INDEX, manifest(key, data))
            result += " SAVED"
    with args.out.open("xb") as out:
        out.write(data)
    print(result, version, args.out)


if __name__ == "__main__":
    main()
