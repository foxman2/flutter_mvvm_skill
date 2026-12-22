---
name: code-map
description: Code Map。跨项目查看结构、按功能定位代码、维护模块地图。在功能开发、界面修改、修 Bug、重构精简、架构讲解和改动审查时主动使用，在对话里展示相关功能块、修改位置和实际影响。纯 Git 操作或单独运行命令无需触发。
---

# Code Map

让用户看清功能放在哪里、这次改了什么、还要验证什么。沿用用户的业务名称和项目约定。遵守原有修改确认、设备和测试规则。查看、排查和审查保持只读。

## 看结构

- 看全图先尝试下方缓存。命中直接展示。否则从当前工作树的 `docs/code-map/modules.json` 读取模块、职责、顺序和关键入口。找具体功能只读对应分支，用名称或别名定位，再查源码。没有地图时从项目入口和调用关系画局部图，说明范围。
- 一张画布逐层展开模块、功能、实现与底层依赖，支持返回和跳转到关联模块。默认只展开需要的部分。多模块优先按 `visualize` 规范直接在对话展示，环境不支持时用简短框图。小改动一句“原来 → 现在”即可。用户指定形式优先。

## 看改动

1. **改前** 记录起点和已有改动。用相关功能块说明现状、涉及文件、预期行为、能复用或删除的逻辑。按适用规则等待确认，已有授权直接继续。
2. **开发中** 遇到遗漏路径、范围扩大或方案变化时，在进度里更新相关块并说明原因。越出授权范围按原规则处理。
3. **改后或审查** 用实际差异核对方案。指定提交逐个与父版本比较。先按文件找候选，再按变动的声明、具体分支和真实调用方归属。查清旧逻辑是否仍可到达。按[核对依据](references/evidence.md)检查误报和遗漏。

在原位置标出 🟢 新增、🟠 修改、🔴 删除、🟡 可能影响。只显示有证据的项。可能影响用虚线并写明原因，无法归属的变动列为待核实。同文件、导入或设计关联都不足以证明功能变化。区分源码推断、测试和设备验证。改界面优先展示同条件的真实前后截图，无法实测时标明。审核先给实际问题。

## 保持更新

每个项目只维护一份[共享设计](references/evidence.md#共享设计)。切分支或换电脑时按它恢复结构，禁止根据缓存重新划分模块。

开发开始前只看相关功能。**在[开发收尾](references/evidence.md#开发收尾)时更新地图**，复用本次审查的差异与源码，补查上次核对后已合入本地的变化，包括他人提交。单独查看、排查、审查或回放不写地图和进度。重大架构调整先确认，缺少授权时列出待更新项。

## 复用完整画布

仅缓存核验过的当前工作树总览。历史对比、临时高亮和计时只放在当次展示中。画布使用 `.code-map/canvas.html` 和 `.code-map/cache/index.json`，与补图进度独立。删除缓存后可重建。无后台任务。项目根目录需已忽略 `/.code-map/`，共享设计须能纳入 Git。非 Git 项目或无法校验时直接按设计和源码查看。

在项目根目录运行下方命令，`OUT` 为本轮对话可用的全新绝对路径。命中只展示已信任的本地副本，不执行项目脚本。未命中或异常时按需重建，禁止沿用旧结果。只读时不写项目。获准更新且准备生成完整总览时，先记下 MISS 的指纹。核对画布与源码后，以 `OUT` 指向新片段、`SAVE` 设为该指纹再运行，输入改变就重新核对。计时区分缓存耗时与实际显示耗时。

<!-- code-map-canvas -->
```sh
python3 -I - "$OUT" "${SAVE:-}" <<'PY'
import hashlib, json, os, subprocess, sys
from pathlib import Path
def git(*args):
    try:
        return subprocess.check_output(['git', *args])
    except subprocess.CalledProcessError:
        raise SystemExit('MISS')
def sha(b):
    return hashlib.sha256(b).hexdigest()
def check(ok):
    if not ok:
        raise SystemExit('MISS')
out, save = Path(sys.argv[1]), sys.argv[2]
db, design = Path('.code-map'), Path('docs/code-map/modules.json')
view, index = db/'canvas.html', db/'cache/index.json'
check(out.is_absolute() and design.is_file() and not git('ls-files','--',str(db)))
check(not any(p.is_symlink() for p in (db,view,index.parent,index,design,*design.parents,out)))
check(set(git('check-ignore','--no-index','--',str(view),str(index),str(design)).splitlines()) == {bytes(view),bytes(index)})
spec = design.read_bytes()
scope = json.loads(spec)['scope']
check(isinstance(scope,list) and scope and all(p and not Path(p).is_absolute() and '..' not in Path(p).parts for p in scope))
files = git('--literal-pathspecs','ls-files','-z','--cached','--others','--exclude-standard','--',*scope)
rev = git('rev-parse','--verify','HEAD').strip()
h = hashlib.sha256(b'code-map-v2'+rev+sha(spec).encode())
for name in sorted(set(files.split(b'\0'))):
    if not name or name.startswith(b'.code-map/'):
        continue
    p = Path(os.fsdecode(name))
    if p.is_file() and not p.is_symlink():
        digest = hashlib.sha256()
        with p.open('rb') as f:
            for block in iter(lambda: f.read(1048576), b''):
                digest.update(block)
        h.update(name+b'\0'+digest.digest())
key = h.hexdigest()
def manifest(data):
    return json.dumps({'input':key,'canvas':sha(data)},sort_keys=True).encode()
if save not in ('','0'):
    check(save == key and out.is_file() and not out.resolve().is_relative_to(db.resolve()))
    data = out.read_bytes()
    check(0 < len(data) < 1000000 and b'<div' in data and b'<script' in data)
    index.parent.mkdir(parents=True, exist_ok=True)
    for path, blob in [(view,data),(index,manifest(data))]:
        tmp = path.with_suffix('.'+str(os.getpid())+'.tmp')
        with tmp.open('xb') as f:
            f.write(blob)
        tmp.replace(path)
    print('SAVED',rev[:7].decode())
else:
    data = view.read_bytes() if view.is_file() else b''
    if not data or not index.is_file() or index.read_bytes() != manifest(data):
        raise SystemExit('MISS '+key)
    with out.open('xb') as f:
        f.write(data)
    print('HIT',rev[:7].decode(),out)
PY
```
