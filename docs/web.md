# Web 版部署

Web 版把管理界面放进浏览器，后端仍由 Python 守护进程承担脱敏、vault、会话和 MCP 数据面；Agent 继续使用 `sdk-bridge` 内嵌的 `@opencode/sdk`。客户端无需安装任何软件，浏览器直接访问即可。

推荐拓扑：

```text
浏览器 ──HTTPS──▶ Caddy / 企业反代 ──▶ app 容器（Python 守护进程 + Node SDK）
                                             │
                                             ├─ /data      配置 / 密钥 / 会话 / 审计 / OpenCode SQLite
                                             ├─ /workspace 上传文件与脱敏 / 还原产物
                                             └─ sandbox 容器（无网络、无密钥，仅共享作业与沙盒工作区卷）
```

## 快速启动

终端一键部署（需要已安装并启动 Docker Desktop 或 Docker Engine + Compose v2）：

```powershell
# Windows PowerShell
irm https://cdn.jsdelivr.net/gh/renengade/mgiaudit@83e12b5/scripts/install.ps1 | iex
```

```bash
# Linux / macOS
curl -fsSL https://cdn.jsdelivr.net/gh/renengade/mgiaudit@83e12b5/scripts/install.sh | sh
```

脚本默认安装到 `~/.mgiaudit-install`（Windows 为 `%USERPROFILE%\.mgiaudit-install`），保留已有 `.env`，拉取 `ghcr.io/renengade/mgiaudit:latest`、启动并等待健康检查；可用 `MGIAUDIT_INSTALL_DIR` 修改安装目录，`MGIAUDIT_REF` 指定分支或标签。镜像由 `.github/workflows/publish-image.yml` 在 `main` 分支和版本标签推送时发布到 GitHub Container Registry。

也可以在当前仓库手动启动：

```bash
cp .env.example .env
docker compose up -d --build
```

不想用 Docker 时，可在 Linux / WSL / macOS 本地直接用 `mgiaudit web` 启动同一套 Web 工作台，用 `mgiaudit update` 更新代码与依赖（步骤见根目录 README「本地 CLI 方式」）。

打开 `http://<服务器地址>:8080`，个人模式直接进入工作台，不再显示登录页。需要把服务暴露给多人或不可信网络时，再启用可选认证：

```bash
# .env
MGIAUDIT_WEB_AUTH=1
MGIAUDIT_WEB_PASSWORD=<建议使用 openssl rand -base64 24 生成>
```

- 浏览器端文件、脱敏、文档、还原、会话、策略、审计与设置都在同一套 Web 工作台里。
- Agent 输入框支持 `/` 命令菜单（`/mask`、`/restore`、`/help`、`/skill`、`/compact` 等）与 `@` 工作区文件引用；多个会话可同时后台运行并分别停止/切换。
- 设置 → 偏好设置可开关 Agent 工具调用、思考过程以及消息中的工具/思考轨迹展示；思考强度可在设置或输入框选择。
- `app` 容器不直接暴露端口，只有 `proxy`（Caddy）发布 `MGIAUDIT_HTTP_PORT`。
- `sandbox` 容器使用 `network_mode: none`，不挂载 `/data`，只挂载作业卷与会话沙盒工作区卷。
- Agent 生成的 pandas 代码与 shell 命令通过共享作业卷交给 `sandbox` 容器执行，资源受 `MGIAUDIT_SANDBOX_MEM` / `MGIAUDIT_SANDBOX_CPUS` / `pids_limit` 限制；AppContainer 仅用于 Windows 本地后端，服务端部署不需要它。

## 生产安全建议

1. **必须终止 HTTPS**：默认 Caddy 配置监听容器内 `:8080` 明文 HTTP，方便放在公司 TLS 反向代理后面或做内网 PoC。生产请在 Caddy 或企业网关配置证书，并通过 `MGIAUDIT_WEB_COOKIE_SECURE=1`（或 `X-Forwarded-Proto: https`）启用 Secure Cookie。
2. **单实例是单用户边界**：当前守护进程的 `settings`、工作区、会话和审批为单实例状态。需要多人使用时，推荐每个用户一个独立 stack（独立 volumes 与密码，由 SSO/反代路由），不要在同一个容器里共享一个工作区。要做共享多租户需把状态按用户隔离后再部署。
3. **访问控制**：默认按个人使用场景直接打开（无登录页）。共享/公网部署可设置 `MGIAUDIT_WEB_AUTH=1` 并同时配置 `MGIAUDIT_WEB_PASSWORD` 或 `MGIAUDIT_WEB_TOKEN`（保留 `/api/auth/login` 接口、登录页与签名 Cookie；也可由 Caddy 前叠加 oauth2-proxy、Authelia 或网关 SSO 控制入口）。若启用认证但未配置密码/Token，服务会拒绝访问而不是放行。
4. **公网/跨域代理**：若浏览器访问的域名与容器内 Host 不一致，设置 `MGIAUDIT_WEB_PUBLIC_ORIGIN=https://audit.example.com`。
5. **LLM 出口**：`app` 容器需要访问所配置的 LLM Base URL。已加入名为 `egress` 的网络用于出站；建议在宿主机防火墙只允许该容器访问模型域名，不要放开其他出站。`sandbox` 容器完全无网络。
6. **不要挂载 Docker socket 到 app 容器**。当前 compose 不使用 Docker socket，只通过受限作业卷与 sandbox 通信。
7. **密钥与备份**：`mgiaudit-data` 卷包含主密钥、加密 vault、会话和 OpenCode SQLite；`mgiaudit-workspace` 包含业务文件。按公司要求加密备份，限制宿主机访问权限。
8. **桌面专属接口**：Web 模式下 `/api/shutdown` 与 `/api/workspace/reveal` 已禁用；工作区默认使用 `MGIAUDIT_WEB_WORKSPACE=/workspace`，但可在「设置 → 通用设置 → 工作区目录」或 `/workspace <目录>` 中修改（容器部署时请选择已挂载卷内的路径以持久化文件）。

## OCR 支持

发布的 `latest` 镜像和默认本地构建都启用 OCR（`INSTALL_OCR=true`），内置 `rapidocr` + `onnxruntime`，并创建 `/app/.ocr-venv/bin/python` 入口供现有 `doc_ocr` 发现；扫描版 PDF 无需额外配置即可识别。

如果只需要更小的无 OCR 本地镜像，可在 `.env` 设置 `INSTALL_OCR=false` 后重新构建：

```bash
docker compose build app
docker compose up -d
```

## 反向代理与 WPS

- Web 工作台提供浏览器文件上传/下载，已覆盖表格、Word、PDF 的脱敏与还原，不依赖 WPS。
- 如仍需 WPS 加载项，需要把它从“本地 daemon 地址 + `wps_token`”改为指向 Web 服务地址并走登录态；现有 WPS 插件默认面向本地桌面服务，未在 Web 模式下自动配置。

## 升级与排障

```bash
docker compose pull      # 使用镜像仓库时
docker compose build
docker compose up -d
docker compose logs -f app sandbox
```

- 健康检查：`GET /api/health`（公开，仅返回运行状态与版本）。
- Agent 工具回调通过每进程随机的 `X-MGI-MCP-Token` 绕过浏览器登录（启用可选认证时），只对 `/api/mcp/tool` 生效；外部请求不能使用该令牌访问其他接口。
- 如果上传大文件或 Agent 响应报 413/超时，检查前置代理的 body 大小限制与读写超时；`Caddyfile` 已为反代设置 30 分钟读写超时。

## 环境变量

| 变量 | 说明 |
|---|---|
| `MGIAUDIT_WEB_AUTH` | 设为 `1` 时启用可选密码/Token 认证（个人模式默认关闭） |
| `MGIAUDIT_WEB_PASSWORD` | 启用认证时使用的密码 |
| `MGIAUDIT_WEB_TOKEN` | 启用认证时使用的 API Bearer Token，同时可作为登录口令 |
| `MGIAUDIT_WEB_ALLOWED_HOSTS` | 额外允许的 Host 列表（逗号分隔）；防止 DNS rebinding |
| `MGIAUDIT_WEB_PUBLIC_ORIGIN` | 浏览器实际访问的完整 Origin，例如 `https://audit.example.com` |
| `MGIAUDIT_WEB_COOKIE_SECURE` | `1` 强制 Secure Cookie；反向代理传入 `X-Forwarded-Proto: https` 也会自动启用 |
| `MGIAUDIT_WEB_AUTH_DISABLED` | `1` 关闭应用登录（仅在上游 SSO/隔离网络保护时使用） |
| `MGIAUDIT_HTTP_PORT` | Caddy 暴露到宿主机的端口，默认 `8080` |
| `MGIAUDIT_SANDBOX_MEM` / `MGIAUDIT_SANDBOX_CPUS` | sandbox 容器资源限制 |
| `INSTALL_OCR` | 构建参数，默认 `true` 安装 OCR 依赖；发布镜像固定为 `true` |
| `MGIAUDIT_WEB_SECRET` | 可选固定 Cookie 签名密钥；未设置时保存在 `/data/web_secret` |
