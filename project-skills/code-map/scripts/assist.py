#!/usr/bin/env python3
"""Code Map 辅助脚本：按需精确查图、从 Git diff 生成标准改动骨架与锚点体检、批量前置校验。

在项目根目录以 `python3 -I` 运行，仅依赖 Python 标准库与 git，
通过加载同级 render.py 复用现有 Diff 解析、行号校验与源码定位逻辑。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path


RENDER_PATH = Path(__file__).resolve().with_name("render.py")
PLACEHOLDER_RE = re.compile(r"^<[^>]+>$")


def positive_int(value):
    """argparse 正整数校验，防止 --limit/-max-candidates 传入 0 或负数导致切片异常。"""
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"必须为正整数：{value}") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError(f"必须 >= 1：{value}")
    return parsed


def load_render():
    """在 python3 -I 隔离模式下加载同级 render.py，避免维护两套解析和校验逻辑。"""
    spec = importlib.util.spec_from_file_location("_code_map_render", RENDER_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {RENDER_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_design(render_mod):
    design_path = render_mod.DESIGN
    if not render_mod.local(design_path) or not design_path.is_file():
        raise ValueError(f"Missing or unsafe {design_path}")
    design = json.loads(design_path.read_bytes())
    if not isinstance(design, dict):
        raise ValueError(f"Expected a JSON object in {design_path}")
    return design


def compress_ranges(numbers):
    """把排序后的行号列表合并成闭区间 [[start, end], ...]，端点均为真实增删行。"""
    nums = sorted(set(numbers))
    if not nums:
        return []
    ranges = [[nums[0], nums[0]]]
    for n in nums[1:]:
        if n == ranges[-1][1] + 1:
            ranges[-1][1] = n
        else:
            ranges.append([n, n])
    return ranges


def resolve_node_files(entries, refs):
    """还原单个节点实际关联的 {文件路径: [符号或 ref]}，与 render.Map.sources 口径一致。"""
    if not refs:
        return {path: list(syms) for path, syms in entries.items()}
    resolved = defaultdict(list)
    for ref in refs:
        base_sym = ref.split("#")[0]
        matched = [path for path, syms in entries.items() if base_sym in syms]
        if len(matched) == 1:
            resolved[matched[0]].append(ref)
    return dict(resolved)


def build_index(design):
    """展开 modules、entryPoints 与 flows，建立路径、文件、符号和流程关联索引。"""
    nodes = []
    by_path = {}
    flows = design.get("flows", [])
    flow_by_name = {f["name"]: f for f in flows if isinstance(f, dict) and f.get("name")}
    direct_flows = defaultdict(set)
    for flow in flows:
        fname = flow.get("name")
        for target in flow.get("targets", []):
            if isinstance(target, list) and target:
                direct_flows[tuple(target)].add(fname)

    def walk(item, path, inherited_entries, inherited_flows):
        if isinstance(item, str):
            item = {"name": item}
        cur_path = path + [item["name"]]
        key = tuple(cur_path)
        entries = item.get("entries", inherited_entries)
        children = item.get("groups") or item.get("features") or item.get("children")
        direct = inherited_flows | direct_flows.get(key, set())
        visible = set(direct)

        refs = item.get("refs", [])
        if children:
            files = {p: list(s) for p, s in entries.items()} if "entries" in item else {}
            is_leaf = False
        else:
            files = resolve_node_files(entries, refs)
            is_leaf = True

        rec = {
            "path": cur_path,
            "name": item["name"],
            "role": item.get("role", ""),
            "aliases": list(item.get("aliases", [])),
            "files": files,
            "entries": {p: list(s) for p, s in entries.items()},
            "refs": list(refs),
            "is_leaf": is_leaf,
            "flows": [],
        }
        nodes.append(rec)
        by_path[key] = rec

        if children:
            for child in children:
                visible |= walk(child, cur_path, entries, direct)
        rec["flows"] = sorted(visible)
        return visible

    for module in design.get("modules", []):
        walk(module, [], {}, set())

    # 同步索引全局入口，支持按入口或文件定位启动链路。
    for name, value in design.get("entryPoints", {}).items():
        if isinstance(value, list):
            value = {"entries": {p: [] for p in value}}
        walk(dict(value, name=name), ["应用入口"], {}, direct_flows.get(("应用入口",), set()))

    file_to_leaves = defaultdict(list)
    for rec in nodes:
        if rec["is_leaf"]:
            for path in rec["files"]:
                file_to_leaves[path].append(rec)

    return {
        "nodes": nodes,
        "by_path": by_path,
        "leaves": [n for n in nodes if n["is_leaf"]],
        "file_to_leaves": file_to_leaves,
        "flows": flows,
        "flow_by_name": flow_by_name,
    }


def read_text_lines(path_str, render_mod, rev=None):
    """读取工作区或指定提交的文本行；二进制或不存在文件返回 None。"""
    if rev is not None:
        try:
            raw = render_mod.git("show", f"{rev}:{path_str}")
        except subprocess.CalledProcessError:
            return None
        try:
            return raw.decode("utf-8").splitlines()
        except UnicodeDecodeError:
            return None
    path = Path(path_str)
    if not render_mod.local(path) or not path.is_file() or path.stat().st_size > 2_000_000:
        return None
    try:
        return path.read_text(encoding="utf-8").splitlines()
    except UnicodeDecodeError:
        return None


def parse_file_filter(spec):
    """解析 `path`、`path:line` 或 `path:start-end` 过滤条件（行号下限夹紧到 1）。"""
    match = re.match(r"^(.+):(\d+)(?:-(\d+))?$", spec)
    if not match:
        return spec, None
    start = max(1, int(match.group(2)))
    end = max(1, int(match.group(3) or start))
    return match.group(1), (min(start, end), max(start, end))


def path_matches(candidate, query_path):
    return candidate == query_path or candidate.endswith("/" + query_path)


def symbol_proximity(lines, symbols, line_spans, render_mod, fallback_without_focus=False):
    """计算文件内一组符号锚点与目标行号区间的最近距离，返回 (距离, 命中行, 命中符号)。"""
    if not lines or not line_spans:
        return None
    best = None
    for sym in symbols:
        if not sym:
            continue
        pos = render_mod.locate(lines, sym)
        matched_sym = sym
        if pos is None and fallback_without_focus and "#" in sym:
            base_sym = sym.split("#")[0]
            pos = render_mod.locate(lines, base_sym)
            matched_sym = base_sym
        if pos is None:
            continue
        anchor = pos + 1
        for start, end in line_spans:
            # 声明位于目标行之前且靠近时优先视为所在方法体。
            if anchor <= end and start <= anchor + 80:
                dist = max(0, start - anchor)
            else:
                dist = min(abs(start - anchor), abs(end - anchor)) + 100
            item = (dist, anchor, matched_sym)
            if best is None or item < best:
                best = item
    return best


def descendant_nodes(index, path):
    """返回指定路径下的全部后代节点（含子分组与叶子），用于非叶子交集展开。"""
    prefix_len = len(path)
    return [
        node for node in index["nodes"]
        if len(node["path"]) > prefix_len and node["path"][:prefix_len] == path
    ]


def descendant_leaves(index, path):
    """返回指定非叶子节点路径下的全部后代叶子节点，用于查分组时一次给出子功能与文件。"""
    prefix_len = len(path)
    return [
        leaf for leaf in index["leaves"]
        if len(leaf["path"]) > prefix_len and leaf["path"][:prefix_len] == path
    ]


def direct_children(index, path):
    """返回指定节点的直接子节点，用于下属叶子过多时输出紧凑目录。"""
    target_len = len(path) + 1
    return [
        node for node in index["nodes"]
        if len(node["path"]) == target_len and node["path"][:len(path)] == path
    ]


def _dedup_records(records):
    seen_keys = set()
    result = []
    for rec in records:
        k = tuple(rec["path"])
        if k not in seen_keys:
            seen_keys.add(k)
            result.append(rec)
    return result


def _match_query_dimensions(args, index, nodes, render_mod):
    """按 --path / --file / --symbol / 关键词分别求命中集合，返回各筛选维度与辅助元数据。"""
    dimensions = []
    match_note = {}
    ambiguous_exact = False

    if args.path:
        path_exact, path_fuzzy = [], []
        for raw_path in args.path:
            parts = [p.strip() for p in re.split(r"[/>]", raw_path) if p.strip()]
            rec = index["by_path"].get(tuple(parts))
            if rec and (not args.module or rec["path"][0] == args.module):
                path_exact.append(rec)
            else:
                for node in nodes:
                    if len(node["path"]) >= len(parts) and node["path"][:len(parts)] == parts:
                        path_fuzzy.append(node)
        dimensions.append(("path", _dedup_records(path_exact or path_fuzzy), True))

    if args.file:
        file_specs = [parse_file_filter(f) for f in args.file]
        scored = []
        line_cache = {}
        for rec in nodes:
            if not rec["is_leaf"]:
                continue
            hit_files = []
            best_prox = None
            for qpath, span in file_specs:
                for fpath, syms in rec["files"].items():
                    if not path_matches(fpath, qpath):
                        continue
                    hit_files.append(fpath)
                    if span is not None:
                        if fpath not in line_cache:
                            line_cache[fpath] = read_text_lines(fpath, render_mod)
                        prox = symbol_proximity(line_cache[fpath], syms, [span], render_mod)
                        if prox is not None and (best_prox is None or prox < best_prox):
                            best_prox = prox
            if hit_files:
                rank = (0, best_prox[0]) if best_prox is not None else (1, len(rec["path"]))
                scored.append((rank, rec, best_prox))
        scored.sort(key=lambda x: (x[0], x[1]["path"]))
        file_hits = []
        for _, rec, best_prox in scored:
            file_hits.append(rec)
            if best_prox is not None:
                match_note[tuple(rec["path"])] = f"邻近 {best_prox[2]} (L{best_prox[1]})"
        dimensions.append(("file", _dedup_records(file_hits), False))

    if args.symbol:
        sym_exact, sym_fuzzy = [], []
        for qsym in args.symbol:
            ql = qsym.lower()
            for rec in nodes:
                if not rec["is_leaf"]:
                    continue
                all_syms = [s for syms in rec["files"].values() for s in syms]
                if any(s.lower() == ql or s.split("#")[0].lower() == ql or s.split(".")[-1].split("#")[0].lower() == ql
                       for s in all_syms):
                    sym_exact.append(rec)
                elif any(ql in s.lower() for s in all_syms):
                    sym_fuzzy.append(rec)
        dimensions.append(("symbol", _dedup_records(sym_exact or sym_fuzzy), False))

    if args.terms:
        term_hits = []
        exact_non_leaf_keys = set()
        for term in args.terms:
            tl = term.lower()
            term_exact, term_fuzzy = [], []
            for rec in nodes:
                names = [rec["name"], *rec["aliases"]]
                if any(n.lower() == tl for n in names):
                    term_exact.append(rec)
                    continue
                haystack = " ".join([
                    " ".join(rec["path"]),
                    " ".join(rec["aliases"]),
                    rec["role"],
                    " ".join(rec["files"].keys()),
                    " ".join(s for syms in rec["files"].values() for s in syms),
                ]).lower()
                if tl in haystack:
                    term_fuzzy.append(rec)
            if len(term_exact) > 1:
                ambiguous_exact = True
            # 单个词各自精确优先、否则回退模糊，避免批量查询时精确词把另一词的模糊结果整批丢弃。
            if term_exact:
                term_hits.extend(term_exact)
                for rec in term_exact:
                    if not rec["is_leaf"]:
                        exact_non_leaf_keys.add(tuple(rec["path"]))
            else:
                term_hits.extend(term_fuzzy)
        dimensions.append(("terms", _dedup_records(term_hits), exact_non_leaf_keys))

    return dimensions, match_note, ambiguous_exact


def _intersect_dimensions(dimensions, index):
    """合并多维度筛选结果：单维度保持原序，多维度优先选最细粒度主维度取交集。"""
    if len(dimensions) == 1:
        return dimensions[0][1]

    def expanded_keys(records, expand_non_leaf):
        # 仅对显式 --path 或精确名称/别名命中的非叶子展开全部后代，避免父模块 role 模糊命中污染交集。
        keys = set()
        for rec in records:
            k = tuple(rec["path"])
            keys.add(k)
            should_expand = (expand_non_leaf is True) or (isinstance(expand_non_leaf, set) and k in expand_non_leaf)
            if should_expand and not rec["is_leaf"]:
                for desc in descendant_nodes(index, rec["path"]):
                    keys.add(tuple(desc["path"]))
        return keys

    def dim_priority(item):
        idx, (name, recs, _) = item
        if name == "file":
            return (0, idx)
        if name == "symbol":
            return (1, idx)
        if recs and all(r["is_leaf"] for r in recs):
            return (2, idx)
        # 多个非叶子维度相交时，优先以路径更深（更具体）的维度为主维度，避免拿父节点去子分组集合里比对落空。
        min_depth = min((len(r["path"]) for r in recs), default=0)
        return (3, -min_depth, idx)

    primary_idx = min(enumerate(dimensions), key=dim_priority)[0]
    primary_recs = dimensions[primary_idx][1]
    other_sets = [
        expanded_keys(recs, expand_non_leaf)
        for i, (_, recs, expand_non_leaf) in enumerate(dimensions) if i != primary_idx
    ]
    return [rec for rec in primary_recs if all(tuple(rec["path"]) in s for s in other_sets)]


def _print_query_json(index, shown, total, ambiguous_exact, match_note, matched_flows, args):
    flow_by_name = index["flow_by_name"]
    matches_json = []
    for rec in shown:
        entry = {
            "path": rec["path"],
            "is_leaf": rec["is_leaf"],
            "role": rec["role"],
            "aliases": rec["aliases"],
            "files": rec["files"],
            "flows": rec["flows"],
            **({"note": match_note[tuple(rec["path"])]} if tuple(rec["path"]) in match_note else {}),
        }
        if not rec["is_leaf"]:
            leaves = descendant_leaves(index, rec["path"])
            entry["children_total"] = len(leaves)
            if len(leaves) <= 8:
                entry["children"] = [
                    {"path": lf["path"], "role": lf["role"], "files": lf["files"]}
                    for lf in leaves
                ]
            else:
                entry["children"] = [
                    {"path": ch["path"], "role": ch["role"], "is_leaf": ch["is_leaf"]}
                    for ch in direct_children(index, rec["path"])[:args.limit]
                ]
        matches_json.append(entry)

    payload = {
        "total": total,
        "truncated": total > len(shown),
        "ambiguous": ambiguous_exact,
        "matches": matches_json,
    }
    if args.flows:
        flow_names = sorted({f for rec in shown for f in rec["flows"]} | {fl["name"] for fl in matched_flows})
        payload["flow_details"] = [
            {
                "name": flow_by_name[fn]["name"],
                "role": flow_by_name[fn].get("role", ""),
                "targets": flow_by_name[fn].get("targets", []),
                "steps": [
                    {
                        "name": st.get("name", ""),
                        "role": st.get("role", ""),
                        "label": st.get("label", ""),
                        "entries": st.get("entries", {}),
                    }
                    for st in flow_by_name[fn].get("children", [])
                ],
            }
            for fn in flow_names if fn in flow_by_name
        ]
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _print_query_text(index, shown, total, ambiguous_exact, match_note, matched_flows, args):
    flow_by_name = index["flow_by_name"]
    if not shown and not matched_flows:
        print("未命中地图节点，请尝试更短关键词或回到源码搜索。")
        return

    if ambiguous_exact:
        print(f"提示：命中 {total} 个重名节点，请按完整路径确认，不自动归属。")
    elif total > len(shown):
        print(f"共命中 {total} 项，仅展示前 {len(shown)} 项（可用 --limit 或 --file path:line 进一步缩小范围）：")

    compact_list = len(shown) > 5
    for idx, rec in enumerate(shown, 1):
        title = " > ".join(rec["path"])
        note = match_note.get(tuple(rec["path"]))
        header = f"{idx}. {title}" if len(shown) > 1 else title
        if note:
            header += f"  [{note}]"
        print(header)
        if rec["role"]:
            print(f"   说明：{rec['role']}")
        if not compact_list:
            if rec["is_leaf"]:
                for fpath, syms in rec["files"].items():
                    print(f"   {fpath}: {', '.join(syms)}" if syms else f"   {fpath}")
            else:
                leaves = descendant_leaves(index, rec["path"])
                if leaves and len(leaves) <= 8:
                    print(f"   子功能（共 {len(leaves)} 项）：")
                    for lf in leaves:
                        sub = " > ".join(lf["path"][len(rec["path"]):])
                        desc = f"：{lf['role']}" if lf["role"] else ""
                        print(f"   - {sub}{desc}")
                        for fpath, syms in lf["files"].items():
                            print(f"     {fpath}: {', '.join(syms)}" if syms else f"     {fpath}")
                elif leaves:
                    children = direct_children(index, rec["path"])
                    print(f"   下属分支（共 {len(children)} 个分支，{len(leaves)} 个细分功能）：")
                    for ch in children[:args.limit]:
                        desc = f"：{ch['role']}" if ch["role"] else ""
                        print(f"   - {ch['name']}{desc}")
        elif rec["files"]:
            print(f"   文件：{', '.join(rec['files'].keys())}")
        if rec["flows"]:
            print(f"   关联流程：{', '.join(rec['flows'])}")

    if args.flows or (not shown and matched_flows):
        flow_names = sorted({f for rec in shown for f in rec["flows"]} | {fl["name"] for fl in matched_flows})
        if flow_names:
            print("\n关联调用流程详情：")
            for fn in flow_names:
                fl = flow_by_name.get(fn)
                if not fl:
                    continue
                print(f"- {fl['name']}：{fl.get('role', '')}")
                for st in fl.get("children", []):
                    files = ", ".join(st.get("entries", {}).keys())
                    label = st.get("label") or ""
                    print(f"  · {st.get('name', '')} ({label}) -> {files}")


def run_query(args, design, render_mod):
    index = build_index(design)
    nodes = [n for n in index["nodes"] if n["path"][0] == args.module] if args.module else index["nodes"]
    dimensions, match_note, ambiguous_exact = _match_query_dimensions(args, index, nodes, render_mod)

    if not dimensions and args.module:
        # 仅传 --module 时列出该模块的分组摘要，避免整块倾倒。
        ordered = _dedup_records([n for n in nodes if len(n["path"]) == 2])
    elif dimensions:
        ordered = _intersect_dimensions(dimensions, index)
        if len(dimensions) > 1 and len(ordered) <= 1:
            ambiguous_exact = False
    else:
        ordered = []

    total = len(ordered)
    shown = ordered[:args.limit]

    matched_flows = []
    if args.terms:
        flow_terms = [t.lower() for t in args.terms]
        for fl in index["flows"]:
            if args.module and not any(t and t[0] == args.module for t in fl.get("targets", [])):
                continue
            text = " ".join([fl.get("name", ""), fl.get("role", "")]).lower()
            if any(t in text for t in flow_terms):
                matched_flows.append(fl)

    if args.json:
        _print_query_json(index, shown, total, ambiguous_exact, match_note, matched_flows, args)
    else:
        _print_query_text(index, shown, total, ambiguous_exact, match_note, matched_flows, args)
    return 0


def parse_worktree_status(render_mod):
    """解析工作区三态（已暂存、未暂存、未跟踪），防止误把无关改动混入本次 diff。"""
    raw = render_mod.git("status", "--porcelain=v1", "-z", "--untracked-files=all")
    entries = raw.split(b"\0")
    staged, unstaged, untracked = [], [], []
    i = 0
    while i < len(entries):
        item = entries[i]
        i += 1
        if len(item) < 4:
            continue
        x = chr(item[0])
        y = chr(item[1])
        path = os.fsdecode(item[3:])
        # porcelain -z 下重命名/复制后紧跟旧路径条目，需一并消费；仅重命名 R 需要把旧路径纳入 diff。
        if x in ("R", "C") or y in ("R", "C"):
            old_path = os.fsdecode(entries[i]) if i < len(entries) else ""
            i += 1
            if (x == "R" or y == "R") and old_path and not old_path.startswith(".code-map/"):
                staged.append(old_path)
        if path.startswith(".code-map/"):
            continue
        if x == "?" and y == "?":
            untracked.append(path)
        else:
            if x not in (" ", "?"):
                staged.append(path)
            if y not in (" ", "?"):
                unstaged.append(path)
    return {
        "staged": sorted(set(staged)),
        "unstaged": sorted(set(unstaged)),
        "untracked": sorted(set(untracked)),
    }


def hunk_preview(hunk, max_lines=4):
    """提取每个差异块最具辨识度的少量增删行预览，方便 AI 识别而不倾倒整份 diff。"""
    changed = []
    for before, after, text in hunk:
        if before is None:
            changed.append(f"+L{after}: {text.strip()[:90]}")
        elif after is None:
            changed.append(f"-L{before}: {text.strip()[:90]}")
    if len(changed) <= max_lines:
        return changed
    return changed[:2] + [f"... (+{len(changed) - 3} 行)"] + changed[-1:]


def check_file_anchors(design, target_files, render_mod, head_rev):
    """仅对本次改动涉及的文件执行锚点存活体检（覆盖模块、应用入口与调用流程步骤），判断是否触发红线 1。"""
    index = build_index(design)
    broken = []
    seen = set()
    line_cache = {}

    def check_entries(entries_map, feature_path):
        for fpath, syms in entries_map.items():
            if fpath not in target_files:
                continue
            if fpath not in line_cache:
                line_cache[fpath] = read_text_lines(fpath, render_mod, rev=head_rev)
            lines = line_cache[fpath]
            if lines is None:
                key = (fpath, "<file-missing>")
                if key not in seen:
                    seen.add(key)
                    broken.append({"path": fpath, "symbol": None, "reason": "文件已删除或无法读取", "feature": feature_path})
                continue
            for sym in syms:
                if not sym:
                    continue
                if render_mod.locate(lines, sym) is None:
                    key = (fpath, sym)
                    if key not in seen:
                        seen.add(key)
                        broken.append({"path": fpath, "symbol": sym, "reason": "锚点无法定位", "feature": feature_path})

    for rec in index["nodes"]:
        check_entries(rec["files"], rec["path"])

    for flow in design.get("flows", []):
        fname = flow.get("name", "")
        for step in flow.get("children", []):
            check_entries(step.get("entries", {}), ["主要调用流程", fname, step.get("name", "")])

    return broken


def _discover_diff_files(base_rev, head_rev, current_head, render_mod):
    """发现目标比较范围内的变更文件清单；工作区模式额外返回三态信息。"""
    if head_rev is None:
        worktree = parse_worktree_status(render_mod)
        if base_rev != current_head:
            # 比较较早的 base 提交与当前工作区时，需纳入 base..HEAD 已提交改动与未跟踪文件。
            raw = render_mod.git("diff", "--name-only", "-z", "--no-renames", base_rev)
            diff_paths = {os.fsdecode(p) for p in raw.split(b"\0") if p}
            return sorted(diff_paths | set(worktree["untracked"])), worktree
        return sorted(set(worktree["staged"] + worktree["unstaged"] + worktree["untracked"])), worktree

    raw = render_mod.git("diff", "--name-only", "-z", "--no-renames", base_rev, head_rev)
    return sorted({os.fsdecode(p) for p in raw.split(b"\0") if p}), None


def _parse_diff_files(target_files, base_rev, head_rev, mapped_set, render_mod):
    """复用 render.file_diff 解析各文件 hunks 与合法增删行闭区间，跳过不可展示文件并记录原因。"""
    parsed_files, skipped, unmapped = [], [], []
    file_hunk_spans, hunk_by_file = {}, {}

    for path in target_files:
        try:
            diff_obj = render_mod.file_diff(path, base_rev, head_rev)
        except (ValueError, subprocess.CalledProcessError) as exc:
            skipped.append({"path": path, "reason": str(exc)})
            continue

        hunks_info = []
        old_spans, new_spans = [], []
        for idx, hunk in enumerate(diff_obj["hunks"], 1):
            old_lines = [row[0] for row in hunk if row[1] is None]
            new_lines = [row[1] for row in hunk if row[0] is None]
            if old_lines:
                old_spans.append((min(old_lines), max(old_lines)))
            if new_lines:
                new_spans.append((min(new_lines), max(new_lines)))
            hunks_info.append({
                "hunk": idx,
                "plus": len(new_lines),
                "minus": len(old_lines),
                "old_ranges": compress_ranges(old_lines),
                "new_ranges": compress_ranges(new_lines),
                "preview": hunk_preview(hunk),
            })

        in_map = path in mapped_set
        if not in_map:
            unmapped.append(path)
        file_hunk_spans[path] = (old_spans, new_spans)
        hunk_by_file[path] = hunks_info
        parsed_files.append({
            "path": path,
            "in_map": in_map,
            "plus": diff_obj["plus"],
            "minus": diff_obj["minus"],
            "hunks": hunks_info,
        })
    return parsed_files, unmapped, skipped, file_hunk_spans, hunk_by_file


def _rank_diff_candidates(parsed_files, index, file_hunk_spans, hunk_by_file, base_rev, head_rev, render_mod):
    """结合文件与新/旧两侧 hunk 行号邻近度排序候选叶子，并附现有 role 与关联流程供红线 3 核对。"""
    flow_by_name = index["flow_by_name"]
    candidate_scores = {}
    new_line_cache, base_line_cache = {}, {}

    for f_entry in parsed_files:
        fpath = f_entry["path"]
        leaves = index["file_to_leaves"].get(fpath, [])
        if not leaves:
            continue
        if fpath not in new_line_cache:
            new_line_cache[fpath] = read_text_lines(fpath, render_mod, rev=head_rev)
            base_line_cache[fpath] = read_text_lines(fpath, render_mod, rev=base_rev)
        new_lines = new_line_cache[fpath]
        base_lines = base_line_cache[fpath]
        old_spans, new_spans = file_hunk_spans.get(fpath, ([], []))

        for rec in leaves:
            key = tuple(rec["path"])
            syms = rec["files"].get(fpath, [])
            prox_candidates = [
                p for p in (
                    symbol_proximity(new_lines, syms, new_spans, render_mod, fallback_without_focus=True),
                    symbol_proximity(base_lines, syms, old_spans, render_mod, fallback_without_focus=True),
                )
                if p is not None
            ]
            prox = min(prox_candidates) if prox_candidates else None
            score = prox[0] if prox is not None else 500
            item = candidate_scores.get(key)
            if item is None:
                item = {
                    "feature": rec["path"],
                    "role": rec["role"],
                    "score": score,
                    "matched_files": [],
                    "flows": [
                        {"name": fn, "role": flow_by_name[fn].get("role", "")}
                        for fn in rec["flows"] if fn in flow_by_name
                    ],
                }
                candidate_scores[key] = item
            else:
                item["score"] = min(item["score"], score)
            hit_desc = {"path": fpath, "hunks": [h["hunk"] for h in hunk_by_file[fpath]]}
            if prox is not None:
                hit_desc["nearest_anchor"] = f"{prox[2]}@L{prox[1]}"
            item["matched_files"].append(hit_desc)

    return sorted(candidate_scores.values(), key=lambda c: (c["score"], c["feature"]))


def _build_diff_skeleton(parsed_files, candidates, base_rev, head_rev, args):
    """生成 100% 标准 render.py --diff - 协议骨架，无自定义 DSL。"""
    skeleton = {}
    if head_rev is not None:
        skeleton["head"] = head_rev[:7]
        if args.base:
            skeleton["base"] = base_rev[:7]
    elif args.base:
        skeleton["base"] = base_rev[:7]

    skeleton_files = [f["path"] for f in parsed_files]
    skeleton_evidence = []
    for f in parsed_files:
        # 仅从同一 hunk 取示例 old/new 区间，避免跨 hunk 拼凑不相关的行号。
        first_hunk = f["hunks"][0] if f["hunks"] else None
        key_obj = {}
        if first_hunk:
            if first_hunk["old_ranges"]:
                key_obj["old"] = [first_hunk["old_ranges"][0]]
            if first_hunk["new_ranges"]:
                key_obj["new"] = [first_hunk["new_ranges"][0]]
        if key_obj:
            skeleton_evidence.append({"path": f["path"], "label": "<动作 · 方法名>", "key": key_obj})

    # 仅在候选唯一时预填 feature；多候选或无候选时保留占位符，避免 AI 误用首项。
    if len(candidates) == 1:
        first_target = {"feature": candidates[0]["feature"]}
    elif candidates:
        first_target = {"feature": ["<请从上方候选路径中核实选择>"]}
    else:
        first_target = {"title": "<功能名>"}

    skeleton["changes"] = [
        {
            **first_target,
            "summary": "<一句话概括本次业务变化>",
            "files": skeleton_files,
            "points": [
                {
                    "name": "<改动点名称>",
                    "before": "<修改前行为>",
                    "after": "<修改后行为>",
                    "evidence": skeleton_evidence,
                }
            ],
        }
    ] if skeleton_files else []
    return skeleton


def _print_diff_prep_text(report):
    worktree = report["worktree"]
    parsed_files = report["files"]
    unmapped = report["unmapped_files"]
    skipped = report["skipped"]
    candidates = report["candidates"]
    broken_anchors = report["broken_anchors"]

    print(f"比较范围：{report['base']} -> {report['head']}")
    if worktree is not None:
        print(
            f"工作区三态：已暂存 {len(worktree['staged'])} · "
            f"未暂存 {len(worktree['unstaged'])} · 未跟踪 {len(worktree['untracked'])}"
        )
        if report["map_modified"]:
            print("提示：docs/code-map/modules.json 在当前工作区也有修改，默认未纳入产品代码骨架。")

    print(f"\n变更文件（{len(parsed_files)} 个可展示，{len(unmapped)} 个未入图，{len(skipped)} 个跳过）：")
    for f in parsed_files:
        tag = "已入图" if f["in_map"] else "未入图"
        print(f"- {f['path']} [{tag}] +{f['plus']}/-{f['minus']} ({len(f['hunks'])} hunks)")
        for h in f["hunks"]:
            parts = []
            if h["old_ranges"]:
                parts.append(f"old={h['old_ranges']}")
            if h["new_ranges"]:
                parts.append(f"new={h['new_ranges']}")
            print(f"  #{h['hunk']} ({', '.join(parts)})")
            for line in h["preview"]:
                print(f"     {line}")

    if skipped:
        print("\n跳过文件（不可直接进入文本 diff）：")
        for s in skipped:
            print(f"- {s['path']}：{s['reason']}")

    if candidates:
        print(f"\n候选功能路径（按行号邻近排序，共列前 {len(candidates)} 项；请结合源码核实归属与 role 是否已过时）：")
        for i, c in enumerate(candidates, 1):
            print(f"{i}. {' > '.join(c['feature'])}")
            if c["role"]:
                print(f"   现有 role：{c['role']}")
            hits = ", ".join(
                f"{m['path']}#{m['hunks']}" + (f" ({m['nearest_anchor']})" if "nearest_anchor" in m else "")
                for m in c["matched_files"]
            )
            print(f"   命中：{hits}")
            if c["flows"]:
                fl_txt = "; ".join(f"{fl['name']}({fl['role']})" if fl["role"] else fl["name"] for fl in c["flows"])
                print(f"   关联流程：{fl_txt}")
    else:
        print("\n候选功能路径：无直接匹配，可用 title 临时挂到「本次改动」或用 query 检索。")

    if broken_anchors:
        print(f"\n锚点体检告警（{len(broken_anchors)} 处失效，触发地图更新红线 1）：")
        for b in broken_anchors:
            sym = b["symbol"] or "<文件>"
            print(f"- {b['path']} · {sym}（{' > '.join(b['feature'])}）：{b['reason']}")
    else:
        print("\n锚点体检：本次改动涉及的已登记锚点均有效。")

    print("\n标准 render.py --diff - 骨架（请替换占位符并核实归属/行号）：")
    skeleton_text = json.dumps(report["skeleton"], ensure_ascii=False, indent=2)
    # 压缩行号二元组与单元素行号数组换行，减少视觉噪音与上下文占用。
    skeleton_text = re.sub(r"\[\s+(\d+),\s+(\d+)\s+\]", r"[\1, \2]", skeleton_text)
    skeleton_text = re.sub(r"\[\s+(\[\d+, \d+\])\s+\]", r"[\1]", skeleton_text)
    print(skeleton_text)


def run_diff_prep(args, design, render_mod):
    try:
        head_rev = render_mod.revision(args.head) if args.head else None
        base_rev = render_mod.revision(args.base or (f"{head_rev}^" if head_rev else "HEAD"))
        current_head = render_mod.revision("HEAD") if head_rev is None else None
    except subprocess.CalledProcessError as exc:
        print(f"无效的 base/head 提交基线：{exc}", file=sys.stderr)
        return 1

    discovered, worktree = _discover_diff_files(base_rev, head_rev, current_head, render_mod)
    if args.files:
        target_files = list(dict.fromkeys(args.files))
    else:
        # 默认不把地图自身改动混入产品代码 diff 骨架；若需审查地图自身可显式传 --files。
        target_files = [p for p in discovered if p != render_mod.DESIGN.as_posix()]

    index = build_index(design)
    mapped_set = set(index["file_to_leaves"].keys())
    parsed_files, unmapped, skipped, file_hunk_spans, hunk_by_file = _parse_diff_files(
        target_files, base_rev, head_rev, mapped_set, render_mod,
    )
    candidates = _rank_diff_candidates(
        parsed_files, index, file_hunk_spans, hunk_by_file, base_rev, head_rev, render_mod,
    )
    broken_anchors = check_file_anchors(design, set(target_files), render_mod, head_rev)
    skeleton = _build_diff_skeleton(parsed_files, candidates, base_rev, head_rev, args)

    report = {
        "base": base_rev[:7],
        "head": head_rev[:7] if head_rev else "工作区",
        "worktree": worktree,
        "map_modified": render_mod.DESIGN.as_posix() in discovered,
        "files": parsed_files,
        "unmapped_files": unmapped,
        "skipped": skipped,
        # 只限制展示数量，骨架必须根据全部候选判断功能是否唯一。
        "candidates": candidates[:args.max_candidates],
        "broken_anchors": broken_anchors,
        "skeleton": skeleton,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_diff_prep_text(report)
    return 0


def valid_key_hint(file_obj):
    """生成某文件已选 hunks 的合法 old/new 行号闭区间提示，帮助 AI 一次修完所有行号错误。"""
    old_nums = [row[0] for h in file_obj["hunks"] for row in h if row[1] is None]
    new_nums = [row[1] for h in file_obj["hunks"] for row in h if row[0] is None]
    parts = []
    if old_nums:
        parts.append(f"old={compress_ranges(old_nums)}")
    if new_nums:
        parts.append(f"new={compress_ranges(new_nums)}")
    return ", ".join(parts) or "无有效增删行"


def _validate_change_item(change, ci, content, index, extra, base, head, render_mod, errors):
    prefix = f"changes[{ci}]"
    if not isinstance(change, dict):
        errors.append(f"{prefix}: 必须是对象")
        return

    if isinstance(change.get("title"), str) and PLACEHOLDER_RE.match(change["title"].strip()):
        errors.append(f"{prefix}.title: 请替换为真实功能名，不能保留占位符")
    if "feature" in change and not isinstance(change["feature"], list):
        errors.append(f"{prefix}.feature: 必须是路径字符串数组")
    else:
        try:
            node = render_mod.review_target(content, change, extra)
            node["comparison"] = {}
        except (ValueError, TypeError) as exc:
            msg = f"{prefix}: {exc}"
            feat = change.get("feature")
            if isinstance(feat, list) and feat and isinstance(feat[-1], str):
                leaf_hint = [" > ".join(rec["path"]) for rec in index["leaves"] if feat[-1] in rec["name"]][:3]
                if leaf_hint:
                    msg += f"（相近叶子：{'; '.join(leaf_hint)}）"
            errors.append(msg)

    raw_files = change.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        errors.append(f"{prefix}.files: 必须是非空数组")
        return

    parsed_files = []
    seen_paths, failed_paths = set(), set()
    for fi, item in enumerate(raw_files):
        path = item if isinstance(item, str) else (item.get("path") if isinstance(item, dict) else None)
        if not isinstance(path, str) or not path:
            errors.append(f"{prefix}.files[{fi}]: 缺少合法文件路径")
            continue
        if path in seen_paths:
            errors.append(f"{prefix}.files[{fi}]: 重复的文件路径 {path}")
            continue
        seen_paths.add(path)
        if isinstance(item, dict) and isinstance(item.get("label"), str) and PLACEHOLDER_RE.match(item["label"].strip()):
            errors.append(f"{prefix}.files[{fi}].label: 请替换为真实标签，不能保留占位符")
        try:
            parsed_files.append(render_mod.file_diff(item, base, head))
        except (ValueError, TypeError, subprocess.CalledProcessError) as exc:
            failed_paths.add(path)
            hint = ""
            if isinstance(item, dict) and ("key" in item or "hunks" in item):
                try:
                    bare = render_mod.file_diff({"path": path}, base, head)
                    hint = f"（共 {len(bare['hunks'])} 个 hunk；整文件合法行号：{valid_key_hint(bare)}）"
                except Exception:
                    pass
            errors.append(f"{prefix}.files[{fi}] ({path}): {exc}{hint}")

    if "points" not in change:
        return

    summary = change.get("summary")
    if not isinstance(summary, str) or not summary.strip() or PLACEHOLDER_RE.match(summary.strip()):
        errors.append(f"{prefix}.summary: 缺少有效的改动摘要（不能留空或保留占位符）")

    points = change.get("points")
    by_path = {f["path"]: f for f in parsed_files}
    if not isinstance(points, list) or not points:
        errors.append(f"{prefix}.points: 必须是非空数组")
        return

    for pi, pt in enumerate(points):
        pp = f"{prefix}.points[{pi}]"
        if not isinstance(pt, dict):
            errors.append(f"{pp}: 必须是对象")
            continue
        for field in ("name", "before", "after"):
            val = pt.get(field)
            if not isinstance(val, str) or not val.strip() or PLACEHOLDER_RE.match(val.strip()):
                errors.append(f"{pp}.{field}: 不能为空或保留占位符")
        ev_list = pt.get("evidence")
        if not isinstance(ev_list, list) or not ev_list:
            errors.append(f"{pp}.evidence: 至少需要一段证据")
            continue
        for ei, ev in enumerate(ev_list):
            ep = f"{pp}.evidence[{ei}]"
            if not isinstance(ev, dict):
                errors.append(f"{ep}: 必须是对象")
                continue
            ev_path = ev.get("path")
            if not isinstance(ev_path, str) or not ev_path:
                errors.append(f"{ep}.path: 必须是非空文件路径字符串")
                continue
            fobj = by_path.get(ev_path)
            if fobj is None:
                # 若该路径已在 files 中但因 file_diff 失败，不重复报误导性的「未选文件」错误。
                if ev_path not in failed_paths:
                    errors.append(f"{ep}: path 必须引用本功能已选 files 中的文件（当前={ev_path!r}）")
                continue
            key = ev.get("key", fobj["key"])
            try:
                render_mod.check_key(key, fobj)
            except (ValueError, TypeError) as exc:
                errors.append(f"{ep} ({fobj['path']}): {exc}（当前合法行号：{valid_key_hint(fobj)}）")
            if "highlight" in ev and not isinstance(ev["highlight"], str):
                errors.append(f"{ep}.highlight: 必须是字符串")
            if isinstance(ev.get("label"), str) and PLACEHOLDER_RE.match(ev["label"].strip()):
                errors.append(f"{ep}.label: 请替换为真实动作和方法名，不能保留占位符")


def collect_validation_errors(spec, design, render_mod):
    """复用 render.py 的解析与校验函数，一次性收集全部错误而非遇错即停。"""
    errors = []
    if not isinstance(spec, dict):
        return ["顶层输入必须是 JSON 对象"]

    changes = spec.get("changes")
    if not isinstance(changes, list) or not changes:
        return ["changes 必须是非空数组"]

    head_raw = spec.get("head")
    base_raw = spec.get("base")
    if head_raw is not None and not isinstance(head_raw, str):
        return ["head 必须是提交号字符串"]
    if "base" in spec and (not isinstance(base_raw, str) or not base_raw.strip()):
        return ["base 必须是有效的提交号字符串"]
    try:
        head = render_mod.revision(head_raw) if head_raw else None
        base = render_mod.revision(base_raw if "base" in spec else (head + "^" if head else "HEAD"))
    except (subprocess.CalledProcessError, TypeError, ValueError) as exc:
        return [f"无效的 base/head 提交基线：{exc}"]

    # 构造只含结构骨架的 tree 供 review_target 校对路径唯一性与叶子约束（不读全部源码）。
    index = build_index(design)
    try:
        content = render_mod.Map(design, set()).data("validate")
    except ValueError as exc:
        return [f"项目地图结构异常：{exc}"]
    extra = []

    for ci, change in enumerate(changes):
        _validate_change_item(change, ci, content, index, extra, base, head, render_mod, errors)

    impacts = spec.get("impacts", [])
    if not isinstance(impacts, list):
        errors.append("impacts: 必须是数组")
    else:
        for ii, impact in enumerate(impacts):
            ip = f"impacts[{ii}]"
            if not isinstance(impact, dict):
                errors.append(f"{ip}: 必须是对象")
                continue
            reason = impact.get("reason")
            if not isinstance(reason, str) or not reason.strip() or PLACEHOLDER_RE.match(reason.strip()):
                errors.append(f"{ip}.reason: 必须填写具体的调用关系与可能后果")
            if "files" in impact:
                errors.append(f"{ip}: 可能影响不能传 files")
            if "feature" in impact and not isinstance(impact["feature"], list):
                errors.append(f"{ip}.feature: 必须是路径字符串数组")
            else:
                try:
                    node = render_mod.review_target(content, impact, extra)
                    node["impact"] = reason.strip() if isinstance(reason, str) else ""
                except (ValueError, TypeError) as exc:
                    errors.append(f"{ip}: {exc}")

    return errors


def run_validate(args, design, render_mod):
    raw_text = args.spec.read()
    try:
        spec = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        print(f"JSON 解析失败：{exc}", file=sys.stderr)
        return 1

    errors = collect_validation_errors(spec, design, render_mod)
    if errors:
        print(f"校验未通过，共发现 {len(errors)} 处问题（请一次修正）：", file=sys.stderr)
        for idx, err in enumerate(errors, 1):
            print(f"{idx}. {err}", file=sys.stderr)
        return 1

    changes = spec.get("changes", [])
    impacts = spec.get("impacts", [])
    pts = sum(len(c.get("points", [])) for c in changes if isinstance(c, dict))
    print(f"OK 校验通过：{len(changes)} 项改动 · {pts} 个改动点 · {len(impacts)} 项可能影响")
    return 0


def run_render_wrapper(args, design, render_mod):
    """先执行全量前置校验，通过后透传给同级 render.py，保证产物与直接调用逐字节一致。"""
    raw_text = args.diff.read()
    try:
        spec = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        print(f"JSON 解析失败：{exc}", file=sys.stderr)
        return 1

    errors = collect_validation_errors(spec, design, render_mod)
    if errors:
        print(f"前置校验未通过，共发现 {len(errors)} 处问题（请一次修正）：", file=sys.stderr)
        for idx, err in enumerate(errors, 1):
            print(f"{idx}. {err}", file=sys.stderr)
        return 1

    cmd = [sys.executable, "-I", str(RENDER_PATH), str(args.out)]
    if args.antigravity:
        cmd.append("--antigravity")
    cmd.extend(["--diff", "-"])
    proc = subprocess.run(cmd, input=raw_text.encode("utf-8"))
    return proc.returncode


def build_parser():
    parser = argparse.ArgumentParser(description="Code Map 辅助查询、骨架生成与全量前置校验工具")
    sub = parser.add_subparsers(dest="command", required=True)

    q = sub.add_parser("query", help="按路径、名称/别名、文件(:行号)或符号精确查询地图")
    q.add_argument("terms", nargs="*", help="功能名称、别名或关键词")
    q.add_argument("--path", action="append", default=[], help="完整或前缀功能路径（以 / 或 > 分隔）")
    q.add_argument("--file", action="append", default=[], help="项目相对文件路径，可附 :line 或 :start-end")
    q.add_argument("--symbol", action="append", default=[], help="源码符号反查")
    q.add_argument("--module", help="限定一级模块名称")
    q.add_argument("--flows", action="store_true", help="展开关联调用流程的步骤明细")
    q.add_argument("--limit", type=positive_int, default=12, help="最多返回的候选数（默认 12，必须 >= 1）")
    q.add_argument("--json", action="store_true", help="输出结构化 JSON")

    dp = sub.add_parser("diff-prep", help="从 Git diff 提取精确行号、候选归属、锚点体检与标准骨架")
    dp.add_argument("--base", help="比较起点提交（默认 HEAD 或 head^）")
    dp.add_argument("--head", help="比较终点提交（省略则比较工作区）")
    dp.add_argument("--files", nargs="*", default=[], help="显式指定纳入的文件路径，防止混入无关修改")
    dp.add_argument("--max-candidates", type=positive_int, default=12, help="最多返回的候选功能路径数（默认 12，必须 >= 1）")
    dp.add_argument("--json", action="store_true", help="输出结构化 JSON")

    val = sub.add_parser("validate", help="批量校验标准 --diff JSON 并一次列出全部错误及合法行号")
    val.add_argument("spec", type=argparse.FileType("r", encoding="utf-8"), help="JSON 文件路径或 -（stdin）")

    ren = sub.add_parser("render", help="先批量校验再透传 render.py 渲染，产物与直调逐字节一致")
    ren.add_argument("out", type=Path, help="项目外全新的绝对输出路径")
    ren.add_argument("--antigravity", action="store_true", help="透传给 render.py 包入 Antigravity HTML 壳")
    ren.add_argument("--diff", required=True, type=argparse.FileType("r", encoding="utf-8"),
                     help="标准改动 JSON（通常传 - 从 stdin 读取）")
    return parser


def main():
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = build_parser()
    args = parser.parse_args()
    render_mod = load_render()
    try:
        design = load_design(render_mod)
    except (ValueError, json.JSONDecodeError) as exc:
        print(f"无法读取地图：{exc}", file=sys.stderr)
        return 2

    if args.command == "query":
        return run_query(args, design, render_mod)
    if args.command == "diff-prep":
        return run_diff_prep(args, design, render_mod)
    if args.command == "validate":
        return run_validate(args, design, render_mod)
    if args.command == "render":
        return run_render_wrapper(args, design, render_mod)
    return 2


if __name__ == "__main__":
    sys.exit(main())
