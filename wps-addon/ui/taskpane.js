// MGI Audit WPS 表格任务窗格：读取当前工作簿 → 调用本机 mgiaudit 服务 → 打开结果。
// 所有脱敏、vault 加密、还原都由本地 Python 服务完成，这里只做薄交互壳。

var state = {
    mode: "mask",
    format: "excel",
    connection: null,
    workspaceDir: "",
    busy: false,
    inspect: null,
    source: null,
    choices: {},
    selectedSheets: {},
    runs: [],
    doc: null
};

var KIND_LABELS = {
    token: "一致性 Token",
    affine: "数值仿射（仅预览）",
    scale: "比例缩放（仅预览）",
    date_shift: "日期平移（仅预览）",
    text_redact: "文本内嵌脱敏",
    keep: "保持原样"
};

function getRootApps() {
    var roots = [];
    if (typeof window.Application !== "undefined" && window.Application) {
        roots.push(window.Application);
    }
    if (typeof window.wps !== "undefined" && window.wps &&
        roots.indexOf(window.wps) < 0) {
        roots.push(window.wps);
    }
    return roots;
}

function getRootApp() {
    var roots = getRootApps();
    return roots.length ? roots[0] : null;
}

function getFileSystem() {
    var roots = getRootApps();
    for (var i = 0; i < roots.length; i++) {
        if (roots[i] && roots[i].FileSystem) {
            return roots[i].FileSystem;
        }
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
    var ids = [
        "inspectBtn",
        "maskBtn",
        "browseProcessedBtn",
        "browseMaskedBtn",
        "restoreProcessedBtn",
        "browseDocBtn",
        "docInspectBtn",
        "docAddFieldBtn",
        "docMaskBtn",
        "browseDocModifiedBtn",
        "browseDocMaskedBtn",
        "docRestoreBtn",
        "refreshConn",
        "refreshRuns",
        "connSave"
    ];
    for (var i = 0; i < ids.length; i++) {
        var el = document.getElementById(ids[i]);
        if (!el) {
            continue;
        }
        var locked = state.busy;
        if (ids[i] === "maskBtn" && !state.inspect) {
            locked = true;
        }
        if (ids[i] === "docMaskBtn" && !(state.doc && state.doc.fileId)) {
            locked = true;
        }
        el.disabled = locked;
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
    var roots = getRootApps();
    for (var i = 0; i < roots.length; i++) {
        var env = roots[i] && roots[i].Env;
        if (!env) {
            continue;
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
    }
    return "";
}

function readEmbeddedConfig() {
    var cfg = window.MGI_WPS_CONNECTION;
    if (cfg && cfg.url && cfg.token) {
        return {
            baseUrl: String(cfg.url).replace(/\/+$/, ""),
            token: String(cfg.token),
            source: "connection.js"
        };
    }
    return null;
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
        return "本地服务拒绝了 WPS 访问令牌（请重启 WPS 插件或点击“刷新连接”）";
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

function addCandidate(candidates, seen, cfg) {
    if (!cfg || !cfg.baseUrl || !cfg.token) {
        return;
    }
    var key = cfg.baseUrl + "|" + cfg.token;
    if (seen[key]) {
        return;
    }
    seen[key] = true;
    candidates.push(cfg);
}

async function loadConnection(force) {
    if (!force && state.connection) {
        return state.connection;
    }
    var candidates = [];
    var seen = {};
    addCandidate(candidates, seen, readEmbeddedConfig());
    addCandidate(candidates, seen, await readDaemonConfig());
    addCandidate(candidates, seen, readManualConfig());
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
    var hint = "未连接到本地 mgiaudit 服务。";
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

function sleep(ms) {
    return new Promise(function (resolve) {
        setTimeout(resolve, ms);
    });
}

function loadScriptOnce(src) {
    return new Promise(function (resolve) {
        var old = document.getElementById("mgi-connection-script");
        if (old && old.parentNode) {
            old.parentNode.removeChild(old);
        }
        var script = document.createElement("script");
        script.id = "mgi-connection-script";
        script.type = "text/javascript";
        script.src = src;
        script.onload = function () {
            resolve(true);
        };
        script.onerror = function () {
            resolve(false);
        };
        document.head.appendChild(script);
    });
}

async function reloadConnectionScript() {
    var stamp = String(new Date().getTime());
    var ok = await loadScriptOnce("connection.js?t=" + stamp);
    if (!ok) {
        ok = await loadScriptOnce("connection.js");
    }
    return ok;
}

async function connectOrStart(force) {
    await reloadConnectionScript();
    try {
        await loadConnection(!!force);
        document.getElementById("connDetails").open = false;
        setMessage("", "");
        return true;
    } catch (firstErr) {
        // 不在 WPS 内调用外部程序（会触发 WPS 安全警告）；只等待登录自启脚本启动后端。
        setMessage("未检测到本地服务，正在等待登录自启的后台服务就绪…", "");
        var deadline = Date.now() + 30000;
        while (Date.now() < deadline) {
            await sleep(700);
            await reloadConnectionScript();
            try {
                await loadConnection(true);
                document.getElementById("connDetails").open = false;
                setMessage("本地 mgiaudit 服务已连接。", "ok");
                return true;
            } catch (e) {}
        }
        document.getElementById("connDetails").open = true;
        setMessage(
            "本地 mgiaudit 服务尚未就绪。请运行 %APPDATA%\\kingsoft\\wps\\jsaddons\\" +
            "mgiaudit_0.1.0\\start-backend.vbs 后点击“刷新连接”，并查看 " +
            "%APPDATA%\\mgiaudit-desktop\\wps-launcher.log。详情：" +
            errorText(firstErr),
            "error"
        );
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

function openLocalFile(path) {
    var low = String(path || "").toLowerCase();
    if (low.slice(-5) === ".xlsx" || low.slice(-4) === ".xls") {
        return openWorkbook(path);
    }
    var roots = getRootApps();
    for (var i = 0; i < roots.length; i++) {
        var app = roots[i];
        if (app && app.Documents && typeof app.Documents.Open === "function") {
            try {
                app.Documents.Open(path);
                return true;
            } catch (e) {}
        }
    }
    if (typeof window.wps !== "undefined" && window.wps &&
        typeof window.wps.WpsApplication === "function") {
        try {
            var wa = window.wps.WpsApplication();
            if (wa && wa.Documents && typeof wa.Documents.Open === "function") {
                wa.Documents.Open(path);
                return true;
            }
        } catch (e) {}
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
                if (!openLocalFile(path)) {
                    setMessage("当前 WPS 无法打开该文件，请手动打开：" + path, "error");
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
        if (openLocalFile(path)) {
            setMessage("已生成并打开：" + path, "ok");
            return;
        }
    } catch (e) {}
    setMessage("已生成：" + path + "（未能自动打开，请点击“打开结果文件”或手动打开）", "ok");
}

async function readCurrentWorkbook(requireXlsx) {
    var wb = getActiveWorkbook();
    if (!wb) {
        throw new Error("请先在 WPS 表格中打开一个已保存的工作簿");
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
        throw new Error("当前工作簿尚未保存到本地，请先保存");
    }
    var lower = name.toLowerCase();
    if (requireXlsx) {
        if (lower.slice(-5) !== ".xlsx") {
            throw new Error("还原修改后的工作簿仅支持 .xlsx，请先在 WPS 中另存为 .xlsx");
        }
    } else if (lower.slice(-5) !== ".xlsx" && lower.slice(-4) !== ".xls") {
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
    return { name: name, fullName: fullName, dir: dirname(fullName), bytes: bytes };
}

async function inspectActiveWorkbook() {
    if (state.busy) {
        return;
    }
    setBusy(true);
    setMessage("正在读取当前工作簿…", "");
    try {
        await loadConnection(true);
        var src = await readCurrentWorkbook(false);
        var name = src.name;
        var fullName = src.fullName;
        var bytes = src.bytes;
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
        state.source = { name: name, fullName: fullName, dir: src.dir };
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

function pickLocalFile(title, filterLabel, filterPattern) {
    var roots = getRootApps();
    var lastErr = null;
    for (var i = 0; i < roots.length; i++) {
        var app = roots[i];
        if (!app || typeof app.FileDialog !== "function") {
            continue;
        }
        try {
            // msoFileDialogFilePicker = 3
            var dialog = app.FileDialog(3);
            try { dialog.Title = title || "选择文件"; } catch (e) {}
            try { dialog.AllowMultiSelect = false; } catch (e) {}
            try { dialog.ButtonName = "选择"; } catch (e) {}
            try { dialog.InitialFileName = ""; } catch (e) {}
            try {
                dialog.Filters.Clear();
                dialog.Filters.Add(filterLabel || "文件", filterPattern || "*.*", 1);
            } catch (e) {}
            try { dialog.FilterIndex = 1; } catch (e) {}
            var shown = dialog.Show();
            if (shown !== -1) {
                return null;
            }
            if (!dialog.SelectedItems || !dialog.SelectedItems.Count) {
                return null;
            }
            var selected = dialog.SelectedItems.Item(1);
            if (selected && typeof selected === "object") {
                selected = selected.Path || selected.Name || String(selected);
            }
            return String(selected || "");
        } catch (err) {
            lastErr = err;
        }
    }
    throw new Error("当前 WPS 版本不支持文件选择对话框" +
        (lastErr ? "：" + errorText(lastErr) : ""));
}

function pickWorkbookFile(title) {
    return pickLocalFile(title, "Excel 工作簿 (*.xlsx)", "*.xlsx");
}

function pickDocFile(titlePrefix) {
    if (state.format === "word") {
        return pickLocalFile(
            titlePrefix + " Word 文档（.docx）",
            "Word 文档 (*.docx)",
            "*.docx"
        );
    }
    return pickLocalFile(
        titlePrefix + " PDF 文档（.pdf）",
        "PDF 文档 (*.pdf)",
        "*.pdf"
    );
}

async function readLocalFileBytes(path) {
    var fs = getFileSystem();
    if (!fs || typeof fs.readAsBinaryString !== "function") {
        throw new Error("当前 WPS 版本不支持文件读取接口");
    }
    var binary = await Promise.resolve(fs.readAsBinaryString(path));
    var bytes = null;
    if (typeof binary === "string") {
        bytes = binaryToBytes(binary);
    } else if (binary && typeof ArrayBuffer !== "undefined" && binary instanceof ArrayBuffer) {
        bytes = new Uint8Array(binary);
    } else if (binary && binary.buffer && typeof ArrayBuffer !== "undefined" && binary.buffer instanceof ArrayBuffer) {
        bytes = new Uint8Array(binary.buffer);
    }
    if (!bytes) {
        throw new Error("读取所选文件失败");
    }
    return { name: basename(path), fullName: path, dir: dirname(path), bytes: bytes };
}

async function readWorkbookFile(path) {
    var name = basename(path);
    if (name.toLowerCase().slice(-5) !== ".xlsx") {
        throw new Error("该还原流程仅支持 .xlsx 工作簿；.xls 请先另存为 .xlsx");
    }
    return await readLocalFileBytes(path);
}

function documentKindFromName(name) {
    var lower = String(name || "").toLowerCase();
    if (lower.slice(-5) === ".docx") {
        return "word";
    }
    if (lower.slice(-4) === ".pdf") {
        return "pdf";
    }
    if (lower.slice(-4) === ".doc") {
        throw new Error(".doc 旧格式暂不支持，请先在 WPS 中另存为 .docx");
    }
    return "";
}

async function readDocumentFile(path, expectedKind) {
    var name = basename(path);
    var kind = documentKindFromName(name);
    if (!kind) {
        throw new Error("文档仅支持 .docx / .pdf");
    }
    if (expectedKind && kind !== expectedKind) {
        throw new Error("文件扩展名与当前格式不一致，请切换到对应格式标签后再操作");
    }
    var src = await readLocalFileBytes(path);
    src.kind = kind;
    return src;
}

function updateProcessedSelectionInfo() {
    var cPath = String(document.getElementById("processedPath").value || "").trim();
    var bPath = String(document.getElementById("maskedPath").value || "").trim();
    var lines = [];
    if (cPath) {
        lines.push("修改文件 C：" + cPath);
    }
    if (bPath) {
        lines.push("脱敏副本 B：" + bPath);
    }
    document.getElementById("processedInfo").textContent = lines.join("；");
}

function browseProcessedFile() {
    if (state.busy) {
        return;
    }
    try {
        var path = pickWorkbookFile("选择修改/另存后的工作簿 C（.xlsx）");
        if (!path) {
            return;
        }
        document.getElementById("processedPath").value = path;
        updateProcessedSelectionInfo();
        setMessage("", "");
    } catch (err) {
        setMessage(errorText(err), "error");
    }
}

function browseMaskedFile() {
    if (state.busy) {
        return;
    }
    try {
        var path = pickWorkbookFile("选择 C 对应的脱敏副本 B（.xlsx）");
        if (!path) {
            return;
        }
        document.getElementById("maskedPath").value = path;
        updateProcessedSelectionInfo();
        setMessage("", "");
    } catch (err) {
        setMessage(errorText(err), "error");
    }
}

async function restoreProcessedWorkbook() {
    if (state.busy) {
        return;
    }
    setBusy(true);
    setMessage("正在读取所选文件…", "");
    try {
        await loadConnection(false);
        var cPath = String(document.getElementById("processedPath").value || "").trim();
        var bPath = String(document.getElementById("maskedPath").value || "").trim();
        if (!cPath) {
            throw new Error("请先点击“浏览选择修改文件 C…”选择修改后的工作簿 C（.xlsx）");
        }
        if (!bPath) {
            throw new Error("请先点击“浏览选择脱敏副本 B…”选择 C 对应的脱敏副本 B（.xlsx）");
        }
        updateProcessedSelectionInfo();
        var cSrc = await readWorkbookFile(cPath);
        var bSrc = await readWorkbookFile(bPath);

        setMessage("正在识别所选脱敏副本 B 对应的脱敏记录…", "");
        var resolved = await apiJson("/api/restore/processed/resolve-masked", {
            method: "POST",
            headers: {
                "Content-Type": "application/octet-stream",
                "X-Filename": encodeURIComponent(bSrc.name)
            },
            body: new Blob([bSrc.bytes], { type: "application/octet-stream" })
        });
        if (!resolved || !resolved.run_id) {
            throw new Error("所选脱敏副本 B 未匹配到本机脱敏记录：" + bPath);
        }

        setMessage("正在扫描 C 中的 Token 并准备还原…", "");
        var inspected = await apiJson("/api/restore/processed/inspect", {
            method: "POST",
            headers: {
                "Content-Type": "application/octet-stream",
                "X-Filename": encodeURIComponent(cSrc.name)
            },
            body: new Blob([cSrc.bytes], { type: "application/octet-stream" })
        });
        var tokenCount = Number((inspected && inspected.tokens_found) || 0);
        if (tokenCount <= 0) {
            throw new Error(
                "所选修改文件 C 未发现 ⟦T:...⟧ Token：" + cPath +
                "。请确认选中的是脱敏后修改得到的文件 C。"
            );
        }
        var runs = (inspected && inspected.runs) || [];
        for (var i = 0; i < runs.length; i++) {
            if (runs[i].id === resolved.run_id && Number(runs[i].token_hits || 0) <= 0) {
                throw new Error(
                    "所选脱敏副本 B 对应的脱敏记录与 C 中的 Token 不匹配，请确认 B 是 C 所基于的脱敏副本。"
                );
            }
        }

        setMessage("正在用所选脱敏副本 B 对应的记录还原 C…", "");
        var result = await apiJson("/api/restore/processed/apply", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                file_id: inspected.file_id,
                run_id: resolved.run_id
            })
        });
        if (!result || !result.download_url) {
            throw new Error("本地服务没有返回还原结果");
        }
        var target = backendOutputPath(result);
        if (!target || !fileExists(getFileSystem(), target)) {
            var dir = cSrc.dir || restoreDirectory();
            if (!dir) {
                throw new Error("找不到可写入的输出目录，请先打开一个工作簿");
            }
            var fileName = result.output_name || (cSrc.name.replace(/\.[^.]+$/, "") + "_restored.xlsx");
            var buffer = await apiBytes(result.download_url);
            target = await writeLocalFile(dir, fileName, buffer);
        }
        var summary = "已按所选脱敏副本「" + (resolved.masked_filename || bSrc.name) +
            "」对应的记录还原 C：" + target +
            "；还原 Token " + Number(result.replaced_tokens || 0) + " 处" +
            "；数值 " + Number(result.restored_numbers || 0) + " 格" +
            "；日期 " + Number(result.restored_dates || 0) + " 格" +
            "；变更单元格 " + Number(result.changed_cells || 0) + " 个";
        if (Number(result.unresolved_tokens || 0) > 0) {
            summary += "；仍有 " + result.unresolved_tokens + " 个 Token 未还原（可能不属于所选脱敏记录）";
        }
        var ambiguous = result.ambiguous_columns || [];
        if (ambiguous.length) {
            summary += "；未还原歧义列：" + ambiguous.slice(0, 3).join("、") +
                (ambiguous.length > 3 ? " 等" : "");
        }
        showResult("restoreResult", summary, target);
        tryOpen(target);
    } catch (err) {
        if (!state.connection) {
            document.getElementById("connDetails").open = true;
        }
        setMessage(errorText(err), "error");
    } finally {
        setBusy(false);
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

function detectHostFormat() {
    var roots = getRootApps();
    for (var i = 0; i < roots.length; i++) {
        var app = roots[i];
        if (!app) {
            continue;
        }
        if (app.Documents && !app.Workbooks) {
            return "word";
        }
        if (app.ActiveDocument && !app.ActiveWorkbook) {
            return "word";
        }
    }
    return "excel";
}

function formatLabel(format) {
    if (format === "word") {
        return "Word";
    }
    if (format === "pdf") {
        return "PDF";
    }
    return "表格";
}

function updateDocPlaceholders() {
    var isWord = state.format === "word";
    var p1 = document.getElementById("docPath");
    var p2 = document.getElementById("docModifiedPath");
    var p3 = document.getElementById("docMaskedPath");
    if (p1) {
        p1.placeholder = isWord ? "C:\\...\\文档.docx" : "C:\\...\\文档.pdf";
    }
    if (p2) {
        p2.placeholder = isWord ? "C:\\...\\修改后的文档.docx" : "C:\\...\\修改后的文档.pdf";
    }
    if (p3) {
        p3.placeholder = isWord ? "C:\\...\\脱敏文档.docx" : "C:\\...\\脱敏文档.pdf";
    }
}

function setFormat(format) {
    if (format !== "excel" && format !== "word" && format !== "pdf") {
        format = "excel";
    }
    var changed = state.format !== format;
    if (changed) {
        state.doc = null;
        var pathInput = document.getElementById("docPath");
        if (pathInput) {
            pathInput.value = "";
        }
        var box = document.getElementById("docFieldsBox");
        if (box) {
            box.textContent = "";
        }
        var maskResult = document.getElementById("docMaskResult");
        if (maskResult) {
            maskResult.hidden = true;
            maskResult.textContent = "";
        }
        var restoreResult = document.getElementById("docRestoreResult");
        if (restoreResult) {
            restoreResult.hidden = true;
            restoreResult.textContent = "";
        }
    }
    state.format = format;
    var tabs = {
        excel: document.getElementById("fmtExcel"),
        word: document.getElementById("fmtWord"),
        pdf: document.getElementById("fmtPdf")
    };
    for (var key in tabs) {
        if (tabs[key]) {
            tabs[key].className = key === format ? "active" : "";
        }
    }
    var isExcel = format === "excel";
    document.getElementById("maskPanel").hidden = !(state.mode === "mask" && isExcel);
    document.getElementById("restorePanel").hidden = !(state.mode === "restore" && isExcel);
    document.getElementById("docMaskPanel").hidden = !(state.mode === "mask" && !isExcel);
    document.getElementById("docRestorePanel").hidden = !(state.mode === "restore" && !isExcel);
    document.getElementById("modeTitle").textContent =
        (state.mode === "restore" ? "数据还原" : "数据脱敏") + " · " + formatLabel(format);
    updateDocPlaceholders();
    var maskBtn = document.getElementById("docMaskBtn");
    if (maskBtn) {
        maskBtn.disabled = state.busy || !(state.doc && state.doc.fileId);
    }
}

function browseDocFile() {
    if (state.busy) {
        return;
    }
    try {
        var path = pickDocFile("选择要脱敏的");
        if (!path) {
            return;
        }
        document.getElementById("docPath").value = path;
        setMessage("", "");
    } catch (err) {
        setMessage(errorText(err), "error");
    }
}

function renderDocFields() {
    var box = document.getElementById("docFieldsBox");
    box.textContent = "";
    if (!state.doc) {
        return;
    }
    var fields = state.doc.fields || [];
    if (!fields.length) {
        var empty = document.createElement("div");
        empty.className = "muted";
        empty.textContent = "暂无字段：请在下方输入要脱敏的字段原文并点击“添加字段”（区分大小写）。";
        box.appendChild(empty);
        return;
    }
    for (var i = 0; i < fields.length; i++) {
        var field = fields[i];
        var row = document.createElement("div");
        row.className = "doc-field-row";
        var checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.checked = field.checked !== false;
        (function (idx, el) {
            el.addEventListener("change", function () {
                if (state.doc && state.doc.fields[idx]) {
                    state.doc.fields[idx].checked = el.checked;
                }
            });
        })(i, checkbox);
        row.appendChild(checkbox);

        var valueEl = document.createElement("span");
        valueEl.className = "doc-field-value";
        valueEl.textContent = String(field.value) +
            (Number(field.count || 0) > 0 ? "（" + field.count + " 次）" : "");
        row.appendChild(valueEl);

        var select = document.createElement("select");
        var tokenOption = document.createElement("option");
        tokenOption.value = "token";
        tokenOption.textContent = "Token";
        select.appendChild(tokenOption);
        var maskOption = document.createElement("option");
        maskOption.value = "mask";
        maskOption.textContent = "▇ 打码";
        select.appendChild(maskOption);
        select.value = field.kind === "mask" ? "mask" : "token";
        (function (idx, el) {
            el.addEventListener("change", function () {
                if (state.doc && state.doc.fields[idx]) {
                    state.doc.fields[idx].kind = el.value === "mask" ? "mask" : "token";
                }
            });
        })(i, select);
        row.appendChild(select);
        box.appendChild(row);
    }
}

function addDocField() {
    if (!state.doc) {
        setMessage("请先读取文档，再添加字段。", "error");
        return;
    }
    var input = document.getElementById("docCustomField");
    var value = String(input.value || "").trim();
    if (!value) {
        setMessage("请输入要脱敏的字段原文。", "error");
        return;
    }
    var fields = state.doc.fields || [];
    for (var i = 0; i < fields.length; i++) {
        if (String(fields[i].value) === value) {
            setMessage("字段已存在：" + value, "error");
            return;
        }
    }
    var kind = document.getElementById("docCustomKind").value === "mask" ? "mask" : "token";
    fields.push({ value: value, kind: kind, checked: true, count: 0 });
    state.doc.fields = fields;
    input.value = "";
    renderDocFields();
    setMessage("已添加字段：" + value, "ok");
}

async function inspectDoc() {
    if (state.busy) {
        return;
    }
    setBusy(true);
    setMessage("正在读取文档…", "");
    try {
        await loadConnection(false);
        var path = String(document.getElementById("docPath").value || "").trim();
        if (!path) {
            throw new Error("请先点击“浏览选择文档…”选择 .docx 或 .pdf 文件");
        }
        var expected = state.format === "word" ? "word" : "pdf";
        var src = await readDocumentFile(path, expected);
        setMessage("正在解析文档文本（PDF 扫描页可能需要 OCR）…", "");
        var data = await apiJson("/api/doc/inspect", {
            method: "POST",
            headers: {
                "Content-Type": "application/octet-stream",
                "X-Filename": encodeURIComponent(src.name)
            },
            body: new Blob([src.bytes], { type: "application/octet-stream" })
        });
        var candidates = (data && data.info && data.info.candidates) || [];
        var fields = [];
        for (var i = 0; i < candidates.length; i++) {
            var value = String(candidates[i].value || "").trim();
            if (!value) {
                continue;
            }
            fields.push({
                value: value,
                kind: "token",
                checked: true,
                count: Number(candidates[i].count || 0)
            });
        }
        state.doc = {
            fileId: data.file_id,
            kind: data.file_kind,
            name: data.filename,
            path: path,
            dir: src.dir,
            fields: fields
        };
        renderDocFields();
        var resultBox = document.getElementById("docMaskResult");
        resultBox.hidden = true;
        resultBox.textContent = "";
        document.getElementById("docInfo").textContent =
            "文档：" + data.filename +
            "；类型：" + (data.file_kind === "word" ? "Word" : "PDF") +
            "；自动识别候选字段 " + fields.length +
            " 个。可勾选/切换处理方式，或在下方添加自定义字段。";
        document.getElementById("docMaskBtn").disabled = false;
        setMessage("已读取文档，请确认要脱敏的字段后生成脱敏文档。", "ok");
    } catch (err) {
        if (!state.connection) {
            document.getElementById("connDetails").open = true;
        }
        setMessage(errorText(err), "error");
    } finally {
        setBusy(false);
    }
}

async function maskDoc() {
    if (state.busy) {
        return;
    }
    if (!state.doc || !state.doc.fileId) {
        setMessage("请先读取文档。", "error");
        return;
    }
    var fields = [];
    for (var i = 0; i < (state.doc.fields || []).length; i++) {
        var field = state.doc.fields[i];
        if (field.checked !== false && String(field.value).trim()) {
            fields.push({ value: String(field.value), kind: field.kind === "mask" ? "mask" : "token" });
        }
    }
    if (!fields.length) {
        setMessage("请至少勾选或添加一个要脱敏的字段。", "error");
        return;
    }
    setBusy(true);
    setMessage("正在生成脱敏文档（PDF 扫描页可能需要 OCR）…", "");
    try {
        await loadConnection(false);
        var result = await apiJson("/api/doc/mask", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ file_id: state.doc.fileId, fields: fields })
        });
        if (!result || !result.download_url) {
            throw new Error("本地服务没有返回脱敏文档");
        }
        var target = backendOutputPath(result);
        if (!target || !fileExists(getFileSystem(), target)) {
            var dir = state.doc.dir || restoreDirectory();
            if (!dir) {
                throw new Error("找不到可写入的输出目录");
            }
            var suffix = state.doc.name.slice(state.doc.name.lastIndexOf("."));
            var fileName = result.saved_name || result.output_name ||
                (state.doc.name.slice(0, state.doc.name.lastIndexOf(".")) + "_masked" + suffix);
            var buffer = await apiBytes(result.download_url);
            target = await writeLocalFile(dir, fileName, buffer);
        }
        var summary = "脱敏文档已生成：" + target +
            "；替换 " + Number(result.total_replacements || 0) + " 处" +
            "；Token " + Number(result.token_count || 0) + " 个";
        if (Number(result.seals_removed || 0) > 0) {
            summary += "；清除印章 " + result.seals_removed + " 处";
        }
        showResult("docMaskResult", summary, target);
        tryOpen(target);
    } catch (err) {
        setMessage(errorText(err), "error");
    } finally {
        setBusy(false);
    }
}

function updateDocRestoreInfo() {
    var cPath = String(document.getElementById("docModifiedPath").value || "").trim();
    var bPath = String(document.getElementById("docMaskedPath").value || "").trim();
    var lines = [];
    if (cPath) {
        lines.push("修改文档 C：" + cPath);
    }
    if (bPath) {
        lines.push("脱敏副本 B：" + bPath);
    }
    document.getElementById("docRestoreInfo").textContent = lines.join("；");
}

function browseDocModifiedFile() {
    if (state.busy) {
        return;
    }
    try {
        var path = pickDocFile("选择修改后的文档 C：");
        if (!path) {
            return;
        }
        document.getElementById("docModifiedPath").value = path;
        updateDocRestoreInfo();
        setMessage("", "");
    } catch (err) {
        setMessage(errorText(err), "error");
    }
}

function browseDocMaskedFile() {
    if (state.busy) {
        return;
    }
    try {
        var path = pickDocFile("选择匹配的脱敏副本 B：");
        if (!path) {
            return;
        }
        document.getElementById("docMaskedPath").value = path;
        updateDocRestoreInfo();
        setMessage("", "");
    } catch (err) {
        setMessage(errorText(err), "error");
    }
}

async function restoreDocDocument() {
    if (state.busy) {
        return;
    }
    setBusy(true);
    setMessage("正在读取所选文档…", "");
    try {
        await loadConnection(false);
        var cPath = String(document.getElementById("docModifiedPath").value || "").trim();
        var bPath = String(document.getElementById("docMaskedPath").value || "").trim();
        if (!cPath) {
            throw new Error("请先点击“浏览选择修改文档 C…”选择修改后的文档");
        }
        if (!bPath) {
            throw new Error("请先点击“浏览选择脱敏副本 B…”选择对应的脱敏副本");
        }
        updateDocRestoreInfo();
        var expected = state.format === "word" ? "word" : "pdf";
        var cSrc = await readDocumentFile(cPath, expected);
        var bSrc = await readDocumentFile(bPath, expected);
        if (cSrc.kind !== bSrc.kind) {
            throw new Error("修改文档 C 与脱敏副本 B 的格式不一致，请选择同一格式的文档");
        }

        setMessage("正在识别所选脱敏副本 B 对应的脱敏记录…", "");
        var resolved = await apiJson("/api/doc/resolve-masked", {
            method: "POST",
            headers: {
                "Content-Type": "application/octet-stream",
                "X-Filename": encodeURIComponent(bSrc.name)
            },
            body: new Blob([bSrc.bytes], { type: "application/octet-stream" })
        });
        if (!resolved || !resolved.run_id) {
            throw new Error("所选脱敏副本 B 未匹配到本机脱敏记录：" + bPath);
        }

        setMessage("正在还原修改文档 C 中的脱敏字段…", "");
        var result = await apiJson("/api/doc/restore/apply?run_id=" +
            encodeURIComponent(resolved.run_id), {
            method: "POST",
            headers: {
                "Content-Type": "application/octet-stream",
                "X-Filename": encodeURIComponent(cSrc.name)
            },
            body: new Blob([cSrc.bytes], { type: "application/octet-stream" })
        });
        if (!result || !result.download_url) {
            throw new Error("本地服务没有返回还原文档");
        }
        var target = backendOutputPath(result);
        if (!target || !fileExists(getFileSystem(), target)) {
            var dir = cSrc.dir || restoreDirectory();
            if (!dir) {
                throw new Error("找不到可写入的输出目录");
            }
            var suffix = cSrc.name.slice(cSrc.name.lastIndexOf("."));
            var fileName = result.output_name ||
                (cSrc.name.slice(0, cSrc.name.lastIndexOf(".")) + "_restored" + suffix);
            var buffer = await apiBytes(result.download_url);
            target = await writeLocalFile(dir, fileName, buffer);
        }
        var summary = "已按所选脱敏副本「" + (resolved.masked_filename || bSrc.name) +
            "」对应的记录还原文档：" + target +
            "；还原 Token " + Number(result.replaced_tokens || 0) + " 处";
        if (Number(result.unresolved_tokens || 0) > 0) {
            summary += "；仍有 " + result.unresolved_tokens + " 个 Token 未还原";
        }
        showResult("docRestoreResult", summary, target);
        tryOpen(target);
    } catch (err) {
        if (!state.connection) {
            document.getElementById("connDetails").open = true;
        }
        setMessage(errorText(err), "error");
    } finally {
        setBusy(false);
    }
}

function init() {
    var hash = String(window.location.hash || "");
    state.mode = hash.indexOf("restore") >= 0 ? "restore" : "mask";
    state.format = detectHostFormat();

    document.getElementById("inspectBtn").addEventListener("click", inspectActiveWorkbook);
    document.getElementById("maskBtn").addEventListener("click", generateMask);
    document.getElementById("browseProcessedBtn").addEventListener("click", browseProcessedFile);
    document.getElementById("browseMaskedBtn").addEventListener("click", browseMaskedFile);
    document.getElementById("restoreProcessedBtn").addEventListener("click", restoreProcessedWorkbook);
    document.getElementById("refreshRuns").addEventListener("click", refreshRuns);
    document.getElementById("fmtExcel").addEventListener("click", function () { setFormat("excel"); });
    document.getElementById("fmtWord").addEventListener("click", function () { setFormat("word"); });
    document.getElementById("fmtPdf").addEventListener("click", function () { setFormat("pdf"); });
    document.getElementById("browseDocBtn").addEventListener("click", browseDocFile);
    document.getElementById("docInspectBtn").addEventListener("click", inspectDoc);
    document.getElementById("docAddFieldBtn").addEventListener("click", addDocField);
    document.getElementById("docMaskBtn").addEventListener("click", maskDoc);
    document.getElementById("browseDocModifiedBtn").addEventListener("click", browseDocModifiedFile);
    document.getElementById("browseDocMaskedBtn").addEventListener("click", browseDocMaskedFile);
    document.getElementById("docRestoreBtn").addEventListener("click", restoreDocDocument);
    document.getElementById("refreshConn").addEventListener("click", async function () {
        var ok = await connectOrStart(true);
        if (ok && state.mode === "restore" && state.format === "excel" && state.connection) {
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
        if (ok && state.mode === "restore" && state.format === "excel") {
            refreshRuns();
        }
    });

    setFormat(state.format);
    connectOrStart(true).then(function (ok) {
        if (ok && state.mode === "restore" && state.format === "excel") {
            refreshRuns();
        }
    });
}

if (document.readyState === "complete") {
    init();
} else {
    window.onload = init;
}
