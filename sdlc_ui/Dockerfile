# Build context: sdlc_ui/. UI and BFF in one image (NFR-ARCH-001).
FROM node:24-slim AS build
WORKDIR /app
COPY package.json package-lock.json ./
# The npm registry: npmjs, or an environment's private registry that mirrors it (npm then fetches the lock file's
# packages from it).
ARG NPM_CONFIG_REGISTRY=https://registry.npmjs.org/
RUN npm ci
COPY . .
# The build, without its cache and traces (not needed to serve).
RUN npm run build && rm -rf dist/cache dist/trace dist/trace-build dist/diagnostics
# The runtime's packages: production dependencies only.
RUN npm ci --omit=dev

FROM node:24-slim
WORKDIR /app
ENV NODE_ENV=production PORT=8080 BIND_HOST=0.0.0.0
# index.js (CommonJS, no Next.js CLI) serves /app/dist.
# next.config.ts too: Next's router reads it (distDir) whatever index.js passes as conf.
COPY --from=build /app/package.json /app/index.js /app/next.config.ts ./
COPY --from=build /app/node_modules ./node_modules
COPY --from=build /app/dist ./dist
USER node
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
    CMD node -e "fetch('http://127.0.0.1:' + process.env.PORT + '/api/healthz').then(r => process.exit(r.ok ? 0 : 1)).catch(() => process.exit(1))"
CMD ["node", "-e", "require('./index.js').start()"]
