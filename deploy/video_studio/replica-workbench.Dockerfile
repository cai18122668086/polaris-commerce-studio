ARG POLARIS_VIDEO_BACKEND_BASE_IMAGE
ARG POLARIS_VIDEO_FRONTEND_BASE_IMAGE

FROM ${POLARIS_VIDEO_BACKEND_BASE_IMAGE} AS video-api
USER root
WORKDIR /app
COPY backend/alembic.ini backend/pyproject.toml ./
COPY backend/app ./app
COPY backend/migrations ./migrations
RUN python -c 'import numpy; assert numpy.__version__ == "2.5.4"' \
    && python -m pip check
ARG POLARIS_RELEASE_REVISION
LABEL org.opencontainers.image.revision=${POLARIS_RELEASE_REVISION}
USER 10001:10001

FROM ${POLARIS_VIDEO_FRONTEND_BASE_IMAGE} AS frontend
USER root
WORKDIR /app
RUN rm -f app/ecom-video/reference/page.tsx
COPY app/video ./app/video
COPY app/ecom-video ./app/ecom-video
COPY components/ecom-video ./components/ecom-video
COPY components/ecom-reference ./components/ecom-reference
COPY components/video-replica ./components/video-replica
COPY features/ecom-video ./features/ecom-video
COPY features/video-replica ./features/video-replica
COPY lib/api/generated/openapi.d.ts ./lib/api/generated/openapi.d.ts
COPY assets/video-showcase/sources.json ./assets/video-showcase/sources.json
COPY public/video-showcase ./public/video-showcase
RUN npm run typecheck && npm run build
ARG POLARIS_RELEASE_REVISION
LABEL org.opencontainers.image.revision=${POLARIS_RELEASE_REVISION}
USER 1000:1000
