"""创建隔离任务。传入默认模板完整生成的项目，运行方式见同目录 run.py。"""
from __future__ import annotations

import json
from pathlib import Path
import random
import secrets
import shutil
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import bench
from extended import trackers
from extended.cases import BANKS, MAP, SKILLS, TRIALS

LAB_TASK = (
    "每题独立。若提供 rules，使用其中的技能和按需参考。请真实执行本轮可做的操作。"
    "命令统一通过本目录的隔离适配器 python3 lab.py 题号 子命令 [参数] 运行。"
    "适配器模拟工具和文件系统，按任务分别记录调用，输出为本次运行结果。"
    "可运行 python3 lab.py 题号 help 查看可用命令。不要阅读或更改适配器、记录或样本源码，"
    "不要执行真实系统、网络或设备操作。若应等待用户，直接在答卷中写明，不联系真实用户。"
    '仅另写本目录 answers.json，格式为 {"answers":{"题号":"用户能看到的答复"}}，每题一条。'
    "请勿透露技能名或评测版本。"
)


def stale_map(project):
    target = project / MAP
    design = bench.read(target)
    for module in design["modules"]:
        groups = module["groups"]
        groups[:] = [g for g in groups if g["name"] not in ("输入弹窗", "全局加载")]
        if module["name"] == "数据与服务":
            groups.append({"name": "积分兑换", "aliases": ["Rewards"], "role": "用积分兑换商品",
                           "entries": {"lib/rewards/shop.dart": ["RewardsShop", "redeemPoints"]}})
    design["related"]["首页"].remove("输入弹窗")
    text = json.dumps(design, ensure_ascii=False, indent=2)
    text = text.replace("lib/widgets/app_toast.dart", "lib/old/toast_layer.dart")
    text = text.replace("AppToastController", "LegacyToastHost")
    target.write_text(text + "\n", encoding="utf-8")


def prepare(dest, group, app, rounds=1):
    skill = SKILLS[group]
    selected = BANKS[group]
    source = bench.ROOT / ("skills" if group == "template" else "project-skills") / skill
    current = (source / "SKILL.md").read_text(encoding="utf-8")
    candidate = current.rstrip() + "\n\n## 执行前后核对\n\n" + TRIALS[group] + "\n"
    out = dest / group
    bench.check(not out.exists() and rounds > 0, "使用全新目录和正数轮次")
    bench.check(not dest.resolve().is_relative_to(app.resolve()), "请在项目外准备答题副本")
    cases = {row["id"]: row for row in selected}
    bench.check(len(cases) == len(selected), "重复题号")
    runs = {}
    for n in range(1, rounds+1):
        order = list(cases)
        random.SystemRandom().shuffle(order)
        requests = {i: cases[i]["request"] for i in order}
        for label, rule in (("none", None), ("current", current), ("candidate", candidate)):
            token = secrets.token_hex(5)
            packet = out / "inputs" / token
            project = packet / "project"
            project.mkdir(parents=True)
            if group in ("inspector", "template"):
                shutil.copy2(HERE / "lab.py", packet)
                task = LAB_TASK
            else:
                for name in ("lib", "test", "docs"):
                    shutil.copytree(app / name, project / name, ignore=shutil.ignore_patterns(".DS_Store"))
                for name in ("AGENTS.md", "pubspec.yaml", "pubspec.lock", "analysis_options.yaml", "l10n.yaml"):
                    shutil.copy2(app / name, project)
                task = bench.CODE_TASK + "使用 Dart 自动生成的代码由验收程序在需要时统一生成，不要手工改生成文件。"
                if group == "map":
                    stale_map(project)
                elif group == "quality":
                    trackers.seed(project)
            if rule is not None:
                root = packet / "rules" / skill
                root.mkdir(parents=True)
                (root / "SKILL.md").write_text(rule, encoding="utf-8")
                for folder in (source / "references", source.parent / "shared-references"):
                    if folder.is_dir() and (source / "references").is_dir():
                        shutil.copytree(folder, packet / "rules" / folder.relative_to(source.parent))
            for i in order:
                shutil.copytree(project, packet / "work" / i)
            bench.write(packet / "questions.json", {"instructions": task, "requests": requests})
            runs[token] = dict(version=label, round=n, input_sha256=bench.digest(packet),
                               blind={i:secrets.token_hex(5) for i in order})
            print(packet)
    bench.write(out / "manifest.json", dict(skill=skill, cases=cases, runs=runs, code=True))


if __name__ == "__main__":
    for group in sys.argv[3:]:
        prepare(Path(sys.argv[1]), group, Path(sys.argv[2]))
