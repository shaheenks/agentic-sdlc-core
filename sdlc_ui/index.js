// The sdlc_ui server (CommonJS, no Next.js CLI): `node index.js` (npm start, and the image's command) serves the build
// in dist/ (npm run build) on PORT (default 8080), beside /app/dist and the standalone output's node_modules.
"use strict";

const fs = require("node:fs");
const path = require("node:path");

const distDir = "dist";

async function start() {
  process.env.NODE_ENV = "production";
  process.env.NEXT_TELEMETRY_DISABLED = "1";
  process.chdir(__dirname);
  const port = Number.parseInt(process.env.PORT || "8080", 10);
  // Not `process.env.HOSTNAME`: Git Bash and container runtimes set it to the machine or pod name.
  const hostname = process.env.BIND_HOST || "0.0.0.0";
  let keepAliveTimeout = Number.parseInt(process.env.KEEP_ALIVE_TIMEOUT, 10);
  if (!Number.isFinite(keepAliveTimeout) || keepAliveTimeout < 0) keepAliveTimeout = undefined;
  // The configuration the build resolved from next.config.ts (not in the image), as the standalone server reads it.
  const serverFiles = path.join(__dirname, distDir, "required-server-files.json");
  if (!fs.existsSync(serverFiles)) {
    throw new Error(`no build in ${path.join(__dirname, distDir)}: run npm run build first`);
  }
  const { config } = require(serverFiles);
  process.env.__NEXT_PRIVATE_STANDALONE_CONFIG = JSON.stringify(config);
  require("next");
  // What the generated dist/standalone/server.js runs; it needs only the standalone output's traced node_modules.
  const { startServer } = require("next/dist/server/lib/start-server");
  await startServer({ dir: __dirname, isDev: false, config, hostname, port, allowRetry: false, keepAliveTimeout });
}

// Starts the server; an error is logged and exits 1.
function run() {
  return start().catch((err) => {
    console.error(err instanceof Error ? err.message : err);
    process.exit(1);
  });
}

module.exports = { start: run };

if (require.main === module) {
  run();
}
