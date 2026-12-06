ARG WORKSPACE=compiled
FROM python:3.14-slim-bookworm AS build-tools
WORKDIR /build
COPY requirements-runtime.txt ./
RUN python -m pip install --no-cache-dir "setuptools>=77.0.1" \
    && python -m pip download --only-binary=:all: --require-hashes -r requirements-runtime.txt -d /wheelhouse

FROM python:3.14-slim-bookworm AS catalog
WORKDIR /build
COPY src/skill2workflow/__init__.py src/skill2workflow/example_skills.py ./src/skill2workflow/
COPY schemas/workflow.schema.json schemas/workflow-0.2.0.schema.json schemas/workflow-0.3.0.schema.json ./schemas/
COPY scripts/workspace_catalog.py ./scripts/
RUN python -I -S scripts/workspace_catalog.py > /catalog.json

FROM node:24-bookworm-slim AS compiled
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/src ./src
COPY web/vite.config.js web/tsconfig.json ./
COPY --from=catalog /catalog.json /catalog.json
RUN WORKSPACE_CATALOG=/catalog.json ./node_modules/.bin/vite build

FROM scratch AS prepared
COPY web/assets /web/assets

FROM ${WORKSPACE} AS workspace
FROM build-tools AS builder
COPY pyproject.toml requirements-runtime.in setup.py MANIFEST.in README.md LICENSE ./
COPY scripts/workspace_assets.py ./scripts/
COPY src ./src
COPY web/index.html web/control.html web/editor-json.js web/workspace.sha256 ./web/
COPY --from=workspace /web/assets ./web/assets
COPY schemas/service-config-0.2.0.schema.json ./schemas/
COPY examples/control-plane-snapshot.json ./examples/control-plane-snapshot.json
COPY examples/workflows ./examples/workflows
COPY examples/skills ./examples/skills
RUN python -m pip wheel --no-deps --no-build-isolation --wheel-dir /wheelhouse .

FROM python:3.14-slim-bookworm

RUN groupadd --system --gid 65532 skill2workflow \
    && useradd --system --uid 65532 --gid 65532 \
       --home-dir /nonexistent --shell /usr/sbin/nologin skill2workflow \
    && mkdir -p /srv/skill2workflow/team-a
COPY --from=builder /wheelhouse /wheelhouse
RUN python -m pip install --no-cache-dir --no-index --find-links=/wheelhouse /wheelhouse/skill2workflow-*.whl \
    && rm -rf /wheelhouse

USER 65532:65532
ENTRYPOINT ["skill2workflow"]
CMD ["service", "--config", "/srv/skill2workflow/team-a/config/service.json"]
