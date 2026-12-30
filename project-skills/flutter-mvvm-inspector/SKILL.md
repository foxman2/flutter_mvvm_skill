---
name: flutter-mvvm-inspector
description: >-
  启动和管理当前 Flutter MVVM 项目的调试实例，执行热重载、热重启、日志和网络检查，定位选中 Widget。不接管外部进程，不接受 VM Service URI。
---

# Flutter 调试与 Inspector

只操作 helper 管理的当前项目实例。在 Flutter 项目根目录运行：

```bash
RUNTIME=".agents/skills/flutter-mvvm-inspector/scripts/flutter_runtime.py"
```

## 启动调试

启动或复用前，先运行 `python3 "$RUNTIME" status`。已知目标设备 ID 时只查状态。未知时，将这次状态查询与 `flutter devices` 并行执行，拿到两项结果后再决定是否启动。

用户要求模拟器时，选明确标记为 `simulator` 的设备，不用 `ios` 这样的泛化名称。

| status | 下一步 |
|---|---|
| `not_started` / `stopped` | 确认设备 ID 后执行一次 `python3 "$RUNTIME" start -- -d <device-id> -t lib/main.dart`。 |
| `running` | VM Service 可访问。已有实例符合目标时直接复用。无法确认设备时如实说明，不声称已切换设备。 |
| `starting` | 等待当前启动完成，不重复启动。 |
| `unreachable` | 排查现有实例的连接，不另起实例。 |

- 仅在 `not_started` 或 `stopped` 时新建实例。`start` 会复用已有受管进程，只有新建时 `-d` 才生效。`status` 本身无法确认设备 ID。
- `start` 会等待 VM Service，iOS 冷构建可能很久没有输出。只有退出码为 0 且输出 `running` 才算本次启动连接就绪。
- 旧日志或进程存活不能证明连接就绪。`running` 也不能证明模拟器窗口已在桌面前台。

## 其他调试命令

热重载、热重启、查看日志等操作直接执行所需命令，无需额外查询 `status`。

| 目标 | 命令 |
|---|---|
| 热重载，保留页面状态 | `python3 "$RUNTIME" reload` |
| 热重启，重置应用状态 | `python3 "$RUNTIME" restart` |
| 查看状态 | `python3 "$RUNTIME" status` |
| 查看日志 | `python3 "$RUNTIME" logs --lines 200` |
| 查看异常 | `python3 "$RUNTIME" errors --lines 400` |
| 清空并开启网络记录 | `python3 "$RUNTIME" network-start` |
| 读取网络记录 | `python3 "$RUNTIME" network-logs --limit 100` |
| 定位选中 Widget | `python3 "$RUNTIME" selected-summary` |
| 打开已连接的 DevTools | `python3 "$RUNTIME" devtools` |
| 停止实例 | `python3 "$RUNTIME" stop` |

## 操作规则

- 不加固定延时或持续轮询。不预先扫描进程、端口或连接地址，不读取 helper 原始状态文件。
- 不接管其他 Flutter 进程，不接受用户提供的 VM Service URI。
- localhost 不可达时，取得所需权限后重试同一命令。不要把失败的 `reload` 或 `restart` 换成 `start`。
- `start` 和 `restart` 会尝试开启 DevTools Network。网络记录失败会输出 warning，但启动或重启仍可能成功；需要网络检查时，等应用就绪后再运行 `network-start`。
- `restart` 清空并重开网络记录，`reload` 保留记录。只有需要丢弃旧请求时才运行 `network-start`。
- 网络日志含完整 URI、headers、cookies 和 body。除非用户明确要求，不保存到文件或发送到外部。

## 定位 Widget

- 每次都重新运行 `selected-summary`，只用本次返回的 `creationLocation`。没有选中项时，请用户重新选择。
