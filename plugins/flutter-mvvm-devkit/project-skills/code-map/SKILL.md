---
name: code-map
description: Code Map。讲解架构、审查改动，或修改代码、界面、配置与部署（免图白名单除外）时必须使用。按需精准定位源码、按红线维护模块地图、按模块对照修改前后行为并展示关键代码与完整 Git Diff。
---

# Code Map

沿用用户业务名称与项目约定；所有结论必须基于真实源码和 Git 差异，不臆测影响、不混入他人改动、不伪造行号。常规开发只需读本文件；仅在修改地图结构、补录历史或处理复杂基线时再读 [references/evidence.md](references/evidence.md)。

## 查结构与定位

- **按需查图**：找具体功能、反查文件归属或核对调用流程时运行 `assist.py query`，**不直接通读整份 `docs/code-map/modules.json`**：
  ```sh
  python3 -I "$SKILL_DIR/scripts/assist.py" query "功能名或别名" [--path "模块/分组/功能"] [--file 相对路径[:行号]] [--symbol 符号] [--flows]
  ```
- **重名与复用**：命中多个重名节点或高扇出文件时仅作候选，须回源码确认，禁止自动归属。同任务已确认路径在地图、分支、范围未变时直接复用；无法确认一致时重查。脚本不可用或未命中时回退源码搜索。
- **项目总览**：看完整结构时用下方[固定画布](#固定画布)展示 `docs/code-map/modules.json`，环境不支持内嵌时用简短框图。

## 看改动（触发、防重与白名单）

1. **计划阶段**：默认用简短文字说明现状、涉及模块/文件和预期行为；仅用户要求或跨多模块大型架构改造时才画计划图（不虚构增删行）。
2. **连续开发防重**：连续修改、测试、调整期间不重复绘图，在**同一交付阶段收尾统一生成 1 次**改动视图（用户要求看中间态时立即生成）。后续复审或提交核对若代码差异未变，复用业务说明和证据，只刷新基线与验证状态；无法确认一致时重新生成。
3. **免图白名单（严禁按文件数/行数免图）**：仅以下 4 类免图——① 纯文档；② 仅改版本号/构建号（只改版本声明行或构建号文件，混入依赖、配置或代码改动即出图）；③ 自动化格式化且可客观确认无逻辑/文案/配置变化的纯格式化（无法确认即出图）；④ 用户明确要求免图。**纯锁文件同步与纯测试代码默认出图**。

## 生成改动视图

标记仅两种：🔴 实际改动；🟡 经调用关系核实可能受影响（不传 `files`，同文件/导入/设计关联不构成证据）。区分源码推断、测试和设备验证。

1. **生成骨架与锚点体检**：
   ```sh
   python3 -I "$SKILL_DIR/scripts/assist.py" diff-prep [--base 提交] [--head 提交] [--files 路径...]
   ```
   一次拿到工作区三态清单、hunk 编号与合法 `old`/`new` 行号闭区间、按行号邻近排序的候选 `feature`（含现有 `role` 与关联流程）、改动文件的锚点体检及标准 JSON 骨架。
2. **填业务解释并批量校验渲染**：在标准骨架中填写简明 `summary`、独立变化 `points`（同场景对照 `before`/`after`，忌空泛描述）与有依据的 `impacts`，运行 `assist.py render`（批量吐出全部错误与合法行号，通过后透传 `render.py`）：
   ```sh
   python3 -I "$SKILL_DIR/scripts/assist.py" render "$OUT" --diff - <<'JSON'
   {
     "changes": [{
       "feature": ["任务管理", "排程", "保存"],
       "summary": "改期检查从编辑时移到保存时，未通过则停止提交。",
       "files": ["src/editor", "src/submit", {"path": "tests/schedule", "label": "回归测试"}],
       "points": [{
         "name": "检查时机", "icon": "clock-3",
         "before": "编辑日期时自动检查", "after": "点保存并通过本地校验后才检查",
         "evidence": [
           {"path": "src/editor", "label": "编辑 · editDate()", "key": {"old": [[15, 15]]}},
           {"path": "src/submit", "label": "保存 · save()", "key": {"new": [[41, 42]]}, "highlight": "checkSchedule"}
         ]
       }]
     }],
     "impacts": [{"feature": ["任务管理", "排程", "批量改期"], "reason": "批量改期也调用 save()，提交前会多一次改期检查。"}]
   }
   JSON
   ```
   - `changes` 与 `impacts` 同功能只写一次；`feature` 到叶子且省略项目名，未入图用 `"title"` 挂「本次改动」。
   - 默认比较 `HEAD` 与工作区；顶层 `"head"` 比较该提交与第一父提交，另选起点传 `"base"`。同文件混有无关改动时用 `"hunks":[2,4]` 圈选；改名分列旧、新路径。
   - 每个改动点至少 1 段 `evidence`，`key.old`/`key.new` 闭区间端点须为已选差异行，不传源码正文。改动视图不读写画布缓存，不向 `modules.json` 写临时数据。
   - 渲染成功后，按[固定画布](#固定画布)在最终回复中内嵌改动视图，不用普通文件链接代替。环境不支持内嵌时，给出文字对照和文件行号。
3. **失败回退与容量限制**：
   - `assist.py` 不可用 → 回退 `git diff --no-renames -U1 --inter-hunk-context=0` 与直调 `render.py --diff -`。
   - 校验失败 → 按批量报错一次修正，重试上限 1 次；复杂混合 hunk 回退手写精确 `key`，禁止扩大范围掩盖失败。
   - 二进制、无可信基线或超 1 MB 上限（原始画布 ≥800,000 字节预警；≥1,000,000 字节禁止截断或裁剪功能树：差异过大按功能分图，底图自身超限直报容量问题）→ 停止重试，明示原因并输出文字对照与文件/行号证据，严禁拿过期画布代替。

## 保持更新（三条红线）

仅当本次修改满足以下任一条件时，收尾同步更新 `docs/code-map/modules.json`（格式细则见 [references/evidence.md](references/evidence.md)）：

1. `diff-prep` 检出已有源码定位或锚点失效；
2. 功能结构、职责、入口路径或关键符号发生变化；
3. 现有 `role` 或 `flows` 对业务行为的描述因本次修改而变得错误（允许简略，不保留已知错误）。

普通内部实现微调且未触及上述 3 条时，不改 `modules.json`。查看、排查、审查或回放不写地图和进度；无写入授权时列出待更新项。

## 固定画布

**Codex 对话**支持内嵌时，总览和改动视图都按 `visualize` 规范展示。

1. 优先使用可写根目录中列出的当前对话可视化目录。未列出时用任务提供的 `work/`，两者都没有时用项目下的 `artifacts/code-map/`。
2. 展示目录在项目外时，直接将 `OUT` 设为其中的新文件。在项目内时，仍用项目外的全新绝对路径渲染，成功后再原样复制到展示目录，按需建目录，不覆盖已有文件，不纳入 Git。
3. 最终回复单独一行引用**展示目录中的文件绝对路径**，不用中间路径。仅在用户要求导出时另存独立页面。

总览与改动视图统一由 [render.py](scripts/render.py) 按 [canvas.html](templates/canvas.html) 渲染（`OUT` 为项目外全新绝对路径）：

```sh
python3 -I "$SKILL_DIR/scripts/render.py" "$OUT"
```

- `HIT` 复用缓存，`MISS` 已按源码重建；仅获准更新缓存时追加 `--cache`（写 `.code-map/canvas.html` 与 `.code-map/cache/index.json`）；清缓存只删这两项，保留 `.code-map/cache/reviewed`。
- **Antigravity**：在 `render.py` 或 `assist.py render` 末尾加 `--antigravity`，按 [antigravity.html](templates/antigravity.html) 包入最小 HTML 宿主壳（容量仍按原始画布字节数计），写入制品目录后用 `<agent-embed>` 内嵌展示并附制品链接。
