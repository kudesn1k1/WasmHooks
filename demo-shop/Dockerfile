FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.12.24 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH"
# The SDK is a path dependency (../sdk/python), passed as the build context
# "sdk": compose sets it; by hand, `docker build --build-context sdk=../sdk/python .`
COPY --from=sdk pyproject.toml README.md /sdk/python/
COPY --from=sdk src /sdk/python/src
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev
EXPOSE 8000
CMD ["uvicorn", "--factory", "demoshop.app:create_app_from_env", "--host", "0.0.0.0", "--port", "8000"]
