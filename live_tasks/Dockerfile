# Build context: the repository root (uv workspace): docker build -f live_tasks/Dockerfile .
# One image, two uses: the nightly job (the default) and its target service (LIVE_TASKS_COMMAND=serve-target).
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.12.16 /uv /bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY . .
RUN uv sync --frozen --no-dev --no-editable --package sdlc-live-tasks

FROM python:3.12-slim
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PORT=8080
USER nobody
CMD ["sdlc-live-tasks"]
