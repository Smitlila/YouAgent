# syntax=docker/dockerfile:1.7
# YouAgent dashboard image (Next.js standalone server). The browser talks only to this server;
# it proxies /api/v1 to the API at YOUAGENT_API_ORIGIN, read at runtime (DECISIONS D-050).

ARG NODE_IMAGE=node:24.24.0-bookworm-slim

FROM ${NODE_IMAGE} AS deps
WORKDIR /src
ENV NEXT_TELEMETRY_DISABLED=1
# Manifests first (cached layer). Only the web workspace's dependencies are installed, and
# dependency install scripts are not run.
COPY package.json package-lock.json .npmrc ./
COPY apps/web/package.json apps/web/package.json
COPY packages/contracts/package.json packages/contracts/package.json
RUN --mount=type=cache,target=/root/.npm \
    npm ci --workspace @youagent/web --no-audit --ignore-scripts

FROM deps AS build
COPY packages/contracts packages/contracts
COPY apps/web apps/web
RUN npm run build --workspace @youagent/web

FROM ${NODE_IMAGE} AS runtime
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    HOSTNAME=0.0.0.0 \
    PORT=3000
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app
WORKDIR /app
# The standalone output keeps the workspace layout: the server is apps/web/server.js.
COPY --from=build --chown=root:root /src/apps/web/.next/standalone ./
COPY --from=build --chown=root:root /src/apps/web/.next/static ./apps/web/.next/static
USER app
EXPOSE 3000
CMD ["node", "apps/web/server.js"]
