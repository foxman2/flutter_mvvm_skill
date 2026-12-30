from __future__ import annotations

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
GENERATOR_PATH = ROOT / "skills/flutter-mvvm-template/scripts/flutter_mvvm.py"
OVERLAY_PATH = ROOT / "skills/flutter-mvvm-template/assets/flutter_mvvm_overlay"
OVERLAY_TEST_PATH = OVERLAY_PATH / "test"
CONTRACT_TEST_PATH = ROOT / "tests/template_contract"
PM_UI_SKILL_PATH = ROOT / "project-skills/flutter-mvvm-pm-ui"
MARKETPLACE_PM_UI_SKILL_PATH = (
    ROOT / "plugins/flutter-mvvm-devkit/project-skills/flutter-mvvm-pm-ui"
)
FEATURE_DEV_SKILL_PATH = ROOT / "project-skills/flutter-mvvm-feature-dev"
INSPECTOR_SKILL_PATH = ROOT / "project-skills/flutter-mvvm-inspector"
MOCK_API_DEV_SKILL_PATH = ROOT / "project-skills/flutter-mvvm-mock-api-dev"
API_DEV_SKILL_PATH = ROOT / "project-skills/flutter-mvvm-api-dev"
MARKETPLACE_API_DEV_SKILL_PATH = (
    ROOT / "plugins/flutter-mvvm-devkit/project-skills/flutter-mvvm-api-dev"
)
CODE_MAP_SKILL_PATH = ROOT / "project-skills/code-map"
MARKETPLACE_CODE_MAP_SKILL_PATH = (
    ROOT / "plugins/flutter-mvvm-devkit/project-skills/code-map"
)
CODE_QUALITY_SKILL_PATH = ROOT / "project-skills/code-quality"
MARKETPLACE_CODE_QUALITY_SKILL_PATH = (
    ROOT / "plugins/flutter-mvvm-devkit/project-skills/code-quality"
)
MARKETPLACE_PROJECT_SKILLS_PATH = (
    ROOT / "plugins/flutter-mvvm-devkit/project-skills"
)
MARKETPLACE_TEMPLATE_SKILL_PATH = (
    ROOT / "plugins/flutter-mvvm-devkit/skills/flutter-mvvm-template"
)
RETIRED_TEST_SKILL_NAME = "flutter-mvvm-" + "test"
RETIRED_TEST_SKILL_PATH = ROOT / "project-skills" / RETIRED_TEST_SKILL_NAME
MARKETPLACE_RETIRED_TEST_SKILL_PATH = (
    MARKETPLACE_PROJECT_SKILLS_PATH / RETIRED_TEST_SKILL_NAME
)
CONTRACT_TEST_RANDOMIZATION_SEED = 2
PROJECT_SKILLS = (
    "code-map",
    "code-quality",
    "flutter-mvvm-api-dev",
    "flutter-mvvm-feature-dev",
    "flutter-mvvm-inspector",
    "flutter-mvvm-mock-api-dev",
    "flutter-mvvm-pm-ui",
)
ALL_SKILL_NAMES = ("flutter-mvvm-template", *PROJECT_SKILLS)
CROSS_SKILL_ROUTING_PHRASES = (
    "对应开发 skill",
    "使用该项目内的局部 skills",
    "交由开发处理",
    "交由正式功能开发处理",
)
ARCHITECTURE_PROJECT_SKILLS = tuple(
    skill_name
    for skill_name in PROJECT_SKILLS
    if skill_name != "flutter-mvvm-inspector"
)
REMOVED_ARCHITECTURE_REFERENCES = (
    "App" + "Services",
    "app_" + "services.dart",
    "ApiService." + "shared",
    "AuthRepository." + "shared",
    "_replaced" + "Container",
    "replace" + "ForTesting",
    "AppContainer." + "restore",
)
LEGACY_APP_SERVICES_FILE = "app_" + "services.dart"


def load_generator():
    spec = importlib.util.spec_from_file_location(
        "flutter_mvvm_template_generator_test",
        GENERATOR_PATH,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"could not load module: {GENERATOR_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


generator = load_generator()


def directory_snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
        and path.name != ".DS_Store"
        and "__pycache__" not in path.parts
        and path.suffix != ".pyc"
    }


def searchable_text(root: Path, *, exclude: Path | None = None) -> str:
    contents: list[str] = []
    for path in sorted(root.rglob("*")):
        if path == exclude:
            continue
        if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        try:
            contents.append(path.read_text(encoding="utf-8"))
        except UnicodeDecodeError:
            continue
    return "\n".join(contents)


class TemplateGenerationUnitTests(unittest.TestCase):
    def test_inspector_locates_widget_without_edit_instructions(self) -> None:
        skill = (INSPECTOR_SKILL_PATH / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("selected-summary", skill)
        self.assertIn("creationLocation", skill)
        self.assertNotRegex(skill, r"(修改|编辑|改动|调整).{0,10}(Widget|展示代码|基础组件|测试)")
        self.assertEqual(
            directory_snapshot(INSPECTOR_SKILL_PATH),
            directory_snapshot(MARKETPLACE_PROJECT_SKILLS_PATH / INSPECTOR_SKILL_PATH.name),
        )

    def test_api_dev_recommends_json_serializable_and_matches_marketplace_source(
        self,
    ) -> None:
        skill_text = searchable_text(API_DEV_SKILL_PATH)

        self.assertIn("dart run build_runner build", skill_text)
        self.assertNotIn("JSON model 必须使用", skill_text)
        self.assertNotIn("所有正式 request/response model 都使用", skill_text)
        self.assertNotIn("先用普通 Dart model 和手写", skill_text)
        self.assertEqual(
            directory_snapshot(API_DEV_SKILL_PATH),
            directory_snapshot(MARKETPLACE_API_DEV_SKILL_PATH),
        )

    def test_pm_ui_does_not_prescribe_dart_define_arguments(self) -> None:
        markdown = "\n".join(
            path.read_text(encoding="utf-8")
            for path in sorted(PM_UI_SKILL_PATH.rglob("*.md"))
        )
        dart_define_arguments = set(
            re.findall(r"--dart-define=[A-Za-z0-9_.-]+=[A-Za-z0-9_.-]+", markdown)
        )

        self.assertEqual(dart_define_arguments, set())

    def test_pm_ui_defines_compact_change_handoff(self) -> None:
        skill = (PM_UI_SKILL_PATH / "SKILL.md").read_text(encoding="utf-8")
        handoff_path = PM_UI_SKILL_PATH / "references/change-handoff-pattern.md"

        self.assertTrue(handoff_path.is_file())
        self.assertIn("references/change-handoff-pattern.md", skill)

        handoff = handoff_path.read_text(encoding="utf-8")
        self.assertIn("docs/pm-changes/<change-id>.md", handoff)
        for heading in ("## PM 改动", "## 接口对接", "## 查看改动"):
            self.assertIn(heading, handoff)
        for interface_delta in (
            "- 修改 `PATCH /users/me`",
            "- 新增 `POST /files/avatar`",
            "- 调用顺序：上传头像成功后更新用户资料。",
        ):
            self.assertIn(interface_delta, handoff)
        self.assertIn("`- 无。`", handoff)
        self.assertNotIn("\n## 待确认事项\n", handoff)
        self.assertNotIn("\n## 明确不包含\n", handoff)

    def test_marketplace_pm_ui_skill_matches_source(self) -> None:
        self.assertEqual(
            directory_snapshot(PM_UI_SKILL_PATH),
            directory_snapshot(MARKETPLACE_PM_UI_SKILL_PATH),
        )

    def test_code_map_skill_and_marketplace_include_evidence_guide(self) -> None:
        skill = (CODE_MAP_SKILL_PATH / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("name: code-map\n", skill)
        self.assertNotRegex(searchable_text(CODE_MAP_SKILL_PATH), r"(?i)\b(?:flutter|dart)\b")
        self.assertIn("docs/code-map/modules.json", skill)
        self.assertIn("references/evidence.md", skill)
        self.assertTrue((CODE_MAP_SKILL_PATH / "references/evidence.md").is_file())
        self.assertIn("$code-map", (CODE_MAP_SKILL_PATH / "agents/openai.yaml").read_text())
        self.assertEqual(
            directory_snapshot(CODE_MAP_SKILL_PATH),
            directory_snapshot(MARKETPLACE_CODE_MAP_SKILL_PATH),
        )

    def test_generated_code_map_uses_project_name_and_real_entries(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            app = Path(temporary)
            generator.copy_overlay(OVERLAY_PATH, app, {"{{project_name}}": "demo_app"})
            instructions = (app / "AGENTS.md").read_text()
            self.assertIn("$code-map", instructions)
            self.assertIn("docs/code-map/modules.json", instructions)
            self.assertFalse((app / "docs/FEATURE_CODE_MAP.md").exists())
            design = json.loads((app / "docs/code-map/modules.json").read_text())
            self.assertEqual(design["name"], "demo_app")
            self.assertEqual(design["packages"], {"package:demo_app/": "lib/"})
            self.assertIn("lib/", design["scope"])
            for paths in design["entryPoints"].values():
                for path in paths:
                    self.assertTrue((app / path).is_file(), path)
            names = set()
            for module in design["modules"]:
                for group in module["groups"]:
                    names.add(group["name"])
                    for path, symbols in group["entries"].items():
                        source = (app / path).read_text()
                        for symbol in symbols:
                            self.assertRegex(source, rf"\b{re.escape(symbol)}\b", path)
            for name, targets in design["related"].items():
                self.assertIn(name, names)
                self.assertTrue(set(targets) <= names)

    def test_code_quality_skill_is_language_agnostic_and_matches_marketplace_source(
        self,
    ) -> None:
        skill = (CODE_QUALITY_SKILL_PATH / "SKILL.md").read_text(encoding="utf-8")

        self.assertIn("避免过度设计", skill)
        self.assertNotIn("Flutter", skill)
        self.assertEqual(
            directory_snapshot(CODE_QUALITY_SKILL_PATH),
            directory_snapshot(MARKETPLACE_CODE_QUALITY_SKILL_PATH),
        )

    def test_retired_testing_skill_is_absent(self) -> None:
        self.assertFalse(RETIRED_TEST_SKILL_PATH.exists())
        self.assertFalse(MARKETPLACE_RETIRED_TEST_SKILL_PATH.exists())
        self.assertNotIn(
            RETIRED_TEST_SKILL_NAME,
            (ROOT / "README.md").read_text(encoding="utf-8"),
        )
        for skill_name in PROJECT_SKILLS:
            self.assertNotIn(
                RETIRED_TEST_SKILL_NAME,
                searchable_text(ROOT / "project-skills" / skill_name),
            )

    def test_skills_keep_testing_guidance_concise(self) -> None:
        detailed_test_guidance = (
            "`addTearDown`",
            "`pumpAndSettle()`",
            "`testWidgets`",
            "--test-randomize-ordering-seed",
            "flutter test <scope> --coverage",
        )
        for skill_name in PROJECT_SKILLS:
            markdown = "\n".join(
                path.read_text(encoding="utf-8")
                for path in sorted((ROOT / "project-skills" / skill_name).rglob("*.md"))
            )
            for guidance in detailed_test_guidance:
                self.assertNotIn(guidance, markdown)

        for skill_path in (
            FEATURE_DEV_SKILL_PATH,
            API_DEV_SKILL_PATH,
            MOCK_API_DEV_SKILL_PATH,
            PM_UI_SKILL_PATH,
            INSPECTOR_SKILL_PATH,
        ):
            skill = (skill_path / "SKILL.md").read_text(encoding="utf-8")
            self.assertNotIn("或新增和修改测试", skill)
            self.assertNotIn("不在本工作流中新增或修改测试", skill)

    def test_skills_do_not_reference_other_skills(self) -> None:
        skill_paths = {
            "flutter-mvvm-template": ROOT / "skills/flutter-mvvm-template",
            **{
                skill_name: ROOT / "project-skills" / skill_name
                for skill_name in PROJECT_SKILLS
            },
        }

        for skill_name, skill_path in skill_paths.items():
            # 生成项目的 AGENTS.md 负责选择技能，不属于模板技能自身的指令。
            skill_text = searchable_text(skill_path, exclude=OVERLAY_PATH / "AGENTS.md")
            for other_skill_name in ALL_SKILL_NAMES:
                if other_skill_name == skill_name:
                    continue
                self.assertNotIn(
                    other_skill_name,
                    skill_text,
                    f"{skill_name} references {other_skill_name}",
                )
            for routing_phrase in CROSS_SKILL_ROUTING_PHRASES:
                self.assertNotIn(
                    routing_phrase,
                    skill_text,
                    f"{skill_name} contains cross-skill routing",
                )

    def test_all_marketplace_project_skills_match_source(self) -> None:
        canonical_skill_names = tuple(
            path.name
            for path in sorted((ROOT / "project-skills").iterdir())
            if (path / "SKILL.md").is_file()
        )
        marketplace_skill_names = tuple(
            path.name
            for path in sorted(MARKETPLACE_PROJECT_SKILLS_PATH.iterdir())
            if (path / "SKILL.md").is_file()
        )
        self.assertEqual(canonical_skill_names, PROJECT_SKILLS)
        self.assertEqual(marketplace_skill_names, PROJECT_SKILLS)
        for skill_name in PROJECT_SKILLS:
            self.assertEqual(
                directory_snapshot(ROOT / "project-skills" / skill_name),
                directory_snapshot(MARKETPLACE_PROJECT_SKILLS_PATH / skill_name),
            )

    def test_marketplace_template_skill_matches_source(self) -> None:
        self.assertEqual(
            directory_snapshot(ROOT / "skills/flutter-mvvm-template"),
            directory_snapshot(MARKETPLACE_TEMPLATE_SKILL_PATH),
        )

    def test_copy_project_skills_installs_skills_and_shared_references(self) -> None:
        with tempfile.TemporaryDirectory(prefix="flutter-mvvm-project-skills-") as temporary:
            target = Path(temporary)

            generator.copy_project_skills(target)

            self.assertFalse((target / ".codex/skills").exists())
            installed_skills = target / ".agents/skills"
            self.assertEqual(
                sorted(p.parent.name for p in installed_skills.glob("*/SKILL.md")),
                list(PROJECT_SKILLS),
            )
            for skill_name in PROJECT_SKILLS:
                self.assertEqual(
                    directory_snapshot(ROOT / "project-skills" / skill_name),
                    directory_snapshot(installed_skills / skill_name),
                )
            inspector = (installed_skills / "flutter-mvvm-inspector/SKILL.md").read_text()
            runtime = ".agents/skills/flutter-mvvm-inspector/scripts/flutter_runtime.py"
            self.assertIn(f'RUNTIME="{runtime}"', inspector)
            self.assertTrue((target / runtime).is_file())
            shared = Path("shared-references/architecture-responsibilities.md")
            self.assertEqual(
                (installed_skills / shared).read_bytes(),
                (ROOT / "project-skills" / shared).read_bytes(),
            )
            self.assertEqual(
                list(installed_skills.rglob(shared.name)), [installed_skills / shared]
            )
            for document in installed_skills.rglob("*.md"):
                for link in re.findall(r"\]\(([^)]+architecture-responsibilities\.md)\)", document.read_text()):
                    self.assertEqual((document.parent / link).resolve(), (installed_skills / shared).resolve())

    def test_overlay_uses_app_container_architecture(self) -> None:
        lib = OVERLAY_PATH / "lib"

        self.assertTrue((lib / "app_container.dart").is_file())
        self.assertFalse((lib / "services" / LEGACY_APP_SERVICES_FILE).exists())
        for removed in REMOVED_ARCHITECTURE_REFERENCES:
            self.assertNotIn(removed, searchable_text(OVERLAY_PATH))

    def test_overlay_uses_json_serializable(self) -> None:
        pubspec_patch = (OVERLAY_PATH / "template_pubspec_patch.yaml").read_text(
            encoding="utf-8"
        )
        user_model = (
            OVERLAY_PATH / "lib/models/user/user_profile.dart"
        ).read_text(encoding="utf-8")
        generated_model = (
            OVERLAY_PATH / "lib/models/user/user_profile.g.dart"
        ).read_text(encoding="utf-8")

        for dependency in ("json_annotation", "json_serializable", "build_runner"):
            self.assertIn(dependency, pubspec_patch)
        self.assertIn("@JsonSerializable()", user_model)
        self.assertIn("part 'user_profile.g.dart';", user_model)
        self.assertIn("_$UserProfileFromJson", generated_model)
        self.assertIn("_$UserProfileToJson", generated_model)

    def test_handwritten_template_dart_files_have_chinese_docs(self) -> None:
        lib = OVERLAY_PATH / "lib"
        handwritten_files = [
            path
            for path in sorted(lib.rglob("*.dart"))
            if not path.name.endswith(".g.dart")
        ]

        self.assertGreater(len(handwritten_files), 0)
        for path in handwritten_files:
            source = path.read_text(encoding="utf-8")
            self.assertRegex(
                source,
                r"(?m)^\s*///.*[\u4e00-\u9fff]",
                f"missing Chinese DartDoc: {path.relative_to(OVERLAY_PATH)}",
            )

    def test_default_overlay_contains_only_smoke_test(self) -> None:
        generated_tests = sorted(path.name for path in OVERLAY_TEST_PATH.glob("*.dart"))
        contract_tests = sorted(path.name for path in CONTRACT_TEST_PATH.glob("*.dart"))

        self.assertEqual(generated_tests, ["app_smoke_test.dart"])
        self.assertEqual(
            contract_tests,
            [
                "api_service_test.dart",
                "mvvm_test.dart",
                "navigation_test.dart",
                "widget_test.dart",
            ],
        )

    def test_final_checks_run_format_analyze_and_smoke_test(self) -> None:
        target = Path("/tmp/generated-flutter-mvvm-app")

        with mock.patch.object(generator, "run", return_value=0) as run:
            generator.run_final_checks(target)

        self.assertEqual(
            run.call_args_list,
            [
                mock.call(
                    [
                        "dart",
                        "run",
                        "build_runner",
                        "build",
                    ],
                    cwd=target,
                    allow_failure=True,
                ),
                mock.call(
                    ["dart", "format", "lib", "test"],
                    cwd=target,
                    allow_failure=True,
                ),
                mock.call(["flutter", "analyze"], cwd=target, allow_failure=True),
                mock.call(
                    ["flutter", "test", "test/app_smoke_test.dart"],
                    cwd=target,
                    allow_failure=True,
                ),
            ],
        )


class TemplateCliResultTests(unittest.TestCase):
    def create(self, failures=(), *, skip=False, missing=None):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        project = Path(folder.name).resolve() / "cli_example"
        args = [
            "create", project.name, "--output", folder.name,
            "--app-name", "CLI Example", "--package-name", "com.example.cli",
        ]
        if skip:
            args.append("--skip-final-checks")
        commands = []

        # 只替换外部进程，实际执行参数解析、模板复制、检查汇总和退出码处理。
        def execute(command, *, cwd):
            name = " ".join(command)
            commands.append(name)
            if name == missing:
                raise FileNotFoundError("tool not found")
            if command[:2] == ["flutter", "create"]:
                project.mkdir()
                (project / "pubspec.yaml").write_text("name: cli_example\n", encoding="utf-8")
            return subprocess.CompletedProcess(command, 7 if name in failures else 0)

        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(generator, "ensure_flutter"),
            mock.patch.object(generator.subprocess, "run", side_effect=execute),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            code = generator.main(args)
        self.assertTrue((project / "lib/main.dart").is_file())
        self.assertFalse((project / "scripts/update-codex-skills.py").exists())
        self.assertFalse((project / ".agents/flutter-mvvm-skills.json").exists())
        self.assertFalse((project / ".codex/flutter-mvvm-skills.json").exists())
        self.assertIn(str(project), stdout.getvalue() + stderr.getvalue())
        return code, commands[1:], stdout.getvalue(), stderr.getvalue()

    def test_success_and_explicit_skip_are_distinguishable(self):
        code, commands, output, errors = self.create()
        self.assertEqual((code, errors), (0, ""))
        self.assertEqual(len(commands), 5)
        self.assertNotIn("skipped", output.lower())
        code, commands, output, errors = self.create(skip=True)
        self.assertEqual((code, errors), (0, ""))
        self.assertEqual(commands, ["flutter pub get"])
        self.assertIn("skipped", output.lower())

    def test_pub_get_failure_keeps_files_and_stops_even_when_skipping_checks(self):
        for skip in (True, False):
            with self.subTest(skip=skip):
                code, commands, output, errors = self.create(["flutter pub get"], skip=skip)
                self.assertNotEqual(code, 0)
                self.assertEqual(commands, ["flutter pub get"])
                self.assertIn("flutter pub get", errors)
                self.assertNotIn("Created Flutter MVVM project", output)

    def test_final_failures_are_reported_together_after_all_checks(self):
        checks = [
            "dart run build_runner build", "dart format lib test",
            "flutter analyze", "flutter test test/app_smoke_test.dart",
        ]
        for failures in [[cmd] for cmd in checks] + [checks]:
            with self.subTest(failures=failures):
                self.check_failures(checks, failures)

    def test_missing_final_tool_reports_error_and_runs_remaining_checks(self):
        code, commands, output, errors = self.create(missing="dart format lib test")
        self.assertNotEqual(code, 0)
        self.assertIn("dart format lib test (tool not found)", errors)
        self.assertEqual(commands[-2:], ["flutter analyze", "flutter test test/app_smoke_test.dart"])
        self.assertNotIn("Created Flutter MVVM project", output)

    def check_failures(self, checks, failures):
        code, commands, output, errors = self.create(failures)
        self.assertNotEqual(code, 0)
        self.assertEqual(commands, ["flutter pub get", *checks])
        self.assertNotIn("Created Flutter MVVM project", output)
        for command in checks:
            self.assertEqual(command in errors, command in failures)


@unittest.skipUnless(shutil.which("flutter"), "Flutter is required for template integration tests")
class TemplateGenerationIntegrationTests(unittest.TestCase):
    def run_command(self, command: list[str], *, cwd: Path | None = None) -> None:
        completed = subprocess.run(
            command,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
        )
        if completed.returncode != 0:
            self.fail(
                f"command failed ({completed.returncode}): {' '.join(command)}\n"
                f"stdout:\n{completed.stdout}\n"
                f"stderr:\n{completed.stderr}"
            )

    def test_generated_project_smoke_and_full_contract_suite(self) -> None:
        project_name = "template_contract_app"
        with tempfile.TemporaryDirectory(prefix="flutter-mvvm-template-test-") as temporary:
            output = Path(temporary)
            self.run_command(
                [
                    sys.executable,
                    str(GENERATOR_PATH),
                    "create",
                    project_name,
                    "--app-name",
                    "Template Contract App",
                    "--package-name",
                    "com.example.templatecontractapp",
                    "--output",
                    str(output),
                    "--skip-final-checks",
                ]
            )
            project = output / project_name

            self.assertEqual(
                sorted(path.name for path in (project / "test").glob("*.dart")),
                ["app_smoke_test.dart"],
            )
            self.assertTrue((project / "lib/app_container.dart").is_file())
            self.assertFalse(
                (project / "lib/services" / LEGACY_APP_SERVICES_FILE).exists()
            )

            for skill_name in PROJECT_SKILLS:
                self.assertEqual(
                    directory_snapshot(ROOT / "project-skills" / skill_name),
                    directory_snapshot(project / ".agents/skills" / skill_name),
                )

            for source in CONTRACT_TEST_PATH.glob("*.dart"):
                content = source.read_text(encoding="utf-8").replace(
                    "{{project_name}}",
                    project_name,
                )
                (project / "test" / source.name).write_text(content, encoding="utf-8")

            self.run_command(
                [
                    "dart",
                    "run",
                    "build_runner",
                    "build",
                ],
                cwd=project,
            )
            self.run_command(
                [
                    "dart",
                    "format",
                    "--output=none",
                    "--set-exit-if-changed",
                    "lib",
                    "test",
                ],
                cwd=project,
            )
            self.run_command(["flutter", "analyze"], cwd=project)
            self.run_command(
                [
                    "flutter",
                    "test",
                    f"--test-randomize-ordering-seed={CONTRACT_TEST_RANDOMIZATION_SEED}",
                ],
                cwd=project,
            )

            generated_architecture = "\n".join(
                [
                    searchable_text(project / "lib"),
                    *[
                        searchable_text(project / ".agents/skills" / skill_name)
                        for skill_name in ARCHITECTURE_PROJECT_SKILLS
                    ],
                ]
            )
            for removed in REMOVED_ARCHITECTURE_REFERENCES:
                self.assertNotIn(removed, generated_architecture)


if __name__ == "__main__":
    unittest.main()
