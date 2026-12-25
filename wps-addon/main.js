// MGI Audit WPS 表格加载项入口：只负责注册功能区与打开任务窗格。
// 脱敏 / 还原逻辑全部调用本机 mgiaudit 服务，不在 JS 中重复实现。

function GetUrlPath() {
    var url = decodeURI(document.location.toString());
    return url.substring(0, url.lastIndexOf("/"));
}

function OnAddinLoad(ribbonUI) {
    if (typeof window.Application !== "undefined" &&
        typeof window.Application.ribbonUI !== "object") {
        window.Application.ribbonUI = ribbonUI;
    }
    return true;
}

var MGI_TASKPANE_KEYS = {
    mask: "mgiaudit_taskpane_mask",
    restore: "mgiaudit_taskpane_restore"
};

function OpenTaskPane(mode) {
    var app = window.Application || window.wps;
    if (!app || typeof app.CreateTaskPane !== "function") {
        return;
    }
    var otherKey = MGI_TASKPANE_KEYS[mode === "mask" ? "restore" : "mask"];
    try {
        var otherId = app.PluginStorage.getItem(otherKey);
        if (otherId) {
            app.GetTaskPane(otherId).Visible = false;
        }
    } catch (e) {}

    var key = MGI_TASKPANE_KEYS[mode];
    var paneId = "";
    try {
        paneId = app.PluginStorage.getItem(key) || "";
    } catch (e) {}

    var pane = null;
    if (paneId) {
        try {
            pane = app.GetTaskPane(paneId);
        } catch (e) {
            pane = null;
        }
    }
    if (!pane) {
        pane = app.CreateTaskPane(GetUrlPath() + "/ui/taskpane.html#" + mode);
        try {
            app.PluginStorage.setItem(key, pane.ID);
        } catch (e) {}
        pane.Visible = true;
    } else {
        pane.Visible = !pane.Visible;
    }
}

function OnAction(control) {
    var id = control && (control.Id || control.id);
    if (id === "btnMask") {
        OpenTaskPane("mask");
    } else if (id === "btnRestore") {
        OpenTaskPane("restore");
    }
    return true;
}

function GetImage(control) {
    var id = control && (control.Id || control.id);
    if (id === "btnRestore") {
        return "images/restore.svg";
    }
    return "images/mask.svg";
}

function OnGetEnabled(control) {
    return true;
}

function OnGetVisible(control) {
    return true;
}
