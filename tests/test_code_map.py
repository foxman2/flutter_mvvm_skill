import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET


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

    def add_flows(self):
        self.spec["flows"] = [
            {"name": "邮件登录", "targets": [["账号", "登录", "验证", "确认"], ["应用入口", "入口"]],
             "children": [{"name": "确认", "role": "确认 <Login>", "entries": {"src/login.py": ["Login.send#confirm"]}}]},
            {"name": "检查会话", "targets": [["账号", "登录", "未细分"]],
             "children": [{"name": "确认", "entries": {"src/login.py": ["Login.send"]}}]},
        ]
        self.design.write_text(json.dumps(self.spec))

    def test_flows_are_shared_scoped_and_cacheable(self):
        self.add_flows()
        status, html, data = self.render("--cache")
        self.assertIn("SAVED", status)
        self.assertEqual(self.render()[1], html)
        self.assertEqual(data["counts"], "1 个分组 · 2 个细分功能")
        self.assertEqual([f["name"] for f in data["flow"]["children"]], ["邮件登录", "检查会话"])
        module = data["tree"]["children"][0]
        self.assertEqual(module["flowIds"], [0, 1])
        group = module["children"][0]
        self.assertEqual([child["flowIds"] for child in group["children"]], [[0], [1]])
        self.assertEqual(data["startup"]["children"][0]["flowIds"], [0])
        self.assertEqual(data["flow"]["children"][0]["children"][0]["sources"][0][1], 3)
        self.spec["flows"][0]["targets"] = [["账号", "登录"], ["账号", "登录", "验证"]]
        self.design.write_text(json.dumps(self.spec))
        status, _, data = self.render()
        self.assertIn("MISS", status)
        group = data["tree"]["children"][0]["children"][0]
        self.assertEqual([child["flowIds"] for child in group["children"]], [[0], [0, 1]])
        self.assertNotIn("flowIds", data["startup"])

    def test_bad_flow_cannot_be_cached(self):
        self.add_flows()
        self.source.write_text("class Login:\n    def send(self):\n        pass\n")
        self.assertNotIn("SAVED", self.render("--cache")[0])
        self.assertFalse(self.cache.exists())
        for bad in ({"targets": [["账号", "不存在"]]}, {"name": "检查会话"}, {"children": []},
                    {"children": [{"name": "确认", "entries": {"src/login.py": []}}]}):
            with self.subTest(bad=bad):
                self.add_flows()
                self.spec["flows"][0].update(bad)
                self.design.write_text(json.dumps(self.spec))
                with self.assertRaises(subprocess.CalledProcessError):
                    self.render("--cache")
                self.assertFalse(self.cache.exists())

    def test_single_flow_requires_migration_instead_of_silently_disappearing(self):
        self.add_flows()
        self.spec["flow"] = self.spec.pop("flows")[0]
        self.design.write_text(json.dumps(self.spec))
        with self.assertRaises(subprocess.CalledProcessError) as error:
            self.render("--cache")
        self.assertIn("targets", error.exception.stderr)
        self.assertFalse(self.cache.exists())

    @unittest.skipUnless(shutil.which("node"), "Node.js needed for flow navigation")
    def test_scoped_steps_restore_and_return_to_feature(self):
        self.add_flows()
        script = self.render()[1].split("<script>")[1].split("</script>")[0]
        subprocess.run(["node", "-"], text=True, check=True, input=r"""
const assert = require('node:assert/strict');
const fields = {}, events = {};
const root = {
  querySelector: key => key === '.ac-edges' ? null : (fields[key] ??= {}),
  querySelectorAll: () => [],
  addEventListener: (key, fn) => events[key] = fn
};
const document = {getElementById: () => root};
let state;
const window = {openai: {setWidgetState: value => {state = value}},
                addEventListener: (key, fn) => events[key] = fn};
class ResizeObserver { observe() {} }
""" + script + r"""
const jump = fields['.ac-jump'];
jump.classList = {contains: () => false};
const board = () => fields['.ac-paper'].innerHTML;
const click = (id, back=false) => events.click({detail:1, target:{closest:() =>
  id === jump ? jump : {dataset:{go:id}, classList:{contains:()=>back}}}});
const first = () => click(board().match(/data-go="([^"]+)"/)[1]);
const prev = () => click(fields['.ac-crumbs'].innerHTML.match(/data-go="([^"]+)"/)[1], true);
assert.match(jump.innerHTML, /主要调用流程（2）/);
click('root-0');
assert.match(jump.innerHTML, /调用流程（2）/);
first(); first(); first();
const source = board();
assert.match(source, /confirm\(\)/);
assert.match(jump.innerHTML, /调用流程（1）/);
click(jump);
assert.match(board(), /邮件登录/);
assert.doesNotMatch(board(), /检查会话/);
first();
assert.match(board(), /确认 &lt;Login&gt;/);
first();
assert.deepEqual(state.privateContent.path.slice(-4), ['确认','调用流程','邮件登录','确认']);
events['openai:set_globals']({detail:{globals:{widgetState:state}}});
assert.match(board(), /confirm\(\)/);
prev(); prev(); prev();
assert.equal(board(), source);
click(jump); click(jump);
assert.match(board(), /检查会话/);
assert.match(board(), /邮件登录/);
""")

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
        self.assertEqual(
            data["related"]["首页"], ["短消息", "提示弹窗", "输入弹窗", "操作菜单", "底部弹层"]
        )
        self.assertIsNone(data["flow"])

    def test_antigravity_wraps_canvas_verbatim_and_keeps_cache_raw(self):
        _, raw, _ = self.render()
        shell_before, shell_after = (
            self.skill / "templates/antigravity.html"
        ).read_text(encoding="utf-8").split("<!-- __CODE_MAP_CANVAS__ -->")

        def run_raw(*flags, stdin=None):
            output = self.base / "antigravity_out.html"
            output.unlink(missing_ok=True)
            result = subprocess.run(
                [sys.executable, "-I", self.skill / "scripts/render.py", output, *flags],
                cwd=self.project, text=True, encoding="utf-8", input=stdin,
                capture_output=True, check=True,
            )
            return result.stdout, output.read_text(encoding="utf-8")

        status, cold_wrapped = run_raw("--cache", "--antigravity")
        self.assertIn("MISS SAVED", status)
        self.assertEqual(self.cache.joinpath("canvas.html").read_text(encoding="utf-8"), raw)
        self.assertEqual(cold_wrapped, shell_before + raw + shell_after)

        status, warm_wrapped = run_raw("--antigravity")
        self.assertIn("HIT", status)
        self.assertEqual(warm_wrapped, cold_wrapped)

        # Ensure raw mode can still reuse the cache saved during --cache --antigravity.
        status, warm_raw, _ = self.render()
        self.assertIn("HIT", status)
        self.assertEqual(warm_raw, raw)

        # Verify --antigravity composes cleanly with --diff -.
        self.source.write_text("class Login:\n    def send(self):\n        confirm()\n        notify()\n")
        diff_spec = json.dumps({
            "changes": [{
                "feature": ["账号", "登录", "验证", "确认"],
                "summary": "确认后补充通知步骤。",
                "files": ["src/login.py"],
                "points": [{
                    "name": "补发通知",
                    "before": "确认后直接结束",
                    "after": "确认后调用 notify()",
                    "evidence": [{"path": "src/login.py", "key": {"new": [[4, 4]]}}],
                }],
            }],
        })
        _, raw_diff = run_raw("--diff", "-", stdin=diff_spec)
        _, wrapped_diff = run_raw("--antigravity", "--diff", "-", stdin=diff_spec)
        self.assertEqual(wrapped_diff, shell_before + raw_diff + shell_after)

    def test_canvas_has_offline_theme_and_icons_and_keeps_antigravity_mappings(self):
        canvas_txt = (self.skill / "templates/canvas.html").read_text(encoding="utf-8")
        render_txt = (self.skill / "scripts/render.py").read_text(encoding="utf-8")
        shell_txt = (self.skill / "templates/antigravity.html").read_text(encoding="utf-8")

        vars_used = set(re.findall(r"var\((--[a-z0-9-]+)", canvas_txt))
        vars_canvas = set(re.findall(r"(--[a-z0-9-]+)\s*:", canvas_txt))
        vars_shell = set(re.findall(r"(--[a-z0-9-]+)\s*:", shell_txt))
        # 直接打开画布时，所有没有默认值的变量都应在画布内定义。
        required_vars = set(re.findall(r"var\((--[a-z0-9-]+)\s*\)", canvas_txt))
        self.assertEqual(required_vars - vars_canvas, set())
        # Antigravity 仍需将专用主题色映射到画布使用的变量。
        missing_vars = (vars_used - vars_canvas - vars_shell) - {
            "--background", "--foreground", "--font-size-base",
        }
        self.assertEqual(missing_vars, set())

        icon_defs = dict(re.findall(r"'([a-z0-9-]+)':\s*'(<[^']+)'", canvas_txt))
        self.assertIn("info", icon_defs)
        for name, body in icon_defs.items():
            ET.fromstring(f'<svg xmlns="http://www.w3.org/2000/svg">{body}</svg>')

        needed_icons = set(re.findall(r'data-lucide="([a-z0-9-]+)"', canvas_txt))
        for expr in re.findall(r"icon\(([^)]+)\)", canvas_txt):
            needed_icons.update(re.findall(r"'([a-z0-9-]+)'", expr))
        for expr in re.findall(r'"icon":\s*([^\n}]+)', render_txt):
            needed_icons.update(m for m in re.findall(r'"([a-z0-9-]+)"', expr) if m != "files")
        self.assertEqual(needed_icons - set(icon_defs), set())

        if shutil.which("node"):
            script = re.search(r"<script>([\s\S]*?)</script>", canvas_txt).group(1)
            subprocess.run(["node", "--check"], input=script, text=True, encoding="utf-8", check=True)
