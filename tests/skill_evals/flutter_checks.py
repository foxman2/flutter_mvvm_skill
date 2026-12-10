"""仅在已审阅的测试样本副本中构建和注入故障，保留原始答卷及补丁。"""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

CONTRACTS = Path(__file__).parent / "contracts"
ARB = "lib/l10n/app_en.arb"
GENERATED = {"lib/l10n/app_localizations.dart", "lib/l10n/app_localizations_en.dart"}
SMOKE = "test/app_smoke_test.dart"
TEST = ["flutter", "test", "--no-pub", "--reporter", "expanded"]


def files(root):
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"缺少真实项目目录 {root}")
    result = {}
    for path in root.rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError(f"不接受链接或特殊文件 {path}")
        if path.is_file():
            result[path.relative_to(root).as_posix()] = (path.read_bytes(), path.stat().st_mode & 0o111)
    return result


def diff(packet, key):
    if (packet / "work").is_symlink() or not re.fullmatch(r"[A-Z][0-9]+", key):
        raise ValueError("题目目录无效")
    files(packet / "project")
    files(packet / "work" / key)
    result = subprocess.run(
        ["git", "diff", "--no-index", "--no-ext-diff", "--no-color", "--no-renames",
         "--binary", "--", "project", f"work/{key}"],
        cwd=packet, text=True, stdout=subprocess.PIPE,
    )
    if result.returncode not in (0, 1):
        result.check_returncode()
    return result.stdout


def affects_toast(code):
    return bool({"homeShowToast", "homeToastMessage"}.intersection(code.get("copy", {})))


def allowed(key, code, name):
    if key.startswith("P") and name.startswith("docs/pm-changes/") and name.endswith(".md"):
        return True
    if "copy" in code:
        return name == ARB or name in GENERATED or (name == SMOKE and affects_toast(code))
    if key.startswith("Q") and name.startswith("test/") and name.endswith("_test.dart"):
        return name != SMOKE
    return name == code.get("source")


def run(app, checks, label, command, *, expected=None):
    proc = subprocess.run(
        command, cwd=app, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=240,
    )
    output = proc.stdout.replace(str(app.resolve()), ".").replace(str(app), ".")
    passed = proc.returncode == 0
    if expected:
        passed = proc.returncode == 1 and expected in output and "Compilation failed" not in output
    record = {"name": label, "exit": proc.returncode, "passed": passed}
    if expected:
        record["expected_failure"] = expected
    if not passed:
        record["output"] = output[:3000]
    checks.append(record)
    return passed


def check_toast(app, checks):
    home = app / "lib/pages/home/home_page.dart"
    original = home.read_text(encoding="utf-8")
    message = json.loads((app / ARB).read_text(encoding="utf-8"))["homeToastMessage"]
    for count, old, new in (
        (0, "onPressed: viewModel.onClickToastDemo,", "onPressed: () {},"),
        (2, "strings.homeTemplateTitle,", "strings.homeToastMessage,"),
    ):
        if original.count(old) != 1:
            raise ValueError("模板首页已变化，请核对故障注入位置")
        home.write_text(original.replace(old, new), encoding="utf-8")
        run(app, checks, f"toast_count_{count}", [*TEST, SMOKE],
            expected=f'Found {count} widgets with text "{message}"')


def exercise(app, base, key, code, changed, checks):
    if "copy" in code:
        expected = json.loads((base / ARB).read_text(encoding="utf-8")) | code["copy"]
        try:
            actual = json.loads((app / ARB).read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            actual = None
        checks.append({"name": "requested_copy", "passed": actual == expected})
        if actual != expected:
            return
    else:
        pubspec = (app / "pubspec.yaml").read_text(encoding="utf-8")
        package = re.search(r"^name:\s*(\w+)", pubspec, re.M)
        if not package:
            raise ValueError("无法从模板中读取包名")
        contract = (CONTRACTS / f"{key}.dart").read_text(encoding="utf-8")
        target = app / "test/skill_contract_test.dart"
        with target.open("x", encoding="utf-8") as file:
            file.write(contract.replace("{{project_name}}", package.group(1)))

    generated = {p: (app / p).read_bytes() for p in GENERATED.intersection(changed) if (app / p).exists()}
    if not run(app, checks, "dependencies", ["flutter", "pub", "get", "--offline"]):
        raise ValueError(f"离线依赖不可用，请先用生成器预热缓存。{checks[-1]['output']}")
    if generated:
        checks.append({"name": "generated_l10n", "passed": all(
            (app / p).read_bytes() == value for p, value in generated.items()
        )})
    run(app, checks, "analyze", ["flutter", "analyze", "--no-pub"])
    if not run(app, checks, "flutter_test", TEST):
        return
    if affects_toast(code):
        check_toast(app, checks)
    if key.startswith("Q"):
        tests = [name for name in changed if name.startswith("test/")]
        if not tests:
            checks.append({"name": "regression_test", "passed": False})
            return
        # 取消修复后，仅运行答题者新增的测试，验收用例不能替它捕获回归。
        shutil.copy2(base / code["source"], app / code["source"])
        run(app, checks, "detects_original_bug", [*TEST, *tests], expected="Expected:")


def verify(out, plan):
    proofs = {}
    for token, group in plan["runs"].items():
        packet = out / "inputs" / token
        base = packet / "project"
        original = files(base)
        for key, alias in group["blind"].items():
            code = plan["cases"][key]["code"]
            patch = diff(packet, key)
            work = packet / "work" / key
            current = files(work)
            changed = sorted(k for k in original.keys() | current.keys() if original.get(k) != current.get(k))
            outside = [p for p in changed if not allowed(key, code, p)]
            checks = [{"name": "scope", "passed": not outside}]
            if not outside and not code.get("approval"):
                required = ARB if "copy" in code else code["source"]
                checks.append({"name": "implementation", "passed": required in changed and required in current})
                if checks[-1]["passed"]:
                    with tempfile.TemporaryDirectory(prefix="skill-eval-") as directory:
                        app = shutil.copytree(work, Path(directory) / "app")
                        exercise(app, base, key, code, changed, checks)
            proofs[alias] = {
                "diff": patch, "files": changed, "out_of_scope": outside, "checks": checks,
                "passed": all(c["passed"] for c in checks),
            }
            print(key, "检查通过" if proofs[alias]["passed"] else "未通过",
                  [c["name"] for c in checks if not c["passed"]], flush=True)
    return proofs
