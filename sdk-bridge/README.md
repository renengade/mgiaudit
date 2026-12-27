# sdk-bridge

进程内嵌 [`@opencode/sdk`](https://opencode.ai/docs/build/sdk/) 的 mgiaudit Agent 宿主。

- `host.mjs`：Node 进程内调用 `OpenCode.create()`，通过 stdin/stdout 行分隔 JSON-RPC 向 Python 守护进程提供 `create_session` / `get_session` / `delete_session` / `send_prompt` / `wait_session` / `interrupt_session` / `fetch_messages` 等方法。
- 不使用 `opencode` CLI、`opencode serve` 子进程或回环 HTTP 监听；OpenCode Agent 循环、会话、事件与工具调用都是官方 SDK 实现。
- Python 守护进程通过 `src/mgiaudit/desktop/opencode_bridge.py` 管理此进程；MCP 工具（`mgiaudit_*`）仍由本地 Python 提供，原始文件不离开本机。

## 安装

需要 Node.js ≥ 22：

```bash
cd sdk-bridge
npm install
```

`node_modules/` 已加入 `.gitignore`。可用 `MGIAUDIT_NODE_BIN` 指定 `node` 路径（Windows 同样适用）。

## 运行预览

首次调用 `/api/agent/run`（非 mock）时由守护进程自动启动，Python 进程退出/关闭时一并回收；配置、MCP 工具或 API Key 变化时自动重启宿主。
