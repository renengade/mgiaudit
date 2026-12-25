# MGI Audit WPS 表格加载项

最小可用版：在 WPS 表格（Windows）中对当前 `.xlsx` / `.xls` 工作簿执行数据脱敏，并按脱敏记录还原为新文件。脱敏算法、vault、密钥和还原全部复用本机 mgiaudit 服务，插件只负责读取当前工作簿、展示策略和打开结果。

## 安装

先启动 mgiaudit 桌面版（后台守护进程），然后在项目根目录执行：

```bash
.venv/bin/python scripts/install_wps_addon.py
```

脚本会：

- 把 `wps-addon/` 复制到 `%APPDATA%\kingsoft\wps\jsaddons\mgiaudit_0.1.0\`
- 在 `%APPDATA%\kingsoft\wps\jsaddons\publish.xml` 中添加/更新 `mgiaudit`（`type="et"`）条目，保留其它加载项

安装后**完全退出 WPS 表格并重新打开**。顶部会出现 `MGI Audit` 选项卡，包含“数据脱敏”和“数据还原”两个按钮。

`--appdata` 可手动指定 `%APPDATA%` 路径（WSL 下自动探测失败时使用）。

## 使用

1. 在 WPS 表格中打开并保存 `.xlsx` 或 `.xls` 工作簿。
2. 点击 `MGI Audit` → `数据脱敏` → `读取当前工作簿`。
3. 确认各工作表的列策略（默认策略与桌面版一致：文本→Token、日期→日期平移、数值→保持原样），可只勾选部分工作表或调整列策略。
4. 点击 `生成脱敏副本`：结果由本地服务写入 mgiaudit 工作区（通常就是当前工作区目录，例如 `D:\Desktop\test`；自动避开重名），插件直接在 WPS 中打开，原文件不修改。每次脱敏都会在本地服务中生成一条还原记录。
5. 点击 `MGI Audit` → `数据还原`，选择一条脱敏记录点击 `还原为新文件`：还原文件由本地服务写入工作区并打开。若工作区是 WSL 内部路径、Windows 端不可见，插件会回退为把文件写到当前工作簿同目录（或用户主目录）。

## 连接与排查

- 插件自动读取 `%APPDATA%\mgiaudit-desktop\daemon.json` 中的 `url` 和 `wps_token`，并通过 `X-MGI-WPS-Token` 请求头调用本机服务。
- 本地服务只接受不带 `Origin` 的本机请求，或携带正确 `wps_token` 的 WPS 请求；没有令牌的浏览器跨域请求会被拒绝。
- 若显示“未连接”：确认 mgiaudit 桌面版守护进程已启动；点击“刷新连接”；必要时在“本地服务连接设置”中手动填写 `daemon.json` 的 `url` 和 `wps_token`。
- 若 `MGI Audit` 选项卡未出现：确认已完全退出所有 WPS 进程再重开；检查 `%APPDATA%\kingsoft\wps\jsaddons\publish.xml` 与 `mgiaudit_0.1.0\` 是否存在；也可在 WPS 的“工具 → WPS 加载项”中查看启用状态。
- 本版本仅支持 `.xlsx` / `.xls` 表格；`.xls` 会先由后端转换为 `.xlsx`（公式与部分格式沿用既有转换限制）。Word/PDF 不在本版本范围。
