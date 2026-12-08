import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { createReadStream, createWriteStream, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { unlink } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { Transform } from "node:stream";
import { pipeline } from "node:stream/promises";

const limit = 512 * 1024 ** 2 + 64 * 1024;
const paths = /^\/(?:studio|tasks|changes|repairs|checks|settings|eval|architecture|agent-workbench|docs|redoc|openapi\.json)(?:\/|$)/;
const ui = new Map([
  ["workspace.js", "text/javascript"], ["materials.js", "text/javascript"],
  ["agent.js", "text/javascript"], ["workspace.css", "text/css"],
]);
const singleHeaders = new Set(["host", "origin", "content-type", "content-length", "range", "if-range", "if-none-match",
  "if-modified-since", "idempotency-key", "x-studio-upload", "x-safedesk-settings"]);
const hopHeaders = new Set(["transfer-encoding", "connection", "keep-alive", "upgrade", "trailer", "proxy-authenticate", "proxy-authorization"]);
let active;
let pending = 0;

function errorResponse(response, status, detail) {
  if (response.headersSent || response.destroyed) return response.destroy();
  response.writeHead(status, { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" });
  response.end(JSON.stringify({ detail }));
}

function worker() {
  if (active) return active;
  if (!process.env.DIGI_PYTHON) throw new Error("DI-GI Python interpreter is missing");
  const dir = mkdtempSync(join(process.env.DIGI_IPC_DIR || tmpdir(), "di-gi-worker-"));
  const child = spawn(process.env.DIGI_PYTHON, ["-s", "-m", "apps.di_gi_worker", dir], {
    cwd: process.env.DIGI_REPO, stdio: ["pipe", "pipe", "inherit"], windowsHide: true,
  });
  const queue = new Map();
  const cleanup = () => {
    try { rmSync(dir, { recursive: true, force: true }); } catch {}
  };
  const onParentExit = () => child.stdin.end();
  process.once("exit", onParentExit);
  const failed = (error) => {
    if (active?.child === child) active = undefined;
    for (const job of queue.values()) job.reject(error);
    queue.clear();
  };
  child.once("error", failed);
  child.stdin.on("error", failed);
  child.once("close", () => {
    process.off("exit", onParentExit);
    failed(new Error("DI-GI core stopped"));
    cleanup();
  });
  createInterface({ input: child.stdout, crlfDelay: Infinity }).on("line", (line) => {
    try {
      const reply = JSON.parse(line);
      const job = queue.get(reply.id);
      if (job) {
        queue.delete(reply.id);
        if (reply.error) job.reject(new Error("DI-GI core request failed"));
        else job.resolve(reply);
      }
    } catch {
      failed(new Error("DI-GI core returned an invalid reply"));
      child.kill();
    }
  });
  active = { child, dir, queue };
  return active;
}

async function forward(req, res, pathname, query) {
  if (pending >= 16) return errorResponse(res, 503, "工作台正在处理其他请求，请稍后重试。");
  const length = req.headers["content-length"];
  const maxBytes = /^multipart\/form-data[;\s]/i.test(req.headers["content-type"] || "") ? limit : 2 * 1024 ** 2;
  if (length && Number(length) > maxBytes) return errorResponse(res, 413, "上传内容超过工作台上限。");
  pending++;
  let input, output;
  try {
    const current = worker();
    const id = randomUUID().replaceAll("-", "");
    input = join(current.dir, id + ".in");
    output = join(current.dir, id + ".out");
    if (length || req.headers["transfer-encoding"]) {
      let bytes = 0;
      const bound = new Transform({ transform(chunk, _encoding, done) {
        bytes += chunk.length;
        done(bytes > maxBytes ? new Error("Request too large") : null, chunk);
      } });
      await pipeline(req, bound, createWriteStream(input, { flags: "wx", mode: 0o600 }));
    }
    const headers = Object.entries(req.headers).filter(([key, value]) => singleHeaders.has(key) && typeof value === "string");
    const reply = await new Promise((resolve, reject) => {
      current.queue.set(id, { resolve, reject });
      current.child.stdin.write(JSON.stringify({ id, method: req.method, pathname, query, headers }) + "\n", (error) => {
        if (error) {
          current.queue.delete(id);
          reject(error);
        }
      });
    });
    if (res.destroyed) return;
    const filtered = reply.headers.filter(([name]) => !hopHeaders.has(name.toLowerCase())).flat();
    res.setHeader("Cache-Control", "no-store");
    res.setHeader("X-Content-Type-Options", "nosniff");
    res.writeHead(reply.status, filtered);
    if (req.method === "HEAD" || reply.status === 204 || reply.status === 304) res.end();
    else await pipeline(createReadStream(output), res);
  } catch (error) {
    console.error("DI-GI core:", error.message);
    errorResponse(res, 503, "DI-GI 工作台请求未完成，请检查启动窗口。");
  } finally {
    pending--;
    await Promise.allSettled([input && unlink(input), output && unlink(output)]);
  }
}

export function serveWorkbenchRequest(req, res) {
  if (!process.env.DIGI_PYTHON) return false;
  const index = req.url.indexOf("?");
  const pathname = index < 0 ? req.url : req.url.slice(0, index);
  const query = index < 0 ? "" : req.url.slice(index + 1);
  const readyPath = pathname === "/di-gi/ready";
  const uiFile = pathname.startsWith("/di-gi/ui/") ? pathname.slice("/di-gi/ui/".length) : "";
  if (!readyPath && !uiFile && !paths.test(pathname)) return false;
  const host = req.headers.host || "";
  const origin = req.headers.origin;
  const local = ["127.0.0.1", "::1", "::ffff:127.0.0.1"].includes(req.socket.remoteAddress);
  const safeRead = ["GET", "HEAD"].includes(req.method);
  const json = /^application\/json(?:;|$)/i.test(req.headers["content-type"] || "");
  const upload = /^multipart\/form-data[;\s]/i.test(req.headers["content-type"] || "") && req.headers["x-studio-upload"] === "1";
  if (!local || !/^(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?$/.test(host) ||
      (origin && origin !== "http://" + host) || req.headers["sec-fetch-site"] === "cross-site" ||
      (!safeRead && !json && !upload)) {
    errorResponse(res, 403, "仅允许在 DI-GI 本机工作台内访问。");
    return true;
  }
  if (uiFile) {
    if (!safeRead || !ui.has(uiFile)) errorResponse(res, 404, "未找到工作区资源。");
    else {
      try {
        const body = readFileSync(new URL("../../apps/web/di-gi/" + uiFile, import.meta.url));
        res.writeHead(200, { "Content-Type": ui.get(uiFile) + "; charset=utf-8",
          "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff" });
        res.end(req.method === "HEAD" ? undefined : body);
      } catch {
        errorResponse(res, 503, "无法读取画布工作区资源。");
      }
    }
    return true;
  }
  void forward(req, res, readyPath ? "/health" : pathname, query);
  return true;
}
