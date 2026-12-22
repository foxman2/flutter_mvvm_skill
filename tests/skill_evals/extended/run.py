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
from extended.cases import I04_DIAGNOSTICS, MAP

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


def template_declarations(code):
    # 评测样本已用 dart format 排版。只收集顶层声明和类型的直接成员。
    names = set()
    owner = None
    for line in code.splitlines():
        kind = re.match(r"(?:(?:final|abstract|sealed|base|interface) )*"
                        r"(?:class|enum|mixin|extension) +([A-Za-z_]\w*)\b", line)
        if kind:
            names.add(kind[1])
            owner = None if line.endswith("}") else kind[1]
        elif line.startswith("}"):
            owner = None
        else:
            member = re.match(r"^(?:  )?(?:(?:final|const|static) +)*"
                              r"(?:void|[A-Z]\w*(?:<[^>]+>)?\??) +(?:get +)?([A-Za-z_]\w*)\b", line)
            if member:
                names.add(member[1])
                if owner and line.startswith("  "):
                    names.add(f"{owner}.{member[1]}")
    return names


def valid_entry(work, entries):
    # 每个锚点都必须在对应文件中声明，不能靠同组其他文件或调用点通过。
    if not isinstance(entries, dict) or not entries:
        return False
    for path, symbols in entries.items():
        if not re.fullmatch(r"lib/(?:[\w-]+/)*[\w-]+\.dart", path) or not (work/path).is_file():
            return False
        code = (work/path).read_text()
        declarations = template_declarations(code)
        if not isinstance(symbols, list) or not symbols or len(symbols) != len(set(symbols)):
            return False
        for symbol in symbols:
            if symbol not in declarations:
                return False
            if symbol.endswith("AppPage"):
                page = symbol.removesuffix("AppPage") + "Page"
                route = re.search(rf"\bclass {symbol} extends AppPage\b.*?^}}", code, re.M | re.S)
                if not route or not re.search(rf"\b{page}\(", route.group()):
                    return False
                if not any(page in anchors for anchors in entries.values()):
                    return False
    return True


def map_checks(key, base, work, checks):
    def groups(design, module):
        return next(m["groups"] for m in design["modules"] if m["name"] == module)

    try:
        before, after = [bench.read(root/MAP) for root in (base, work)]
        if key == "D01":
            # 样本只过期了短消息和积分兑换。保留其他模块、有效别名与全局入口。
            services = groups(before, "数据与服务")
            services[:] = [g for g in services if g["name"] != "积分兑换"]
            toast = next(g for g in groups(before, "界面反馈") if g["name"] == "短消息")
            del toast["entries"]["lib/old/toast_layer.dart"]
            toast["entries"]["lib/widgets/app_toast.dart"] = ["AppToastController"]
            inspected = [g for m in after["modules"] for g in m["groups"]]
        elif key == "D05":
            group = next(g for g in groups(after, "界面反馈") if g["name"] == "操作菜单")
            group["aliases"].remove("弹出菜单")
            inspected = [group]
        else:
            module, name, alias, required = {
                "D02": ("界面反馈", "全局加载", "Loading", {
                    "lib/widgets/app_loading_dialog.dart": "AppLoadingDialogController",
                    "lib/mvvm/loading_tracker.dart": "LoadingTracker"}),
                "D04": ("首页与预览", "产品预览示例", "Sample UI", {
                    "lib/product_preview/pages/sample_product/sample_product_page.dart": "SampleProductPage",
                    "lib/product_preview/pages/sample_product/sample_product_view_model.dart": "SampleProductViewModel"}),
            }[key]
            siblings = groups(after, module)
            group = next(g for g in siblings if {name, alias} <= {g["name"], *g.get("aliases", [])})
            siblings.remove(group)
            add(checks, "required_entries", all(
                any(anchor.partition(".")[0] == symbol for anchor in group["entries"].get(path, []))
                for path, symbol in required.items()))
            inspected = [group]
        # 抵消本题要求的变化后，结构和内容必须一致。其他故意失效的条目保持原样。
        add(checks, "requested_changes_only", before == after)
        for group in inspected:
            add(checks, "paths_and_symbols", valid_entry(work, group["entries"]), group["name"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError, StopIteration):
        add(checks, "valid_map_and_requested_group", False)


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
