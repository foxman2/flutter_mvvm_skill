"""覆盖 assist.py 的按需查询、diff-prep 骨架/锚点体检、批量前置校验及 render.py 容量预警。"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "project-skills/code-map/scripts"
ASSIST = SCRIPTS / "assist.py"
RENDER = SCRIPTS / "render.py"


class AssistTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "project"
        self.root.mkdir()
        self.git("init", "-q")
        self.write(".gitignore", "/.code-map/\n")

        # 构造一个含多方法的高扇出文件，用于验证行号邻近缩窄与锚点失效体检。
        big_lines = [
            "class TaskFlow {",
            "  void openDraft() {",
            *[f"    // open line {i}" for i in range(1, 25)],
            "  }",
            "  void saveSchedule() {",
            "    checkSchedule();",
            *[f"    // save line {i}" for i in range(1, 25)],
            "  }",
            "  void cancelTask() {",
            "    stopAll();",
            "  }",
            "}",
        ]
        self.write("lib/task_flow.dart", "\n".join(big_lines) + "\n")
        self.write("lib/contact_detail.dart", "class ContactDetail {\n  void loadStatus() {}\n}\n")
        self.write("lib/call_detail.dart", "class CallDetail {\n  void loadStatus() {}\n}\n")
        self.write("docs/code-map/modules.json", json.dumps({
            "name": "Demo",
            "scope": ["lib/"],
            "entryPoints": {
                "启动入口": {"role": "初始化应用", "entries": {"lib/task_flow.dart": ["TaskFlow"]}},
            },
            "modules": [
                {
                    "name": "任务管理",
                    "groups": [{
                        "name": "排程",
                        "aliases": ["拨打排程"],
                        "features": [
                            {"name": "打开草稿", "role": "进入草稿编辑态。", "refs": ["TaskFlow.openDraft"]},
                            {"name": "保存排程", "role": "编辑时立即检查排程。", "refs": ["TaskFlow.saveSchedule#checkSchedule"]},
                            {"name": "取消任务", "role": "停止当前外呼任务。", "refs": ["TaskFlow.cancelTask"]},
                        ],
                        "entries": {
                            "lib/task_flow.dart": [
                                "TaskFlow.openDraft",
                                "TaskFlow.saveSchedule",
                                "TaskFlow.cancelTask",
                            ],
                        },
                    }],
                },
                {
                    "name": "联系人",
                    "groups": [{
                        "name": "联系人详情",
                        "features": [{"name": "详情状态", "role": "展示联系人当前状态。", "refs": ["ContactDetail.loadStatus"]}],
                        "entries": {"lib/contact_detail.dart": ["ContactDetail.loadStatus"]},
                    }],
                },
                {
                    "name": "通话记录",
                    "groups": [{
                        "name": "通话详情",
                        "features": [{"name": "详情状态", "role": "展示通话结果状态。", "refs": ["CallDetail.loadStatus"]}],
                        "entries": {"lib/call_detail.dart": ["CallDetail.loadStatus"]},
                    }],
                },
            ],
            "flows": [{
                "name": "排程保存链路",
                "role": "从排程编辑提交到服务端校验。",
                "targets": [["任务管理", "排程"]],
                "children": [{
                    "name": "提交排程",
                    "label": "saveSchedule",
                    "entries": {"lib/task_flow.dart": ["TaskFlow.saveSchedule"]},
                }],
            }],
        }, ensure_ascii=False))
        self.git("add", ".")
        self.git("commit", "-qm", "base")

    def git(self, *args):
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgSign=false", *args],
            cwd=self.root, check=True,
        )

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def run_assist(self, *args, input_text=None, check=True):
        return subprocess.run(
            [sys.executable, "-I", str(ASSIST), *args],
            cwd=self.root, text=True, input=input_text, capture_output=True, check=check,
        )

    def test_query_exact_alias_duplicate_and_flows(self):
        # 精确名称命中单叶子并返回解析后的文件、符号和关联流程名。
        res = self.run_assist("query", "保存排程", "--json")
        data = json.loads(res.stdout)
        self.assertEqual(data["total"], 1)
        self.assertFalse(data["ambiguous"])
        hit = data["matches"][0]
        self.assertEqual(hit["path"], ["任务管理", "排程", "保存排程"])
        self.assertEqual(hit["files"], {"lib/task_flow.dart": ["TaskFlow.saveSchedule#checkSchedule"]})
        self.assertEqual(hit["flows"], ["排程保存链路"])

        # 重名叶子必须全部返回且标明 ambiguous，不自动归属。
        dup = json.loads(self.run_assist("query", "详情状态", "--json").stdout)
        self.assertEqual(dup["total"], 2)
        self.assertTrue(dup["ambiguous"])
        self.assertEqual(
            [m["path"] for m in dup["matches"]],
            [["联系人", "联系人详情", "详情状态"], ["通话记录", "通话详情", "详情状态"]],
        )

        # 查父分组节点应自动附带下属子功能及文件映射，避免再查一轮。
        grp = json.loads(self.run_assist("query", "拨打排程", "--json").stdout)
        self.assertEqual(grp["total"], 1)
        self.assertFalse(grp["matches"][0]["is_leaf"])
        self.assertEqual(grp["matches"][0]["children_total"], 3)
        child_names = [c["path"][-1] for c in grp["matches"][0]["children"]]
        self.assertEqual(child_names, ["打开草稿", "保存排程", "取消任务"])
        self.assertIn("lib/task_flow.dart", grp["matches"][0]["children"][1]["files"])

        # 文本模式查分组同样展示子功能与文件，不漏掉源码定位。
        grp_text = self.run_assist("query", "拨打排程").stdout
        self.assertIn("子功能（共 3 项）", grp_text)
        self.assertIn("TaskFlow.saveSchedule#checkSchedule", grp_text)

        # 组合多条件（关键词 + --file）应取交集而非忽略关键词。
        inter = json.loads(self.run_assist("query", "取消", "--file", "lib/task_flow.dart", "--json").stdout)
        self.assertEqual(inter["total"], 1)
        self.assertEqual(inter["matches"][0]["path"], ["任务管理", "排程", "取消任务"])

        # 分组精确名 + --file 取交集时展开分组后代，命中对应文件下的叶子。
        inter_grp = json.loads(self.run_assist("query", "拨打排程", "--file", "lib/task_flow.dart", "--json").stdout)
        self.assertEqual(inter_grp["total"], 3)

        # --path 非叶子 + --symbol 组合查询应优先取叶子级维度交集，不出现假阴性。
        path_sym = json.loads(
            self.run_assist("query", "--path", "任务管理/排程", "--symbol", "TaskFlow.cancelTask", "--json").stdout
        )
        self.assertEqual(path_sym["total"], 1)
        self.assertEqual(path_sym["matches"][0]["path"], ["任务管理", "排程", "取消任务"])

        # 批量查询同时传精确词与模糊词时，不能丢弃模糊词的命中结果。
        batch = json.loads(self.run_assist("query", "保存排程", "外呼", "--json").stdout)
        batch_names = [m["path"][-1] for m in batch["matches"]]
        self.assertIn("保存排程", batch_names)
        self.assertIn("取消任务", batch_names)

        # 两个非叶子条件组合（父模块 --path + 子分组精确名）应命中较深子分组而非空结果。
        nested = json.loads(self.run_assist("query", "--path", "任务管理", "排程", "--json").stdout)
        self.assertEqual(nested["total"], 1)
        self.assertEqual(nested["matches"][0]["path"], ["任务管理", "排程"])

        # 非正整数 --limit 应由参数解析拒绝，不发生负数切片。
        bad_limit = self.run_assist("query", "保存排程", "--limit", "-1", check=False)
        self.assertNotEqual(bad_limit.returncode, 0)

        # 限定 --module 时，跨模块调用流程不应泄漏到结果中。
        mod_miss = self.run_assist("query", "排程", "--module", "联系人").stdout
        self.assertIn("未命中地图节点", mod_miss)
        self.assertNotIn("排程保存链路", mod_miss)

        # --flows 展开关联流程步骤明细。
        fl = json.loads(self.run_assist("query", "拨打排程", "--flows", "--json").stdout)
        self.assertEqual(fl["flow_details"][0]["name"], "排程保存链路")
        self.assertEqual(fl["flow_details"][0]["steps"][0]["label"], "saveSchedule")

    def test_query_file_line_proximity_ranks_nearest_leaf_first(self):
        # lib/task_flow.dart 第 29 行位于 saveSchedule 内，邻近排序应把「保存排程」排第一。
        res = json.loads(self.run_assist("query", "--file", "lib/task_flow.dart:29", "--json").stdout)
        self.assertGreaterEqual(res["total"], 3)
        self.assertEqual(res["matches"][0]["path"], ["任务管理", "排程", "保存排程"])

        # 第 55 行位于 cancelTask 内，应把「取消任务」排第一。
        res2 = json.loads(self.run_assist("query", "--file", "lib/task_flow.dart:55", "--json").stdout)
        self.assertEqual(res2["matches"][0]["path"], ["任务管理", "排程", "取消任务"])

    def test_diff_prep_states_broken_anchor_binary_and_byte_identical_render(self):
        # 1) 修改 saveSchedule 并破坏 #checkSchedule 锚点（同时未暂存）。
        text = (self.root / "lib/task_flow.dart").read_text(encoding="utf-8")
        text = text.replace("checkSchedule();", "validateOnSave();")
        self.write("lib/task_flow.dart", text)
        # 2) 新增未跟踪测试文件（未入图）与已暂存二进制文件。
        self.write("test/schedule_test.dart", "void main() {}\n")
        bin_path = self.root / "assets/icon.bin"
        bin_path.parent.mkdir(parents=True, exist_ok=True)
        bin_path.write_bytes(b"\x00\x01\x02\xff\xfe")
        self.git("add", "assets/icon.bin")

        prep = json.loads(self.run_assist("diff-prep", "--json").stdout)
        self.assertEqual(prep["worktree"]["staged"], ["assets/icon.bin"])
        self.assertEqual(prep["worktree"]["unstaged"], ["lib/task_flow.dart"])
        self.assertEqual(prep["worktree"]["untracked"], ["test/schedule_test.dart"])
        self.assertEqual(prep["unmapped_files"], ["test/schedule_test.dart"])
        self.assertEqual([s["path"] for s in prep["skipped"]], ["assets/icon.bin"])

        # 候选叶子应把「保存排程」排最前，并附带现有 role 与关联流程。
        self.assertEqual(prep["candidates"][0]["feature"], ["任务管理", "排程", "保存排程"])
        self.assertEqual(prep["candidates"][0]["role"], "编辑时立即检查排程。")
        self.assertEqual(prep["candidates"][0]["flows"][0]["name"], "排程保存链路")

        # 锚点体检应检出被改坏的 #checkSchedule 锚点。
        self.assertTrue(any(b["symbol"] == "TaskFlow.saveSchedule#checkSchedule" for b in prep["broken_anchors"]))

        # 基于骨架填入业务说明后，assist.py render 产物必须与直调 render.py 逐字节一致。
        spec = prep["skeleton"]
        spec["changes"][0]["feature"] = ["任务管理", "排程", "保存排程"]
        spec["changes"][0]["summary"] = "改为保存时执行校验。"
        spec["changes"][0]["points"][0].update(
            name="校验时机", before="编辑时立即检查", after="点击保存时调用 validateOnSave",
        )
        spec["changes"][0]["points"][0]["evidence"][0]["label"] = "保存 · saveSchedule()"
        spec["changes"][0]["points"][0]["evidence"][1]["label"] = "回归测试 · main()"
        payload = json.dumps(spec, ensure_ascii=False)

        out_assist = self.root.parent / "via_assist.html"
        out_direct = self.root.parent / "via_direct.html"
        out_ag = self.root.parent / "via_assist_ag.html"
        for p in (out_assist, out_direct, out_ag):
            p.unlink(missing_ok=True)

        self.run_assist("render", str(out_assist), "--diff", "-", input_text=payload)
        subprocess.run(
            [sys.executable, "-I", str(RENDER), str(out_direct), "--diff", "-"],
            cwd=self.root, text=True, input=payload, capture_output=True, check=True,
        )
        self.assertEqual(out_assist.read_bytes(), out_direct.read_bytes())

        # 普通画布也包含离线图标，直接核对 --antigravity 是否包入完整外壳。
        self.run_assist("render", str(out_ag), "--antigravity", "--diff", "-", input_text=payload)
        shell = (SCRIPTS.parent / "templates/antigravity.html").read_text(encoding="utf-8")
        expected = shell.replace("<!-- __CODE_MAP_CANVAS__ -->", out_direct.read_text(encoding="utf-8"))
        self.assertEqual(out_ag.read_text(encoding="utf-8"), expected)

    def test_candidate_limit_does_not_change_feature_selection(self):
        self.write("lib/contact_detail.dart", "class ContactDetail { void loadStatus() {} }\n")
        limited = ("diff-prep", "--json", "--max-candidates", "1")
        single = json.loads(self.run_assist(*limited).stdout)
        self.assertEqual(single["skeleton"]["changes"][0]["feature"], ["联系人", "联系人详情", "详情状态"])

        self.write("lib/call_detail.dart", "class CallDetail { void loadStatus() {} }\n")
        full = json.loads(self.run_assist("diff-prep", "--json").stdout)
        first = json.loads(self.run_assist(*limited).stdout)
        self.assertEqual(len(full["candidates"]), 2)
        self.assertEqual(first["candidates"], full["candidates"][:1])
        self.assertEqual(first["skeleton"], full["skeleton"])
        self.assertNotIn(first["skeleton"]["changes"][0]["feature"], [c["feature"] for c in full["candidates"]])

    def test_diff_prep_explicit_files_and_commit_isolation(self):
        # 构造一次包含两文件的提交，再在工作区混入第三处修改。
        base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.root, text=True).strip()
        self.write("lib/contact_detail.dart", "class ContactDetail {\n  void loadStatus() { /* v2 */ }\n}\n")
        self.write("lib/call_detail.dart", "class CallDetail {\n  void loadStatus() { /* v2 */ }\n}\n")
        self.git("commit", "-qam", "two files")

        # 仅传 --base <旧提交>（无 --head）且工作区干净时，仍应检出 base..HEAD 已提交改动。
        base_prep = json.loads(self.run_assist("diff-prep", "--base", base_sha, "--json").stdout)
        self.assertEqual(
            [f["path"] for f in base_prep["files"]],
            ["lib/call_detail.dart", "lib/contact_detail.dart"],
        )

        self.write("lib/task_flow.dart", "// dirty worktree\n")

        prep = json.loads(
            self.run_assist("diff-prep", "--head", "HEAD", "--files", "lib/contact_detail.dart", "--json").stdout
        )
        self.assertEqual([f["path"] for f in prep["files"]], ["lib/contact_detail.dart"])
        self.assertEqual(prep["candidates"][0]["feature"], ["联系人", "联系人详情", "详情状态"])
        self.assertEqual(prep["skeleton"]["head"], prep["head"])

        # 无效提交基线应优雅返回非零退出码而非抛出未捕获堆栈。
        bad_rev = self.run_assist("diff-prep", "--head", "no-such-ref-xyz", check=False)
        self.assertEqual(bad_rev.returncode, 1)
        self.assertIn("无效的 base/head 提交基线", bad_rev.stderr)
        self.assertNotIn("Traceback", bad_rev.stderr)

    def test_flow_only_anchor_detection_and_coherent_hunk_skeleton(self):
        # 增加仅存在于 flows 步骤中的 #focus 锚点（不在 modules.entries 里）。
        design = json.loads((self.root / "docs/code-map/modules.json").read_text(encoding="utf-8"))
        design["flows"][0]["children"].append({
            "name": "停止外呼",
            "label": "stopAll",
            "entries": {"lib/task_flow.dart": ["TaskFlow.cancelTask#stopAll"]},
        })
        self.write("docs/code-map/modules.json", json.dumps(design, ensure_ascii=False))
        self.git("commit", "-qam", "add flow-only anchor")

        # Hunk 1 仅在顶部插入一行（无 old），Hunk 2 在底部替换 stopAll（有 old 与 new）。
        lines = (self.root / "lib/task_flow.dart").read_text(encoding="utf-8").splitlines()
        lines.insert(0, "// top header")
        lines = [ln.replace("stopAll();", "haltAll();") for ln in lines]
        self.write("lib/task_flow.dart", "\n".join(lines) + "\n")

        prep = json.loads(self.run_assist("diff-prep", "--json").stdout)
        # 1) 必须检出仅登记在 flows 中的失效锚点。
        flow_broken = [b for b in prep["broken_anchors"] if b["symbol"] == "TaskFlow.cancelTask#stopAll"]
        self.assertEqual(len(flow_broken), 1)
        self.assertEqual(flow_broken[0]["feature"], ["主要调用流程", "排程保存链路", "停止外呼"])

        # 2) 骨架示例 key 必须只取自同一 hunk（hunk #1 只有 new=[[1, 1]]，不能混入 hunk #2 的 old）。
        ev_key = prep["skeleton"]["changes"][0]["points"][0]["evidence"][0]["key"]
        self.assertEqual(ev_key, {"new": [[1, 1]]})

    def test_validate_collects_all_errors_with_valid_line_hints(self):
        self.write("lib/contact_detail.dart", "class ContactDetail {\n  void loadStatus() { /* updated */ }\n}\n")
        bad_spec = {
            "changes": [{
                "feature": ["联系人", "联系人详情", 123],
                "summary": "<一句话概括本次业务变化>",
                "files": [{"path": "lib/contact_detail.dart", "label": "<文件标签>"}],
                "points": [{
                    "name": "<改动点名称>",
                    "before": "旧行为",
                    "after": "新行为",
                    "evidence": [{
                        "path": "lib/contact_detail.dart",
                        "label": "<动作 · 方法名>",
                        "key": {"new": [[1, 1]]},
                    }],
                }],
            }],
            "impacts": [{"title": "其他模块", "reason": "有影响", "files": ["lib/contact_detail.dart"]}],
        }
        res = self.run_assist("validate", "-", input_text=json.dumps(bad_spec, ensure_ascii=False), check=False)
        self.assertEqual(res.returncode, 1)
        err = res.stderr
        # 一次输出全部错误：非字符串 feature 不崩溃、占位符未替换（含 file/evidence label）、行号越界附合法行号、impact 传 files。
        self.assertNotIn("Traceback", err)
        self.assertIn("Missing or ambiguous feature", err)
        self.assertIn("changes[0].files[0].label", err)
        self.assertIn("changes[0].summary", err)
        self.assertIn("changes[0].points[0].name", err)
        self.assertIn("changes[0].points[0].evidence[0].label", err)
        self.assertIn("new=[[2, 2]]", err)
        self.assertIn("impacts[0]: 可能影响不能传 files", err)

        # base 为 null 或非字符串时应返回友好报错，不抛 TypeError 堆栈。
        null_base = self.run_assist(
            "validate", "-",
            input_text=json.dumps({"base": None, "changes": [{"title": "T", "files": ["lib/contact_detail.dart"]}]}),
            check=False,
        )
        self.assertEqual(null_base.returncode, 1)
        self.assertIn("base 必须是有效的提交号字符串", null_base.stderr)
        self.assertNotIn("Traceback", null_base.stderr)

        # files 中某文件因 hunks 解析失败时，引用该文件的 evidence 不应重复误报「未选文件」。
        bad_hunk = self.run_assist(
            "validate", "-",
            input_text=json.dumps({
                "changes": [{
                    "title": "Hunk 测试",
                    "summary": "摘要",
                    "files": [{"path": "lib/contact_detail.dart", "hunks": [99]}],
                    "points": [{
                        "name": "改动点", "before": "前", "after": "后",
                        "evidence": [{"path": "lib/contact_detail.dart", "key": {"new": [[2, 2]]}}],
                    }],
                }],
            }, ensure_ascii=False),
            check=False,
        )
        self.assertEqual(bad_hunk.returncode, 1)
        self.assertIn("Invalid hunk selection", bad_hunk.stderr)
        self.assertNotIn("path 必须引用本功能已选 files 中的文件", bad_hunk.stderr)

        # 非列表 feature / 非列表 hunks 均应友好报错，不抛 TypeError 堆栈。
        bad_types = self.run_assist(
            "validate", "-",
            input_text=json.dumps({
                "changes": [{
                    "feature": 123,
                    "files": [{"path": "lib/contact_detail.dart", "hunks": 99}],
                }],
                "impacts": [{"feature": "联系人/详情", "reason": "受影响"}],
            }, ensure_ascii=False),
            check=False,
        )
        self.assertEqual(bad_types.returncode, 1)
        self.assertNotIn("Traceback", bad_types.stderr)
        self.assertIn("changes[0].feature: 必须是路径字符串数组", bad_types.stderr)
        self.assertIn("impacts[0].feature: 必须是路径字符串数组", bad_types.stderr)

    def test_invalid_evidence_paths_do_not_hide_later_errors(self):
        path = "lib/contact_detail.dart"
        self.write(path, "class ContactDetail {\n  void loadStatus() { /* updated */ }\n}\n")
        spec = {"changes": [{
            "title": "联系人", "summary": "更新状态", "files": [path],
            "points": [{
                "name": "状态", "before": "旧行为", "after": "新行为",
                "evidence": [
                    {"path": [path], "key": {"new": [[2, 2]]}},
                    {"path": {"file": path}, "key": {"new": [[2, 2]]}},
                    {"path": path, "key": {"new": [[99, 99]]}},
                ],
            }],
        }]}
        result = self.run_assist("validate", "-", input_text=json.dumps(spec), check=False)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("evidence[0].path", result.stderr)
        self.assertIn("evidence[1].path", result.stderr)
        self.assertIn("evidence[2]", result.stderr)
        self.assertIn("new=[[2, 2]]", result.stderr)

    def test_render_capacity_warning_and_base_map_overflow(self):
        # 构造约 830 KB 原始画布，验证 >=800,000 字节发出容量预警且不截断。
        pad = "说明" * 200
        design = json.loads((self.root / "docs/code-map/modules.json").read_text(encoding="utf-8"))
        design["modules"].append({
            "name": "大容量模块",
            "groups": [{
                "name": f"分组{i}",
                "role": pad,
                "features": [{"name": f"功能{j}", "role": pad} for j in range(10)],
                "entries": {"lib/contact_detail.dart": ["ContactDetail.loadStatus"]},
            } for i in range(60)],
        })
        self.write("docs/code-map/modules.json", json.dumps(design, ensure_ascii=False))
        out_warn = self.root.parent / "warn.html"
        out_warn.unlink(missing_ok=True)
        res = subprocess.run(
            [sys.executable, "-I", str(RENDER), str(out_warn)],
            cwd=self.root, text=True, capture_output=True, check=True,
        )
        self.assertIn("容量预警", res.stderr)
        self.assertTrue(out_warn.is_file())
        self.assertGreaterEqual(out_warn.stat().st_size, 800_000)

        # 继续扩大到底图自身超 1 MB，再跑 --diff 时应明确指出是底图本身超限而非建议分图。
        self.write("lib/contact_detail.dart", "class ContactDetail {\n  void loadStatus() { /* big */ }\n}\n")
        design["modules"][-1]["groups"].extend([{
            "name": f"超限分组{i}",
            "role": pad,
            "features": [{"name": f"功能{j}", "role": pad} for j in range(10)],
            "entries": {"lib/contact_detail.dart": ["ContactDetail.loadStatus"]},
        } for i in range(30)])
        self.write("docs/code-map/modules.json", json.dumps(design, ensure_ascii=False))
        out_over = self.root.parent / "over.html"
        out_over.unlink(missing_ok=True)
        over = subprocess.run(
            [sys.executable, "-I", str(RENDER), str(out_over), "--diff", "-"],
            cwd=self.root, text=True,
            input=json.dumps({"changes": [{"feature": ["联系人", "联系人详情", "详情状态"], "files": ["lib/contact_detail.dart"]}]}),
            capture_output=True, check=False,
        )
        self.assertNotEqual(over.returncode, 0)
        self.assertIn("base map itself", over.stderr)

        # 总览模式（无 --diff）底图自身超 1 MB 时，也应报底图超限，不能误导为 split diff by feature。
        out_over_overview = self.root.parent / "over-overview.html"
        out_over_overview.unlink(missing_ok=True)
        over_ov = subprocess.run(
            [sys.executable, "-I", str(RENDER), str(out_over_overview)],
            cwd=self.root, text=True, capture_output=True, check=False,
        )
        self.assertNotEqual(over_ov.returncode, 0)
        self.assertIn("base map itself", over_ov.stderr)
        self.assertNotIn("split diff by feature", over_ov.stderr)


if __name__ == "__main__":
    unittest.main()
