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
ANTIGRAVITY_TEMPLATE = Path(__file__).resolve().parents[1] / "templates/antigravity.html"
DESIGN = Path("docs/code-map/modules.json")
CACHE = Path(".code-map")
VIEW = CACHE / "canvas.html"
INDEX = CACHE / "cache/index.json"
LIMIT = 1_000_000
WARN_LIMIT = 800_000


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


def revision(ref):
    return git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()


def read_patch(name, base, head):
    """Read one reviewed path, never the entire dirty tree."""
    path = Path(name)
    if (not path.name or not local(path) or path.is_dir() or ".git" in path.parts
            or CACHE in path.parents or path.as_posix() != name):
        raise ValueError(f"Invalid diff path: {path}")
    command = ["-c", "diff.suppressBlankEmpty=false", "--literal-pathspecs", "diff"]
    options = ["--raw", "-z", "--patch", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames",
               "--unified=1", "--inter-hunk-context=0"]
    refs = [base, head] if head else [base]
    output = git(*command, *options, *refs, "--", name)
    if not output and not head and git("--literal-pathspecs", "ls-files", "--others",
                                       "--exclude-standard", "-z", "--", name):
        result = subprocess.run(["git", *command, "--no-index", *options, "--", os.devnull, name],
                                stdout=subprocess.PIPE)
        if result.returncode != 1:
            raise ValueError(f"Cannot compare new file: {name}")
        output = result.stdout
    if not output:
        return ""
    # A literal pathspec can still match descendants of a deleted directory.
    raw, separator, patch = output.partition(b"\0\0")
    if not separator or raw.split(b"\0")[1:] != [os.fsencode(name)] or b"\0" in patch:
        raise ValueError(f"Expected a single text file: {name}")
    return patch.decode()


def check_key(key, file):
    """关键行只能指向本次选中的增删行，不能借用同文件的其他改动。"""
    name = file["path"]
    if not isinstance(key, dict) or not key or set(key) - {"old", "new"}:
        raise ValueError(f"Invalid key lines for {name}")
    for side, ranges in key.items():
        column = 0 if side == "old" else 1
        changed = {row[column] for h in file["hunks"] for row in h if row[1-column] is None}
        if not isinstance(ranges, list) or not ranges:
            raise ValueError(f"Invalid key lines for {name}")
        for pair in ranges:
            if (not isinstance(pair, list) or len(pair) != 2 or any(type(n) is not int for n in pair)
                    or pair[0] > pair[1] or not changed.issuperset(pair)):
                raise ValueError(f"Key lines outside the selected diff for {name}")


def file_diff(item, base, head):
    if isinstance(item, str):
        item = {"path": item}
    name = item["path"]
    hunks = []
    for line in read_patch(name, base, head).split("\n"):
        header = re.match(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
        if header:
            old, new = map(int, header.groups())
            hunks.append([])
        elif hunks and line and line[0] in " +-":
            before = old if line[0] != "+" else None
            after = new if line[0] != "-" else None
            hunks[-1].append([before, after, line[1:]])
            old += before is not None
            new += after is not None
    if not hunks:
        raise ValueError(f"No text diff for {name}. Check the comparison and file type.")
    if "hunks" in item:
        selected = item["hunks"]
        if not selected or any(type(i) is not int or not 1 <= i <= len(hunks) for i in selected):
            raise ValueError(f"Invalid hunk selection for {name}")
        hunks = [h for i, h in enumerate(hunks, 1) if i in selected]
    rows = [line for hunk in hunks for line in hunk]
    file = dict(path=name, label=item.get("label"), hunks=hunks, key=item.get("key"),
                plus=sum(i is None for i, _, _ in rows), minus=sum(j is None for _, j, _ in rows))
    if file["key"] is not None:
        check_key(file["key"], file)
    return file


def change_points(points, files):
    """前后描述来自核对结果。每段证据只引用既有 Git 差异，不接收代码正文。"""
    if not isinstance(points, list) or not points:
        raise ValueError("Expected nonempty change points")
    by_path = {f["path"]: f for f in files}
    result = []
    for point in points:
        if not isinstance(point, dict) or not all(
                isinstance(point.get(k), str) and point[k].strip() for k in ("name", "before", "after")):
            raise ValueError("Each point needs a name, before and after")
        evidence = point.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            raise ValueError(f"Missing evidence for {point['name']}")
        parts = []
        for part in evidence:
            file = by_path.get(part.get("path")) if isinstance(part, dict) else None
            if not file:
                raise ValueError(f"Evidence must reference a selected file for {point['name']}")
            key = part.get("key", file["key"])
            check_key(key, file)
            if "highlight" in part and not isinstance(part["highlight"], str):
                raise ValueError(f"Expected text to highlight for {point['name']}")
            parts.append(dict(path=file["path"], key=key, label=part.get("label") or file["label"],
                              highlight=part.get("highlight")))
        result.append(dict(name=point["name"], before=point["before"], after=point["after"],
                           icon=point.get("icon"), evidence=parts))
    return result


def review_target(data, item, extra):
    """定位已有功能或本次展示的临时卡片，不写入项目地图。"""
    if ("feature" in item) == ("title" in item):
        raise ValueError("Specify either feature or title")
    if "feature" in item:
        node = tree = data["tree"]
        for name in item["feature"]:
            children = node.get("children", [])
            if node is tree:
                children = children + [data["startup"], data["flow"]]
            matches = [c for c in children if c and c["name"] == name]
            if len(matches) != 1:
                raise ValueError(f"Missing or ambiguous feature: {name}")
            node = matches[0]
        if "children" in node or "comparison" in node or "impact" in node:
            raise ValueError(f"Expected a distinct leaf: {node['name']}")
    else:
        title = item["title"]
        if not isinstance(title, str) or not title.strip() or any(c["name"] == title for c in extra):
            raise ValueError(f"Expected a distinct title: {title}")
        node = {"name": title, "icon": "file-diff" if "files" in item else "info"}
        extra.append(node)
    return node


def attach_changes(data, spec):
    """只有真实差异标红。黄点由核对过的影响原因提供，不能从文件或关联关系推断。"""
    if not spec["changes"]:
        raise ValueError("No changes selected")
    head = revision(spec["head"]) if spec.get("head") else None
    base = revision(spec.get("base", head + "^" if head else "HEAD"))
    extra = []
    for change in spec["changes"]:
        node = review_target(data, change, extra)
        files = [file_diff(item, base, head) for item in change["files"]]
        if not files or len({f["path"] for f in files}) != len(files):
            raise ValueError("Each change needs a nonempty list of distinct files")
        comparison = dict(base=base[:7], head=head[:7] if head else "工作区", files=files)
        if "points" in change:
            comparison["points"] = change_points(change["points"], files)
            if not isinstance(change.get("summary"), str) or not change["summary"].strip():
                raise ValueError("Summarize the change for the collapsed module")
        node["comparison"] = comparison
        if change.get("summary"):
            node["role"] = change["summary"]
    for impact in spec.get("impacts", []):
        reason = impact.get("reason")
        if not isinstance(reason, str) or not reason.strip() or "files" in impact:
            raise ValueError("Each possible impact needs a reason and no diff files")
        node = review_target(data, impact, extra)
        node["impact"] = reason.strip()
    if extra:
        data["tree"]["children"].append(dict(name="本次改动", icon="file-diff", children=extra))
    data["diffId"] = hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()[:16]


def render(design, version, files, changes=None):
    model = Map(design, files)
    content = model.data(version)
    if changes is not None:
        attach_changes(content, changes)
    payload = json.dumps(content, ensure_ascii=False, separators=(",", ":"))
    for ref in model.missing:
        print("待核实", ref, file=sys.stderr)
    # Embed JSON as data only. Never interpolate project strings into markup.
    payload = payload.replace("<", r"\u003c").replace("\\\\", r"\u005c").replace(r'\"', r"\u0022")
    template = TEMPLATE.read_text(encoding="utf-8")
    if template.count("__CODE_MAP_DATA__") != 1:
        raise ValueError("Invalid canvas template")
    data = template.replace("__CODE_MAP_DATA__", payload).encode()
    if len(data) >= LIMIT:
        # 仅在超限时区分底图自身超限与本次差异叠加超限，不截断也不裁剪功能树。
        if changes is None:
            raise ValueError(f"Canvas exceeds the inline size limit: base map itself is {len(data)} bytes")
        base_payload = json.dumps(Map(design, files).data(version), ensure_ascii=False, separators=(",", ":"))
        base_payload = base_payload.replace("<", r"\u003c").replace("\\\\", r"\u005c").replace(r'\"', r"\u0022")
        base_data = template.replace("__CODE_MAP_DATA__", base_payload).encode()
        if len(base_data) >= LIMIT:
            raise ValueError(
                f"Canvas exceeds the inline size limit: base map itself is {len(base_data)} bytes; "
                "splitting diff will not resolve it"
            )
        raise ValueError(f"Canvas exceeds the inline size limit ({len(data)} bytes); split diff by feature")
    if len(data) >= WARN_LIMIT:
        # 与 LIMIT 同口径统计未包宿主壳的原始画布字节数，确保 Codex 与 Antigravity 判定一致。
        print(f"容量预警 原始画布已达 {len(data)} / {LIMIT} 字节", file=sys.stderr)
    return data, not model.missing


def wrap_antigravity(data):
    """将固定画布原样包入 Antigravity 宿主适配壳，不改动 canvas.html 与本地缓存。"""
    shell = ANTIGRAVITY_TEMPLATE.read_text(encoding="utf-8")
    marker = "<!-- __CODE_MAP_CANVAS__ -->"
    if shell.count(marker) != 1:
        raise ValueError("Invalid Antigravity shell template")
    return shell.replace(marker, data.decode("utf-8"), 1).encode("utf-8")


def main():
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="New absolute output path outside the project")
    parser.add_argument("--antigravity", action="store_true",
                        help="Wrap output in the minimal Antigravity HTML shell (cache stays raw)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--cache", action="store_true", help="Save a validated full canvas on miss")
    mode.add_argument("--diff", type=argparse.FileType("r", encoding="utf-8"),
                      help="Show reviewed changes from a JSON selection (use - for stdin)")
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
    data = None if args.diff else cached(key)
    result = "HIT"
    if data is None:
        if args.diff:
            try:
                changes = json.load(args.diff)
                if not isinstance(changes, dict):
                    raise ValueError("Expected a JSON object")
                data, verified = render(design, version, files, changes)
            except (ValueError, TypeError, KeyError, subprocess.CalledProcessError) as exc:
                parser.error(f"Cannot render diff: {exc}")
        else:
            data, verified = render(design, version, files)
        result = "MISS"
        if args.cache and key and verified:
            if snapshot(scope)[2] != key or DESIGN.read_bytes() != raw:
                parser.error("Inputs changed while rendering. Run again.")
            atomic_write(VIEW, data)
            atomic_write(INDEX, manifest(key, data))
            result += " SAVED"
    output = wrap_antigravity(data) if args.antigravity else data
    with args.out.open("xb") as out:
        out.write(output)
    print(result, version, args.out)


if __name__ == "__main__":
    main()
