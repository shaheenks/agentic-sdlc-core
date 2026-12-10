// sdlc_ui without the Next.js CLI (CommonJS). `node index.js` builds into dist/ (npm run build); `start()` serves
// that build on PORT (default 8080): npm start, and the image's command, beside /app/dist.
"use strict";

const http = require("node:http");

const distDir = "dist";

async function build() {
  process.env.NODE_ENV = "production";
  // What `next build` runs; it reads next.config.ts (distDir dist, standalone output, the security headers).
  const { default: nextBuild } = require("next/dist/build");
  await nextBuild(__dirname);
}

async function start() {
  process.env.NODE_ENV = "production";
  const next = require("next");
  const port = Number.parseInt(process.env.PORT || "8080", 10);
  // Not `process.env.HOSTNAME`: Git Bash and container runtimes set it to the machine or pod name.
  const hostname = process.env.BIND_HOST || "0.0.0.0";
  // next.config.ts is not in the image: the build already holds its headers; the server needs only these.
  const app = next({ dev: false, dir: __dirname, hostname, port, conf: { distDir, poweredByHeader: false } });
  await app.prepare();
  const handle = app.getRequestHandler();
  const server = http.createServer((req, res) => handle(req, res));
  server.listen(port, hostname, () => console.log(`sdlc_ui listening on http://${hostname}:${port}`));
  return server;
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
