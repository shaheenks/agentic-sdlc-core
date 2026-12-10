# Build context: sdlc_ui/. UI and BFF in one image (NFR-ARCH-001).
FROM node:24-slim AS build
WORKDIR /app
COPY package.json package-lock.json ./
# The npm registry: npmjs, or an environment's private registry that mirrors it (npm then fetches the lock file's
# packages from it).
ARG NPM_CONFIG_REGISTRY=https://registry.npmjs.org/
# No Next.js usage data to Vercel (the build script and index.js set it too).
ENV NEXT_TELEMETRY_DISABLED=1
RUN npm ci
COPY . .
RUN npm run build

FROM node:24-slim
WORKDIR /app
ENV NODE_ENV=production PORT=8080 BIND_HOST=0.0.0.0 NEXT_TELEMETRY_DISABLED=1
# The server's build (dist/standalone/dist) and its traced node_modules to /app, the browser assets to
# /app/dist/static, and index.js (CommonJS, no Next.js CLI) to /app/index.js.
COPY --from=build /app/dist/standalone/dist ./dist
COPY --from=build /app/dist/standalone/node_modules ./node_modules
COPY --from=build /app/dist/standalone/package.json /app/index.js ./
COPY --from=build /app/dist/static ./dist/static
USER node
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
    CMD node -e "fetch('http://127.0.0.1:' + process.env.PORT + '/api/healthz').then(r => process.exit(r.ok ? 0 : 1)).catch(() => process.exit(1))"
CMD ["node", "index.js"]
