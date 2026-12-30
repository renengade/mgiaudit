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
let configuredContextWindow = 0;
const sessionOptions = new Map();

function normaliseSessionModel(model) {
  if (!model || typeof model !== "object") return null;
  return {
    id: String(model.id || "desktop"),
    providerID: String(model.providerID || "mgiaudit"),
    ...(model.variant ? { variant: String(model.variant) } : {}),
  };
}

function sameJson(a, b) {
  return JSON.stringify(a) === JSON.stringify(b);
}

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

function numberOrZero(value) {
  const number = Number(value);
  return Number.isFinite(number) ? number : 0;
}

function summariseNativeUsage(session, contextUsage, messages) {
  let turns = 0;
  let steps = 0;
  let modelMs = 0;
  let toolMs = 0;
  let ttftSum = 0;
  let ttftCount = 0;
  let generatedTokens = 0;
  let lastAssistantTokens = null;
  for (const message of Array.isArray(messages) ? messages : []) {
    if (!message || typeof message !== "object") continue;
    if (message.type === "user") {
      turns += 1;
      continue;
    }
    if (message.type !== "assistant") continue;
    steps += 1;
    lastAssistantTokens = message.tokens || null;
    const created = numberOrZero(message.time?.created);
    const completed = numberOrZero(message.time?.completed);
    const streamed = numberOrZero(message.time?.streamed);
    const firstToken = numberOrZero(message.time?.firstToken);
    const modelEnd = streamed > 0 ? streamed : completed;
    if (created > 0 && modelEnd > created) modelMs += modelEnd - created;
    if (created > 0 && firstToken >= created) {
      ttftSum += firstToken - created;
      ttftCount += 1;
    }
    const tokens = message.tokens || {};
    generatedTokens += numberOrZero(tokens.output) + numberOrZero(tokens.reasoning);
    const content = Array.isArray(message.content) ? message.content : [];
    for (const part of content) {
      if (!part || part.type !== "tool") continue;
      const timing = part.time || {};
      const start = numberOrZero(timing.ran ?? timing.created);
      const end = numberOrZero(timing.completed);
      if (start > 0 && end > start) toolMs += end - start;
    }
  }
  const sessionTokens = session?.tokens || {};
  const contextCache = contextUsage?.cache?.session || {};
  const input = numberOrZero(sessionTokens.input ?? contextCache.input);
  const output = numberOrZero(sessionTokens.output);
  const reasoning = numberOrZero(sessionTokens.reasoning);
  const outputTotal = output + reasoning;
  const cacheRead = numberOrZero(sessionTokens.cache?.read ?? contextCache.cacheRead);
  const cacheWrite = numberOrZero(sessionTokens.cache?.write ?? contextCache.cacheWrite);
  const totalTokens = input + outputTotal + cacheRead + cacheWrite;
  const cacheDenominator = input + cacheRead + cacheWrite;
  const cacheHitPercent = cacheDenominator > 0 ? (cacheRead / cacheDenominator) * 100 : 0;
  const lastTokens = lastAssistantTokens || {};
  const lastInput = numberOrZero(lastTokens.input);
  const lastCacheRead = numberOrZero(lastTokens.cache?.read);
  const lastCacheWrite = numberOrZero(lastTokens.cache?.write);
  const lastDenominator = lastInput + lastCacheRead + lastCacheWrite;
  const lastCacheHitPercent = lastDenominator > 0 ? (lastCacheRead / lastDenominator) * 100 : 0;
  const measuredRaw = numberOrZero(contextUsage?.window?.measured);
  const estimatedTotal = numberOrZero(contextUsage?.estimatedTotal);
  const measured = measuredRaw > 0 ? measuredRaw : estimatedTotal;
  const limit = numberOrZero(contextUsage?.window?.limit) || configuredContextWindow;
  const contextPercent = limit > 0 ? (measured / limit) * 100 : 0;
  const promptSystem = (Array.isArray(contextUsage?.prompt?.system) ? contextUsage.prompt.system : [])
    .reduce((sum, part) => sum + numberOrZero(part?.tokens), 0);
  const promptTools = (Array.isArray(contextUsage?.prompt?.tools) ? contextUsage.prompt.tools : [])
    .reduce((sum, part) => sum + numberOrZero(part?.tokens), 0);
  const conversationTokens = Math.max(0, Math.round((estimatedTotal || measured) - promptSystem - promptTools));
  const tps = modelMs > 0 ? generatedTokens / (modelMs / 1000) : 0;
  return {
    session_id: String(session?.id || ""),
    title: String(session?.title || ""),
    turns,
    steps,
    tokens: {
      input,
      output,
      output_total: outputTotal,
      reasoning,
      cache_read: cacheRead,
      cache_write: cacheWrite,
      total: totalTokens,
    },
    cache_hit_percent: cacheHitPercent,
    last_request_cache_hit_percent: lastCacheHitPercent,
    context: {
      measured,
      limit,
      percent: contextPercent,
      estimated_total: estimatedTotal,
      compaction_count: numberOrZero(contextUsage?.compactionCount),
      breakdown: {
        system: promptSystem,
        tools: promptTools,
        conversation: conversationTokens,
      },
    },
    timing: {
      model_ms: modelMs,
      tool_ms: toolMs,
      ttft_ms: ttftCount > 0 ? ttftSum / ttftCount : 0,
      tps,
    },
    cost: numberOrZero(session?.cost),
    updated_at: numberOrZero(session?.time?.updated),
  };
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
      configuredContextWindow = numberOrZero(
        config?.providers?.mgiaudit?.models?.desktop?.limit?.context,
      );
      sessionOptions.clear();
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
      sessionOptions.set(String(session.id), {
        model: normaliseSessionModel(params.model),
        permissions: null,
      });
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
      const sessionID = String(params.session_id || "");
      try {
        await oc.sessions.remove({ sessionID });
      } catch (error) {
        if (!isSessionNotFound(error)) throw error;
      }
      sessionOptions.delete(sessionID);
      return { ok: true };
    }
    case "send_prompt": {
      const oc = requireHost();
      const input = {
        sessionID: String(params.session_id || ""),
        text: String(params.text ?? ""),
      };
      if (Array.isArray(params.files) && params.files.length) input.files = params.files;
      const result = await oc.sessions.prompt(input);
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
    case "switch_model": {
      const oc = requireHost();
      const model = params.model;
      if (!model || typeof model !== "object") throw new Error("switch_model.model is required");
      const sessionID = String(params.session_id || "");
      const nextModel = normaliseSessionModel(model);
      const record = sessionOptions.get(sessionID) || { permissions: null };
      if (sameJson(record.model, nextModel)) return { ok: true, skipped: true };
      await oc.sessions.switchModel({ sessionID, model: nextModel });
      sessionOptions.set(sessionID, { ...record, model: nextModel });
      return { ok: true };
    }
    case "update_session": {
      const oc = requireHost();
      const sessionID = String(params.session_id || "");
      const input = { sessionID };
      const record = sessionOptions.get(sessionID) || { model: null, permissions: null };
      if (Array.isArray(params.permissions) && !sameJson(record.permissions, params.permissions)) {
        input.permissions = params.permissions;
      }
      if (typeof params.title === "string") input.title = params.title;
      if (Object.keys(input).length === 1) return { ok: true, skipped: true };
      await oc.sessions.update(input);
      sessionOptions.set(sessionID, {
        ...record,
        ...(Array.isArray(params.permissions) ? { permissions: params.permissions } : {}),
      });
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
      const cursor =
        typeof params.cursor === "string" && params.cursor ? params.cursor : null;
      const query = cursor
        ? { sessionID: String(params.session_id || ""), limit, cursor }
        : {
            sessionID: String(params.session_id || ""),
            limit,
            order: "asc",
          };
      const result = await oc.message.list(query);
      return {
        data: Array.isArray(result?.data) ? result.data : [],
        cursor: result?.cursor?.next || null,
      };
    }
    case "session_usage": {
      const oc = requireHost();
      const sessionID = String(params.session_id || "");
      const session = await oc.sessions.get({ sessionID });
      let contextUsage = null;
      try {
        contextUsage = await oc.experimental.session.contextUsage({ sessionID });
      } catch {
        contextUsage = null;
      }
      const messages = [];
      let cursor = null;
      for (let pageIndex = 0; pageIndex < 25; pageIndex += 1) {
        const input = cursor
          ? { sessionID, limit: 200, cursor }
          : { sessionID, limit: 200, order: "asc" };
        const result = await oc.message.list(input);
        const page = Array.isArray(result?.data) ? result.data : [];
        messages.push(...page);
        const next = result?.cursor?.next;
        if (!next || next === cursor || !page.length) break;
        cursor = next;
      }
      return summariseNativeUsage(session, contextUsage, messages);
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
