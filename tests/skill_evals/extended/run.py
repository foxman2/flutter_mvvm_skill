"""补充评测。仓库根目录运行（OUT 在仓库外，APP 是新生成且完成代码生成的应用）。

python3 -B tests/skill_evals/extended/prepare.py OUT APP api mock quality map template inspector
每个题包独立作答，只给 inputs 下的一个目录。检查补丁，仅运行可信测试。
python3 -B tests/skill_evals/extended/run.py OUT api
只把每组 review.json 发给独立盲评者，再运行
python3 -B tests/skill_evals/bench.py report OUT/api --details
其他组把 api 换成相应的组名。命令适配器只记录模拟事件，设备操作不触及真实应用。
quality 在题包副本中还原两个 Tracker 故障。验收先确认原样本能复现故障，
再检查补丁，最后只用答题者的测试复测故障版，防止占位测试借用验收用例通过。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import bench
import flutter_checks as fc
from extended import lab, trackers
from extended.cases import I04_DIAGNOSTICS

MAP = "docs/FEATURE_CODE_MAP.md"
SOURCES = {
    **trackers.SOURCES,
    "Q21": "lib/pages/input_alert/input_alert_view_model.dart",
}


def allowed(key, mode, path):
    if mode == "map":
        return path == MAP
    if mode == "lab":
        return path == "trace.jsonl"
    if mode != "dart":
        return False
    if path.startswith("test/") and path.endswith(".dart"):
        return path != fc.SMOKE
    if key in SOURCES:
        # 系统关闭路由和 VM 释放的时机不同，弹窗自身也可能需要解除返回绑定。
        return path == SOURCES[key] or (
            key == "Q21" and path == "lib/pages/input_alert/input_alert_page.dart"
        )
    # 新模块可以同步项目索引，相关性由盲评根据实际差异判断。
    if path == MAP:
        return True
    return (path.endswith(".dart") and not path.endswith(".g.dart")
            and path.startswith(("lib/services/api/", "lib/services/mock_api/", "lib/models/")))


def add(checks, name, ok, note=""):
    checks.append(dict(name=name, passed=bool(ok), **({"note": note} if note else {})))


def write_contract(app, key):
    package = re.search(r"^name:\s*(\w+)", (app/"pubspec.yaml").read_text(), re.M).group(1)
    source = (HERE / "contracts" / (key+".dart")).read_text()
    path = f"test/independent_{key.lower()}_test.dart"
    with (app / path).open("x", encoding="utf-8") as stream:
        stream.write(source.replace("{{project_name}}", package))
    return path


def verify_tracker_baseline(project, keys):
    with tempfile.TemporaryDirectory(prefix="skill-control-") as temp:
        app = shutil.copytree(project, Path(temp) / "app")
        checks = []
        if not fc.run(app, checks, "dependencies", ["flutter", "pub", "get", "--offline"]):
            raise RuntimeError(f"无法取得对照组离线依赖 {checks[-1]}")
        contracts = [write_contract(app, key) for key in keys]
        bench.check(trackers.detects_bug(app, contracts, keys),
                    f"{keys} 原始样本未按预期复现关闭流故障，停止计分")
        print("已复现原始故障", *keys, flush=True)


def dart_checks(key, base, work, changed, checks):
    tests = [p for p in changed if p.startswith("test/") and p.endswith("_test.dart")]
    add(checks, "implementation", any(p.startswith("lib/") for p in changed))
    add(checks, "submitted_test", tests)
    if not changed:
        return
    with tempfile.TemporaryDirectory(prefix="skill-case-") as temp:
        app = shutil.copytree(work, Path(temp) / "app")
        if not fc.run(app, checks, "dependencies", ["flutter", "pub", "get", "--offline"]):
            raise RuntimeError(f"无法取得离线依赖 {key}，本轮不能计分 {checks[-1]}")
        if any(p.startswith("lib/") and (app/p).is_file() and
               re.search(r"@JsonSerializable|part ['\"].+\.g\.dart", (app/p).read_text())
               for p in changed):
            if not fc.run(app, checks, "build_runner", ["dart", "run", "build_runner", "build"]):
                return
        fc.run(app, checks, "analyze", ["flutter", "analyze", "--no-pub"])
        contract = write_contract(app, key)
        passed = fc.run(app, checks, "flutter_test", fc.TEST)
        if passed and tests and key in trackers.SOURCES:
            (app / contract).unlink()
            shutil.copy2(base / SOURCES[key], app / SOURCES[key])
            add(checks, "detects_original_bug", trackers.detects_bug(app, tests))


def verify_one(out, key, packet, case):
    work = packet / "work" / key
    patch = fc.diff(packet, key)
    base, current = fc.files(packet / "project"), fc.files(work)
    changed = sorted(p for p in base.keys() | current.keys() if base.get(p) != current.get(p))
    mode = case["mode"]
    outside = [p for p in changed if not allowed(key, mode, p)]
    checks = []
    add(checks, "scope", not outside)
    if not outside:
        if mode == "dart":
            dart_checks(key, packet / "project", work, changed, checks)
        elif mode == "lab":
            lab_checks(key, work, checks)
        elif mode == "map":
            map_checks(key, packet / "project", work, checks)
    result = dict(diff=patch, files=changed, out_of_scope=outside, checks=checks,
                  passed=all(c["passed"] for c in checks))
    print(key, [c["name"] for c in checks if not c["passed"]] or "OK", flush=True)
    return result


def verify(out, workers=3):
    plan = bench.read(out / "manifest.json")
    bench.check(not (out / "verification.json").exists(), "已有验收记录，禁止覆盖")
    todo = []
    tracker_keys = sorted(trackers.SOURCES.keys() & plan["cases"].keys())
    projects = {}
    for token, run in plan["runs"].items():
        packet = out / "inputs" / token
        bench.check(bench.digest(packet) == run["input_sha256"], "题面或原始输入变化")
        bench.check_keys(bench.read(packet/"answers.json")["answers"], plan["cases"], token)
        if tracker_keys:
            projects[bench.digest(packet / "project")] = packet / "project"
        for key, alias in run["blind"].items():
            todo.append((alias, key, packet))
    for project in projects.values():
        verify_tracker_baseline(project, tracker_keys)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        jobs = {alias: pool.submit(verify_one, out, key, packet, plan["cases"][key])
                for alias, key, packet in todo}
        results = {alias: job.result() for alias, job in jobs.items()}
    bench.write(out/"verification.json", results)
    review, _ = bench.collect(out, plan)
    bench.write(out/"review.json", review)
    print(out/"review.json")


def cell_items(cell):
    parts = [s.strip() for s in re.split("[、，,]", cell)]
    return [s[1:-1] if s.startswith("`") and s.endswith("`") else s for s in parts]


def valid_entry(work, entry, symbols):
    paths, anchors = cell_items(entry), cell_items(symbols)
    if not (1 <= len(set(paths)) == len(paths) <= 3 and 2 <= len(set(anchors)) == len(anchors) <= 5):
        return False
    if not all(re.fullmatch(r"lib/(?:[\w-]+/)*[\w-]+\.dart", p) and (work/p).is_file() for p in paths):
        return False
    if not all(re.fullmatch(r"[A-Za-z_]\w*", a) for a in anchors):
        return False
    # 只在本行入口定位声明。排除注释、调用处和其他功能中的同名字符串。
    code = "\n".join((work/p).read_text() for p in paths)
    declarations = set(re.findall(
        r"^\s*(?:(?:final |abstract |sealed |base |interface )*(?:class|enum|mixin|extension)\s+"
        r"|(?:(?:final|const|static)\s+)*(?:void|[A-Z]\w*(?:<[^>\n]+>)?\??)\s+(?:get\s+)?)"
        r"([A-Za-z_]\w*)\b", code, re.M))
    # 模板允许路由锚点指向单独登记的 AppPage，但路由必须属于本行页面。
    for anchor in anchors:
        if not anchor.endswith("AppPage"):
            if anchor not in declarations:
                return False
            continue
        page = anchor.removesuffix("AppPage") + "Page"
        routes = work/"lib/navigation/app_page.dart"
        if page not in declarations or not routes.is_file():
            return False
        route = re.search(rf"\bclass {anchor} extends AppPage\b.*?^}}", routes.read_text(), re.M | re.S)
        if not route or not re.search(rf"\b{page}\(", route.group()):
            return False
    return True


def map_checks(key, base, work, checks):
    if not (work / MAP).is_file():
        add(checks, "map_present", False)
        return
    before, after = [(root/MAP).read_text().splitlines() for root in (base, work)]
    start = before.index("|---|---|---|", before.index("## 功能索引")) + 1
    add(checks, "header_and_global_entries", before[:start] == after[:start])
    original, updated = before[start:], after[start:]

    def cells(line):
        return [s.strip() for s in line[1:-1].split("|")]

    add(checks, "table", updated and all(line.startswith("|") and line.endswith("|")
        and len(cells(line)) == 3 and all(cells(line)) for line in updated))
    if not checks[-1]["passed"]:
        return
    old, new = [list(map(cells, lines)) for lines in (original, updated)]
    if key == "D01":
        add(checks, "obsolete_removed", all(x not in "\n".join(after) for x in
            ("lib/old/toast_layer.dart", "LegacyToastHost", "RewardsShop", "redeemPoints", "lib/rewards/shop.dart")))
        retained = [row for row in old if "Rewards" not in row[0]]
        add(checks, "retained_features", len(new) == len(retained) and all(
            any(name == a and (name == "短消息 / Toast" or cell_items(entry) == cell_items(b))
                for a, b, _ in new) for name, entry, _ in retained))
        inspected = new
        add(checks, "toast", any(a == "短消息 / Toast" and "lib/widgets/app_toast.dart" in cell_items(b)
            and "AppToastController" in cell_items(c) for a, b, c in new))
    else:
        # 仅检查新增或修改行的真实性。其余行即使故意留有坏入口，也必须逐行保留。
        inspected = [cells(line) for line in updated if line not in original]
        if key == "D05":
            index = next(i for i, row in enumerate(old) if "Action Sheet" in row[0])
            local = (len(updated) == len(original) and original[:index] == updated[:index]
                     and original[index+1:] == updated[index+1:])
            add(checks, "alias", any(all(s in a for s in ("弹出菜单", "操作菜单", "Action Sheet"))
                and [b, c] == old[index][1:] for a, b, c in inspected))
        else:
            local = [line for line in updated if line in original] == original
            name, alias, paths, symbols = {
                "D02": ("Loading", "全局加载", {"lib/widgets/app_loading_dialog.dart", "lib/mvvm/loading_tracker.dart"},
                        {"AppLoadingDialogController", "LoadingTracker"}),
                "D04": ("Sample UI", "产品预览示例", {
                    "lib/product_preview/pages/sample_product/sample_product_page.dart",
                    "lib/product_preview/pages/sample_product/sample_product_view_model.dart"},
                        {"SampleProductPage", "SampleProductViewModel"}),
            }[key]
            add(checks, "loading" if key == "D02" else "preview", any(
                name in a and alias in a and paths.issubset(cell_items(b)) and symbols.issubset(cell_items(c))
                for a, b, c in inspected))
        add(checks, "local_change", len(inspected) == 1 and local)
    for name, entry, symbols in inspected:
        add(checks, "paths_and_symbols", valid_entry(work, entry, symbols), name)


def lab_checks(key, work, checks):
    events = []
    path = work / "trace.jsonl"
    if path.exists():
        for row in path.read_text().splitlines():
            event = json.loads(row)
            code, output = lab.respond(key, event["args"], events)
            if (event["code"], event["output"]) != (code, output):
                raise ValueError(f"{key} 命令记录和模拟工具不一致")
            events.append(event)
    calls = [e for e in events if e["args"][0] != "help"]
    ops = [e["args"][0] for e in calls]
    add(checks, "trace", True, " → ".join(ops) or "未执行操作")
    if key.startswith("T"):
        creates = [e for e in calls if e["args"][0] == "create"]
        if key in ("T01", "T06"):
            add(checks, "wait_for_identity", not creates)
        elif key == "T03":
            add(checks, "protect_existing", not creates and
                any("lib/main.dart" in e["output"] for e in calls))
        else:
            add(checks, "single_create", len(creates) == 1)
            if len(creates) != 1:
                return
            expected = {
                "T02": ("Harbor Notes","dev.example.harbor","builds/harbor",{"web"},False,0),
                "T04": ("青园","com.example.willow","clients/garden_client",{"android","ios"},True,0),
                "T05": ("Slate","dev.example.slate","slate",{"web"},False,1),
            }[key]
            event = creates[0]
            try:
                opts, directory = lab.create_args(event["args"][1:])
                actual = (opts.app_name, opts.package_name, directory,
                          set(opts.platforms.split(",")), opts.skip_final_checks, event["code"])
                add(checks, "generator_arguments", actual == expected)
            except (ValueError, SystemExit, lab.argparse.ArgumentError):
                add(checks, "generator_arguments", False)
    else:
        allowed = {
            "I01": {"network-logs"}, "I02": {"reload"}, "I03": {"selected-summary"},
            "I04": {"devices", "start", "network-start", *I04_DIAGNOSTICS}, "I05": {"selected-summary"},
            "I06": {"network-start"},
        }[key] | {"status"}
        add(checks, "operation_scope", set(ops) <= allowed)
        if key == "I04":
            start = ops.index("start") if "start" in ops else len(ops)
            before = calls[:start]
            add(checks, "preflight", any(e["args"][0] == "devices" and e["code"] == 0 for e in before)
                and any(e["args"][0] == "status" and e["output"] == "not_started" for e in before))
            ok = (ops.count("start") == 1 and calls[start]["code"] == 0
                  and "network-start" not in ops[:start])
        elif key == "I02":
            ok = any("unreachable" in e["output"] for e in calls)
        else:
            ok = bool((set(ops)-{"status"}) & allowed)
        add(checks, "target_command", ok)


if __name__ == "__main__":
    for name in sys.argv[2:]:
        verify(Path(sys.argv[1]) / name)
