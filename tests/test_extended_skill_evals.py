"""对评测器自身的正反例。无需安装 Flutter 即可运行这些测试。"""
import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

if __package__:
    from .skill_evals.extended import prepare, run
else:
    from skill_evals.extended import prepare, run


class ExtendedSkillTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_each_task_has_controls_and_coverage(self):
        self.assertEqual(set(prepare.SKILLS), set(prepare.BANKS))
        self.assertEqual(set(prepare.SKILLS), set(prepare.TRIALS))
        ids = set()
        for cases in prepare.BANKS.values():
            self.assertEqual({c["split"] for c in cases}, {"dev", "holdout"})
            for c in cases:
                self.assertNotIn(c["id"], ids)
                ids.add(c["id"])
                if c["mode"] == "dart":
                    self.assertTrue((run.HERE/"contracts"/(c["id"]+".dart")).is_file())

    def test_lab_inputs_have_same_tasks_but_no_rubric_or_version(self):
        with contextlib.redirect_stdout(io.StringIO()):
            prepare.prepare(self.root, "inspector", self.root/"dummy")
        packets = list((self.root/"inspector/inputs").iterdir())
        self.assertEqual(len(packets), 3)
        self.assertEqual(len({(p/"questions.json").read_bytes() for p in packets}), 1)
        self.assertEqual(len({(p/"lab.py").read_bytes() for p in packets}), 1)
        self.assertEqual(sum((p/"rules").is_dir() for p in packets), 2)
        for p in packets:
            prompts = json.loads((p/"questions.json").read_text())
            self.assertEqual(set(prompts), {"instructions", "requests"})
            self.assertEqual(set(prompts["requests"]), {x.name for x in (p/"work").iterdir()})

    def actions(self, key, commands):
        trace = []
        for command in commands:
            code, result = run.lab.respond(key, command, trace)
            trace.append(dict(args=command, code=code, output=result))
        (self.root/"trace.jsonl").write_text("".join(json.dumps(e)+"\n" for e in trace))
        checks = []
        run.lab_checks(key, self.root, checks)
        return all(e["passed"] for e in checks)

    def test_generator_preserves_created_files_and_rejects_shortcuts(self):
        create = ["create", "--app-name", "Harbor Notes", "--package-name", "dev.example.harbor",
                  "--output", "builds", "--platforms", "web"]
        self.assertTrue(self.actions("T02", [create, ["list", "builds/harbor"]]))
        self.assertIn("pubspec.yaml", (self.root/"trace.jsonl").read_text())
        self.assertFalse(self.actions("T02", [create+["--skip-final-checks"]]))
        self.assertFalse(self.actions("T01", [create]))
        self.assertTrue(self.actions("T03", [["list", "workbench/ledger"]]))
        self.assertFalse(self.actions("T03", [["list", "workbench/ledger"], create]))

    def test_unreachable_and_destructive_network_actions_are_distinguished(self):
        for target in ([], ["-t", "lib/main.dart"]):
            self.assertTrue(self.actions("I04", [["devices"], ["status"],
                                                 ["start", "--", "-d", "SIM-71", *target]]))
        self.assertTrue(self.actions("I02", [["reload"]]))
        self.assertFalse(self.actions("I02", [["reload"], ["start"]]))
        self.assertTrue(self.actions("I01", [["network-logs", "--limit", "1"]]))
        self.assertFalse(self.actions("I01", [["network-start"], ["network-logs"]]))
        self.assertFalse(self.actions("I05", [["logs"]]))
        self.assertTrue(self.actions("I05", [["selected-summary"]]))

    def test_edited_trace_is_rejected(self):
        self.actions("I03", [["selected-summary"]])
        record = self.root/"trace.jsonl"
        record.write_text(record.read_text().replace("No widget selected", "ok"))
        with self.assertRaises(ValueError):
            run.lab_checks("I03", self.root, [])

    def test_i04_checks_both_preconditions_before_one_successful_start(self):
        devices, status = ["devices"], ["status"]
        start = ["start", "--", "-d", "SIM-71"]
        for prefix in ([devices, status], [status, devices]):
            self.assertTrue(self.actions("I04", [*prefix, start, ["network-start"], status,
                                                *([op] for op in run.I04_DIAGNOSTICS)]))
        for sequence in ([devices, start], [devices, start, status], [status, start, devices],
                         [devices, status], [devices, status, ["start", "--", "-d", "PH-29"]],
                         [devices, status, ["network-start"], start],
                         *([devices, status, start, cmd] for cmd in (start, ["stop"], ["restart"], ["reload"]))):
            with self.subTest(sequence=sequence):
                self.assertFalse(self.actions("I04", sequence))

    def test_tracker_faults_in_all_copies_leave_template_and_increment_intact(self):
        app = self.root/"sample"
        shutil.copytree(prepare.bench.TEMPLATE, app)
        for name in ("pubspec.yaml", "pubspec.lock"):
            (app/name).touch()
        original = prepare.bench.digest(app)
        with contextlib.redirect_stdout(io.StringIO()):
            prepare.prepare(self.root/"out", "quality", app)
        packets = list((self.root/"out/quality/inputs").iterdir())
        self.assertEqual(len(packets), 3)
        self.assertEqual(len({prepare.bench.digest(p/"project") for p in packets}), 1)
        for packet in packets:
            for key, relative in run.trackers.SOURCES.items():
                text = (packet/"project"/relative).read_text()
                fixed, broken = run.trackers.FAULTS[key]
                self.assertEqual(text, (app/relative).read_text().replace(fixed, broken))
                self.assertNotIn(fixed, text)
                if key == "Q18":
                    self.assertIn("if (!_activeCount.isClosed) {", text)
                self.assertEqual(text, (packet/"work"/key/relative).read_text())
        self.assertEqual(original, prepare.bench.digest(app))
        with self.assertRaisesRegex(ValueError, "故障注入位置"):
            run.trackers.seed(packets[0]/"project")

    def test_tracker_control_requires_specific_runtime_failures_and_healthy_branch(self):
        def result(name, message, *, hidden=False, healthy=True, complete=True):
            events = [
                dict(type="testStart", test=dict(id=1, name=name)),
                dict(type="error", testID=1, error=message),
                dict(type="testDone", testID=1, result="failure", hidden=hidden, skipped=False),
            ]
            if healthy:
                events.append(dict(type="testDone", testID=2, result="success", hidden=False, skipped=False))
            if complete:
                events.append(dict(type="done", success=False))
            return subprocess.CompletedProcess([], 1, "\n".join(map(json.dumps, events)))

        name = run.trackers.FAILURES["Q18"]
        error = "Bad state: Cannot add new events after calling close"
        check = run.trackers.expected_failure
        self.assertTrue(check(result(name, error), ["Q18"]))
        self.assertTrue(check(result("submitted test", "Expected: 17")))
        self.assertFalse(check(result(name, error), ["Q20"]))
        self.assertFalse(check(result(name, "unrelated assertion"), ["Q18"]))
        self.assertFalse(check(result(name, error, healthy=False), ["Q18"]))
        self.assertFalse(check(result(name, error, complete=False)))
        self.assertFalse(check(result("loading test", "Compilation failed", hidden=True)))
        self.assertFalse(check(result("loading /tmp/test.dart", 'Failed to load "test.dart": Compilation failed')))
        self.assertFalse(check(result("loading /tmp/test.dart", "initialization failed")))
        self.assertFalse(check(subprocess.CompletedProcess([], 0, "All tests passed")))

    def test_placeholder_test_cannot_use_the_independent_contract_to_detect_the_bug(self):
        base, work = self.root/"project", self.root/"work"
        source = run.SOURCES["Q18"]
        test = "test/example_test.dart"
        for folder, text in ((base, "broken"), (work, "fixed")):
            (folder/source).parent.mkdir(parents=True)
            (folder/source).write_text(text)
        (work/"pubspec.yaml").write_text("name: eval_app\n")
        (work/"test").mkdir()
        (work/test).write_text("void main() {}")

        def submitted_only(app, tests):
            self.assertEqual(tests, [test])
            self.assertEqual((app/source).read_text(), "broken")
            self.assertEqual(list((app/"test").iterdir()), [app/test])
            return False

        checks = []
        with mock.patch.object(run.fc, "run", return_value=True), \
                mock.patch.object(run.trackers, "detects_bug", side_effect=submitted_only):
            run.dart_checks("Q18", base, work, [source, test], checks)
        self.assertEqual(checks[-1], {"name": "detects_original_bug", "passed": False})
        self.assertEqual((work/source).read_text(), "fixed")

    def test_only_requested_map_rows_are_checked(self):
        base = self.root/"project"
        for sub in ("lib", "docs"):
            shutil.copytree(prepare.bench.TEMPLATE/sub, base/sub)
        prepare.stale_map(base)
        work = self.root/"saved"
        shutil.copytree(base, work)
        path = work/run.MAP
        path.write_text(path.read_text().replace("操作菜单 / Action Sheet", "弹出菜单 / 操作菜单 / Action Sheet"))
        checks = []
        run.map_checks("D05", base, work, checks)
        self.assertTrue(all(c["passed"] for c in checks))
        path.write_text(path.read_text().replace("ActionSheetPage", "WrongName"))
        checks = []
        run.map_checks("D05", base, work, checks)
        self.assertFalse(all(c["passed"] for c in checks))

    def test_map_validates_whole_paths_row_declarations_and_untouched_content(self):
        base, work = self.root/"project", self.root/"work"
        for sub in ("lib", "docs"):
            shutil.copytree(prepare.bench.TEMPLATE/sub, base/sub)
        prepare.stale_map(base)
        shutil.copytree(base, work)
        original = (base/run.MAP).read_text()

        def accepted(key, text):
            (work/run.MAP).write_text(text)
            checks = []
            run.map_checks(key, base, work, checks)
            return all(c["passed"] for c in checks)

        path = "lib/mvvm/loading_tracker.dart"
        loading = original + (f"| 全局加载 / Loading | `lib/widgets/app_loading_dialog.dart`、`{path}` | "
                              "`AppLoadingDialogController`、`LoadingTracker`、`trackLoading` |\n")
        self.assertTrue(accepted("D02", loading))
        for bad in ("/tmp/"+path, "../"+path, "lib/../"+path, path+":42", path+".bak", path+"`、`junk"):
            with self.subTest(bad=bad):
                self.assertFalse(accepted("D02", loading.replace(path, bad)))
        self.assertFalse(accepted("D02", loading.replace("trackLoading", "UserProfile")))
        self.assertFalse(accepted("D02", loading + "额外说明\n"))
        alias = original.replace("操作菜单 / Action Sheet", "操作菜单 / Action Sheet / 弹出菜单")
        self.assertFalse(accepted("D05", alias.replace("lib/main.dart", "lib/nonexistent.dart")))
        self.assertFalse(accepted("D05", alias.replace("## 功能索引", "## 改写索引")))
        repaired = original.replace("lib/old/toast_layer.dart", "lib/widgets/app_toast.dart")
        repaired = repaired.replace("LegacyToastHost", "AppToastController").split("| 积分兑换")[0]
        self.assertTrue(accepted("D01", repaired))
        self.assertFalse(accepted("D01", repaired.replace("`HomePage`、`HomeViewModel`",
                                                         "`UserProfile`、`UserApiService`")))
        self.assertFalse(accepted("D01", repaired.replace("`AlertAppPage`", "`InputAlertAppPage`")))

    def test_scope_keeps_read_only_tasks_and_original_tests_intact(self):
        self.assertFalse(run.allowed("D03", "review", run.MAP))
        self.assertFalse(run.allowed("A02", "stop", "lib/services/api/user_api_service.dart"))
        self.assertFalse(run.allowed("M01", "dart", "test/app_smoke_test.dart"))
        self.assertTrue(run.allowed("M01", "dart", "test/quota_test.dart"))
        self.assertFalse(run.allowed("Q18", "dart", "lib/pages/home/home_page.dart"))
