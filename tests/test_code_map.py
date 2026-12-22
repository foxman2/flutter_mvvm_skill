import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "project-skills/code-map"


class CanvasTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.skill = self.base / "code-map"
        shutil.copytree(SKILL, self.skill)
        self.project = self.base / "project"
        self.design = self.project / "docs/code-map/modules.json"
        self.design.parent.mkdir(parents=True)
        self.cache = self.project / ".code-map"
        self.source = self.project / "src/login.py"
        self.source.parent.mkdir()
        self.source.write_text("class Login:\n    def send(self):\n        confirm()\n")
        self.spec = {
            "name": "Example",
            "scope": ["src/"],
            "entryPoints": {"入口": ["src/login.py"]},
            "modules": [{
                "name": "账号",
                "groups": [{
                    "name": "登录",
                    "entries": {"src/login.py": ["Login.send"]},
                    "features": [
                        {"name": "验证", "children": [{"name": "确认", "refs": ["Login.send#confirm"]}]},
                        "未细分",
                    ],
                }],
            }],
        }
        self.design.write_text(json.dumps(self.spec))
        (self.project / ".gitignore").write_text("/.code-map/\n")
        for args in (["init", "-q"], ["add", "."], ["-c", "user.name=Test", "-c",
                "user.email=test@example.com", "commit", "--no-gpg-sign", "-qm", "fixture"]):
            subprocess.run(["git", *args], cwd=self.project, check=True)

    def render(self, *flags):
        output = self.base / "out.html"
        output.unlink(missing_ok=True)
        result = subprocess.run([sys.executable, "-I", self.skill / "scripts/render.py", output, *flags],
                                cwd=self.project, text=True, capture_output=True, check=True)
        html = output.read_text()
        before, after = (self.skill / "templates/canvas.html").read_text().split("__CODE_MAP_DATA__")
        self.assertTrue(html.startswith(before) and html.endswith(after))
        data = json.loads(html[len(before):-len(after)])
        return result.stdout, html, data

    def test_cold_warm_and_deleted_cache_use_same_template(self):
        status, cold, data = self.render()
        self.assertIn("MISS", status)
        self.assertFalse(self.cache.exists())
        self.assertEqual(data["counts"], "1 个分组 · 2 个细分功能")
        group = data["tree"]["children"][0]["children"][0]
        self.assertTrue(group["children"][1]["groupOnly"])
        self.assertEqual(group["children"][0]["children"][0]["sources"][0],
                         ["src/login.py", 3, ["confirm()"]])
        self.assertIsNone(data["flow"])
        self.assertIn("SAVED", self.render("--cache")[0])
        status, warm, _ = self.render()
        self.assertIn("HIT", status)
        self.assertEqual(cold, warm)
        shutil.rmtree(self.cache)
        self.assertEqual(cold, self.render("--cache")[1])

    def test_changed_inputs_and_damaged_cache(self):
        self.render("--cache")
        progress = self.cache / "cache/reviewed"
        progress.write_text("unchanged")
        for path in (self.skill / "templates/canvas.html", self.skill / "scripts/render.py",
                     self.design, self.project / "src/new.py", self.cache / "canvas.html",
                     self.cache / "cache/index.json"):
            with self.subTest(file=path):
                with path.open("a") as stream:
                    stream.write("\n")
                self.assertIn("MISS SAVED", self.render("--cache")[0])
        self.source.write_text("\n" + self.source.read_text())
        status, _, data = self.render("--cache")
        self.assertIn("MISS SAVED", status)
        self.assertEqual(data["tree"]["children"][0]["children"][0]["children"][0]
                         ["children"][0]["sources"][0][1], 4)
        self.assertEqual(progress.read_text(), "unchanged")

    def test_unresolved_anchor_and_symlink_do_not_show_other_source(self):
        self.source.write_text("class Login:\n    def send(self):\n        pass\n")
        status, html, _ = self.render("--cache")
        self.assertIn("待核实", html)
        self.assertNotIn("SAVED", status)
        self.source.unlink()
        outside = self.base / "outside"
        outside.write_text("class Login:\n    def send(self):\n        confirm('outside data')\n")
        self.source.symlink_to(outside)
        self.assertNotIn("outside data", self.render("--cache")[1])
        self.assertFalse(self.cache.exists())

    def test_missing_focus_cannot_resolve_in_another_method(self):
        source = self.project / "src/login.dart"
        self.spec["modules"][0]["groups"][0]["entries"] = {"src/login.dart": ["Login.send"]}
        self.design.write_text(json.dumps(self.spec))
        source.write_text(
            "class Login {\n  void send({\n    bool retry = false,\n  }) {\n"
            "    confirm();\n  }\n  void refresh() {\n    confirm();\n  }\n}\n"
        )
        self.assertIn("SAVED", self.render("--cache")[0])
        source.write_text(source.read_text().replace("    confirm();\n", "", 1))
        for _ in range(2):
            status, _, data = self.render("--cache")
            self.assertTrue(status.startswith("MISS "))
            self.assertNotIn("SAVED", status)
            group = data["tree"]["children"][0]["children"][0]
            path, line, lines = group["children"][0]["children"][0]["sources"][0]
            self.assertIn("待核实", path)
            self.assertIsNone(line)
            self.assertEqual(lines, [])

    @unittest.skipUnless(shutil.which("node"), "Node.js needed to exercise the overview markup")
    def test_overview_displays_project_role_as_text(self):
        self.spec["role"] = "List<Task> & <b>demo</b>"
        self.design.write_text(json.dumps(self.spec))
        _, html, _ = self.render()
        # Exercise the template's actual overview builder without a browser.
        script = html[html.index("const {tree,"):html.index("const find =")]
        script += html[html.index("const safe ="):html.index("function branches(")]
        markup = subprocess.check_output(["node", "-e", script + "console.log(overview())"], text=True)
        self.assertIn("List&lt;Task&gt; &amp; &lt;b&gt;demo&lt;/b&gt;", markup)

    def test_unsafe_cache_and_html_in_project_data(self):
        self.cache.symlink_to(self.base, target_is_directory=True)
        self.spec["name"] = '</script><script>alert("no")</script>'
        self.design.write_text(json.dumps(self.spec))
        status, html, data = self.render("--cache")
        self.assertNotIn("SAVED", status)
        self.assertFalse((self.base / "canvas.html").exists())
        self.assertNotIn("</script><script>", html)
        self.assertEqual(data["tree"]["name"], self.spec["name"])

    def test_starter_project_other_module_counts_and_no_flow(self):
        starter = ROOT / "skills/flutter-mvvm-template/assets/flutter_mvvm_overlay"
        shutil.copytree(starter, self.project, dirs_exist_ok=True)
        _, html, data = self.render()
        self.assertNotIn("Cali-Call", html)
        self.assertEqual(len(data["tree"]["children"]), 3)
        self.assertEqual(len(data["startup"]["children"]), 7)
        self.assertEqual(data["related"]["首页"][0], "产品预览列表")
        self.assertIsNone(data["flow"])
