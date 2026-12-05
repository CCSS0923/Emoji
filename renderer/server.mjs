import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PUBLIC_DIR = path.join(__dirname, "public");
const SPINE_BUNDLE = path.join(
  __dirname,
  "node_modules",
  "@esotericsoftware",
  "spine-webgl",
  "dist",
  "iife",
  "spine-webgl.min.js"
);

function parseArgs(argv) {
  const args = {};
  for (let i = 2; i < argv.length; i++) {
    if (argv[i] === "--work-dir" && argv[i + 1]) {
      args.workDir = path.resolve(argv[++i]);
    } else if (argv[i] === "--browser" && argv[i + 1]) {
      args.browser = argv[++i];
    }
  }
  return args;
}

function findBrowser(explicitPath) {
  const candidates = [
    explicitPath,
    process.env.BROWSER_PATH,
    "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
    "C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe",
    "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
    "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
  ].filter(Boolean);

  for (const p of candidates) {
    if (fs.existsSync(p)) return p;
  }
  throw new Error(
    "No Chromium-based browser (Chrome or Edge) found. Install Chrome or Microsoft Edge, or set BROWSER_PATH."
  );
}

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".mjs": "application/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".png": "image/png",
  ".atlas": "text/plain; charset=utf-8",
  ".txt": "text/plain; charset=utf-8",
};

function sendFile(res, filePath) {
  if (!fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
    res.writeHead(404);
    res.end("Not found");
    return;
  }
  const ext = path.extname(filePath).toLowerCase();
  res.writeHead(200, {
    "Content-Type": MIME[ext] || "application/octet-stream",
    "Cache-Control": "no-store",
  });
  fs.createReadStream(filePath).pipe(res);
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () => resolve(Buffer.concat(chunks)));
    req.on("error", reject);
  });
}

async function main() {
  const args = parseArgs(process.argv);
  if (!args.workDir) {
    console.error("Usage: node server.mjs --work-dir <dir>");
    process.exit(2);
  }
  const workDir = args.workDir;
  const framesRoot = path.join(workDir, "frames");
  const rawRoot = path.join(workDir, "raw");
  fs.mkdirSync(framesRoot, { recursive: true });
  fs.mkdirSync(rawRoot, { recursive: true });

  const browserPath = findBrowser(args.browser);
  const results = [];
  let browserProc = null;
  let finished = false;
  const tmpProfile = fs.mkdtempSync(path.join(os.tmpdir(), "er-emo-browser-"));

  function cleanup(exitCode = 0) {
    if (finished) return;
    finished = true;
    try {
      if (browserProc && !browserProc.killed) {
        browserProc.kill("SIGTERM");
        setTimeout(() => {
          try {
            browserProc?.kill("SIGKILL");
          } catch {}
        }, 1500);
      }
    } catch {}
    server.close(() => {
      try {
        fs.rmSync(tmpProfile, { recursive: true, force: true });
      } catch {}
      process.exit(exitCode);
    });
    setTimeout(() => {
      try {
        fs.rmSync(tmpProfile, { recursive: true, force: true });
      } catch {}
      process.exit(exitCode);
    }, 3000);
  }

  const server = http.createServer(async (req, res) => {
    try {
      const urlObj = new URL(req.url, "http://127.0.0.1");
      const pathname = decodeURIComponent(urlObj.pathname);

      if (req.method === "GET") {
        if (pathname === "/" || pathname === "/index.html") {
          return sendFile(res, path.join(PUBLIC_DIR, "index.html"));
        }
        if (pathname === "/vendor/spine-webgl.min.js") {
          return sendFile(res, SPINE_BUNDLE);
        }
        if (pathname.startsWith("/work/")) {
          const rel = pathname.slice("/work/".length);
          const resolved = path.resolve(workDir, rel);
          if (!resolved.startsWith(workDir)) {
            res.writeHead(403);
            res.end("Forbidden");
            return;
          }
          return sendFile(res, resolved);
        }
        const pubPath = path.resolve(PUBLIC_DIR, pathname.replace(/^\/+/, ""));
        if (pubPath.startsWith(PUBLIC_DIR)) {
          return sendFile(res, pubPath);
        }
        res.writeHead(404);
        res.end("Not found");
        return;
      }

      if (req.method === "POST") {
        if (pathname === "/api/frames-raw") {
          const name = urlObj.searchParams.get("name") || "unknown";
          const safeName = name.replace(/[^a-zA-Z0-9._-]/g, "_");
          const outFile = path.join(rawRoot, `${safeName}.rgba`);
          await new Promise((resolve, reject) => {
            const ws = fs.createWriteStream(outFile);
            req.pipe(ws);
            ws.on("finish", resolve);
            ws.on("error", reject);
            req.on("error", reject);
          });
          res.writeHead(200, { "Content-Type": "text/plain" });
          res.end("ok");
          return;
        }

        const body = await readBody(req);

        if (pathname === "/api/frame") {
          const name = urlObj.searchParams.get("name") || "unknown";
          const idx = Number(urlObj.searchParams.get("idx") || 0);
          const safeName = name.replace(/[^a-zA-Z0-9._-]/g, "_");
          const dir = path.join(framesRoot, safeName);
          fs.mkdirSync(dir, { recursive: true });
          const outFile = path.join(dir, `frame_${String(idx).padStart(4, "0")}.png`);
          fs.writeFileSync(outFile, body);
          res.writeHead(200, { "Content-Type": "text/plain" });
          res.end("ok");
          return;
        }

        if (pathname === "/api/job-done") {
          const info = JSON.parse(body.toString("utf-8"));
          results.push(info);
          const tag = info.status === "ok" ? "OK" : "ERR";
          console.log(
            `[renderer] [${results.length}] ${tag} ${info.kind}:${info.name} ` +
              `(${info.frameCount || 0} frames, ${info.width || 0}x${info.height || 0})` +
              (info.error ? ` -> ${info.error}` : "")
          );
          res.writeHead(200, { "Content-Type": "text/plain" });
          res.end("ok");
          return;
        }

        if (pathname === "/api/log") {
          const msg = JSON.parse(body.toString("utf-8"));
          console.log(`[browser:${msg.level || "log"}] ${msg.text}`);
          res.writeHead(200, { "Content-Type": "text/plain" });
          res.end("ok");
          return;
        }

        if (pathname === "/api/all-done") {
          const summary = JSON.parse(body.toString("utf-8"));
          fs.writeFileSync(
            path.join(workDir, "render_results.json"),
            JSON.stringify({ results, summary }, null, 2),
            "utf-8"
          );
          res.writeHead(200, { "Content-Type": "text/plain" });
          res.end("ok");
          console.log(`[renderer] Completed ${results.length} animated jobs.`);
          cleanup(summary.fatalError ? 1 : 0);
          return;
        }
      }

      res.writeHead(404);
      res.end("Not found");
    } catch (err) {
      console.error("[renderer] HTTP error:", err);
      res.writeHead(500);
      res.end(String(err));
    }
  });

  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address();
  const targetUrl = `http://127.0.0.1:${port}/index.html`;
  console.log(`[renderer] Server listening on ${targetUrl}`);
  console.log(`[renderer] Launching headless browser: ${browserPath}`);

  const chromeArgs = [
    "--headless=new",
    "--enable-webgl",
    "--ignore-gpu-blocklist",
    "--enable-unsafe-swiftshader",
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
    "--disable-ipc-flooding-protection",
    "--disable-features=IntensiveWakeUpThrottling,CalculateNativeWinOcclusion,UseEcoQoSForBackgroundProcess",
    "--no-first-run",
    "--no-default-browser-check",
    `--user-data-dir=${tmpProfile}`,
    "--window-size=600,600",
    targetUrl,
  ];

  browserProc = spawn(browserPath, chromeArgs, {
    stdio: ["ignore", "pipe", "pipe"],
  });

  browserProc.stderr.on("data", (d) => {
    const s = d.toString("utf-8").trim();
    if (s && !s.includes("DevTools listening") && !s.includes("DEPRECATED_ENDPOINT")) {
      // Only surface real errors, suppress noisy Chromium INFO logs
      if (s.includes("ERROR:") || s.includes("FATAL:")) {
        console.error(`[browser-stderr] ${s}`);
      }
    }
  });

  browserProc.on("exit", (code) => {
    if (!finished) {
      console.error(`[renderer] Browser exited unexpectedly with code ${code}`);
      cleanup(1);
    }
  });

  // Safety watchdog (15 minutes max)
  setTimeout(() => {
    if (!finished) {
      console.error("[renderer] Global render timeout reached.");
      cleanup(1);
    }
  }, 15 * 60 * 1000).unref();
}

main().catch((err) => {
  console.error("[renderer] Fatal:", err);
  process.exit(1);
});
