"""Exercise the fixed canvas against real, isolated Git changes."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


RENDER = Path(__file__).resolve().parents[1] / "project-skills/code-map/scripts/render.py"


class DiffTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "project"
        self.root.mkdir()
        self.git("init", "-q")
        self.write(".gitignore", "/.code-map/\n")
        self.write("lib/task", "old\n2\n3\n4\n5\n6\nother\n")
        self.write("docs/code-map/modules.json", json.dumps({
            "name": "Demo", "scope": ["lib/"],
            "modules": [{"name": "Task", "groups": [
                {"name": "Chat", "entries": {"lib/task": []}},
                {"name": "Unchanged", "entries": {"lib/task": []}},
            ]}],
        }))
        self.git("add", ".")
        self.git("commit", "-qm", "base")

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "-c", "commit.gpgSign=false", *args], cwd=self.root, check=True)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def render(self, *args, spec=None):
        out = self.root.parent / "out.html"
        out.unlink(missing_ok=True)
        result = subprocess.run([sys.executable, "-I", str(RENDER), str(out), *args],
                                cwd=self.root, text=True, input=json.dumps(spec),
                                capture_output=True, check=True)
        html = out.read_text(encoding="utf-8")
        self.assertEqual(html.count("</script>"), 1)
        payload = next(line for line in html.splitlines() if line.startswith("const {tree,"))
        return result.stdout, json.loads(payload.split(" = ", 1)[1][:-1])

    def test_history_filters_shared_file_and_preserves_both_line_numbers(self):
        self.write("lib/task", "not part of chat\nextra\n2\n3\n4\n5\n6\nchanged\n")
        self.git("commit", "-qam", "two unrelated edits")
        self.write("lib/task", "later work\n")
        change = {"feature": ["Task", "Chat"], "files": [{"path": "lib/task", "hunks": [2]}]}
        _, data = self.render("--diff", "-", spec={"head": "HEAD", "changes": [change]})
        self.assertNotIn("focus", data)
        diff = data["tree"]["children"][0]["children"][0]["comparison"]["files"][0]
        self.assertEqual(diff["hunks"], [[[6, 7, "6"], [7, None, "other"], [None, 8, "changed"]]])
        self.assertEqual((diff["plus"], diff["minus"]), (1, 1))

    def run_canvas(self, assertions):
        html = (self.root.parent / "out.html").read_text(encoding="utf-8")
        script = html.split("<script>")[1].split("</script>")[0]
        subprocess.run(["node", "-"], input=r"""
const assert = require('node:assert/strict');
const fields = {}, events = {};
const root = {
  querySelector: key => key === '.ac-edges' ? null : (fields[key] ??= {}),
  // 模拟没有 Lucide 的页面，让画布替换实际生成的图标占位符。
  querySelectorAll(selector) {
    if (selector !== 'i[data-lucide]') return [];
    const paper = fields['.ac-paper'];
    return [...paper.innerHTML.matchAll(/<i data-lucide="([^"]+)"[^>]*><\/i>/g)].map(([tag, lucide]) => ({
      dataset: {lucide},
      set outerHTML(svg) { paper.innerHTML = paper.innerHTML.replace(tag, svg); }
    }));
  },
  addEventListener: (key, fn) => events[key] = fn
};
const document = {getElementById: () => root};
let state;
const window = {openai:{setWidgetState(value) {state = value}},
                addEventListener:(key, fn) => events[key] = fn};
class ResizeObserver { observe() {} }
""" + script + r"""
const board = () => fields['.ac-paper'].innerHTML;
const jump = fields['.ac-jump'];
jump.classList = {contains: () => false};
const click = (id, back = false) => events.click({detail: 1, target: {closest: () =>
  id === jump ? jump : {dataset: {go: id}, classList: {contains: () => back}}}});
const prev = () => click(fields['.ac-crumbs'].innerHTML.match(/data-go="([^"]+)" class="[^"]*ac-back"/)[1], true);
const buttons = () => [...board().matchAll(/<button [^>]*data-go="([^"]+)"[\s\S]*?<\/button>/g)];
const card = name => buttons().find(([html]) => html.includes(name));
const red = /class="cm-dot cm-changed"/;
const yellow = /class="cm-dot cm-impact"/;
const toggle = dataset => events.click({detail:1,target:{closest:()=>({dataset})}});
const openPoint = name => {
  const row = [...board().matchAll(/<button [^>]*data-point="([^"]+)"[^>]*>[\s\S]*?<\/button>/g)]
    .find(([html]) => html.includes(name));
  assert.ok(row, name);
  toggle({point:row[1]});
};
const changeFile = value => events.change({target:{value,matches:s=>s==='.cm-select'}});
const restore = saved => events['openai:set_globals']({detail:{globals:{widgetState:saved}}});
""" + assertions, text=True, check=True)

    @unittest.skipUnless(shutil.which("node"), "Node.js needed for interactive comparisons")
    def test_points_open_in_place_with_scoped_evidence_and_file_switching(self):
        self.write("lib/task", "new check\n2\n3\n4\n5\n6\nunrelated change\n")
        self.write("lib/editor", "onSave()\nsubmit()\n")
        self.render("--diff", "-", spec={"changes": [{
            "feature": ["Task", "Chat"], "summary": "仅保存时检查",
            "files": ["lib/task", "lib/editor"],
            "points": [
                {"name": "检查时机", "before": "编辑时 <检查>", "after": "保存时检查",
                 "evidence": [
                     {"path": "lib/task", "label": "编辑 · edit()", "key": {"old": [[1, 1]]}},
                     {"path": "lib/editor", "label": "保存 · save()", "key": {"new": [[1, 1]]},
                      "highlight": "onSave"}]},
                {"name": "重试", "before": "未提交", "after": "可提交",
                 "evidence": [{"path": "lib/editor", "key": {"new": [[2, 2]]}}]},
            ]}]})
        self.run_canvas(r"""
const start = board();
assert.match(start,/1 个模块 · 2 项改动/);
assert.match(start, /class="cm-code-icon"><svg [^>]*data-lucide="code-xml"[^>]*><path /);
assert.match(start,/修改前.*修改后.*编辑时 &lt;检查&gt;.*保存时检查/);
assert.doesNotMatch(start,/cm-patch|unrelated change|onSave/);
openPoint('检查时机');
const first = board();
assert.match(first,/编辑 · edit\(\).*old.*>2<.*保存 · save\(\).*<mark>onSave<\/mark>/);
assert.doesNotMatch(first,/new check|unrelated change|submit\(\)/);
assert.equal(state.modelContent.改动点,'检查时机');
openPoint('重试');
assert.match(board(),/submit\(\)/);
assert.doesNotMatch(board(),/onSave|编辑 · edit/);
assert.equal(state.modelContent.文件,'lib/editor');
toggle({mode:'1'});
assert.match(board(),/cm-select.*onSave\(\).*submit\(\)/);
changeFile(0);
const full = board(), saved = state;
assert.match(full,/new check.*unrelated change/);
toggle({mode:'0'});
assert.doesNotMatch(board(),/unrelated change/);
assert.equal(state.modelContent.文件,'lib/editor');
restore(saved);
assert.equal(board(),full);
openPoint('检查时机');
assert.equal(board(),first);
openPoint('检查时机');
assert.equal(board(),start);
click(jump);
click(card('Task')[1]);
click(card('Chat')[1]);
openPoint('重试');
assert.match(board(),/submit\(\)/);
restore(state);
assert.match(board(),/submit\(\)/);
""")

    @unittest.skipUnless(shutil.which("node"), "Node.js needed for module folding")
    def test_module_folding_shared_file_totals_and_filtered_full_diff(self):
        self.write("lib/task", "first\n2\n3\n4\n5\n6\nlast\n")
        self.write("lib/other", "separate file\n")
        self.write("lib/more", "third file\n")
        self.write("docs/code-map/modules.json", json.dumps({
            "name": "Demo", "modules": [
                {"name": name, "groups": [{"name": leaf, "entries": {"lib/task": []}}
                                           for leaf in leaves]}
                for name, leaves in [("Task", ["Edit", "Save", "Retry"]), ("Settings", ["Reset"]),
                                     ("Other", ["More"])]
            ]}))

        def change(module, name, path, line=1, hunks=None):
            file = {"path": path, "key": {"new": [[line, line]]}}
            if hunks:
                file["hunks"] = hunks
            return {"feature": [module, name], "summary": f"{name} summary", "files": [file],
                    "points": [{"name": name, "before": "before", "after": "after",
                                "evidence": [{"path": path}]}]}

        changes = [change("Task", "Edit", "lib/task", 7, [2]),
                   change("Task", "Save", "lib/task", 1, [1]),
                   change("Task", "Retry", "lib/task", 1, [1]),
                   change("Settings", "Reset", "lib/other")]
        self.render("--diff", "-", spec={"changes": changes})
        self.run_canvas(r"""
const start=board();
assert.match(start,/2 个模块 · 4 项改动.*2 个文件/);
assert.match(start,/Task.*1 个文件.*>\+2<.*>−2<.*Settings/);
assert.equal((start.match(/data-point=/g)||[]).length,4);
openPoint('Save');
assert.match(board(),/first/);
assert.doesNotMatch(board(),/last|separate file/);
toggle({mode:'1'});
assert.match(board(),/first.*last/);
assert.doesNotMatch(board(),/separate file|lib\/other|cm-select/);
openPoint('Reset');
assert.match(board(),/separate file/);
assert.doesNotMatch(board(),/lib\/<b>task|>first<|>last</);
toggle({fold:'all'});
assert.match(board(),/全部展开.*Edit summary.*Reset summary/);
assert.doesNotMatch(board(),/cm-patch|data-point/);
toggle({fold:'root-0'});
const partial=board();
assert.match(partial,/data-point.*Reset summary/);
restore(state);
assert.equal(board(),partial);
toggle({fold:'all'});
assert.equal(board(),start);
""")
        changes.append(change("Other", "More", "lib/more"))
        self.render("--diff", "-", spec={"changes": changes})
        self.run_canvas(r"""
assert.match(board(),/3 个模块.*全部展开.*Save summary.*More summary/);
assert.doesNotMatch(board(),/data-point|cm-patch/);
toggle({fold:'all'});
assert.equal((board().match(/data-point=/g)||[]).length,5);
restore(state);
assert.match(board(),/全部收起/);
""")

    def test_point_evidence_requires_a_real_changed_line_in_this_selection(self):
        self.write("lib/task", "first\n2\n3\n4\n5\n6\nlast\n")
        self.write("lib/new", "different file\n")
        change = {"title": "Temporary", "summary": "Update",
                  "files": [{"path": "lib/task", "hunks": [1]}]}
        evidence = {"path": "lib/task", "key": {"new": [[1, 1]]}}
        point = {"name": "Edit", "before": "a", "after": "b", "evidence": [evidence]}
        for invalid in [[], [dict(point, before=" ")], [dict(point, evidence=[])],
                        [dict(point, evidence=[dict(evidence, path="lib/new")])],
                        [dict(point, evidence=[dict(evidence, key={"new": [[7, 7]]})])],
                        [dict(point, evidence=[dict(evidence, key={"old": [[2, 2]]})])],
                        [dict(point, evidence=[dict(evidence, key={"old": [[True, 1]]})])]]:
            with self.subTest(points=invalid), self.assertRaises(subprocess.CalledProcessError):
                self.render("--diff", "-", spec={"changes": [dict(change, points=invalid)]})

    @unittest.skipUnless(shutil.which("node"), "Node.js needed to exercise canvas navigation")
    def test_changes_open_as_cards_and_back_returns_to_the_selection(self):
        self.write("lib/task", "changed task\n")
        self.write("lib/new", "new file\n")
        changes = [
            {"feature": ["Task", "Chat"], "summary": "Chat summary", "files": ["lib/task"]},
            {"title": "Settings", "summary": "Settings summary", "files": ["lib/new"]},
        ]
        for count in (1, 2):
            with self.subTest(count=count):
                self.render("--diff", "-", spec={"changes": changes[:count]})
                self.run_canvas(f"const count = {count};" + r"""
const cards = board();
assert.doesNotMatch(cards, /cm-patch|Unchanged|changed task|new file|cm-impact/);
assert.match(cards, /Task/);
assert.match(cards, /Chat summary/);
assert.equal(buttons().length, count);
if (count === 2) assert.match(cards, /Settings summary/);
for (const [html, id] of buttons()) {
  assert.match(html, red);
  assert.match(html, /实际改动/);
  click(id);
  assert.match(board(), /cm-patch/);
  assert.match(board(), html.includes('Settings') ? /new file/ : /changed task/);
  prev();
  assert.equal(board(), cards);
}
""")

    @unittest.skipUnless(shutil.which("node"), "Node.js needed for impact markers")
    def test_impact_has_a_reason_not_a_patch_and_stays_out_of_cache(self):
        self.write("lib/task", "changed task\n")
        self.render("--cache")
        spec = {
            "changes": [{"feature": ["Task", "Chat"], "files": ["lib/task"]}],
            "impacts": [{"feature": ["Task", "Unchanged"], "reason": "Uses <Chat> & receives its result"},
                        {"title": "External caller", "reason": "Reads the returned selection"}],
        }
        _, data = self.render("--diff", "-", spec=spec)
        impact = data["tree"]["children"][0]["children"][1]
        self.assertNotIn("comparison", impact)
        self.assertEqual(impact["impact"], spec["impacts"][0]["reason"])
        self.run_canvas(r"""
const cards = board();
assert.equal(buttons().length, 3);
assert.match(card('Chat，')[0], red);
assert.match(card('Unchanged')[0], yellow);
assert.match(card('Unchanged')[0], /可能影响/);
assert.match(card('Unchanged')[0], /Uses &lt;Chat&gt; &amp;/);
assert.doesNotMatch(card('Unchanged')[0], /查看差异|cm-changed/);
assert.match(fields['.ac-depth'].textContent, /1 项改动.*2 项可能影响/);
for (const name of ['Unchanged', 'External caller']) {
  click(card(name)[1]);
  const detail = board();
  assert.match(detail, name === 'Unchanged' ? /Uses &lt;Chat&gt;/ : /Reads the returned selection/);
  assert.doesNotMatch(detail, /cm-patch|查看差异|源码待核实/);
  events['openai:set_globals']({detail:{globals:{widgetState:state}}});
  assert.equal(board(), detail);
  prev();
  assert.equal(board(), cards);
}
click(jump);
assert.match(card('Task')[0], red);
assert.doesNotMatch(card('Task')[0], yellow);
assert.match(card('本次改动')[0], yellow);
click(card('Task')[1]);
assert.match(card('Unchanged')[0], yellow);
assert.match(card('Chat')[0], red);
""")
        status, overview = self.render()
        self.assertTrue(status.startswith("HIT"))
        self.assertNotIn("diffId", overview)
        self.run_canvas("assert.doesNotMatch(board(), /cm-dot/);")

    @unittest.skipUnless(shutil.which("node"), "Node.js needed for entry and flow markers")
    def test_only_explicit_paths_are_marked_even_when_they_share_code(self):
        self.write("lib/task", "changed\n")
        design = json.loads((self.root / "docs/code-map/modules.json").read_text(encoding="utf-8"))
        design.update(entryPoints={"Start": ["lib/task"]}, flows=[{
            "name": "Send", "targets": [["Task", "Chat"]],
            "children": [{"name": "Submit", "entries": {"lib/task": ["changed"]}}],
        }])
        self.write("docs/code-map/modules.json", json.dumps(design))
        self.render("--diff", "-", spec={
            "changes": [{"feature": ["应用入口", "Start"], "files": ["lib/task"]}],
            "impacts": [{"feature": ["主要调用流程", "Send", "Submit"], "reason": "Uses startup data"}],
        })
        self.run_canvas(r"""
assert.match(card('Start')[0], red);
assert.match(card('Submit')[0], yellow);
click(jump);
assert.match(card('Start')[0], red);
assert.doesNotMatch(card('Task')[0], /cm-dot/);
click(jump);
assert.match(card('Send')[0], yellow);
click(card('Send')[1]);
assert.match(card('Submit')[0], yellow);
click(card('Submit')[1]);
assert.match(board(), /Uses startup data/);
assert.match(board(), /源码快照/);
""")

    def test_impacts_require_a_distinct_target_and_nonempty_reason(self):
        self.write("lib/task", "new\n")
        actual = {"feature": ["Task", "Chat"], "files": ["lib/task"]}
        for bad in ({"title": "Other"}, {"title": "Other", "reason": " "},
                    {"title": "Other", "reason": "why", "files": ["lib/task"]},
                    {"feature": ["Task", "Missing"], "reason": "why"},
                    {"feature": actual["feature"], "reason": "also changed"}):
            with self.subTest(item=bad), self.assertRaises(subprocess.CalledProcessError):
                self.render("--diff", "-", spec={"changes": [actual], "impacts": [bad]})

    def test_worktree_and_cache_are_independent(self):
        self.write("lib/task", "staged\n")
        self.git("add", "lib/task")
        self.write("lib/task", "staged\nunstaged\n")
        self.write("lib/new", '</script>"\\end')
        self.render("--cache")
        change = {"title": "New work", "files": ["lib/task", "lib/new"]}
        _, data = self.render("--diff", "-", spec={"changes": [change]})
        first, new = data["tree"]["children"][-1]["children"][0]["comparison"]["files"]
        self.assertEqual((first["plus"], first["minus"]), (2, 7))
        self.assertEqual(new["hunks"], [[[None, 1, '</script>"\\end']]])
        result, overview = self.render()
        self.assertTrue(result.startswith("HIT"))
        self.assertNotIn("diffId", overview)
        self.assertEqual(len(overview["tree"]["children"]), 1)

    def test_blank_context_keeps_line_numbers_with_suppression_enabled(self):
        self.git("config", "diff.suppressBlankEmpty", "true")
        self.write("lib/task", "start\n\nold\n\nend\n")
        self.git("commit", "-qam", "blank context")
        self.write("lib/task", "start\n\nnew\n\nend\n")
        change = {"feature": ["Task", "Chat"], "files": ["lib/task"]}
        _, data = self.render("--diff", "-", spec={"changes": [change]})
        diff = data["tree"]["children"][0]["children"][0]["comparison"]["files"][0]
        self.assertEqual(diff["hunks"], [
            [[2, 2, ""], [3, None, "old"], [None, 3, "new"], [4, 4, ""]]
        ])

    def test_removed_directory_cannot_stand_in_for_its_only_file(self):
        (self.root / "lib/task").unlink()
        (self.root / "lib").rmdir()
        for historical in (False, True):
            with self.subTest(historical=historical):
                if historical:
                    self.git("commit", "-qam", "remove task")
                change = {"title": "Removal", "files": ["lib/task"]}
                spec = {"changes": [change]}
                if historical:
                    spec["head"] = "HEAD"
                _, data = self.render("--diff", "-", spec=spec)
                diff = data["tree"]["children"][-1]["children"][0]["comparison"]["files"][0]
                self.assertEqual((diff["path"], diff["minus"]), ("lib/task", 7))
                change["files"] = ["lib"]
                with self.assertRaises(subprocess.CalledProcessError):
                    self.render("--diff", "-", spec=spec)

    def test_invalid_selection_does_not_fall_back_to_another_diff(self):
        self.write("lib/task", "new\n")
        with self.assertRaises(subprocess.CalledProcessError):
            self.render("--diff", "-", spec={"changes": []})
        for item in ["../outside", "lib", {"path": "lib/task", "hunks": [3]},
                     {"path": "lib/task", "key": {"new": [[10, 10]]}}]:
            with self.subTest(item=item), self.assertRaises(subprocess.CalledProcessError):
                self.render("--diff", "-", spec={"changes": [{"title": "Test", "files": [item]}]})

    def test_utf8_chinese_stdin_selection_works_in_isolated_mode(self):
        self.write("docs/code-map/modules.json", json.dumps({
            "name": "示例", "scope": ["lib/"],
            "modules": [{"name": "客户端", "groups": [
                {"name": "设置页", "entries": {"lib/task": []}},
            ]}],
        }, ensure_ascii=False))
        self.git("commit", "-qam", "chinese map")
        self.write("lib/task", "updated\n")
        out = self.root.parent / "out-utf8.html"
        out.unlink(missing_ok=True)
        payload = json.dumps({
            "changes": [{"feature": ["客户端", "设置页"], "summary": "导出日志", "files": ["lib/task"]}],
        }, ensure_ascii=False).encode("utf-8")
        subprocess.run([sys.executable, "-I", str(RENDER), str(out), "--diff", "-"],
                       cwd=self.root, input=payload, capture_output=True, check=True)
        html = out.read_text(encoding="utf-8")
        data = json.loads(next(line for line in html.splitlines() if line.startswith("const {tree,")).split(" = ", 1)[1][:-1])
        node = data["tree"]["children"][0]["children"][0]
        self.assertEqual(node["role"], "导出日志")
        self.assertEqual(node["comparison"]["files"][0]["path"], "lib/task")


if __name__ == "__main__":
    unittest.main()
