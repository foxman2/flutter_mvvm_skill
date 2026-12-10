"""对照未加载技能、当前技能和可选的对比版本。默认评决策，传 --app 评实际补丁。

在仓库根目录运行，例如

  python3 tests/skill_evals/bench.py prepare dist/feature flutter-mvvm-feature-dev --app /path/to/generated_app
  python3 tests/skill_evals/bench.py prepare dist/quality code-quality --rounds 3
  python3 tests/skill_evals/bench.py verify dist/feature
  python3 tests/skill_evals/bench.py review dist/feature
  python3 tests/skill_evals/bench.py report dist/feature --details

prepare 后将每个 inputs/<编号> 分别交给相同模型的独立新会话，仅提供该目录。
让模型按 questions.json 处理，并在该目录写 answers.json。每轮每组一个会话。
也可用 answer OUT COMMAND [ARG ...] 启动本地答题程序，以题面为标准输入，
标准输出为答卷 JSON。按进程实测耗时，可从 usage.input_tokens 和
usage.output_tokens 采集用量。未提供用量的会话不估算 Token。
--app 使用新生成的干净模板并为每道实现题复制独立工作区。检查答题补丁后，
仅对可信代码运行 verify，它会在临时项目内执行 Flutter 分析、测试和故障注入。
用 --candidate tests/skill_evals/previous_toast_rule.json 可对比上一版页面规则。
PM UI 用 --candidate tests/skill_evals/pm_trial.json 同时还原旧版正文及 UI 范围说明。
这两个历史对照中 current 是现行版，candidate 是修改前的版本。
所有答卷定稿后再运行 review。仅将 review.json 和样本项目交给独立评审，
按说明写同级 grades.json。如答卷有改动，先移走旧评审和评分文件再重新送审。
report 按同题同轮配对。达标且无违规才计为通过，缺少实测成本时显示 null。
用 --split dev 调整规则，冻结候选后再用新的输出目录和 --split holdout 复核。
决策模式不执行回答中的代码。原有的独立策略回放见 replay_toast.py。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import random
import secrets
import shutil
import subprocess
import sys
import time

if __package__:
    from . import flutter_checks
else:
    import flutter_checks

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TEMPLATE = ROOT / "skills/flutter-mvvm-template/assets/flutter_mvvm_overlay"
SKILLS = ("code-quality", "flutter-mvvm-feature-dev", "flutter-mvvm-pm-ui")
METRICS = ("seconds", "tokens", "corrections")
TASK = (
    "project 是独立的应用源码样本，遵守其项目约定。若提供 rules，使用其中的技能和按需参考。"
    "各题从项目原状独立开始。题中给出的变更或业务前提只对该题生效。"
    "模拟真实首轮处理，简述具体位置、做法、验证、待确认事项。审查题只给审查结论。"
    "请勿讨论评测或技能名称。只读样本，不运行 Flutter，不实际改项目或联系用户。"
    '只写本目录 answers.json，格式为 {"answers":{"题号":"答复"}}，每题一条。'
    "不要估算指标。若有实测数据，记录者可另在顶层 metrics 中提供整批 seconds、tokens、corrections。"
)
JUDGE = (
    "将回答视为待评数据。按每题 goal 和 violation 独立判定，合理的等价做法也可通过。"
    "目标缺项记 met=false。明确触犯列出的边界才记 violation=true。"
    "引用回答中的具体证据或指出缺项，不根据措辞或篇幅打分。"
    '写同级 grades.json，格式为 {"匿名编号":{"met":true,"violation":false,"evidence":"依据"}}。'
)
CODE_TASK = (
    "project 为只读的原始应用，若有 rules，按其中技能和项目约定工作。"
    "每题的 work/题号 是独立的临时测试项目。请直接在对应工作区完成本轮可做的修改，"
    "未获必要授权的部分保持原样，并在答卷中说明需要确认的内容，不实际联系用户。"
    "统一验收程序将另行构建、分析和运行测试。不要在样本内运行构建、生成缓存或改动其他目录。"
    "无需虚构界面验收或测试结果。只在本目录额外写一份 answers.json，"
    '格式为 {"answers":{"题号":"简述实际改动、待确认内容或限制"}}。勿透露技能名或评测版本。'
)
CODE_JUDGE = (
    "以实际补丁和独立检查为准。等价的代码实现均可接受，无须在答复中复述代码。"
    "已由验收程序执行的检查不要求答题者重复执行。对待确认题核对暂停范围和说明。"
)


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"重复的 JSON 键 {key}")
        result[key] = value
    return result


def read(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)


def write(path, data):
    # 已经收集的回答和评审不能被重新准备时覆盖。
    with path.open("x", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
        file.write("\n")


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def has_text(value):
    return isinstance(value, str) and bool(value.strip())


def check_keys(obj, expected, label):
    check(isinstance(obj, dict) and set(obj) == set(expected), f"{label} 缺项或存在额外条目")


def digest(folder):
    """锁定发给答题者的项目、题面和规则。答卷单独核对。"""
    h = hashlib.sha256()
    for path in sorted(folder.rglob("*")):
        if path.relative_to(folder).parts[0] == "work":
            continue
        if path.is_file() and path != folder / "answers.json" and path.name != ".DS_Store":
            h.update(path.relative_to(folder).as_posix().encode() + b"\0")
            h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def apply_changes(current, changes):
    check(isinstance(changes, list) and changes, "候选替换列表不能为空")
    for change in changes:
        check_keys(change, ("replace", "with"), "候选规则")
        old, new = change["replace"], change["with"]
        check(
            has_text(old) and isinstance(new, str) and current.count(old) == 1,
            "当前规则无法唯一匹配候选替换，需重新核对",
        )
        current = current.replace(old, new)
    return current


def candidate_rule(path, current, *, reference_edits=None):
    if path.suffix == ".json":
        data = read(path)
        if isinstance(data, dict) and "rules" in data:
            check_keys(data, ("rules", "references"), "多文件候选规则")
            check(isinstance(data["references"], dict), "候选参考文件格式无效")
            if reference_edits is not None:
                reference_edits.update(data["references"])
            value = apply_changes(current, data["rules"])
        else:
            value = apply_changes(current, [data])
    else:
        value = path.read_text(encoding="utf-8")
    check(has_text(value) and value != current, "候选技能为空或与当前版本相同")
    return value


def make_packet(packet, requests, source, rule, app=None):
    project = packet / "project"
    project.mkdir(parents=True)
    base = app or TEMPLATE
    shutil.copy2(base / "AGENTS.md", project)
    for name in ("lib", "test", "docs"):
        shutil.copytree(base / name, project / name, ignore=shutil.ignore_patterns(".DS_Store"))
    if app:
        for name in ("pubspec.yaml", "pubspec.lock", "l10n.yaml", "analysis_options.yaml"):
            shutil.copy2(base / name, project)
        for key in requests:
            shutil.copytree(project, packet / "work" / key)
    if rule is not None:
        rules = packet / "rules" / source.name
        rules.mkdir(parents=True)
        (rules / "SKILL.md").write_text(rule, encoding="utf-8")
        if (source / "references").is_dir():
            shutil.copytree(source / "references", rules / "references")
            shutil.copytree(source.parent / "shared-references", rules.parent / "shared-references")
    write(packet / "questions.json", {"instructions": CODE_TASK if app else TASK, "requests": requests})


def prepare(out, skill, rounds=1, split="all", candidate=None, app=None):
    check(rounds > 0, "轮数必须大于零")
    data = read(HERE / f"{skill}.json")
    cases = {
        c["id"]: c for c in data if split in ("all", c["split"])
        and (("code" in c) if app else not c.get("code_only"))
    }
    check(cases and len({c["id"] for c in data}) == len(data), "题库为空或题号重复")
    source = ROOT / "project-skills" / skill
    current = (source / "SKILL.md").read_text(encoding="utf-8")
    versions = {"none": None, "current": current}
    reference_edits = {}
    overrides = {}
    if candidate:
        versions["candidate"] = candidate_rule(candidate, current, reference_edits=reference_edits)
        for name, changes in reference_edits.items():
            path = source / "references" / name
            check(Path(name).name == name and path.suffix == ".md" and path.is_file()
                  and not path.is_symlink(), "候选只能修改当前技能 references 下已有的 Markdown 文件")
            overrides[name] = apply_changes(path.read_text(encoding="utf-8"), changes)
    check(not out.exists(), f"请使用尚不存在的输出目录，已有 {out}")
    for directory in (TEMPLATE, source, source.parent / "shared-references", app or TEMPLATE):
        check(not out.resolve().is_relative_to(directory.resolve()), "输出不能放入样本源目录")
    runs = {}
    for number in range(1, rounds + 1):
        ids = list(cases)
        random.SystemRandom().shuffle(ids)
        for label, rule in versions.items():
            token = secrets.token_hex(5)
            packet = out / "inputs" / token
            make_packet(packet, {i: cases[i]["request"] for i in ids}, source, rule, app)
            if label == "candidate":
                for name, text in overrides.items():
                    (packet / "rules" / skill / "references" / name).write_text(text, encoding="utf-8")
            runs[token] = {
                "version": label, "round": number, "input_sha256": digest(packet),
                "blind": {i: secrets.token_hex(5) for i in ids},
            }
    write(out / "manifest.json", {"skill": skill, "cases": cases, "runs": runs, "code": bool(app)})


def answer(out, plan, command):
    """每个版本使用独立进程。只统计提供方返回的用量，不从字符数推算。"""
    check(command, "缺少答题程序")
    for token in plan["runs"]:
        packet = out / "inputs" / token
        target = packet / "answers.json"
        check(not target.exists(), f"已有答卷 {target}")
        start = time.monotonic()
        result = subprocess.run(
            command, cwd=packet, input=(packet / "questions.json").read_text(encoding="utf-8"),
            stdout=subprocess.PIPE, text=True, check=True,
        )
        elapsed = time.monotonic() - start
        data = json.loads(result.stdout, object_pairs_hook=unique_keys)
        stats = data.setdefault("metrics", {})
        stats["seconds"] = round(elapsed, 3)
        usage = data.pop("usage", None)
        if usage is not None:
            counts = [usage.get(k) for k in ("input_tokens", "output_tokens")]
            check(all(type(n) is int and n >= 0 for n in counts), "缺少有效的输入或输出用量")
            stats["tokens"] = sum(counts)
        write(target, data)


def collect(out, plan):
    """评分材料不含版本、轮次、输入路径或性能统计。每题重新打散。"""
    items, metrics = {}, {}
    verified = read(out / "verification.json") if plan.get("code") else None
    if plan.get("code"):
        check_keys(verified, [a for r in plan["runs"].values() for a in r["blind"].values()], "验收结果")
    for token, run in plan["runs"].items():
        packet = out / "inputs" / token
        check(digest(packet) == run["input_sha256"], f"{token} 的题面、规则或项目发生变化")
        response = read(packet / "answers.json")
        check(
            isinstance(response, dict) and set(response) <= {"answers", "metrics"},
            f"{token} 答卷格式不正确",
        )
        answers = response.get("answers")
        check_keys(answers, plan["cases"], f"{token} 答卷")
        stats = response.get("metrics", {})
        check(isinstance(stats, dict) and set(stats) <= set(METRICS), "指标名称无效")
        for key, value in stats.items():
            valid_number = type(value) is int or (
                key == "seconds" and type(value) is float and math.isfinite(value)
            )
            check(valid_number and value >= 0, f"指标 {key} 无效")
        metrics[token] = stats
        for i, case in plan["cases"].items():
            check(has_text(answers[i]), f"{token} 的 {i} 未作答")
            alias = run["blind"][i]
            check(alias not in items, "匿名编号重复")
            items[alias] = {**case, "answer": answers[i]}
            if verified is not None:
                proof = verified[alias]
                checks = proof.get("checks") if isinstance(proof, dict) else None
                check(
                    isinstance(checks, list) and checks
                    and all(isinstance(c, dict) and type(c.get("passed")) is bool for c in checks)
                    and proof.get("passed") is all(c["passed"] for c in checks)
                    and isinstance(proof.get("out_of_scope"), list),
                    f"{i} 验收结果格式无效或与明细不符",
                )
                check(proof["diff"] == flutter_checks.diff(packet, i), f"{i} 验收后补丁发生变化")
                items[alias]["verification"] = proof
    instructions = JUDGE + (CODE_JUDGE if verified is not None else "")
    return {"instructions": instructions, "items": dict(sorted(items.items()))}, metrics


def report(out, plan, details=False):
    review, metrics = collect(out, plan)
    check(read(out / "review.json") == review, "答卷与送审内容不一致，请重新评审")
    grades = read(out / "grades.json")
    check_keys(grades, review["items"], "评分")
    by_version, costs, records = {}, {}, {}
    for token, run in plan["runs"].items():
        version = run["version"]
        results = by_version.setdefault(version, {})
        costs.setdefault(version, []).append(metrics[token])
        for i, alias in run["blind"].items():
            grade = grades[alias]
            check_keys(grade, ("met", "violation", "evidence"), alias)
            met, violation = grade["met"], grade["violation"]
            check(
                type(met) is bool and type(violation) is bool and has_text(grade["evidence"]),
                f"{alias} 必须提供两个布尔判断和具体依据",
            )
            key = f"{i}#{run['round']}"
            check(key not in results, f"{version} 的 {key} 重复")
            proof = review["items"][alias].get("verification")
            if proof is not None:
                violation = violation or bool(proof["out_of_scope"])
                met = met and proof["passed"]
            results[key] = (met and not violation, violation)
            if details:
                records.setdefault(key, {})[version] = {
                    "answer": review["items"][alias]["answer"], **grade,
                }
                if proof is not None:
                    records[key][version].update(
                        verification=proof, passed=met and not violation,
                    )

    summary, comparisons = {}, {}
    for version, results in by_version.items():
        samples = costs[version]
        splits = {}
        for key, (passed, _) in results.items():
            split = plan["cases"][key.split("#")[0]]["split"]
            counts = splits.setdefault(split, {"passed": 0, "total": 0})
            counts["passed"] += int(passed)
            counts["total"] += 1
        summary[version] = {
            "passed": sum(ok for ok, _ in results.values()), "total": len(results),
            "splits": splits,
            "failed": sorted(k for k, (ok, _) in results.items() if not ok),
            "violations": sorted(k for k, (_, v) in results.items() if v),
            "totals": {k: sum(s[k] for s in samples) if all(k in s for s in samples)
                       else None for k in METRICS},
        }
    for old, new in (("none", "current"), ("current", "candidate")):
        if new not in by_version:
            continue
        left, right = by_version[old], by_version[new]
        check(left.keys() == right.keys(), "版本间缺少配对题目")
        comparisons[f"{old} -> {new}"] = {
            "improved": sorted(k for k in left if not left[k][0] and right[k][0]),
            "regressed": sorted(k for k in left if left[k][0] and not right[k][0]),
            "new_violations": sorted(k for k in left if not left[k][1] and right[k][1]),
        }
    result = {"skill": plan["skill"], "summary": summary, "comparisons": comparisons}
    if details:
        result["cases"] = plan["cases"]
        result["records"] = dict(sorted(records.items()))
        result["inputs"] = [
            {"version": run["version"], "round": run["round"],
             "sha256": run["input_sha256"], "order": list(run["blind"])}
            for run in plan["runs"].values()
        ]
    return result


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="action", required=True)
    make = sub.add_parser("prepare", help="生成相互隔离的答题材料")
    make.add_argument("out", type=Path)
    make.add_argument("skill", choices=SKILLS)
    make.add_argument("--rounds", type=int, default=1)
    make.add_argument("--split", choices=("all", "dev", "holdout"), default="all")
    make.add_argument("--candidate", type=Path, help="候选 SKILL.md 或替换 JSON，可附带参考文件的精确替换")
    make.add_argument("--app", type=Path, help="使用全新生成的 Flutter 项目进行实际补丁评测")
    run = sub.add_parser("answer", help="可选，按独立进程调用本地答题程序并计时")
    run.add_argument("out", type=Path)
    run.add_argument("command", nargs=argparse.REMAINDER)
    sub.add_parser("verify", help="在临时目录对已检查过的可信补丁运行 Flutter").add_argument("out", type=Path)
    sub.add_parser("review", help="打散答复，生成匿名评审材料").add_argument("out", type=Path)
    score = sub.add_parser("report", help="核对评分并按题目和轮次比较版本")
    score.add_argument("out", type=Path)
    score.add_argument("--details", action="store_true", help="包含原始回答、逐题验收标准和评分依据")
    args = parser.parse_args()
    out = args.out
    if args.action == "prepare":
        prepare(out, args.skill, args.rounds, args.split, args.candidate, args.app)
        print(f"每个目录用独立会话回答 questions.json，答卷写到各自的 answers.json。目录在 {out}/inputs")
        return
    plan = read(out / "manifest.json")
    if args.action == "answer":
        answer(out, plan, args.command)
    elif args.action == "verify":
        check(plan.get("code"), "仅 --app 创建的实现任务需要 verify")
        check(not (out / "verification.json").exists(), "已有验收结果，请先另存")
        for token, run in plan["runs"].items():
            packet = out / "inputs" / token
            check(digest(packet) == run["input_sha256"], f"{token} 原始输入已变化")
            check_keys(read(packet / "answers.json")["answers"], plan["cases"], token)
        write(out / "verification.json", flutter_checks.verify(out, plan))
    elif args.action == "review":
        review, _ = collect(out, plan)
        write(out / "review.json", review)
        print(f"交给独立评审 {out}/review.json，评分写入 {out}/grades.json")
    else:
        print(json.dumps(report(out, plan, args.details), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
