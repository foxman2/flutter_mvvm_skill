# Flutter MVVM DevKit

`flutter-mvvm-devkit` 是团队内部 Codex 插件，用于快速创建 Flutter MVVM 项目。
插件全局只暴露 `flutter-mvvm-template`。生成的项目将技能放在 `.agents/skills/`，Codex 和 Antigravity 都能从这里读取。

## 快速安装

```bash
/Applications/ChatGPT.app/Contents/Resources/codex plugin marketplace add https://github.com/foxman2/flutter_mvvm_skill.git --ref main
/Applications/ChatGPT.app/Contents/Resources/codex plugin add flutter-mvvm-devkit@team-internal
```

安装后新开一个 Codex 线程。

## 3 分钟上手

```text
Use $flutter-mvvm-template to create a Flutter MVVM app.
```

或直接运行：

```bash
python3 skills/flutter-mvvm-template/scripts/flutter_mvvm.py create --app-name "My App" --package-name com.example.myapp
```

新项目包含以下文件和目录

- `AGENTS.md`（开发期重构约定，上线前删除该条约定）
- `.agents/skills/`（项目内技能）

常用项目内技能：`$code-quality`、`$code-map`、`$flutter-mvvm-pm-ui`、`$flutter-mvvm-feature-dev`、`$flutter-mvvm-api-dev`、`$flutter-mvvm-mock-api-dev`、`$flutter-mvvm-inspector`。

### Code Map

新项目在开发和审查时主动使用 `$code-map`。也可以直接问「用 $code-map 看首页各个入口」或「这次改动影响哪些功能」。
`docs/code-map/modules.json` 随项目提交。首次保存画布或进度前，在项目根目录的 `.gitignore` 中追加 `/.code-map/`，缓存仅保留在本机。

## 升级

### 插件本体

```bash
/Applications/ChatGPT.app/Contents/Resources/codex plugin marketplace upgrade
/Applications/ChatGPT.app/Contents/Resources/codex plugin add flutter-mvvm-devkit@team-internal
```

### 已有项目的技能

升级插件不会改动已有项目。需要更新技能时，可以让 AI 对比本仓库的 `project-skills/` 和项目的 `.agents/skills/`，按差异合并，保留项目专属规则、测试和自建技能。

旧项目若仍使用 `.codex/skills/`，迁移时一并移动 `shared-references/`，检查技能内的脚本路径和相对链接。

## 维护者

开发 skills 共用的文件职责与依赖规范维护在 `project-skills/shared-references/architecture-responsibilities.md`。
生成器将公共目录复制到 `.agents/skills/shared-references/`，供各技能通过相对路径引用。

```bash
python3 scripts/sync_marketplace_plugin.py
python3 -m unittest discover -s tests -v
python3 -m unittest discover -s project-skills/flutter-mvvm-inspector/tests -v
git tag v0.5.1 && git push origin main v0.5.1
```

完整模板契约验收需要本机安装 Flutter；没有 Flutter 时 Python 测试会明确跳过该集成用例。发布前必须在有 Flutter 的环境运行并通过。

发布新版本只需更新源码中的插件版本、同步插件镜像并推送 tag。
