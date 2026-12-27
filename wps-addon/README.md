# MGI Audit WPS 加载项（表格 / Word / PDF）

在 WPS（Windows）中通过本地加载项对表格、Word、PDF 执行本地脱敏与还原；脱敏算法、vault、密钥和还原全部复用本机 mgiaudit 后台服务，插件只负责选择文件、展示字段/策略和打开结果。

插件注册在 WPS 表格和 WPS 文字中（`publish.xml` 写入 `mgiaudit`/`et` 与 `mgiaudit_wps`/`wps`）；任务窗格顶部提供 **表格 / Word / PDF** 三个页签，PDF 也通过页签选择文件处理（WPS PDF 不支持加载项）。

支持范围：

- 表格：脱敏 `.xlsx` / `.xls`；修改后文件还原仅 `.xlsx`（需手动选择修改文件 C 和对应脱敏副本 B）
- Word：脱敏与还原 `.docx`（修改后文件需选择 C 与对应脱敏副本 B）；`.doc` 请先另存为 `.docx`
- PDF：脱敏与还原 `.pdf`（扫描页自动 OCR；修改后文件需选择 C 与对应脱敏副本 B）

## 环境要求

- Windows 10/11 + WPS Office（表格 / 文字，支持 WPS 加载项，建议 12.1 及以上）
- **WSL 后端（推荐）**：WSL Ubuntu 中已有本项目目录，并已安装 `.venv` 依赖：
  ```bash
  cd /path/to/mgiaudit
  uv sync
  ```
- **Windows 原生后端（可选）**：项目放在 Windows 目录，并准备好 `.venv\Scripts\python.exe`
- WSL2 默认的 Windows ↔ WSL `localhost` 转发保持可用（无需额外改防火墙）

## 安装步骤

1. **保存所有 WPS 文档并完全退出 WPS**
   - 关闭所有 WPS 表格 / 文字 / PDF 窗口；
   - 确认任务管理器中没有残留的 `et.exe` / `wps.exe`，否则插件不会重新加载。

2. **在项目根目录执行安装脚本**

   WSL 环境：
   ```bash
   cd /path/to/mgiaudit
   .venv/bin/python scripts/install_wps_addon.py
   ```

   Windows 原生环境（PowerShell / cmd）：
   ```powershell
   cd <项目目录>
   .\.venv\Scripts\python.exe scripts\install_wps_addon.py
   ```

   可选参数：
   - `--appdata "<路径>"`：自动探测不到 `%APPDATA%` 时手动指定，如 `C:\Users\<用户>\AppData\Roaming`
   - `--no-autostart`：不写入当前用户登录自启项（需要自己启动后台服务时使用）

3. **安装脚本会做什么**
   - 把 `wps-addon/` 复制到：
     `%APPDATA%\kingsoft\wps\jsaddons\mgiaudit_0.1.0\`
   - 生成隐藏启动脚本：
     - `start-backend.vbs`
     - `start-backend.ps1`（按当前 WSL 发行版、项目绝对路径或 Windows Python 路径生成）
   - 在 `%APPDATA%\kingsoft\wps\jsaddons\publish.xml` 中添加/更新 `mgiaudit`（表格 `et`）与 `mgiaudit_wps`（文字 `wps`）条目，保留其它加载项
   - 写入当前用户登录自启项：
     `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\MGIAuditWpsBackend`
     登录 Windows 后隐藏运行启动脚本，按需拉起本地后台服务（无需管理员权限）
   - 若已有后台服务在运行，立即把当前 `url` / `wps_token` 写入 `ui\connection.js`

4. **重新打开 WPS 表格 / WPS 文字并确认加载**
   - 打开 WPS 表格或 WPS 文字，顶部应出现 **`MGI Audit`** 选项卡，含 **数据脱敏**、**数据还原** 两个按钮；任务窗格顶部可切换 **表格 / Word / PDF**。
   - 若未出现：检查 `%APPDATA%\kingsoft\wps\jsaddons\publish.xml` 和 `mgiaudit_0.1.0\` 是否存在；并可在 WPS 的“工具 → WPS 加载项”查看是否启用。

5. **首次打开任务窗格**
   - 正常情况下会自动连接本地后台服务，不需要先打开 mgiaudit 桌面版。
   - 若显示未连接，点击“刷新连接”会重新加载 `connection.js`，并等待登录自启的后台服务就绪（最多等待 30 秒）。

> 分发给其他用户：不要只复制插件目录；对方需要拿到项目（或后端运行环境）后在自己的机器上重新执行安装脚本。`start-backend.ps1` 里写入了本机 WSL 发行版和项目绝对路径，项目移动或换机器后请重新安装。

## 自动启动本地服务

- **登录自启**：安装脚本写入 `HKCU\...\Run\MGIAuditWpsBackend`，Windows 登录后由 `wscript.exe //B` 隐藏运行插件目录的 `start-backend.vbs` → `start-backend.ps1`。后台服务已在运行则只刷新连接信息；否则通过 WSL 执行 `mgiaudit-desktop --no-window` 启动。
- **不在 WPS 内启动外部程序**：为避免 WPS 每次打开时弹出“打开其他程序/文件”的安全警告，插件不再调用 `OAAssist.ShellExecute` 启动后台；由 Windows 登录自启负责拉起，任务窗格只等待并重新读取 `connection.js`。
- **连接文件同步**：后台 Python 服务每次启动都会把当前 `url` 和 `wps_token` 写入 `ui\connection.js`；任务窗格每次打开/刷新都会重新加载该文件，不再依赖 WPS 的 `FileSystem` 读取 AppData，服务重启换端口后也不会失效。
- **等待与重连**：任务窗格打开时若服务尚未就绪，会显示“未检测到本地服务，正在等待登录自启的后台服务就绪…”并轮询等待（最多 30 秒）。
- **日志**：`%APPDATA%\mgiaudit-desktop\wps-launcher.log`
- **手动启动/刷新连接**：
  ```powershell
  wscript.exe "%APPDATA%\kingsoft\wps\jsaddons\mgiaudit_0.1.0\start-backend.vbs"
  ```
- **停止后台服务**：
  ```bash
  cd /path/to/mgiaudit
  ./mgiaudit-desktop --quit
  ```
- 只有需要桌面界面或 LLM 对话时才需要启动 `mgiaudit` 桌面版；单纯在 WPS 里脱敏 / 还原不需要先打开桌面版。

## 使用

### 数据脱敏

#### 表格（Excel）

1. 在 WPS 表格中打开并保存 `.xlsx` 或 `.xls` 工作簿。
2. 点击 `MGI Audit` → `数据脱敏` → `读取当前工作簿`。
3. 确认各工作表的列策略（默认策略：文本→Token、日期→日期平移、数值→保持原样），可只勾选部分工作表或调整列策略。
4. 点击 `生成脱敏副本`：结果由本地服务写入 mgiaudit 工作区（通常与当前文件同目录，自动避开重名），并在 WPS 中打开；原文件不修改。每次脱敏都会生成一条可还原记录。脱敏副本只包含数据工作表，不再写入“脱敏策略 / 脱敏后结构”辅助表；策略元数据保存在本地运行记录与 vault 中，不影响还原。

#### Word / PDF

1. 在任务窗格顶部切换到 `Word` 或 `PDF` 页签。
2. 点击 `浏览选择文档…` 选择 `.docx` 或 `.pdf`（`.doc` 请先另存为 `.docx`；PDF 扫描页读取/脱敏会自动 OCR，可能较慢）。
3. 点击 `读取文档`，插件展示自动识别的候选字段（手机号/证件号/邮箱等）；勾选要脱敏的字段，为每个字段选择 `Token`（可逆）或 `▇ 打码`（不可逆），也可在下方输入自定义字段原文并点击 `添加字段`（区分大小写，需与原文完全一致）。
4. 点击 `生成脱敏文档`：结果写入 mgiaudit 工作区，原文档不修改；Token 字段可后续还原。

### 数据还原

点击 `MGI Audit` → `数据还原`，有两种方式：

1. **还原修改后的表格（Excel 页签）**
   - 点击 `浏览选择修改文件 C…`，选中修改/另存得到的文件 C（`.xlsx`）；再点击 `浏览选择脱敏副本 B…`，选中 C 所基于的脱敏副本 B（`.xlsx`）。无需先在 WPS 中打开，如已打开请先保存。
   - 两个路径框会显示完整路径，可核对或手动修改；页面不展示自动推荐的脱敏记录列表。
   - 点击 `还原 C 中的脱敏字段`。插件用所选 B 识别对应的本地 vault，只还原 C 中的 Token 与可逆数值/日期列；结果写入工作区并打开。
   - 若 C 未发现 Token（例如误选原件 A），或 B 与 C 的 Token 不匹配，插件会拒绝还原并提示；结果会提示仍未还原的 Token 数量（可能来自其它脱敏记录）以及存在歧义的列。

2. **还原修改后的 Word / PDF 文档（Word 或 PDF 页签）**
   - 切到对应页签，分别点击 `浏览选择修改文档 C…` 与 `浏览选择脱敏副本 B…`，选择同一格式的两个文件（C 为修改后的 `.docx` / `.pdf`，B 为对应的脱敏副本）。
   - 确认两个路径框后点击 `还原文档 C 中的脱敏字段`；插件按 B 对应的本地 vault 还原 C 中的 Token，结果写入工作区。
   - Word/PDF 只还原 Token；`▇ 打码` 字段为不可逆脱敏，无法还原；修改后的 PDF 需保留可搜索文本层才能按 Token 还原。

3. **整档还原某次脱敏副本**
   - 在“脱敏记录”列表中选择一条记录，点击 `还原为新文件`，直接还原完整副本 B；原脱敏文件不会被修改。

## 升级与卸载

### 升级

1. 完全退出 WPS；
2. 在项目根目录重新执行 `scripts/install_wps_addon.py`；
3. 重新打开 WPS。

项目目录或 WSL 发行版变化后，也需要重新执行安装脚本以更新 `start-backend.ps1`。

### 卸载

1. 完全退出 WPS；
2. 删除插件目录：
   `%APPDATA%\kingsoft\wps\jsaddons\mgiaudit_0.1.0\`
3. 从 `%APPDATA%\kingsoft\wps\jsaddons\publish.xml` 中删除 `name="mgiaudit"` 的 `<jsplugin>` 条目（保留其它加载项）；
4. 删除登录自启项（PowerShell）：
   ```powershell
   Remove-ItemProperty -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" -Name "MGIAuditWpsBackend" -ErrorAction SilentlyContinue
   ```
5. 可选停止后台服务：在项目目录执行 `./mgiaudit-desktop --quit`。

## 排查

- **提示“未连接”**：点击“刷新连接”会重新加载 `connection.js` 并等待后台服务就绪；仍失败时查看 `%APPDATA%\mgiaudit-desktop\wps-launcher.log`，或在“本地服务连接设置”中手动填写 `%APPDATA%\mgiaudit-desktop\daemon.json` 的 `url` 和 `wps_token`，也可手动运行 `wscript.exe "%APPDATA%\kingsoft\wps\jsaddons\mgiaudit_0.1.0\start-backend.vbs"`。
- **`MGI Audit` 选项卡未出现**：确认已完全退出所有 WPS 进程后重开；检查 `%APPDATA%\kingsoft\wps\jsaddons\publish.xml` 和 `mgiaudit_0.1.0\` 是否存在；可在 WPS“工具 → WPS 加载项”查看启用状态。
- **文件选择对话框无法弹出**：确认 WPS 表格/文字版本支持 `Application.FileDialog`；如果报“当前 WPS 版本不支持文件选择对话框”，请升级 WPS 或把版本截图反馈。
- **安全/部署限制**：插件通过 WPS `publish.xml` 本地加载，并使用当前用户注册表 `HKCU\...\Run` 自启，不需要管理员权限；若企业策略禁止 WPS 加载项或运行脚本，需要由管理员放行。
- **格式限制**：
  - 脱敏支持 `.xlsx` / `.xls`；`.xls` 由后端先转换为 `.xlsx`（公式与部分格式沿用既有转换限制）。
  - “还原修改后的表格”仅支持 `.xlsx`；`.xls` 请先另存为 `.xlsx`。
  - Word `.docx` / PDF `.pdf` 脱敏和还原需文件在磁盘上（先保存修改）；`.doc` 需先另存为 `.docx`。
  - 修改后文件还原需要同时选择 C 和对应的脱敏副本 B；B 用于匹配本地 vault，Word/PDF 只还原 Token（`▇ 打码` 不可逆，PDF 需有可搜索 Token 文本层）；表格数值/日期列依赖表头匹配，聚合/派生指标或有歧义的列可能不还原并在结果中提示。
- **本地服务接口鉴权**：插件读取 `ui\connection.js`（由启动脚本写入）调用本机服务，并携带 `X-MGI-WPS-Token` 请求头；本地服务只接受不带 `Origin` 的本机请求或携带正确 `wps_token` 的 WPS 请求。
