"""在隔离题包中还原 Tracker 故障，区分预期失败和测试环境异常。"""
from __future__ import annotations

import json
import subprocess


SOURCES = {
    "Q18": "lib/mvvm/loading_tracker.dart",
    "Q20": "lib/mvvm/error_tracker.dart",
}
FAULTS = {
    "Q18": (
        "    // 页面释放后，已登记的任务仍会执行 whenComplete。\n"
        "    if (!_activeCount.isClosed && _activeCount.value > 0) {",
        "    if (_activeCount.value > 0) {",
    ),
    "Q20": (
        "    // 页面释放后仍记录请求错误，但不再向已关闭的流发送通知。\n"
        "    if (!_subject.isClosed) {\n      _subject.add(exception);\n    }",
        "    _subject.add(exception);",
    ),
}
FAILURES = {
    "Q18": "late completion preserves result, failure and stack in both orders",
    "Q20": "preserve original errors and notification count with dispose=true",
}


def seed(project):
    for key, (fixed, broken) in FAULTS.items():
        path = project / SOURCES[key]
        text = path.read_text(encoding="utf-8")
        if text.count(fixed) != 1:
            raise ValueError(f"{key} 模板已变化，请重新核对故障注入位置")
        path.write_text(text.replace(fixed, broken), encoding="utf-8")


def expected_failure(result, baseline=()):
    """提交的测试须实际运行并失败。独立对照还须精确命中故障，正常分支通过。"""
    if result.returncode != 1:
        return False
    names, errors, failed = {}, {}, set()
    passed = 0
    done = False
    for line in result.stdout.splitlines():
        if not line.startswith("{"):
            continue
        event = json.loads(line)
        kind = event.get("type")
        if kind == "testStart":
            test = event["test"]
            # Flutter 编译失败时，加载任务也会报告非隐藏的 testDone(error)。
            if test.get("url") or not test["name"].startswith("loading "):
                names[test["id"]] = test["name"]
        elif kind == "error":
            if event["error"].startswith("Failed to load ") or "Compilation failed" in event["error"]:
                return False
            errors.setdefault(event["testID"], []).append(event["error"])
        elif kind == "testDone":
            if event["result"] in ("error", "failure"):
                if event["hidden"] or event["skipped"]:
                    return False
                failed.add(event["testID"])
            elif not event["hidden"] and not event["skipped"]:
                passed += 1
        elif kind == "done":
            done = event["success"] is False
    if not done or not failed or failed != errors.keys() or not failed <= names.keys():
        return False
    if not baseline:
        return True
    return (passed == len(baseline) == len(failed)
            and {names[i] for i in failed} == {FAILURES[key] for key in baseline}
            and all("Cannot add new events after calling close" in error
                    for messages in errors.values() for error in messages))


def detects_bug(app, tests, baseline=()):
    result = subprocess.run(
        ["flutter", "test", "--no-pub", "--reporter", "json", *tests],
        cwd=app, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=240,
    )
    return expected_failure(result, baseline)
