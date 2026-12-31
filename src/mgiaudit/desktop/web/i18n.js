/* English UI localization for the web workbench.
 *
 * The web UI source is authored in Chinese; when the user selects English in
 * Settings -> General, this module translates rendered text nodes and common
 * attributes in place. Dynamic values (paths, filenames, token counts) are
 * preserved through pattern rules.
 */
(() => {
  const DICT = {
    // Shell / navigation
    "MGI Audit · 隐私优先的数据工作台": "MGI Audit · Privacy-first data workbench",
    "新建会话": "New chat",
    "新会话": "New chat",
    "会话": "Sessions",
    "已归档": "Archived",
    "工具": "Tools",
    "脱敏": "Mask",
    "还原": "Restore",
    "设置": "Settings",
    "隐私边界已启用": "Privacy boundary enabled",
    "主导航": "Main navigation",
    "设置导航": "Settings navigation",
    "返回新会话": "Back to new chat",
    "关闭导航": "Close navigation",
    "打开导航": "Open navigation",
    "刷新会话": "Refresh sessions",
    "核心功能": "Core tools",
    "收起侧边栏": "Collapse sidebar",
    "展开侧边栏": "Expand sidebar",
    "点击更改工作区目录": "Change workspace directory",
    "切换主题": "Toggle theme",
    "切换为浅色": "Switch to light",
    "切换为深色": "Switch to dark",
    "关闭设置": "Close settings",
    "关闭": "Close",
    "取消": "Cancel",
    "保存": "Save",
    "应用": "Apply",
    "刷新": "Refresh",
    "浏览": "Browse",
    "前往": "Go",
    "删除": "Delete",
    "确定": "OK",
    "确认": "Confirm",
    "重命名": "Rename",
    "清除": "Clear",
    "移除": "Remove",
    "继续处理": "Continue",
    "继续脱敏": "Mask another",
    "换一份文件": "Change file",
    "换一份文档": "Change document",
    "下载": "Download",
    "保存设置": "Save settings",
    "确认并添加附件": "Confirm and attach",
    "结果预览": "Result preview",
    "本地还原结果": "Local restored result",
    "预览": "Preview",
    "搜索": "Search",
    "上传文件": "Upload file",
    "添加": "Add",
    "浏览并选择目录": "Browse and choose directory",
    "选择此文件夹": "Choose this folder",
    "选择工作区目录": "Choose workspace directory",
    "当前目录：": "Current folder:",
    "输入目录路径后点击前往": "Enter a folder path and click Go",
    "此目录下没有子文件夹": "No subfolders in this folder",
    "正在读取目录…": "Reading folders…",
    "无法读取目录。": "Unable to read folder.",
    "请先进入一个目录。": "Please open a folder first.",
    ".. 上一级": ".. Parent folder",
    "主目录": "Home",
    "根目录": "Root",
    "当前工作区": "Current workspace",
    "C 盘": "C: drive",
    "工作区": "Workspace",
    "内置": "Built-in",

    // Session menu / toasts
    "会话操作": "Chat actions",
    "归档会话": "Archive chat",
    "恢复会话": "Restore chat",
    "重命名会话": "Rename chat",
    "置顶会话": "Pin chat",
    "取消置顶": "Unpin",
    "删除会话": "Delete chat",
    "还没有进行中的会话": "No active chats yet",
    "会话、沙盒和本地还原映射将一并清理，且不可恢复。": "This chat, sandbox, and local restore mappings will be permanently removed.",
    "会话名称": "Chat name",
    "请输入会话名称。": "Please enter a chat name.",
    "会话已删除。": "Chat deleted.",
    "会话已重命名。": "Chat renamed.",
    "会话已恢复。": "Chat restored.",
    "查看、恢复或永久删除已归档任务": "View, restore, or permanently delete archived tasks",
    "全部删除": "Delete all",
    "永久删除": "Delete permanently",
    "显示更多": "Show more",
    "暂无已归档会话": "No archived chats yet",
    "已永久删除会话。": "Chat permanently deleted.",
    "已删除全部归档会话。": "All archived chats deleted.",
    "会话已置顶。": "Chat pinned.",
    "已取消置顶。": "Chat unpinned.",
    "会话已归档，可在「已归档」中查看或恢复。": "Chat archived. View or restore it under Archived.",
    "会话已归档，可在设置「已归档」中恢复。": "Chat archived. Restore it in Settings → Archived.",
    "加载失败。": "Failed to load.",
    "创建会话失败。": "Failed to create chat.",
    "无法连接服务：": "Unable to connect to service: ",
    "请求失败": "Request failed",
    "请求失败（HTTP ": "Request failed (HTTP ",
    "未授权。": "Unauthorized.",
    "未授权：如启用了访问认证，请通过反向代理访问。": "Unauthorized: access authentication is enabled; please use the reverse proxy.",
    "当前会话正在运行；请停止后再发送，或切换到其他会话。": "This chat is running. Stop it before sending, or switch to another chat.",
    "已停止生成。": "Generation stopped.",
    "已请求停止当前会话。": "Requested to stop this chat.",
    "Agent 执行失败。": "Agent run failed.",
    "有会话正在运行，请完成或停止后再切换模型。": "A chat is running. Finish or stop it before switching models.",
    "切换模型失败。": "Failed to switch model.",
    "已切换模型：": "Model switched: ",
    "“": "“",
    "”已完成，可在侧边栏查看。": "” finished. View it in the sidebar.",
    "会话执行失败：": "Chat failed: ",

    // Composer / chat
    "输入问题，/ 调用命令，@ 引用工作区文件…": "Ask a question, / for commands, @ to reference workspace files…",
    "从工作区添加文件": "Add file from workspace",
    "保存脱敏副本": "Save masked copy",
    "将脱敏副本保存到工作区": "Save masked copy to workspace",
    "发送": "Send",
    "停止": "Stop",
    "查看当前会话统计": "View session stats",
    "查看 Token 用量明细": "View token usage details",
    "会话统计": "Session stats",
    "Token 用量": "Token usage",
    "模型用时": "Model time",
    "工具调用用时": "Tool time",
    "首 token 平均 (TTFT)": "Avg time to first token (TTFT)",
    "输出速度 (TPS)": "Output speed (TPS)",
    "缓存命中": "Cache hit",
    "缓存命中（累计）": "Cache hit (cumulative)",
    "最近请求命中": "Last request hit",
    "未缓存输入": "Uncached input",
    "缓存读取": "Cache read",
    "缓存写入": "Cache write",
    "输出": "Output",
    "上下文已用": "Context used",
    "上下文用量": "Context usage",
    "系统提示词": "System prompt",
    "工具定义": "Tool definitions",
    "对话消息": "Conversation",
    "问答": "Q&A",
    "已脱敏分析": "Masked analysis",
    "复制回答": "Copy answer",
    "复制表格": "Copy table",
    "已复制表格。": "Table copied.",
    "复制失败。": "Copy failed.",
    "已复制回答。": "Answer copied.",
    "开始提问，或上传文件让 Agent 分析。": "Ask a question or upload a file for Agent analysis.",
    "正在分析并调用工具…": "Analyzing and calling tools…",
    "正在由 OpenCode agent 分析…": "Analyzing with OpenCode agent…",
    "正在由 OpenCode agent 生成回答…": "Generating answer with OpenCode agent…",
    "思考强度": "Reasoning effort",
    "上下文窗口": "Context window",
    "自动识别": "Auto-detect",
    "会话不存在或已被删除。": "Chat does not exist or has been deleted.",
    "目录不存在，请检查路径后重试。": "Folder does not exist. Check the path and try again.",
    "该路径不是文件夹。": "This path is not a folder.",
    "请先配置模型名称。": "Configure a model name first.",
    "文件不存在或已被移除。": "File does not exist or has been removed.",
    "未找到该接口。": "Endpoint not found.",
    "目录选择窗口已打开，请先完成选择。": "The folder picker is already open. Finish it first.",
    "Windows 目录选择窗口打开失败。": "Failed to open the Windows folder picker.",
    "目录选择超时。": "Folder picker timed out.",
    "默认": "Default",
    "关闭思考": "Thinking off",
    "最低": "Minimal",
    "低": "Low",
    "中": "Medium",
    "高": "High",
    "极高": "Extra high",
    "选择模型": "Choose model",
    "刷新模型列表": "Refresh models",
    "正在获取模型列表…": "Loading models…",
    "当前为 Mock 离线模式，无远程模型。": "Offline mock mode; no remote models.",
    "暂无可用模型，请先在设置中配置 API 连接。": "No models available. Configure an API connection in Settings first.",
    "当前服务没有返回可用模型。": "The service returned no available models.",
    "保存 API 连接后即可加载可用模型列表。": "Save an API connection to load available models.",
    "没有可选项": "No options",
    "命令": "Commands",
    "引用工作区文件": "Reference workspace files",
    "没有匹配的命令": "No matching commands",
    "没有匹配的工作区文件": "No matching workspace files",
    "工作区没有可引用的文件，可先上传或更改工作区目录": "No workspace files to reference. Upload files or change the workspace directory first.",
    "正在读取工作区文件…": "Reading workspace files…",
    "该文件类型不支持在聊天框中解析。": "This file type cannot be parsed in chat.",
    "工作区文件：": "Workspace files: ",
    "读取工作区文件失败：": "Failed to read workspace files: ",
    "命令与 @ 文件引用": "Commands and @ file references",
    "查看可用命令与 @ 文件用法": "View available commands and @ file usage",
    "压缩当前会话上下文": "Compact current chat context",
    "按技能指令执行，例如 /skill reconcile 问题": "Run a skill instruction, e.g. /skill reconcile <question>",
    "用法": "Usage",
    "仅可查看": "Read only",
    "每次询问": "Ask every time",
    "工作区内修改": "Modify in workspace",
    "完全权限": "Full access",
    "只能查看与计算，不能写入文件或执行命令": "View and compute only; cannot write files or run commands",
    "允许沙盒内的写入与命令，覆盖导出前确认": "Allow writes and commands in the sandbox; ask before overwriting exports",
    "自动执行所有工具，不再请求确认": "Run all tools automatically without confirmation",
    "选择文件": "Choose file",
    "选择附件": "Select attachment",
    "仅脱敏文本字段": "Mask text fields only",
    "尚未选择": "No file selected",
    "移除附件": "Remove attachment",
    "调整脱敏范围": "Adjust masking scope",
    "保留原文字段会进入模型上下文，请确认不含敏感信息。": "Kept fields are sent to the model as-is; confirm they contain no sensitive data.",
    "保留原文字段已进入模型上下文，请确认不含敏感信息。": "Kept fields were sent to the model as-is; confirm they contain no sensitive data.",
    "全部保留原文": "Keep all as original",
    "全部脱敏": "Mask all",
    "全部 Token 脱敏": "Token-mask all",
    "建议": "Suggested",
    "脱敏文本": "Mask text",
    "保留数字": "Keep numbers",
    "全部": "All",
    "全部字段保留原文 · 清除印章": "Keep all fields as original · seals removed",
    "未自动识别到字段，可在下方手动添加。": "No fields detected automatically; add one below.",
    "未选择脱敏字段，文档原文会进入模型上下文，请确认不含敏感信息。": "No field is masked; the original document text will be sent to the model. Confirm it contains no sensitive data.",
    "请输入要添加的字段原文。": "Enter the original field value to add.",
    "确认文档脱敏范围": "Confirm document masking scope",
    "恢复建议": "Restore suggested",
    "批量设置": "Bulk actions",
    "为本轮": "For this turn",
    "确认脱敏范围": "Confirm masking scope",
    "脱敏方式": "Masking method",
    "提供给 Agent": "Provide to Agent",
    "包含本表": "Include sheet",
    "删除所选": "Delete selected",
    "取消选择": "Clear selection",
    "选择全部文件": "Select all files",
    "已选择": "Selected",

    // Tool traces / approvals
    "思考": "Thinking",
    "次命令": "commands",
    "次编辑": "edits",
    "次计算": "calculations",
    "次读取": "reads",
    "次写入": "writes",
    "次导出": "exports",
    "次工具": "tool calls",
    "段思考": "thoughts",
    "代码": "Code",
    "命令行": "Command",
    "文件路径": "File",
    "原内容": "Original",
    "新内容": "New",
    "内容": "Content",
    "参数": "Arguments",
    "输入": "Input",
    "错误": "Error",
    "无附加输出": "No additional output",
    "需要确认：": "Confirmation needed: ",
    "请求来自当前会话。": " requested by this chat.",
    "拒绝": "Deny",
    "批准一次": "Approve once",

    // Mask / document pages
    "表格": "Spreadsheet",
    "文档": "Document",
    "脱敏类型": "Masking type",
    "把工作簿拖到这里，或点击选择": "Drag a workbook here, or click to choose",
    "支持 .xlsx / .xls；解析在本机完成，样例不会离开当前工作区。": "Supports .xlsx / .xls. Parsed locally; samples stay in the current workspace.",
    "选择工作簿": "Choose workbook",
    "从工作区选择": "Choose from workspace",
    "把 Word / PDF 拖到这里，或点击选择": "Drag a Word / PDF file here, or click to choose",
    "支持 .docx / .pdf；扫描页按服务器 OCR 能力识别，PDF 可清除红色印章。": "Supports .docx / .pdf; scanned pages use server OCR; PDF red seals can be removed.",
    "选择文档": "Choose document",
    "工作表": "Sheet",
    "列名": "Column",
    "样例": "Sample",
    "原始数据": "Original data",
    "脱敏数据": "Masked data",
    "类型": "Type",
    "非空 / 唯一": "Non-null / unique",
    "脱敏策略": "Masking policy",
    "没有可处理的列": "No processable columns",
    "没有可处理的工作表": "No processable sheets",
    "生成设置": "Generation settings",
    "副本写入工作区，原始值由 vault 保存。": "The masked copy is saved to the workspace; originals are stored in the local vault.",
    "输出文件名": "Output file name",
    "列数": "Columns",
    "还原能力": "Restore support",
    "加密 Vault": "Encrypted vault",
    "生成脱敏副本": "Generate masked copy",
    "同值映射为同一 Token；数值缩放/仿射与日期平移可通过本记录还原。": "Equal values map to the same token; numeric scaling/affine transforms and date shifts can be restored from this record.",
    "脱敏副本已写入工作区 · 记录": "Masked copy saved to workspace · run",
    "下载脱敏副本": "Download masked copy",
    "处理行数": "Rows processed",
    "脱敏列": "Masked columns",
    "保留列": "Kept columns",
    "还原状态": "Restore status",
    "可还原": "Restorable",
    "不可还原": "Not restorable",
    "查看脱敏策略明细": "View masking policy details",
    "Word 文档": "Word document",
    "PDF 文档": "PDF document",
    "处理字段": "Fields to process",
    "取消勾选可保留原文；Token 可在本地按 vault 还原。": "Uncheck to keep original text; tokens can be restored locally via the vault.",
    "未自动识别到字段，可在右侧手动添加。": "No fields detected automatically; add them manually on the right.",
    "手动添加字段原文": "Enter field text to add",
    "Token 可还原": "Reversible token",
    "▇ 打码": "▇ Redact",
    "▇ 打码不可还原": "▇ Redact (irreversible)",
    "字段": "Fields",
    "文档类型": "Document type",
    "Vault": "Vault",
    "加密保存": "Stored encrypted",
    "清除红色印章 / 签章": "Remove red seals / stamps",
    "字段替换": "Field replacements",
    "Token": "Tokens",
    "清除印章": "Seals removed",
    "生成脱敏文档": "Generate masked document",
    "脱敏文档已写入工作区 · 记录": "Masked document saved to workspace · run",
    "下载脱敏文档": "Download masked document",
    "启用字段": "Enable field",
    "必填": "Required",

    // Restore page
    "刷新记录": "Refresh records",
    "历史脱敏记录": "Masking history",
    "还没有脱敏记录": "No masking records yet",
    "先完成一次表格或文档脱敏，再回到这里还原。": "Complete a spreadsheet or document masking first, then return here to restore.",
    "下载副本": "Download copy",
    "一键还原": "One-click restore",
    "下载还原文件": "Download restored file",
    "还原表格": "Restore spreadsheet",
    "上传经过筛选、编辑或重排的脱敏工作簿，自动匹配本机脱敏记录后再还原 Token。": "Upload a filtered, edited, or reordered masked workbook; local masking records are matched automatically before restoring tokens.",
    "修改后的 .xlsx 文件": "Edited .xlsx file",
    "对应的脱敏文件": "Corresponding masked file",
    "分别选择修改后的工作簿和它对应的脱敏文件，系统按所选脱敏文件的本地记录还原。": "Choose the edited workbook and its corresponding masked file; the local record for the selected masked file is used to restore it.",
    "分别选择修改后的文档和它对应的脱敏文件，系统按所选脱敏文件的本地记录还原。": "Choose the edited document and its corresponding masked file; the local record for the selected masked file is used to restore it.",
    "留空则自动命名": "Leave blank to auto-name",
    "留空则自动命名（默认：原文件名_restored，如 合同_restored.docx）": "Leave blank to auto-name (default: original-name_restored, e.g. contract_restored.docx)",
    "留空则自动命名（默认：原文件名_restored，如 数据_restored.xlsx）": "Leave blank to auto-name (default: original-name_restored, e.g. data_restored.xlsx)",
    "还原表格中的脱敏字段": "Restore masked fields in spreadsheet",
    "还原文档中的脱敏字段": "Restore masked fields in document",
    "请选择修改后的 .xlsx 文件。": "Choose the edited .xlsx file.",
    "请选择修改后的文档。": "Choose the edited document.",
    "请选择对应的脱敏文件。": "Choose the corresponding masked file.",
    "所选脱敏文件未匹配到本机脱敏记录。": "No local masking record matches the selected masked file.",
    "所选修改后的文件未发现脱敏 Token；请确认选中的是脱敏后修改得到的文件。": "No masking tokens were found in the edited file; confirm it is a modified copy of a masked file.",
    "所选脱敏文件对应的脱敏记录与修改后的文件中的 Token 不匹配，请确认脱敏文件是该文件所基于的副本。": "The record for the selected masked file does not match the tokens in the edited file; confirm the masked file is the base copy.",
    "所选脱敏文件未在本机找到对应的脱敏记录；请确认它是由本机 mgiaudit 生成的脱敏副本。": "No local masking record matches the selected masked file; confirm it was generated by mgiaudit.",
    "输出文件名（可选）": "Output file name (optional)",
    "还原筛选后的工作簿": "Restore filtered workbook",
    "还原文档": "Restore document",
    "上传脱敏副本识别记录，再上传修改后的文档还原原始字段。": "Upload the masked copy to identify its record, then upload the edited document to restore original text.",
    "脱敏副本": "Masked copy",
    "修改后的文件": "Edited file",
    "识别脱敏副本": "Identify masked copy",
    "还原修改文档": "Restore edited document",
    "已识别记录": "Record identified",
    "没有匹配到脱敏记录": "No matching masking records",
    "已匹配 ": "Matched ",
    " 条脱敏记录。": " masking records.",
    "已识别脱敏副本对应的记录。": "Identified the masking record for this copy.",
    "正在还原数据…": "Restoring data…",
    "正在应用脱敏策略并生成副本…": "Applying masking policy and generating copy…",
    "正在生成脱敏文档并写入 vault…": "Generating masked document and writing vault…",
    "正在读取工作簿（解析工作表与列信息）…": "Reading workbook (sheets and columns)…",
    "正在读取文档（扫描版 PDF 会自动 OCR）…": "Reading document (scanned PDFs use OCR)…",
    "已添加文档": "Document added",
    "正在生成脱敏副本": "Generating masked copy",
    "正在处理…": "Processing…",
    "处理进度": "Processing progress",
    "正在应用脱敏策略并写入加密 vault，请稍候…": "Applying the masking policy and writing the encrypted vault, please wait…",
    "文档已添加，正在后台解析（扫描版 PDF 会自动 OCR），请稍候…": "Document added; parsing in the background (scanned PDFs use OCR), please wait…",
    "自动识别的候选字段默认未勾选；勾选或手动添加的字段才会脱敏，Token 可在本地按 vault 还原。": "Auto-detected candidate fields are unchecked by default; only checked or manually added fields are masked. Tokens can be restored locally via the vault.",
    "正在读取文件结构（工作表与字段）…": "Reading file structure (sheets and fields)…",
    "已还原：": "Restored: ",
    "来源：": "Source: ",

    // Files page
    "工作区目录": "Workspace directory",
    "工作区目录：": "Workspace directory: ",
    "。隐藏目录与系统文件不会显示。": ". Hidden folders and system files are not shown.",
    "MGIAUDIT 像素粒子字标": "MGIAUDIT pixel wordmark",
    "其他文件": "Other files",
    "脱敏文件": "Masked files",
    "还原文件": "Restored files",
    "报告/日志": "Reports / logs",
    "一致性 Token": "Consistent token",
    "文本内嵌替换": "Inline text replacement",
    "数值仿射 a·x+b": "Numeric affine a·x+b",
    "比例缩放 a·x": "Proportional scale a·x",
    "日期平移": "Date shift",
    "不脱敏（保留原值）": "No masking (keep original)",
    "文本替换": "Text replacement",
    "数值仿射": "Numeric affine",
    "比例缩放": "Proportional scale",
    "保留原值": "Keep original",
    "同值映射为同一 Token，保留分组与计数": "Consistent token mapping; preserves grouping and counts",
    "只替换文本中的手机号、邮箱、证件号等": "Replaces phone numbers, emails, and IDs in text",
    "a·x+b，保留顺序、和与差值关系": "a·x+b; preserves order, sums, and differences",
    "a·x，保留比率、占比与乘积关系": "a·x; preserves ratios, shares, and products",
    "整体平移日期，保留先后与间隔": "Shifts dates globally; preserves order and intervals",
    "原样写入输出，请确认不含敏感信息": "Writes as-is; confirm it contains no sensitive data",
    "按文件名或路径筛选…": "Filter by file name or path…",
    "已选择 ": "Selected ",
    " 个文件": " files",
    "文件名": "File name",
    "大小": "Size",
    "修改时间": "Modified",
    "工作区是空的": "Workspace is empty",
    "上传文件或在脱敏 / 分析流程中生成结果。": "Upload files or generate results from masking / analysis.",
    "工作区没有符合条件的文件，请先上传。": "No matching files in the workspace. Upload one first.",
    "该文件暂不支持页面内预览，请下载查看。": "This file cannot be previewed in the page; download it to view.",
    "没有可预览的工作表": "No previewable sheets",
    "文件": "Files",
    "文件会从工作区移除，无法在页面中撤销。": "The file will be removed from the workspace and cannot be undone here.",
    "删除文件": "Delete file",
    "文件已删除。": "File deleted.",
    "删除所选文件": "Delete selected files",
    "所选文件删除失败。": "Failed to delete selected files.",
    "重命名文件": "Rename file",
    "新文件名": "New file name",
    "请输入新文件名。": "Please enter a new file name.",
    "已重命名。": "Renamed.",
    "已上传：": "Uploaded: ",
    "已删除 ": "Deleted ",

    // Policy page
    "配置默认脱敏策略，供新上传的工作簿使用。": "Configure default masking policies for newly uploaded workbooks.",
    "按数据类型设置默认策略，或直接导入完整 YAML。保存位置：": "Set defaults by data type, or import a complete YAML policy. Saved at: ",
    "导出 YAML": "Export YAML",
    "恢复默认": "Restore defaults",
    "按数据类型默认": "Defaults by data type",
    "新工作簿读取时会优先使用列名 / 工作表规则，其次使用这里的默认值。": "Column/sheet rules take priority for new workbooks, then these defaults.",
    "新工作簿读取时会优先使用列名 / 工作表规则，其次使用这里的默认值；修改后立即生效。": "Column/sheet rules take priority for new workbooks, then these defaults; changes apply immediately.",
    "保存默认策略": "Save default policy",
    "策略 YAML": "Policy YAML",
    "可编辑后直接导入；格式不合法时不会部分生效。": "Edit and import directly; invalid YAML will not partially apply.",
    "导入 YAML": "Import YAML",
    "正在读取策略…": "Reading policy…",
    "默认策略已保存。": "Default policy saved.",
    "策略 YAML 已导入。": "Policy YAML imported.",
    "已恢复默认策略。": "Default policy restored.",
    "恢复默认策略": "Restore default policy",
    "当前的默认策略与列/表规则会被重置。": "Current defaults and column/sheet rules will be reset.",
    "日期": "Date",
    "数值": "Numeric",
    "文本": "Text",
    "保留原文": "Keep original",
    "未选择字段": "No fields selected",

    // Audit page
    "仅展示脱敏、还原与受控导出的元数据，不包含原始单元格内容。": "Shows metadata only for masking, restoring, and controlled exports; original cell contents are excluded.",
    "下载 JSONL": "Download JSONL",
    "时间": "Time",
    "事件": "Event",
    "元数据": "Metadata",
    "暂无审计事件": "No audit events",
    "脱敏、还原和沙盒导出会记录在这里，只保存元数据。": "Masking, restoring, and sandbox exports are recorded here as metadata only.",
    "审计日志": "Audit log",

    // Settings
    "打开配置文件": "Open config file",
    "配置文件": "Config file",
    "当前生效配置（敏感字段已隐藏）。": "Active configuration (sensitive fields hidden).",
    "通用设置": "General",
    "模型": "Models",
    "内置插件": "Plugins",
    "Agent 预设": "Agent presets",
    "工作台与工具": "Workspace & tools",
    "关于 MGI AUDIT": "About MGI AUDIT",
    "权限": "Permissions",
    "选择新会话的默认权限模式": "Default permission mode for new chats",
    "语言": "Language",
    "选择界面与回复的默认语言": "Default language for UI and replies",
    "中文": "Chinese",
    "自动（跟随界面）": "Auto (follow UI)",
    "外观": "Appearance",
    "选择界面主题": "Choose UI theme",
    "浅色": "Light",
    "深色": "Dark",
    "跟随系统": "System",
    "字号大小": "Font size",
    "仅影响会话内容的字号": "Applies to chat content only",
    "工作步骤展示": "Work step display",
    "选择希望看到多少工具调用细节": "Choose how much tool detail to show",
    "标准": "Standard",
    "仅工具调用": "Tools only",
    "隐藏": "Hidden",
    "工作步骤收起时机": "When to collapse work steps",
    "选择何时自动收起工作步骤": "Choose when work steps collapse automatically",
    "回答结束后": "After answer",
    "不自动收起": "Never",
    "发送快捷键": "Send shortcut",
    "选择发送消息的键盘操作": "Choose the keyboard action that sends",
    "Enter 发送": "Send with Enter",
    "Ctrl / ⌘ + Enter 发送": "Send with Ctrl / ⌘ + Enter",
    "输入框最大行数": "Max composer lines",
    "输入框自动增高的最大行数": "Max lines for auto-growing composer",
    "保存通用设置": "Save general settings",
    "通用设置已保存。": "General settings saved.",
    "设置已更新。": "Settings updated.",
    "自定义模型服务": "Custom model service",
    "离线 Mock 模式": "Offline mock mode",
    "已连接": "Connected",
    "未配置 API 密钥": "API key not configured",
    "未选择模型": "No model selected",
    "API 密钥": "API key",
    "输入 API 密钥": "Enter API key",
    "使用已保存的 API key。": "Using the saved API key.",
    "尚未保存 API key。": "No API key saved yet.",
    "自定义设置": "Custom settings",
    "超时（秒）": "Timeout (seconds)",
    "分析模式": "Analysis mode",
    "代码计算（推荐）": "Code execution (recommended)",
    "直接分析": "Direct analysis",
    "离线 Mock 模式（不调用外部模型，用于演示与测试）": "Offline mock mode (no external model; for demos and tests)",
    "清除已保存的 API Key": "Clear saved API key",
    "测试连接": "Test connection",
    "可用模型": "Available models",
    "从当前 API 连接获取，点击即可切换默认模型。": "Loaded from the current API connection; click to switch the default model.",
    "连接成功。": "Connection successful.",
    "连接失败。": "Connection failed.",
    "模型设置已保存。": "Model settings saved.",
    "无法获取模型列表。": "Unable to fetch models.",
    "已获取 ": "Loaded ",
    "Agent 行为": "Agent behavior",
    "控制新会话默认的工具调用与思考过程。": "Control default tool use and thinking for new chats.",
    "允许工具调用": "Allow tool calls",
    "关闭后 Agent 只根据对话上下文回答，不读取附件或工作区。": "When off, Agent answers from conversation context only and does not read attachments or the workspace.",
    "启用思考过程": "Enable thinking",
    "关闭后以“关闭思考”强度请求模型。": "When off, requests the model with thinking disabled.",
    "控制回答风格、语言与依据要求；工作区中的 .mgiaudit/ 可覆盖全局设置。": "Control answer style, language, and citation requirements; workspace .mgiaudit/ can override global settings.",
    "预设": "Preset",
    "数据分析": "Data analysis",
    "审计复核": "Audit review",
    "自定义": "Custom",
    "对账差异": "Reconciliation differences",
    "比较两张表或两组键值，列出匹配、缺失与差异字段，适合对账单/台账核对。": "Compare two tables or key sets to list matches, missing items, and differing fields; useful for reconciliation.",
    "异常值排查": "Anomaly investigation",
    "基于相对分布与稳健统计定位异常记录，输出原因假设与复核建议。": "Locate anomalous records using relative distributions and robust statistics, with hypotheses and review suggestions.",
    "证据优先的复核回答：结论、依据、限制与需人工复核事项分列。": "Evidence-first review response: conclusions, evidence, limitations, and items requiring manual review.",
    "汇总汇报": "Summary report",
    "面向汇报的精炼摘要：核心发现、关键数据点与行动建议。": "Concise reporting summary: key findings, data points, and recommended actions.",
    "字段口径确认": "Field definition check",
    "检查列类型、缺失、唯一值、样例与脱敏策略，帮助确认识别字段和口径。": "Check column types, missing values, uniqueness, samples, and masking policy to confirm fields and definitions.",
    "风格": "Style",
    "简洁": "Concise",
    "详细": "Detailed",
    "文件策略": "File policy",
    "可选": "Optional",
    "优先": "Preferred",
    "必需": "Required",
    "自定义指令": "Custom instructions",
    "例如：先列证据，再列限制。": "e.g. list evidence first, then limitations.",
    "保存 Agent 预设": "Save Agent presets",
    "Agent 预设已保存。": "Agent presets saved.",
    "内置技能会按触发词或 /skill 命令由 Agent 自动加载；工作区 .mgiaudit/skills 中的技能也会显示在这里。": "Built-in skills load automatically by trigger or /skill; skills in workspace .mgiaudit/skills are shown here too.",
    "暂无内置插件。": "No plugins yet.",
    "插件": "Plugin",
    "管理当前工作区目录与工作台工具；切换目录后会按新工作区加载会话和文件。": "Manage the workspace directory and workbench tools. Switching reloads chats and files for the new workspace.",
    "路径为服务器/容器内目录，请选择已持久化的挂载目录。": "Path is on the server/container; choose a persisted mounted directory.",
    "上传、生成与引用文件都保存在此目录。": "Uploaded, generated, and referenced files are stored in this directory.",
    "管理、预览和批量删除工作区文件": "Manage, preview, and bulk-delete workspace files",
    "配置默认脱敏规则与 YAML 策略": "Configure default masking rules and YAML policy",
    "查看脱敏、还原与导出元数据": "View masking, restore, and export metadata",
    "当前服务的运行环境与隐私边界。": "Runtime environment and privacy boundary of the service.",
    "版本": "Version",
    "部署模式": "Deployment",
    "Web 服务（Docker / 反向代理）": "Web service (Docker / reverse proxy)",
    "本地守护进程": "Local daemon",
    "访问认证": "Access auth",
    "密码 / Token": "Password / Token",
    "未启用（请用反代或内网保护）": "Disabled (use a reverse proxy or intranet protection)",
    "沙盒": "Sandbox",
    "独立容器 runner（无网络）": "Isolated container runner (no network)",
    "bubblewrap / AppContainer / 子进程限制": "bubblewrap / AppContainer / process restrictions",
    "会话与密钥": "Chats & keys",
    "工作区数据目录的加密 vault 与服务端数据卷": "Encrypted vault under workspace data dir and server data volume",
    "沙盒计算": "Sandbox compute",
    "本地边界": "Local boundary",
    "本地": "Local",

    // Commands / help
    "打开工作簿脱敏": "Open workbook masking",
    "打开还原中心": "Open restore center",
    "基于输入文件回答你的问题": "Answer questions about input files",
    "查看已生成/下载文件": "View generated / downloaded files",
    "配置默认脱敏策略": "Configure default masking policy",
    "查看本机脱敏与还原日志": "View local masking and restore logs",
    "配置 LLM API 连接": "Configure LLM API connection",
    "切换本地工作区目录": "Switch local workspace directory",
    "打开偏好设置（语言、主题、缩放与会话输入）": "Open preferences (language, theme, zoom, composer)",
    "清空当前会话": "Clear current chat",
    "按技能指令执行（如 /skill reconcile 问题）": "Run a skill instruction (e.g. /skill reconcile <question>)",
    "说明": "Description",

    // Misc
    "已压缩当前会话上下文。": "Chat context compacted.",
    "当前没有可压缩的会话。": "No chat to compact.",
    "已更新附件脱敏设置：": "Attachment masking updated: ",
    "已添加附件：": "Attachment added: ",
    "离线 Mock 模式不支持图片附件，请配置支持视觉的模型后重试。": "Offline Mock mode cannot analyze image attachments; configure a vision-capable model and retry.",
    "该文件已在附件中。": "This file is already attached.",
    "请输入要脱敏的字段原文。": "Enter the field text to mask.",
    "请至少勾选或添加一个要脱敏的字段，或选择清除 PDF 印章。": "Select or add at least one field to mask, or choose to remove PDF seals.",
    "请至少选择一个工作表。": "Select at least one sheet.",
    "请至少选择一个要提供给 Agent 的工作表。": "Select at least one sheet to provide to Agent.",
    "请输入工作区目录。": "Enter a workspace directory.",
    "请在 /analyze 后面输入问题。": "Enter a question after /analyze.",
    "用法：/skill": "Usage: /skill",
    "未知命令：": "Unknown command: ",
    "，输入 /help 查看可用命令。": ". Type /help for available commands.",
    "无法读取待脱敏文件。": "Unable to read the file to mask.",
    "请输入关于 MGI Audit 的问题。": "Enter a question.",
    "上一级": "Parent folder",
    "已选择目录：": "Directory selected: ",
    "工作区已切换：": "Workspace switched: ",
    "当前工作区：": "Current workspace: ",
    "已生成脱敏副本：": "Masked copy generated: ",
    "已生成脱敏文档：": "Masked document generated: ",
    "正在读取": "Reading",
  };

  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  const PATTERNS = [
    [/^(\d+) 轮 (\d+) 步(?: · (.+))?$/, (m) => `${m[1]} turn${m[1] === "1" ? "" : "s"} ${m[2]} step${m[2] === "1" ? "" : "s"}${m[3] ? ` · ${m[3]}` : ""}`],
    [/^(.+ tok) · 缓存命中 (\d+)%$/, (m) => `${m[1]} · Cache hit ${m[2]}%`],
    [/^用量 (.+) tok$/, (m) => `Usage ${m[1]} tok`],
    [/^累计缓存命中 (\d+)%（含首轮无缓存）(?:；最近一次请求命中 (\d+)%)?$/, (m) => `Cumulative cache hit ${m[1]}% (first request uncached)${m[2] ? `; last request ${m[2]}%` : ""}`],
    [/^上下文占用：(.+?) \/ (.+)$/, (m) => `Context usage: ${m[1]} / ${m[2]}`],
    [/^思考强度：(.+)$/, (m) => `Reasoning effort: ${translate(m[1])}`],
    [/^思考 · (.+)$/, (m) => `Thinking · ${m[1]}`],
    [/^无法读取目录：(.+)$/, (m) => `Unable to read folder: ${m[1]}`],
    [/^无法打开目录选择窗口：(.+)$/, (m) => `Unable to open folder picker: ${m[1]}`],
    [/^切换模型：(.+)$/, (m) => `Switch model: ${m[1]}`],
    [/^已连接 · (.+)$/, (m) => `Connected · ${m[1]}`],
    [/^离线 Mock 模式 · (.+)$/, (m) => `Offline mock mode · ${m[1]}`],
    [/^未配置 API 密钥 · (.+)$/, (m) => `API key not configured · ${m[1]}`],
    [/^Mock 离线模式 · (.+)$/, (m) => `Mock offline mode · ${m[1]}`],
    [/^\/mask \[文件\]$/, () => "/mask [file]"],
    [/^\/analyze <问题>$/, () => "/analyze <question>"],
    [/^\/workspace \[目录\]$/, () => "/workspace [dir]"],
    [/^\/skill <id> <问题>$/, () => "/skill <id> <question>"],
    [/^\/skill (.+) <问题>$/, (m) => `/skill ${m[1]} <question>`],
    [/^确认脱敏范围 · (.+)$/, (m) => `Confirm masking scope · ${m[1]}`],
    [/^大小：(.+)$/, (m) => `Size: ${m[1]}`],
    [/^工作区文件：(.+)$/, (m) => `Workspace files: ${m[1]}`],
    [/^工作区目录：(.+)$/, (m) => `Workspace directory: ${m[1]}`],
    [/^已生成脱敏副本：(.+)$/, (m) => `Masked copy generated: ${m[1]}`],
    [/^已生成脱敏文档：(.+)$/, (m) => `Masked document generated: ${m[1]}`],
    [/^已上传：(.+)$/, (m) => `Uploaded: ${m[1]}`],
    [/^已选择目录：(.+)$/, (m) => `Directory selected: ${m[1]}`],
    [/^已还原：(.+)$/, (m) => `Restored: ${m[1]}`],
    [/^已添加附件：(.+)$/, (m) => `Attachment added: ${m[1]}`],
    [/^已更新附件脱敏设置：(.+)$/, (m) => `Attachment masking updated: ${m[1]}`],
    [/^已切换模型：(.+)$/, (m) => `Model switched: ${m[1]}`],
    [/^工作区已切换：(.+)$/, (m) => `Workspace switched: ${m[1]}`],
    [/^当前工作区：(.+)$/, (m) => `Current workspace: ${m[1]}`],
    [/^已匹配 (\d+) 条脱敏记录。$/, (m) => `Matched ${m[1]} masking record${m[1] === "1" ? "" : "s"}.`],
    [/^已删除 (\d+) 个文件。$/, (m) => `Deleted ${m[1]} file${m[1] === "1" ? "" : "s"}.`],
    [/^已删除 (\d+) 个文件，(\d+) 个删除失败。$/, (m) => `Deleted ${m[1]} files; ${m[2]} failed.`],
    [/^已获取 (\d+) 个模型。$/, (m) => `Loaded ${m[1]} model${m[1] === "1" ? "" : "s"}.`],
    [/^共 (\d+) 个文件$/, (m) => `${m[1]} file${m[1] === "1" ? "" : "s"}`],
    [/^共 (\d+) 个工作表 · (\d+) 列。策略会随脱敏记录一起保存。$/, (m) => `${m[1]} sheet${m[1] === "1" ? "" : "s"} · ${m[2]} columns. The policy is saved with the masking record.`],
    [/^(\d+) 个工作表 · (\d+) 个字段脱敏(?:，(\d+) 个字段保留原文)?$/, (m) => `${m[1]} sheets · ${m[2]} fields masked${m[3] ? ` · ${m[3]} kept` : ""}`],
    [/^(\d+) 个工作表$/, (m) => `${m[1]} sheet${m[1] === "1" ? "" : "s"}`],
    [/^(\d+) 个字段脱敏$/, (m) => `${m[1]} fields masked`],
    [/^(\d+) 个字段保留原文$/, (m) => `${m[1]} fields kept`],
    [/^(\d+) 行 · (\d+) 列$/, (m) => `${m[1]} rows · ${m[2]} cols`],
    [/^· (\d+) 行 × (\d+) 列$/, (m) => `· ${m[1]} rows × ${m[2]} cols`],
    [/^工作表 (.+)$/, (m) => `Sheet ${m[1]}`],
    [/^选择 (.+)$/, (m) => `Select ${m[1]}`],
    [/^脱敏字段 (.+)$/, (m) => `Mask field ${m[1]}`],
    [/^确认脱敏范围 · (.+)$/, (m) => `Confirm masking scope · ${m[1]}`],
    [/^确认文档脱敏范围 · (.+)$/, (m) => `Confirm document masking scope · ${m[1]}`],
    [/^Token (\d+) · 打码 (\d+)$/, (m) => `Token ${m[1]} · Redact ${m[2]}`],
    [/^(\d+) 个文档$/, (m) => `${m[1]} document${m[1] === "1" ? "" : "s"}`],
    [/^(\d+) 个文档清除印章$/, (m) => `${m[1]} document${m[1] === "1" ? "" : "s"} with seals removed`],
    [/^文档 · (\d+) 个字段脱敏(?: · (\d+) 个字段保留原文)?(?: · 清除印章)?$/, (m) => `Document · ${m[1]} fields masked${m[2] ? ` · ${m[2]} fields kept` : ""}${m[0].endsWith("清除印章") ? " · seals removed" : ""}`],
    [/^(\d+) 个文档 · (\d+) 个字段脱敏(?: · (\d+) 个字段保留原文)?(?: · (\d+) 个文档清除印章)?$/, (m) => `${m[1]} document${m[1] === "1" ? "" : "s"} · ${m[2]} fields masked${m[3] ? ` · ${m[3]} fields kept` : ""}${m[4] ? ` · ${m[4]} with seals removed` : ""}`],
    [/^(\d+)\/(\d+) 个字段脱敏(?: · 清除印章)?$/, (m) => `${m[1]}/${m[2]} fields masked${m[0].endsWith("清除印章") ? " · seals removed" : ""}`],
    [/^(\d+) 个字段脱敏 · 清除印章$/, (m) => `${m[1]} fields masked · seals removed`],
    [/^(\d+) 年$/, (m) => `${m[1]}`],
    [/^(\d+)月(\d+)日 (\d+):(\d+)$/, (m) => `${MONTHS[Number(m[1]) - 1] || m[1]} ${Number(m[2])}, ${m[3]}:${m[4]}`],
    [/^(\d+)年(\d+)月(\d+)日 (\d+):(\d+)$/, (m) => `${MONTHS[Number(m[2]) - 1] || m[2]} ${Number(m[3])}, ${m[1]} ${m[4]}:${m[5]}`],
    [/^(\d+(?:\.\d+)?)秒$/, (m) => `${m[1]}s`],
    [/^(\d+)分(\d+)秒$/, (m) => `${m[1]}m ${m[2]}s`],
    [/^(\d+) 个文件$/, (m) => `${m[1]} file${m[1] === "1" ? "" : "s"}`],
    [/^（已匹配，命中 (\d+) 个 Token）$/, (m) => `(matched, ${m[1]} token hits)`],
    [/^· 找到 (\d+) 个 Token · 匹配 (\d+) 条脱敏记录$/, (m) => `· Found ${m[1]} tokens · Matched ${m[2]} masking records`],
    [/^· Token 命中 (\d+) · 列命中 (\d+)$/, (m) => `· ${m[1]} token hits · ${m[2]} column hits`],
    [/^替换 (\d+) 个 Token · 修改 (\d+) 个单元格$/, (m) => `Replaced ${m[1]} tokens · Modified ${m[2]} cells`],
    [/^按所选脱敏文件「(.+?)」还原 · 替换 (\d+) 个 Token · 修改 (\d+) 个单元格$/, (m) => `Restored using masked file “${m[1]}” · Replaced ${m[2]} tokens · Modified ${m[3]} cells`],
    [/^已按所选脱敏文件「(.+?)」还原：(.+) · 替换 (\d+) 处$/, (m) => `Restored using masked file “${m[1]}”: ${m[2]} · ${m[3]} replacements`],
    [/^已还原：(.+) · 替换 (\d+) 处$/, (m) => `Restored: ${m[1]} · ${m[2]} replacements`],
    [/^来源：(.+) · 还原 (\d+) 处(.*)$/, (m) => `Source: ${m[1]} · ${m[2]} replaced${m[3] || ""}`],
    [/^· 找到 (\d+) 个 Token · 匹配 (\d+) 条脱敏记录$/, (m) => `· Found ${m[1]} tokens · Matched ${m[2]} records`],
    [/^· 自动识别候选字段 (\d+) 个(.*)$/, (m) => `· ${m[1]} candidate fields detected${m[2] || ""}`],
    [/^查看文档文本预览（(\d+) 字）$/, (m) => `View document text preview (${m[1]} chars)`],
    [/^检测到 (\d+) 处候选印章(.*?)；此操作不可逆。$/, (m) => `${m[1]} candidate seals detected${m[2] || ""}; this cannot be undone.`],
    [/^已识别记录 (.+)（(.+)，命中 (\d+) 个 Token）$/, (m) => `Record identified: ${m[1]} (${m[2]}, ${m[3]} token hits)`],
    [/^需要确认：(.+)$/, (m) => `Confirmation needed: ${m[1]}`],
    [/^工具 (.+)，请求来自当前会话。$/, (m) => `Tool ${m[1]}, requested by this chat.`],
    [/^“(.+)”已完成，可在侧边栏查看。$/, (m) => `“${m[1]}” finished. View it in the sidebar.`],
    [/^会话执行失败：(.+)$/, (m) => `Chat failed: ${m[1]}`],
    [/^无法连接服务：(.+)$/, (m) => `Unable to connect to service: ${m[1]}`],
    [/^请求失败（HTTP (\d+)）$/, (m) => `Request failed (HTTP ${m[1]})`],
    [/^读取工作区文件失败：(.+)$/, (m) => `Failed to read workspace files: ${m[1]}`],
    [/^读取工作区文件失败（HTTP (\d+)）$/, (m) => `Failed to read workspace files (HTTP ${m[1]})`],
    [/^附件「(.+)」尚未确认脱敏范围，请点击附件名称完成设置。$/, (m) => `Attachment “${m[1]}” has no masking scope yet; click its name to configure.`],
    [/^已添加附件：(.+)$/, (m) => `Attachment added: ${m[1]}`],
    [/^已匹配 (\d+) 条脱敏记录。$/, (m) => `Matched ${m[1]} masking record${m[1] === "1" ? "" : "s"}.`],
    [/^共 (\d+) 个文件$/, (m) => `${m[1]} file${m[1] === "1" ? "" : "s"}`],
    [/^已选中 (\d+) 个文件$/, (m) => `${m[1]} files selected`],
    [/^已选择 (\d+) 个文件$/, (m) => `${m[1]} file${m[1] === "1" ? "" : "s"} selected`],
    [/^正在读取 (.+)…$/, (m) => `Reading ${m[1]}…`],
    [/^正在读取工作簿（解析工作表与列信息）…$/, () => "Reading workbook (sheets and columns)…"],
    [/^正在读取文档（扫描版 PDF 会自动 OCR）…$/, () => "Reading document (scanned PDFs use OCR)…"],
    [/^已添加文档：(.+?)。自动识别 (\d+) 个候选字段，默认未勾选；请勾选或手动添加要脱敏的字段。$/, (m) => `Document added: ${m[1]}. ${m[2]} candidate field${m[2] === "1" ? "" : "s"} detected and unchecked by default; check or add fields to mask.`],
    [/^已添加文档：(.+)$/, (m) => `Document added: ${m[1]}`],
    [/^已读取文档：(.+?)（自动识别 (\d+) 个候选字段，默认未勾选）$/, (m) => `Document loaded: ${m[1]} (${m[2]} candidate field${m[2] === "1" ? "" : "s"} detected, unchecked by default)`],
    [/^已读取文档：(.+)$/, (m) => `Document loaded: ${m[1]}`],
    [/^正在识别 PDF 页面文字（(\d+) 页，PP-OCRv6）…$/, (m) => `Recognizing PDF text (${m[1]} page${m[1] === "1" ? "" : "s"}, PP-OCRv6)…`],
    [/^正在识别 PDF 文本层示例页（PP-OCRv6）…$/, () => "Recognizing sample PDF text pages (PP-OCRv6)…"],
    [/^正在识别 PDF 文字 (\d+)\/(\d+) 页(?:（第 (\d+) 页）)?（PP-OCRv6）…$/, (m) => `Recognizing PDF text ${m[1]}/${m[2]} pages${m[3] ? ` (page ${m[3]})` : ""} (PP-OCRv6)…`],
    [/^正在应用脱敏策略并生成副本…$/, () => "Applying masking policy and generating copy…"],
    [/^正在生成脱敏文档并写入 vault…$/, () => "Generating masked document and writing vault…"],
    [/^正在还原数据…$/, () => "Restoring data…"],
  ];

  const PHRASES = [
    ["次命令", "commands"],
    ["次编辑", "edits"],
    ["次计算", "calculations"],
    ["次读取", "reads"],
    ["次写入", "writes"],
    ["次导出", "exports"],
    ["次工具", "tool calls"],
    ["段思考", "thoughts"],
  ];

  const SKIP_TAGS = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "CODE", "PRE"]);
  const SKIP_SELECTOR = [
    ".msg-content",
    ".doc-preview",
    ".json-block",
    ".settings-config-json",
    ".file-name",
    ".file-sub",
    ".sb-session-title",
    ".run-name",
    ".mask-receipt-file-name",
    ".trace-hint",
    ".trace-detail",
    ".trace-pre",
    ".provider-model-chip",
    "[data-no-i18n]",
  ].join(",");

  const ATTRS = ["title", "aria-label", "placeholder"];
  let current = "zh";
  let observer = null;
  let scheduled = false;
  const pendingNodes = new Set();
  const pendingAttrs = new Set();

  function replacePatterns(text) {
    for (const [re, fn] of PATTERNS) {
      const match = text.match(re);
      if (match) {
        const out = fn(match);
        if (typeof out === "string" && out !== text) return out;
      }
    }
    return null;
  }

  function translate(raw) {
    if (current !== "en") return raw;
    const text = String(raw ?? "");
    const trimmed = text.trim();
    if (!trimmed) return text;
    if (!/[\u4e00-\u9fff]/.test(trimmed)) return text;
    if (Object.prototype.hasOwnProperty.call(DICT, trimmed)) return DICT[trimmed];
    const patterned = replacePatterns(trimmed);
    if (patterned !== null) return patterned;
    let result = trimmed;
    for (const [zh, en] of PHRASES) {
      if (result.includes(zh)) result = result.split(zh).join(en);
    }
    return result !== trimmed ? result : text;
  }

  function localizeTextNode(node) {
    if (!node || node.nodeType !== Node.TEXT_NODE) return;
    const raw = node.nodeValue;
    if (!raw || !/[\u4e00-\u9fff]/.test(raw)) return;
    const match = raw.match(/^(\s*)([\s\S]*?)(\s*)$/);
    if (!match) return;
    const translated = translate(match[2]);
    if (translated !== match[2]) {
      node.nodeValue = match[1] + translated + match[3];
    }
  }

  function localizeAttr(el, name) {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) return;
    if (!ATTRS.includes(name)) return;
    const raw = el.getAttribute(name);
    if (!raw || !/[\u4e00-\u9fff]/.test(raw)) return;
    const translated = translate(raw);
    if (translated !== raw) el.setAttribute(name, translated.trim());
  }

  function localizeElement(el) {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) return;
    if (SKIP_TAGS.has(el.tagName)) return;
    if (el.matches && el.matches(SKIP_SELECTOR)) return;
    for (const name of ATTRS) localizeAttr(el, name);
    if (el.tagName === "TEXTAREA") return;
    for (const child of el.childNodes) localizeNode(child);
  }

  function localizeNode(node) {
    if (!node) return;
    if (node.nodeType === Node.TEXT_NODE) {
      localizeTextNode(node);
    } else if (node.nodeType === Node.ELEMENT_NODE) {
      if (SKIP_TAGS.has(node.tagName)) return;
      if (node.matches && node.matches(SKIP_SELECTOR)) return;
      for (const name of ATTRS) localizeAttr(node, name);
      if (node.tagName === "TEXTAREA") return;
      for (const child of node.childNodes) localizeNode(child);
    }
  }

  function flush() {
    scheduled = false;
    for (const node of pendingNodes) {
      if (!node.isConnected) continue;
      localizeNode(node);
    }
    pendingNodes.clear();
    for (const item of pendingAttrs) {
      if (!item.el.isConnected) continue;
      localizeAttr(item.el, item.name);
    }
    pendingAttrs.clear();
  }

  function schedule() {
    if (scheduled) return;
    scheduled = true;
    queueMicrotask(flush);
  }

  function handleMutations(records) {
    for (const mutation of records) {
      if (mutation.type === "childList") {
        for (const node of mutation.addedNodes) {
          if (node.nodeType === Node.ELEMENT_NODE || node.nodeType === Node.TEXT_NODE) {
            pendingNodes.add(node);
          }
        }
      } else if (mutation.type === "characterData") {
        if (mutation.target.nodeType === Node.TEXT_NODE) pendingNodes.add(mutation.target);
      } else if (mutation.type === "attributes") {
        pendingAttrs.add({ el: mutation.target, name: mutation.attributeName });
      }
    }
    if (pendingNodes.size || pendingAttrs.size) schedule();
  }

  function setLanguage(lang) {
    current = lang === "en" ? "en" : "zh";
    document.documentElement.lang = current === "en" ? "en" : "zh-CN";
    if (current !== "en") {
      if (observer) {
        observer.disconnect();
        observer = null;
      }
      return;
    }
    if (document.body) localizeNode(document.body);
    if (!observer && document.body) {
      observer = new MutationObserver(handleMutations);
      observer.observe(document.body, {
        subtree: true,
        childList: true,
        characterData: true,
        attributes: true,
        attributeFilter: ATTRS,
      });
    }
  }

  window.MGI_I18N = { translate, setLanguage, get language() { return current; } };
})();
