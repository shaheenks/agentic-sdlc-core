// sdlc_ui without the Next.js CLI (CommonJS). `node index.js` builds into dist/ (npm run build); `start()` serves
// that build on PORT (default 8080): npm start, and the image's command, beside /app/dist and the standalone
// output's node_modules.
"use strict";

const path = require("node:path");

const distDir = "dist";

async function build() {
  process.env.NODE_ENV = "production";
  // What `next build` runs; it reads next.config.ts (distDir dist, standalone output, the security headers).
  const { default: nextBuild } = require("next/dist/build");
  await nextBuild(__dirname);
}

async function start() {
  process.env.NODE_ENV = "production";
  process.chdir(__dirname);
  const port = Number.parseInt(process.env.PORT || "8080", 10);
  // Not `process.env.HOSTNAME`: Git Bash and container runtimes set it to the machine or pod name.
  const hostname = process.env.BIND_HOST || "0.0.0.0";
  // The configuration the build resolved from next.config.ts (not in the image), as the standalone server reads it.
  const { config } = require(path.join(__dirname, distDir, "required-server-files.json"));
  process.env.__NEXT_PRIVATE_STANDALONE_CONFIG = JSON.stringify(config);
  require("next");
  // What the generated dist/standalone/server.js runs; it needs only the standalone output's traced node_modules.
  const { startServer } = require("next/dist/server/lib/start-server");
  await startServer({ dir: __dirname, isDev: false, config, hostname, port, allowRetry: false });
}

module.exports = { build, start };

if (require.main === module) {
  build().then(
    () => process.exit(0),
    (err) => {
      console.error(err);
      process.exit(1);
    },
  );
}
