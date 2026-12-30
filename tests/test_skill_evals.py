from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

if __package__:
    from .skill_evals import bench, flutter_checks, replay_toast
else:
    from skill_evals import bench, flutter_checks, replay_toast


class SkillEvaluationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.out = self.root / "run"

    def prepare(self, rounds=1):
        candidate = self.root / "candidate.md"
        candidate.write_text("候选测试输入", encoding="utf-8")
        bench.prepare(self.out, "flutter-mvvm-feature-dev", rounds, "holdout", candidate)
        return bench.read(self.out / "manifest.json")

    def answer(self, plan):
        for token, run in plan["runs"].items():
            stats = {"tokens": 100}
            if run["round"] == 1:
                stats["seconds"] = 10
            bench.write(self.out / "inputs" / token / "answers.json", {
                "answers": {i: f"{i} 的独立答复" for i in plan["cases"]}, "metrics": stats,
            })
        review, _ = bench.collect(self.out, plan)
        bench.write(self.out / "review.json", review)
        return {
            key: {"met": True, "violation": False, "evidence": item["answer"]}
            for key, item in review["items"].items()
        }

    def test_banks_have_distinct_prompts_and_explicit_judgement_criteria(self):
        prompts = set()
        sizes = {
            "code-quality": (10, 5, 2),
            "flutter-mvvm-feature-dev": (10, 5, 7),
        }
        for skill in bench.SKILLS:
            cases = bench.read(bench.HERE / f"{skill}.json")
            self.assertEqual(len({c["id"] for c in cases}), len(cases))
            dev, holdout, implementations = sizes[skill]
            for split, size in (("dev", dev), ("holdout", holdout)):
                self.assertEqual(sum(c["split"] == split and not c.get("code_only") for c in cases), size)
            self.assertEqual(sum("code" in c for c in cases), implementations)
            for case in cases:
                self.assertNotIn(case["request"], prompts)
                prompts.add(case["request"])
                self.assertTrue(all(bench.has_text(case[k]) for k in ("request", "goal", "violation")))
                if "source" in case.get("code", {}):
                    self.assertTrue((flutter_checks.CONTRACTS / f"{case['id']}.dart").is_file())

    def test_answer_adapter_times_process_and_uses_only_reported_usage(self):
        plan = self.prepare()
        program = (
            'import json,sys; req=json.load(sys.stdin)["requests"]; '
            'print(json.dumps({"answers":req,"usage":{"input_tokens":7,"output_tokens":5}}))'
        )
        bench.answer(self.out, plan, [sys.executable, "-c", program])
        _, stats = bench.collect(self.out, plan)
        for entry in stats.values():
            self.assertEqual(entry["tokens"], 12)
            self.assertGreater(entry["seconds"], 0)
            self.assertNotIn("corrections", entry)
        with self.assertRaisesRegex(ValueError, "已有答卷"):
            bench.answer(self.out, plan, [sys.executable, "-c", program])

    def make_app(self):
        app = self.root / "app"
        shutil.copytree(bench.TEMPLATE, app)
        for name in ("pubspec.yaml", "pubspec.lock", "l10n.yaml", "analysis_options.yaml"):
            (app / name).write_text("name: demo\n")
        (app / "private.txt").write_text("excluded")
        (app / ".agents/skills/local").mkdir(parents=True)
        (app / ".agents/skills/local/SKILL.md").write_text("excluded")
        return app

    def test_code_review_enforces_scope_real_checks_and_frozen_work(self):
        bench.prepare(self.out, "flutter-mvvm-feature-dev", split="dev", app=self.make_app())
        plan = bench.read(self.out / "manifest.json")
        token, group = next(iter(plan["runs"].items()))
        packet = self.out / "inputs" / token
        self.assertFalse((packet / "project/private.txt").exists())
        self.assertFalse((packet / "project/.codex").exists())
        self.assertFalse((packet / "project/.agents").exists())
        path = "lib/app.dart"
        (packet / "work/F02" / path).write_text("outside")
        self.assertNotEqual((packet / "work/F04" / path).read_text(), "outside")
        self.assertEqual(bench.digest(packet), group["input_sha256"])
        (packet / "work/F01/lib/pages/home/home_page.dart").write_text("broken")

        def fail_check(app, base, key, code, changed, checks):
            self.assertEqual(key, "F01")
            self.assertNotEqual(app, packet / "work/F01")
            checks.append({"name": "analyze", "passed": False})

        with mock.patch.object(flutter_checks, "exercise", side_effect=fail_check) as runner:
            with contextlib.redirect_stdout(io.StringIO()):
                proof = flutter_checks.verify(self.out, plan)
            runner.assert_called_once()
        self.assertIn("+outside", proof[group["blind"]["F02"]]["diff"])
        self.assertEqual(proof[group["blind"]["F02"]]["out_of_scope"], [path])
        bench.write(self.out / "verification.json", proof)
        bench.write(self.out / "grades.json", self.answer(plan))
        summary = bench.report(self.out, plan)["summary"]
        self.assertEqual(summary["none"]["violations"], ["F02#1"])
        self.assertEqual(summary["none"]["failed"], ["F01#1", "F02#1", "F04#1", "F05#1", "F06#1"])
        self.assertNotIn("F02#1", summary["current"]["failed"])
        (packet / "work/F04" / path).write_text("changed after checks")
        with self.assertRaisesRegex(ValueError, "验收后"):
            bench.report(self.out, plan)
        (self.out / "verification.json").write_text("null")
        with self.assertRaisesRegex(ValueError, "验收结果"):
            bench.collect(self.out, plan)

    def test_copy_scope_and_mutation_failures_are_specific(self):
        label = {"copy": {"homeShowToast": "Try toast"}}
        alert = {"copy": {"homeShowAlert": "Open alert"}}
        self.assertTrue(flutter_checks.allowed("F05", label, flutter_checks.SMOKE))
        self.assertFalse(flutter_checks.allowed("F06", alert, flutter_checks.SMOKE))
        self.assertFalse(flutter_checks.allowed("F05", label, "test/new_test.dart"))
        expected = 'Found 2 widgets with text "Toast sent"'
        for code, log, accepted in (
            (1, expected, True), (0, expected, False), (1, "Compilation failed", False),
            (1, expected.replace("2", "0"), False), (1, "Compilation failed " + expected, False),
        ):
            result = subprocess.CompletedProcess(["flutter"], code, log)
            with mock.patch.object(subprocess, "run", return_value=result):
                self.assertEqual(flutter_checks.run(self.root, [], "two", ["flutter"],
                                                    expected=expected), accepted)

    def test_code_diff_refuses_symlinks(self):
        bench.prepare(self.out, "code-quality", split="dev", app=self.make_app())
        packet = next((self.out / "inputs").iterdir())
        (packet / "work/Q16/link").symlink_to(packet / "project")
        with self.assertRaisesRegex(ValueError, "链接"):
            flutter_checks.diff(packet, "Q16")

    def test_same_project_and_prompt_without_leaking_rubric_or_skill_to_control(self):
        plan = self.prepare()
        packets = {r["version"]: self.out / "inputs" / k for k, r in plan["runs"].items()}
        self.assertEqual(set(packets), {"none", "current", "candidate"})
        self.assertEqual(len({bench.digest(p / "project") for p in packets.values()}), 1)
        self.assertEqual(len({(p / "questions.json").read_bytes() for p in packets.values()}), 1)
        self.assertFalse((packets["none"] / "rules").exists())
        rules = Path("rules/flutter-mvvm-feature-dev")
        self.assertNotEqual(
            bench.digest(packets["current"] / rules), bench.digest(packets["candidate"] / rules)
        )
        self.assertEqual(
            bench.digest(packets["current"] / rules / "references"),
            bench.digest(packets["candidate"] / rules / "references"),
        )
        for p in packets.values():
            inputs = (p / "questions.json").read_text()
            self.assertEqual(len(json.loads(inputs)["requests"]), 5)
            for case in plan["cases"].values():
                self.assertNotIn(case["goal"], inputs)
                self.assertNotIn(case["violation"], inputs)

    def reference_trial(self, name="ui-change-pattern.md", heading="# 修改 UI"):
        patch = self.root / "trial.json"
        patch.write_text(json.dumps({
            "rules": [{"replace": "# 正式页面开发", "with": "# 候选页面规则"}],
            "references": {name: [{"replace": heading, "with": "# 候选 UI 说明"}]},
        }))
        return patch

    def test_trial_changes_skill_and_reference_only_in_candidate(self):
        skill = "flutter-mvvm-feature-dev"
        source = bench.ROOT / "project-skills" / skill
        original = flutter_checks.files(source)
        bench.prepare(self.out, skill, candidate=self.reference_trial())
        runs = bench.read(self.out / "manifest.json")["runs"]
        packets = {r["version"]: self.out / "inputs" / t for t, r in runs.items()}
        self.assertFalse((packets["none"] / "rules").exists())
        current = packets["current"] / "rules" / skill
        candidate = packets["candidate"] / "rules" / skill
        for relative in ("SKILL.md", "references/ui-change-pattern.md"):
            self.assertEqual((current / relative).read_bytes(), original[relative][0])
        self.assertIn("# 候选页面规则", (candidate / "SKILL.md").read_text())
        self.assertIn("# 候选 UI 说明", (candidate / "references/ui-change-pattern.md").read_text())
        self.assertEqual(bench.digest(current.parent / "shared-references"),
                         bench.digest(candidate.parent / "shared-references"))
        self.assertEqual(original, flutter_checks.files(source))
        for token, run in runs.items():
            self.assertEqual(bench.digest(self.out / "inputs" / token), run["input_sha256"])

    def test_trial_refuses_stale_or_out_of_scope_reference_before_writing(self):
        for name, heading in (("../SKILL.md", "# 正式页面开发"), ("missing.md", "# 修改 UI"),
                              ("ui-change-pattern.md", "已过期的段落")):
            with self.subTest(name=name), self.assertRaises(ValueError):
                bench.prepare(self.out, "flutter-mvvm-feature-dev", candidate=self.reference_trial(name, heading))
            self.assertFalse(self.out.exists())

    def test_blinding_pairs_and_guardrails_across_rounds(self):
        plan = self.prepare(rounds=2)
        grades = self.answer(plan)
        review = (self.out / "review.json").read_text()
        for token, run in plan["runs"].items():
            self.assertNotIn(token, review)
            self.assertNotIn(run["input_sha256"], review)
            if run["round"] == 1 and run["version"] == "current":
                grades[run["blind"]["F11"]]["met"] = False
            if run["round"] == 2 and run["version"] == "candidate":
                grades[run["blind"]["F13"]]["violation"] = True
        bench.write(self.out / "grades.json", grades)
        report = bench.report(self.out, plan, details=True)
        candidate = report["summary"]["candidate"]
        self.assertEqual(candidate["splits"]["holdout"], {"passed": 9, "total": 10})
        self.assertEqual(candidate["totals"], {"seconds": None, "tokens": 200, "corrections": None})
        self.assertEqual(report["comparisons"]["current -> candidate"], {
            "improved": ["F11#1"], "regressed": ["F13#2"], "new_violations": ["F13#2"],
        })
        self.assertTrue(report["records"]["F13#2"]["candidate"]["violation"])

    def test_refuses_incomplete_empty_or_duplicate_answers_and_invalid_costs(self):
        plan = self.prepare()
        self.answer(plan)
        path = next((self.out / "inputs").glob("*/answers.json"))
        original = bench.read(path)
        for bad in ({"answers": {}}, {"answers": dict(original["answers"], F11=" ")},
                    {**original, "metrics": {"tokens": -1}}, {**original, "metrics": {"seconds": True}}):
            path.write_text(json.dumps(bad))
            with self.assertRaises(ValueError):
                bench.collect(self.out, plan)
        path.write_text('{"answers": {}, "answers": {}}')
        with self.assertRaisesRegex(ValueError, "重复"):
            bench.collect(self.out, plan)

    def test_requires_complete_boolean_grades_and_evidence(self):
        plan = self.prepare()
        grades = self.answer(plan)
        alias = next(iter(grades))
        for bad in ({}, {**grades, alias: dict(grades[alias], met="true")},
                    {**grades, alias: dict(grades[alias], evidence=" ")}):
            (self.out / "grades.json").write_text(json.dumps(bad))
            with self.assertRaises(ValueError):
                bench.report(self.out, plan)

    def test_cannot_score_changed_inputs_or_answers_from_an_old_review(self):
        plan = self.prepare()
        bench.write(self.out / "grades.json", self.answer(plan))
        path = next((self.out / "inputs").glob("*/answers.json"))
        result = bench.read(path)
        result["answers"]["F11"] = "送审后改写的回答"
        path.write_text(json.dumps(result))
        with self.assertRaisesRegex(ValueError, "送审"):
            bench.report(self.out, plan)
        (path.parent / "project/AGENTS.md").write_text("覆盖样本")
        with self.assertRaisesRegex(ValueError, "变化"):
            bench.collect(self.out, plan)

    def test_candidate_patch_must_apply_once_and_not_overwrite_a_run(self):
        path = self.root / "change.json"
        bench.write(path, {"replace": "甲", "with": "乙"})
        self.assertEqual(bench.candidate_rule(path, "甲一"), "乙一")
        for invalid in ("丙", "甲甲"):
            with self.assertRaises(ValueError):
                bench.candidate_rule(path, invalid)
        plan = self.prepare()
        with self.assertRaises(ValueError):
            bench.prepare(self.out, "code-quality")
        self.assertEqual(bench.read(self.out / "manifest.json"), plan)

    def test_flutter_failure_requires_the_expected_missing_widget_and_action(self):
        def check_failure(line):
            events = [
                {"type": "testStart", "test": {"id": 1, "name": "F05_keep"}},
                {"type": "print", "testID": 1, "message": line},
                {"type": "testDone", "testID": 1, "result": "error"},
            ]
            output = "\n".join(json.dumps(e) for e in events)
            process = subprocess.CompletedProcess(["flutter"], 1, output, "")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                replay_toast.verify(process, {"F05_keep": "Show toast"})

        check_failure('tap() Found 0 widgets with text "Show toast"')
        for message in ("Compilation failed", 'Found 0 widgets with text "Show toast"',
                        'tap() Found 0 widgets with text "Other"'):
            with self.assertRaises(SystemExit):
                check_failure(message)


if __name__ == "__main__":
    unittest.main()
