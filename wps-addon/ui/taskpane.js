// MGI Audit WPS 表格任务窗格：读取当前工作簿 → 调用本机 mgiaudit 服务 → 打开结果。
// 所有脱敏、vault 加密、还原都由本地 Python 服务完成，这里只做薄交互壳。

var state = {
    mode: "mask",
    connection: null,
    workspaceDir: "",
    busy: false,
    inspect: null,
    source: null,
    choices: {},
    selectedSheets: {},
    runs: []
};

var KIND_LABELS = {
    token: "一致性 Token",
    affine: "数值仿射（仅预览）",
    scale: "比例缩放（仅预览）",
    date_shift: "日期平移（仅预览）",
    text_redact: "文本内嵌脱敏",
    keep: "保持原样"
};

function getRootApp() {
    if (typeof window.Application !== "undefined" && window.Application) {
        return window.Application;
    }
    if (typeof window.wps !== "undefined" && window.wps) {
        return window.wps;
    }
    return null;
}

function getFileSystem() {
    var app = getRootApp();
    if (app && app.FileSystem) {
        return app.FileSystem;
    }
    if (typeof window.wps !== "undefined" && window.wps && window.wps.FileSystem) {
        return window.wps.FileSystem;
    }
    return null;
}

function errorText(err) {
    if (!err) {
        return "未知错误";
    }
    return err.message ? String(err.message) : String(err);
}

function joinPath() {
    var parts = [];
    for (var i = 0; i < arguments.length; i++) {
        var value = String(arguments[i] === undefined || arguments[i] === null ? "" : arguments[i]).trim();
        if (!value) {
            continue;
        }
        if (parts.length === 0) {
            parts.push(value.replace(/[\\/]+$/, ""));
        } else {
            parts.push(value.replace(/^[\\/]+|[\\/]+$/g, ""));
        }
    }
    return parts.join("\\");
}

function dirname(path) {
    var value = String(path || "");
    var idx = Math.max(value.lastIndexOf("\\"), value.lastIndexOf("/"));
    return idx > 0 ? value.slice(0, idx) : "";
}

function basename(path) {
    var value = String(path || "");
    var idx = Math.max(value.lastIndexOf("\\"), value.lastIndexOf("/"));
    return idx >= 0 ? value.slice(idx + 1) : value;
}

function binaryToBytes(binary) {
    var text = String(binary);
    var bytes = new Uint8Array(text.length);
    for (var i = 0; i < text.length; i++) {
        bytes[i] = text.charCodeAt(i) & 255;
    }
    return bytes;
}

function arrayBufferToBinary(buffer) {
    var bytes = new Uint8Array(buffer);
    var chunks = [];
    var chunk = 0x8000;
    for (var i = 0; i < bytes.length; i += chunk) {
        chunks.push(String.fromCharCode.apply(null, bytes.subarray(i, i + chunk)));
    }
    return chunks.join("");
}

function setMessage(text, kind) {
    var box = document.getElementById("message");
    if (!text) {
        box.hidden = true;
        box.textContent = "";
        box.className = "msg";
        return;
    }
    box.textContent = text;
    box.className = "msg" + (kind ? " " + kind : "");
    box.hidden = false;
}

function setConnectionBadge(ok, cfg) {
    var badge = document.getElementById("connBadge");
    if (ok && cfg) {
        badge.textContent = "已连接";
        badge.className = "badge ok";
        badge.title = cfg.baseUrl;
    } else if (ok) {
        badge.textContent = "已连接";
        badge.className = "badge ok";
        badge.title = "";
    } else {
        badge.textContent = "未连接";
        badge.className = "badge bad";
        badge.title = "";
    }
}

function setBusy(busy) {
    state.busy = !!busy;
    var ids = ["inspectBtn", "maskBtn", "refreshConn", "refreshRuns", "connSave"];
    for (var i = 0; i < ids.length; i++) {
        var el = document.getElementById(ids[i]);
        if (!el) {
            continue;
        }
        el.disabled = state.busy || (ids[i] === "maskBtn" && !state.inspect);
    }
    var restoreButtons = document.querySelectorAll(".restore-btn");
    for (var j = 0; j < restoreButtons.length; j++) {
        restoreButtons[j].disabled = state.busy;
    }
}

function readManualConfig() {
    var url = "";
    var token = "";
    try {
        url = localStorage.getItem("mgiaudit_wps_url") || "";
        token = localStorage.getItem("mgiaudit_wps_token") || "";
    } catch (e) {}
    if (!url || !token) {
        return null;
    }
    return { baseUrl: url.replace(/\/+$/, ""), token: token, source: "manual" };
}

function getAppDataPath() {
    var app = getRootApp();
    var env = app && app.Env;
    if (!env) {
        return "";
    }
    try {
        if (typeof env.GetAppDataPath === "function") {
            var appdata = String(env.GetAppDataPath() || "").trim();
            if (appdata) {
                return appdata;
            }
        }
    } catch (e) {}
    try {
        if (typeof env.GetHomePath === "function") {
            var home = String(env.GetHomePath() || "").trim();
            if (home) {
                return home.replace(/[\\/]+$/, "") + "\\AppData\\Roaming";
            }
        }
    } catch (e) {}
    return "";
}

async function readDaemonConfig() {
    var fs = getFileSystem();
    var appdata = getAppDataPath();
    if (!fs || typeof fs.readFileString !== "function" || !appdata) {
        return null;
    }
    var path = joinPath(appdata, "mgiaudit-desktop", "daemon.json");
    var raw = "";
    try {
        raw = String(await Promise.resolve(fs.readFileString(path)) || "");
    } catch (e) {
        return null;
    }
    raw = raw.replace(/^\uFEFF/, "");
    try {
        var cfg = JSON.parse(raw);
        if (cfg && cfg.url && cfg.wps_token) {
            return {
                baseUrl: String(cfg.url).replace(/\/+$/, ""),
                token: String(cfg.wps_token),
                source: path
            };
        }
    } catch (e) {}
    return null;
}

async function fetchWithToken(cfg, path, options) {
    var headers = {};
    if (options && options.headers) {
        for (var key in options.headers) {
            if (Object.prototype.hasOwnProperty.call(options.headers, key)) {
                headers[key] = options.headers[key];
            }
        }
    }
    headers["X-MGI-WPS-Token"] = cfg.token;
    var opts = {
        method: (options && options.method) || "GET",
        headers: headers
    };
    if (options && options.body !== undefined) {
        opts.body = options.body;
    }
    var response;
    try {
        response = await fetch(cfg.baseUrl + path, opts);
    } catch (err) {
        throw new Error("无法连接本地 mgiaudit 服务（" + cfg.baseUrl + "）：" + errorText(err));
    }
    return response;
}

async function readErrorResponse(response) {
    var text = "";
    try {
        text = await response.text();
    } catch (e) {}
    var data = null;
    if (text) {
        try {
            data = JSON.parse(text);
        } catch (e) {}
    }
    if (data && typeof data === "object" && data.error) {
        return String(data.error);
    }
    if (response.status === 403) {
        return "本地服务拒绝了 WPS 访问令牌（请重启 mgiaudit 桌面版后点击“刷新连接”）";
    }
    return "请求失败（HTTP " + response.status + "）";
}

async function checkHealth(cfg) {
    var response = await fetchWithToken(cfg, "/api/health", { method: "GET" });
    if (!response.ok) {
        throw new Error(await readErrorResponse(response));
    }
    var data = await response.json();
    if (!data || !data.ok) {
        throw new Error("本地服务健康检查未通过");
    }
    return data;
}

async function loadConnection(force) {
    if (!force && state.connection) {
        return state.connection;
    }
    var candidates = [];
    var auto = await readDaemonConfig();
    if (auto) {
        candidates.push(auto);
    }
    var manual = readManualConfig();
    if (manual) {
        candidates.push(manual);
    }
    var errors = [];
    for (var i = 0; i < candidates.length; i++) {
        try {
            var health = await checkHealth(candidates[i]);
            state.connection = candidates[i];
            state.workspaceDir = String(health.workspace_dir || "");
            setConnectionBadge(true, candidates[i]);
            return candidates[i];
        } catch (err) {
            errors.push(errorText(err));
        }
    }
    state.connection = null;
    setConnectionBadge(false, null);
    var hint = "未连接到本地 mgiaudit 服务。请先启动 mgiaudit 桌面版；若已启动，请在“本地服务连接设置”中填写地址和令牌，或点击“刷新连接”。";
    if (errors.length) {
        hint += " 详情：" + errors[errors.length - 1];
    }
    throw new Error(hint);
}

async function initConnection(force) {
    try {
        await loadConnection(!!force);
        document.getElementById("connDetails").open = false;
        setMessage("", "");
        return true;
    } catch (err) {
        document.getElementById("connDetails").open = true;
        setMessage(errorText(err), "error");
        return false;
    }
}

async function apiJson(path, options) {
    var cfg = await loadConnection(false);
    var response = await fetchWithToken(cfg, path, options);
    if (!response.ok) {
        throw new Error(await readErrorResponse(response));
    }
    var text = await response.text();
    if (!text) {
        return null;
    }
    try {
        return JSON.parse(text);
    } catch (err) {
        throw new Error("本地服务返回了无法解析的数据");
    }
}

async function apiBytes(path) {
    var cfg = await loadConnection(false);
    var response = await fetchWithToken(cfg, path, { method: "GET" });
    if (!response.ok) {
        throw new Error(await readErrorResponse(response));
    }
    return await response.arrayBuffer();
}

function getActiveWorkbook() {
    var app = getRootApp();
    if (!app) {
        return null;
    }
    try {
        return app.ActiveWorkbook || null;
    } catch (e) {
        return null;
    }
}

function getWorkbookPath(wb) {
    if (!wb) {
        return "";
    }
    var full = "";
    var name = "";
    try {
        full = String(wb.FullName || "").trim();
    } catch (e) {}
    try {
        name = String(wb.Name || "").trim();
    } catch (e) {}
    if (full && full !== name) {
        return full;
    }
    try {
        var path = String(wb.Path || "").trim();
        if (path && name) {
            return joinPath(path, name);
        }
    } catch (e) {}
    return full;
}

function openWorkbook(path) {
    var app = getRootApp();
    if (app && app.Workbooks && typeof app.Workbooks.Open === "function") {
        app.Workbooks.Open(path);
        return true;
    }
    if (typeof window.wps !== "undefined" && window.wps &&
        typeof window.wps.EtApplication === "function") {
        var et = window.wps.EtApplication();
        if (et && et.Workbooks && typeof et.Workbooks.Open === "function") {
            et.Workbooks.Open(path);
            return true;
        }
    }
    return false;
}

function fileExists(fs, path) {
    try {
        if (fs && typeof fs.Exists === "function") {
            return !!fs.Exists(path);
        }
        if (fs && typeof fs.existsSync === "function") {
            return !!fs.existsSync(path);
        }
    } catch (e) {}
    return false;
}

function uniqueLocalPath(dir, name) {
    var fs = getFileSystem();
    var dot = name.lastIndexOf(".");
    var stem = dot > 0 ? name.slice(0, dot) : name;
    var ext = dot > 0 ? name.slice(dot) : "";
    var counter = 1;
    while (true) {
        var candidate = joinPath(dir, counter === 1 ? name : (stem + "_" + counter + ext));
        if (!fileExists(fs, candidate)) {
            return candidate;
        }
        counter++;
    }
}

function windowsPathFromHost(path) {
    var value = String(path || "").trim();
    if (!value) {
        return "";
    }
    if (/^[A-Za-z]:[\\/]/.test(value)) {
        return value.replace(/\//g, "\\");
    }
    var mnt = value.match(/^\/mnt\/([A-Za-z])\/(.*)$/);
    if (mnt) {
        return mnt[1].toUpperCase() + ":\\" + mnt[2].replace(/\//g, "\\");
    }
    return "";
}

function backendOutputPath(result) {
    var root = windowsPathFromHost(state.workspaceDir);
    var rel = result && (result.saved_path || result.saved_name || result.output_name);
    if (!root || !rel) {
        return "";
    }
    return joinPath(root, String(rel));
}

async function writeLocalFile(dir, name, buffer) {
    var fs = getFileSystem();
    if (!fs || typeof fs.writeAsBinaryString !== "function") {
        throw new Error("当前 WPS 版本不支持文件写入接口");
    }
    if (!dir) {
        throw new Error("找不到可写入的输出目录");
    }
    var target = uniqueLocalPath(dir, name);
    var binary = arrayBufferToBinary(buffer);
    await Promise.resolve(fs.writeAsBinaryString(target, binary));
    return target;
}

function showResult(boxId, text, path) {
    var box = document.getElementById(boxId);
    box.textContent = "";
    var line = document.createElement("div");
    line.textContent = text;
    box.appendChild(line);
    if (path) {
        var actions = document.createElement("div");
        actions.className = "actions";
        var button = document.createElement("button");
        button.type = "button";
        button.className = "primary";
        button.textContent = "打开结果文件";
        button.addEventListener("click", function () {
            try {
                if (!openWorkbook(path)) {
                    setMessage("当前 WPS 无法打开文件，请手动打开：" + path, "error");
                }
            } catch (err) {
                setMessage("打开结果文件失败：" + errorText(err) + "（" + path + "）", "error");
            }
        });
        actions.appendChild(button);
        box.appendChild(actions);
    }
    box.hidden = false;
}

function tryOpen(path) {
    try {
        if (openWorkbook(path)) {
            setMessage("已生成并打开：" + path, "ok");
            return;
        }
    } catch (e) {}
    setMessage("已生成：" + path + "（未能自动打开，请点击“打开结果文件”）", "ok");
}

async function inspectActiveWorkbook() {
    if (state.busy) {
        return;
    }
    setBusy(true);
    setMessage("正在读取当前工作簿…", "");
    try {
        await loadConnection(true);
        var wb = getActiveWorkbook();
        if (!wb) {
            throw new Error("请先在 WPS 表格中打开一个 .xlsx 或 .xls 工作簿");
        }
        var fullName = getWorkbookPath(wb);
        var name = "";
        try {
            name = String(wb.Name || "").trim();
        } catch (e) {}
        if (!name) {
            name = basename(fullName);
        }
        if (!fullName || fullName === name) {
            throw new Error("当前工作簿尚未保存到本地，请先保存后再脱敏");
        }
        var lower = name.toLowerCase();
        if (lower.slice(-5) !== ".xlsx" && lower.slice(-4) !== ".xls") {
            throw new Error("当前仅支持 .xlsx 和 .xls 工作簿");
        }
        try {
            wb.Save();
        } catch (saveErr) {
            throw new Error("保存当前工作簿失败，请先手动保存：" + errorText(saveErr));
        }
        var fs = getFileSystem();
        if (!fs || typeof fs.readAsBinaryString !== "function") {
            throw new Error("当前 WPS 版本不支持文件读取接口");
        }
        var binary = await Promise.resolve(fs.readAsBinaryString(fullName));
        var bytes = null;
        if (typeof binary === "string") {
            bytes = binaryToBytes(binary);
        } else if (binary && typeof ArrayBuffer !== "undefined" && binary instanceof ArrayBuffer) {
            bytes = new Uint8Array(binary);
        } else if (binary && binary.buffer && typeof ArrayBuffer !== "undefined" && binary.buffer instanceof ArrayBuffer) {
            bytes = new Uint8Array(binary.buffer);
        }
        if (!bytes) {
            throw new Error("读取当前工作簿失败");
        }
        var blob = new Blob([bytes], { type: "application/octet-stream" });
        var data = await apiJson("/api/inspect", {
            method: "POST",
            headers: {
                "Content-Type": "application/octet-stream",
                "X-Filename": encodeURIComponent(name)
            },
            body: blob
        });
        state.inspect = data;
        state.source = { name: name, fullName: fullName, dir: dirname(fullName) };
        state.choices = {};
        state.selectedSheets = {};
        for (var i = 0; i < (data.sheets || []).length; i++) {
            var sheet = data.sheets[i];
            state.selectedSheets[sheet.sheet] = true;
            state.choices[sheet.sheet] = {};
            for (var j = 0; j < (sheet.columns || []).length; j++) {
                var col = sheet.columns[j];
                state.choices[sheet.sheet][col.name] = col.kind || "keep";
            }
        }
        renderPolicies();
        document.getElementById("maskBtn").disabled = false;
        document.getElementById("inspectBtn").textContent = "重新读取当前工作簿";
        document.getElementById("fileInfo").textContent =
            "来源：" + data.filename + "（" + (data.sheets || []).length + " 个工作表）";
        var resultBox = document.getElementById("maskResult");
        resultBox.hidden = true;
        resultBox.textContent = "";
        setMessage("已读取工作簿，请确认各列的脱敏策略后生成副本。", "ok");
    } catch (err) {
        if (!state.connection) {
            document.getElementById("connDetails").open = true;
        }
        setMessage(errorText(err), "error");
    } finally {
        setBusy(false);
    }
}

function renderPolicies() {
    var box = document.getElementById("policyBox");
    box.textContent = "";
    if (!state.inspect) {
        return;
    }
    var sheets = state.inspect.sheets || [];
    for (var i = 0; i < sheets.length; i++) {
        var sheet = sheets[i];
        var details = document.createElement("details");
        details.className = "sheet";
        details.open = true;
        var summary = document.createElement("summary");
        var checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.checked = state.selectedSheets[sheet.sheet] !== false;
        (function (sheetName, cb) {
            cb.addEventListener("change", function () {
                state.selectedSheets[sheetName] = cb.checked;
            });
        })(sheet.sheet, checkbox);
        summary.appendChild(checkbox);
        var sheetLabel = document.createElement("label");
        sheetLabel.textContent = sheet.sheet + "（" + sheet.rows + " 行 × " + sheet.cols + " 列）";
        summary.appendChild(sheetLabel);
        details.appendChild(summary);

        var table = document.createElement("table");
        table.className = "policy";
        var head = document.createElement("tr");
        var widths = [["列名", "col-name"], ["示例", "col-sample"], ["脱敏方式", "col-kind"]];
        for (var h = 0; h < widths.length; h++) {
            var th = document.createElement("th");
            th.className = widths[h][1];
            th.textContent = widths[h][0];
            head.appendChild(th);
        }
        table.appendChild(head);
        var columns = sheet.columns || [];
        for (var c = 0; c < columns.length; c++) {
            var col = columns[c];
            var row = document.createElement("tr");
            var nameTd = document.createElement("td");
            nameTd.className = "col-name";
            nameTd.textContent = col.name;
            row.appendChild(nameTd);
            var sampleTd = document.createElement("td");
            sampleTd.className = "col-sample";
            sampleTd.textContent = col.sample === null || col.sample === undefined ? "（空）" : String(col.sample);
            row.appendChild(sampleTd);
            var kindTd = document.createElement("td");
            kindTd.className = "col-kind";
            var select = document.createElement("select");
            var allowed = Array.isArray(col.allowed) && col.allowed.length ? col.allowed.slice() : ["keep", "token"];
            var current = state.choices[sheet.sheet][col.name] || col.kind || "keep";
            if (allowed.indexOf(current) < 0) {
                allowed.push(current);
            }
            for (var a = 0; a < allowed.length; a++) {
                var option = document.createElement("option");
                option.value = allowed[a];
                option.textContent = KIND_LABELS[allowed[a]] || allowed[a];
                select.appendChild(option);
            }
            select.value = current;
            (function (sheetName, colName, el) {
                el.addEventListener("change", function () {
                    state.choices[sheetName][colName] = el.value;
                });
            })(sheet.sheet, col.name, select);
            kindTd.appendChild(select);
            row.appendChild(kindTd);
            table.appendChild(row);
        }
        details.appendChild(table);
        box.appendChild(details);
    }
}

async function generateMask() {
    if (state.busy) {
        return;
    }
    if (!state.inspect || !state.source) {
        setMessage("请先读取当前工作簿。", "error");
        return;
    }
    var selected = [];
    for (var s = 0; s < state.inspect.sheets.length; s++) {
        var sheetName = state.inspect.sheets[s].sheet;
        if (state.selectedSheets[sheetName] !== false) {
            selected.push(sheetName);
        }
    }
    if (!selected.length) {
        setMessage("请至少选择一个工作表。", "error");
        return;
    }
    var states = {};
    for (var i = 0; i < selected.length; i++) {
        var sheet = null;
        for (var k = 0; k < state.inspect.sheets.length; k++) {
            if (state.inspect.sheets[k].sheet === selected[i]) {
                sheet = state.inspect.sheets[k];
                break;
            }
        }
        if (!sheet) {
            continue;
        }
        var perColumn = {};
        var sheetColumns = sheet.columns || [];
        for (var j = 0; j < sheetColumns.length; j++) {
            var col = sheetColumns[j];
            perColumn[col.name] = { kind: state.choices[sheet.sheet][col.name] || col.kind || "keep" };
        }
        states[sheet.sheet] = perColumn;
    }
    setBusy(true);
    setMessage("正在应用脱敏策略并生成副本…", "");
    try {
        await loadConnection(false);
        var result = await apiJson("/api/mask", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                file_id: state.inspect.file_id,
                selected_sheets: selected,
                states: states
            })
        });
        if (!result || !result.download_url) {
            throw new Error("本地服务没有返回脱敏文件");
        }
        var target = backendOutputPath(result);
        if (!target || !fileExists(getFileSystem(), target)) {
            var fileName = result.saved_name || result.output_name || (state.source.name.replace(/\.[^.]+$/, "") + "_masked.xlsx");
            var buffer = await apiBytes(result.download_url);
            target = await writeLocalFile(state.source.dir, fileName, buffer);
        }
        var summary = "脱敏副本已生成：" + target;
        if (result.run && result.run.id) {
            summary += "（记录 " + result.run.id + "）";
        }
        showResult("maskResult", summary, target);
        tryOpen(target);
    } catch (err) {
        setMessage(errorText(err), "error");
    } finally {
        setBusy(false);
    }
}

async function refreshRuns() {
    if (state.busy) {
        return;
    }
    setBusy(true);
    setMessage("正在读取脱敏记录…", "");
    try {
        await loadConnection(false);
        var data = await apiJson("/api/runs", { method: "GET" });
        state.runs = (data && data.runs) || [];
        renderRuns();
        setMessage("", "");
    } catch (err) {
        setMessage(errorText(err), "error");
    } finally {
        setBusy(false);
    }
}

function renderRuns() {
    var box = document.getElementById("runsBox");
    box.textContent = "";
    if (!state.runs.length) {
        var empty = document.createElement("div");
        empty.className = "muted";
        empty.textContent = "暂无脱敏记录。";
        box.appendChild(empty);
        return;
    }
    for (var i = 0; i < state.runs.length; i++) {
        var run = state.runs[i];
        var card = document.createElement("div");
        card.className = "run-card";
        var title = document.createElement("div");
        title.className = "run-title";
        title.textContent = run.source_filename || "未命名文件";
        card.appendChild(title);
        var meta = document.createElement("div");
        meta.className = "muted";
        meta.textContent = (run.masked_filename || "") +
            " · " + (run.created_at || "") +
            " · " + (run.rows || 0) + " 行 / " + (run.columns || 0) + " 列";
        card.appendChild(meta);
        var button = document.createElement("button");
        button.type = "button";
        button.className = "primary restore-btn";
        button.textContent = "还原为新文件";
        button.disabled = state.busy;
        (function (runItem) {
            button.addEventListener("click", function () {
                restoreRun(runItem);
            });
        })(run);
        card.appendChild(button);
        box.appendChild(card);
    }
}

function restoreDirectory() {
    var wb = getActiveWorkbook();
    var full = getWorkbookPath(wb);
    if (full) {
        var dir = dirname(full);
        if (dir) {
            return dir;
        }
    }
    var app = getRootApp();
    var env = app && app.Env;
    try {
        if (env && typeof env.GetHomePath === "function") {
            var home = String(env.GetHomePath() || "").trim();
            if (home) {
                return home;
            }
        }
    } catch (e) {}
    return "";
}

async function restoreRun(run) {
    if (state.busy || !run || !run.id) {
        return;
    }
    setBusy(true);
    setMessage("正在还原 " + (run.source_filename || run.id) + "…", "");
    try {
        await loadConnection(false);
        var result = await apiJson("/api/restore/run", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ run_id: run.id })
        });
        if (!result || !result.download_url) {
            throw new Error("本地服务没有返回还原文件");
        }
        var target = backendOutputPath(result);
        if (!target || !fileExists(getFileSystem(), target)) {
            var dir = restoreDirectory();
            if (!dir) {
                throw new Error("找不到可写入的输出目录，请先打开一个工作簿");
            }
            var fileName = result.output_name || ((run.source_filename || "数据").replace(/\.[^.]+$/, "") + "_restored.xlsx");
            var buffer = await apiBytes(result.download_url);
            target = await writeLocalFile(dir, fileName, buffer);
        }
        var extra = "";
        if (result.unresolved_tokens) {
            extra = "；仍有 " + result.unresolved_tokens + " 个 Token 未还原";
        }
        showResult("restoreResult", "还原文件已生成：" + target + extra, target);
        tryOpen(target);
    } catch (err) {
        setMessage(errorText(err), "error");
    } finally {
        setBusy(false);
    }
}

function init() {
    var hash = String(window.location.hash || "");
    state.mode = hash.indexOf("restore") >= 0 ? "restore" : "mask";
    document.getElementById("modeTitle").textContent = state.mode === "restore" ? "数据还原" : "数据脱敏";
    document.getElementById("maskPanel").hidden = state.mode !== "mask";
    document.getElementById("restorePanel").hidden = state.mode !== "restore";

    document.getElementById("inspectBtn").addEventListener("click", inspectActiveWorkbook);
    document.getElementById("maskBtn").addEventListener("click", generateMask);
    document.getElementById("refreshRuns").addEventListener("click", refreshRuns);
    document.getElementById("refreshConn").addEventListener("click", async function () {
        var ok = await initConnection(true);
        if (ok && state.mode === "restore" && state.connection) {
            refreshRuns();
        }
    });
    document.getElementById("connSave").addEventListener("click", async function () {
        var url = String(document.getElementById("connUrl").value || "").trim();
        var token = String(document.getElementById("connToken").value || "").trim();
        if (!url || !token) {
            setMessage("请填写服务地址和访问令牌。", "error");
            return;
        }
        try {
            localStorage.setItem("mgiaudit_wps_url", url);
            localStorage.setItem("mgiaudit_wps_token", token);
        } catch (e) {}
        state.connection = null;
        var ok = await initConnection(true);
        if (ok && state.mode === "restore") {
            refreshRuns();
        }
    });

    initConnection(true).then(function (ok) {
        if (ok && state.mode === "restore") {
            refreshRuns();
        }
    });
}

if (document.readyState === "complete") {
    init();
} else {
    window.onload = init;
}
