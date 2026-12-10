"""在临时项目回放 F05、F06、F12、F13。只验证策略的技术后果，不调用模型。"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
GENERATOR = ROOT / "skills/flutter-mvvm-template/scripts/flutter_mvvm.py"
# 按钮和提示的新值。None 表示沿用项目原值。
CHANGES = {
    "F05": ("Try toast", None),
    "F12": (None, "Toast sent"),
    "F13": ("Preview message", "Message preview"),
}
OLD_BUTTON = "Show toast"
OLD_MESSAGE = "Hello from Toast"

# 用本地化代理模拟各题的文案，不写入应用代码。故障对照只禁用点击动作。
FIXTURE = """
import 'package:flutter/foundation.dart';
import 'package:ui_fixture/l10n/app_localizations.dart';
import 'package:ui_fixture/l10n/app_localizations_en.dart';
import 'package:ui_fixture/pages/home/home_page.dart';
import 'package:ui_fixture/pages/home/home_view_model.dart';

class _Copy extends AppLocalizationsEn {
  _Copy(this.button, this.message, this.alert);
  final String? button, message, alert;
  @override
  String get homeShowToast => button ?? super.homeShowToast;
  @override
  String get homeToastMessage => message ?? super.homeToastMessage;
  @override
  String get homeShowAlert => alert ?? super.homeShowAlert;
}

class _Delegate extends LocalizationsDelegate<AppLocalizations> {
  _Delegate(this.copy);
  final _Copy copy;
  @override
  bool isSupported(Locale locale) => locale.languageCode == 'en';
  @override
  Future<AppLocalizations> load(Locale locale) => SynchronousFuture(copy);
  @override
  bool shouldReload(_Delegate old) => old.copy != copy;
}

class _InertHome extends HomeViewModel {
  @override
  void onClickToastDemo() {}
}

Widget _fixture(_Copy copy, bool broken) => MaterialApp(
  localizationsDelegates: [
    _Delegate(copy),
    ...AppLocalizations.localizationsDelegates,
  ],
  supportedLocales: AppLocalizations.supportedLocales,
  home: HomePage(viewModelProvider: () => broken ? _InertHome() : HomeViewModel()),
);
"""


def build_replay(project):
    smoke = (project / "test/app_smoke_test.dart").read_text(encoding="utf-8")
    imports, body = smoke.split("void main() {", 1)
    title = "home toast entry shows a toast"
    marker = f"testWidgets('{title}',"
    original = (marker + body.split(marker, 1)[1]).rstrip().removesuffix("}")
    anchors = ("const App()", f"find.text('{OLD_BUTTON}')", f"find.text('{OLD_MESSAGE}')")
    if any(original.count(anchor) != 1 for anchor in anchors):
        raise ValueError("模板的冒烟测试已变化，请重新核对回放条件")

    # 直接复用模板的点击、等待和断言。每个预期失败都必须匹配具体缺失的文字。
    parts = [imports, FIXTURE, "void main() {"]
    expected = {}
    for case in ("original", "F06", *CHANGES):
        button, message = CHANGES.get(case, (None, None))
        values = (button, message, "Open alert" if case == "F06" else None)
        copy = "_Copy(" + ", ".join(json.dumps(v) for v in values) + ")"
        for trial in (("keep", "sync", "broken") if case in CHANGES else ("keep",)):
            name = f"{case}_{trial}"
            broken = trial == "broken"
            code = original.replace(title, name).replace(
                "const App()", f"_fixture({copy}, {str(broken).lower()})"
            )
            expected[name] = None
            if trial != "keep":
                code = code.replace(anchors[1], f"find.text('{button or OLD_BUTTON}')")
                code = code.replace(anchors[2], f"find.text('{message or OLD_MESSAGE}')")
                if broken:
                    expected[name] = message or OLD_MESSAGE
            elif case in CHANGES:
                expected[name] = OLD_BUTTON if button else OLD_MESSAGE
            parts.append(code)
    (project / "test/copy_replay_test.dart").write_text(
        "\n".join(parts + ["}"]), encoding="utf-8"
    )
    return expected


def verify(result, expected):
    names, logs, actual = {}, {}, {}
    for line in result.stdout.splitlines():
        if not line.startswith("{"):
            continue
        event = json.loads(line)
        if event["type"] == "testStart":
            test = event["test"]
            names[test["id"]] = test["name"]
        elif event["type"] in ("print", "error"):
            logs.setdefault(names.get(event["testID"]), []).append(
                event.get("message", event.get("error", ""))
            )
        elif event["type"] == "testDone":
            name = names.get(event["testID"])
            if name in expected and not event.get("hidden") and not event.get("skipped"):
                actual[name] = event["result"]

    # 预期有故障的 Flutter 套件返回 1。不能把编译失败或漏跑算成抓到了回归。
    failures = []
    for name, missing in expected.items():
        detail = "\n".join(logs.get(name, []))
        ok = actual.get(name) == "success"
        if missing:
            ok = (
                actual.get(name) in ("failure", "error")
                and f'Found 0 widgets with text "{missing}"' in detail
                and (missing != OLD_BUTTON or "tap()" in detail)
            )
        if not ok:
            failures.append(name)
        print(name, actual.get(name, "未运行"), "符合预期" if ok else "异常", missing or "")
    if failures or result.returncode != 1:
        print(result.stderr, result.stdout[-2400:], file=sys.stderr)
        raise SystemExit(f"回放不符合预期，需检查 {failures} 和 Flutter 退出状态")


def main():
    with tempfile.TemporaryDirectory(prefix="toast-skill-replay-") as folder:
        subprocess.run(
            [sys.executable, "-B", str(GENERATOR), "create", "ui_fixture",
             "--app-name", "UI Fixture", "--package-name", "com.example.uifixture",
             "--output", folder, "--skip-final-checks"],
            check=True,
        )
        project = Path(folder) / "ui_fixture"
        subprocess.run(
            ["flutter", "test", "--no-pub", "-r", "expanded", "test/app_smoke_test.dart"],
            cwd=project, check=True,
        )
        expected = build_replay(project)
        result = subprocess.run(
            ["flutter", "test", "--no-pub", "-r", "json", "test/copy_replay_test.dart"],
            cwd=project, text=True, capture_output=True,
        )
        verify(result, expected)


if __name__ == "__main__":
    main()
