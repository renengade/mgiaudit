#!/usr/bin/env node
// mgiaudit OpenCode SDK host.
//
// Keeps an @opencode/sdk embedded OpenCode instance in this Node process and
// speaks line-delimited JSON RPC with the Python daemon over stdin/stdout.
// No HTTP listener, no opencode CLI binary and no custom agent loop live here:
// session/prompt/wait/message behavior is the official OpenCode SDK.

import fs from "node:fs";
import readline from "node:readline";
import { OpenCode } from "@opencode/sdk";

// Protocol messages are JSON lines on stdout. Route stray logs to stderr so
// they can never corrupt the RPC stream.
const writeLog = (...args) => {
  try {
    process.stderr.write(args.map((v) => (typeof v === "string" ? v : JSON.stringify(v))).join(" ") + "\n");
  } catch {
    /* ignore logging failures */
  }
};
console.log = writeLog;
console.info = writeLog;
console.warn = writeLog;
console.debug = writeLog;

function packageVersion() {
  try {
    const pkg = JSON.parse(fs.readFileSync(new URL("./package.json", import.meta.url), "utf8"));
    return String(pkg.dependencies?.["@opencode/sdk"] || "2.6.7").replace(/^[~^]/, "");
  } catch {
    return "2.6.7";
  }
}

const SDK_VERSION = packageVersion();
let host = null;

function send(message) {
  process.stdout.write(JSON.stringify(message) + "\n");
}

function normaliseError(error) {
  if (!error) return { name: "Error", tag: "", message: "unknown OpenCode SDK error" };
  if (typeof error === "string") return { name: "Error", tag: "", message: error };
  const tag = String(error._tag || error.code || error.type || "");
  const name = String(error.name || error.constructor?.name || "Error");
  const message =
    typeof error.message === "string"
      ? error.message
      : typeof error.error === "string"
        ? error.error
        : JSON.stringify(error);
  const out = { name, tag, message };
  if (error.status !== undefined) out.status = error.status;
  if (error.sessionID !== undefined) out.sessionID = error.sessionID;
  return out;
}

function isSessionNotFound(error) {
  const tag = String(error?._tag || error?.code || error?.name || "");
  const message = String(error?.message || "");
  return tag === "SessionNotFoundError" || /SessionNotFound|Session not found/i.test(tag + " " + message);
}

function requireHost() {
  if (!host) throw new Error("OpenCode SDK host is not initialised");
  return host;
}

async function dispatch(method, params = {}) {
  switch (method) {
    case "init": {
      const config = params.config;
      const databasePath = params.database_path;
      if (!config || typeof config !== "object") throw new Error("init.config must be an object");
      if (!databasePath) throw new Error("init.database_path is required");
      if (host) {
        try {
          await host.close();
        } catch {
          /* ignore close failures during restart */
        }
        host = null;
      }
      host = await OpenCode.create({
        app: { name: "mgiaudit", version: SDK_VERSION },
        database: { path: databasePath },
        config: { content: JSON.stringify(config), project: false, claude: false },
      });
      let info = {};
      try {
        info = await host.server.info();
      } catch {
        info = {};
      }
      return {
        sdk_version: SDK_VERSION,
        version: String(info.version && info.version !== "unknown" ? info.version : SDK_VERSION),
        server: info,
      };
    }
    case "ping": {
      return { ok: true, sdk_version: SDK_VERSION };
    }
    case "create_session": {
      const oc = requireHost();
      const directory = String(params.directory || "");
      if (!directory) throw new Error("create_session.directory is required");
      const input = { location: { directory } };
      if (params.agent) input.agent = String(params.agent);
      if (params.model && typeof params.model === "object") input.model = params.model;
      if (params.title) input.title = String(params.title);
      const session = await oc.sessions.create(input);
      return { id: session.id, session };
    }
    case "get_session": {
      const oc = requireHost();
      try {
        const session = await oc.sessions.get({ sessionID: String(params.session_id || "") });
        return { session };
      } catch (error) {
        if (isSessionNotFound(error)) return { session: null };
        throw error;
      }
    }
    case "delete_session": {
      const oc = requireHost();
      try {
        await oc.sessions.remove({ sessionID: String(params.session_id || "") });
      } catch (error) {
        if (!isSessionNotFound(error)) throw error;
      }
      return { ok: true };
    }
    case "send_prompt": {
      const oc = requireHost();
      const result = await oc.sessions.prompt({
        sessionID: String(params.session_id || ""),
        text: String(params.text ?? ""),
      });
      return { id: result?.id ? String(result.id) : "" };
    }
    case "interrupt_session": {
      const oc = requireHost();
      try {
        await oc.sessions.interrupt({ sessionID: String(params.session_id || "") });
      } catch (error) {
        if (!isSessionNotFound(error)) throw error;
      }
      return { ok: true };
    }
    case "wait_session": {
      const oc = requireHost();
      const timeoutMs = Math.max(50, Number(params.timeout_ms) || 30000);
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), timeoutMs);
      try {
        await oc.sessions.wait(
          { sessionID: String(params.session_id || "") },
          { signal: controller.signal },
        );
        return { idle: true };
      } catch (error) {
        if (controller.signal.aborted) return { idle: false };
        if (isSessionNotFound(error)) {
          const err = new Error(`Session not found: ${params.session_id}`);
          err.name = "SessionNotFoundError";
          err._tag = "SessionNotFoundError";
          throw err;
        }
        throw error;
      } finally {
        clearTimeout(timer);
      }
    }
    case "fetch_messages": {
      const oc = requireHost();
      const limit = Math.max(1, Math.min(1000, Number(params.limit) || 200));
      const result = await oc.message.list({
        sessionID: String(params.session_id || ""),
        limit,
        order: "asc",
      });
      return { data: Array.isArray(result?.data) ? result.data : [] };
    }
    case "list_agents": {
      const oc = requireHost();
      const result = await oc.agent.list({ location: { directory: String(params.directory || "") } });
      return { data: result?.data || [], location: result?.location };
    }
    case "list_providers": {
      const oc = requireHost();
      const result = await oc.provider.list({ location: { directory: String(params.directory || "") } });
      return { data: result?.data || [], location: result?.location };
    }
    case "close": {
      if (host) {
        const current = host;
        host = null;
        await current.close();
      }
      return { ok: true };
    }
    default:
      throw new Error(`Unknown SDK bridge method: ${method}`);
  }
}

const input = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
let pending = 0;
let closed = false;

input.on("line", (line) => {
  const text = String(line || "").trim();
  if (!text) return;
  let message;
  try {
    message = JSON.parse(text);
  } catch (error) {
    send({ id: null, error: { name: "BridgeError", tag: "InvalidRequest", message: String(error?.message || error) } });
    return;
  }
  const id = message.id ?? null;
  const method = String(message.method || "");
  const params = message.params && typeof message.params === "object" ? message.params : {};
  pending += 1;
  Promise.resolve()
    .then(() => dispatch(method, params))
    .then((result) => send({ id, result: result === undefined ? null : result }))
    .catch((error) => send({ id, error: normaliseError(error) }))
    .finally(() => {
      pending -= 1;
      if (method === "close") {
        input.close();
      } else if (closed && pending === 0) {
        process.exit(0);
      }
    });
});

function shutdown() {
  if (closed) return;
  closed = true;
  if (!host) process.exit(0);
  const current = host;
  host = null;
  Promise.resolve(current.close())
    .catch(() => undefined)
    .finally(() => {
      if (pending <= 1) process.exit(0);
    });
  setTimeout(() => process.exit(0), 1500).unref?.();
}

input.on("close", () => {
  closed = true;
  shutdown();
});
process.on("SIGTERM", () => process.exit(0));
process.on("SIGINT", () => process.exit(0));
process.on("uncaughtException", (error) => {
  writeLog("[sdk-bridge] uncaughtException", normaliseError(error));
});
process.on("unhandledRejection", (error) => {
  writeLog("[sdk-bridge] unhandledRejection", normaliseError(error));
});

send({ id: null, event: "ready", sdk_version: SDK_VERSION });
