ARG POLARIS_NODE_BASE_IMAGE
FROM ${POLARIS_NODE_BASE_IMAGE} AS dependencies
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --fund=false

# 无限画布（vendor/infinite-canvas，开源整包）：单独一层构建成静态文件，产物不进仓库。
# 和 vendor/infinite-canvas/apps/polaris/build-to-public.sh 是同一组命令；
# 必须在主站 npm run build 之前放进 public/canvas-studio/（vinext 构建时才登记 public 里的文件）。
FROM ${POLARIS_NODE_BASE_IMAGE} AS canvas
ENV npm_config_update_notifier=false \
    CI=true
WORKDIR /canvas
COPY vendor/infinite-canvas ./
RUN npx --yes pnpm@12.6.0 install --filter "@infinite-canvas/polaris..." --ignore-scripts --frozen-lockfile \
    && cd apps/polaris \
    && VITE_BASE=/canvas-studio/ npx --yes pnpm@12.6.0 exec vite build \
    && test -f dist/index.html

FROM dependencies AS build
COPY .openai/hosting.json .openai/hosting.json
COPY app app
COPY assets/video-showcase/sources.json assets/video-showcase/sources.json
COPY build build
COPY components components
COPY db db
COPY drizzle drizzle
COPY features features
COPY lib lib
COPY backend/app/processing_notice.json backend/app/processing_notice.json
COPY public public
COPY --from=canvas /canvas/apps/polaris/dist public/canvas-studio
COPY worker worker
COPY drizzle.config.ts eslint.config.mjs next.config.ts ./
COPY postcss.config.mjs tsconfig.json vite.config.ts ./
RUN npm run build

FROM ${POLARIS_NODE_BASE_IMAGE} AS runtime
ENV NODE_ENV=production \
    PORT=3000 \
    HOSTNAME=0.0.0.0
WORKDIR /app
COPY --from=build --chown=1000:1000 /app /app
USER 1000:1000
EXPOSE 3000
CMD ["npm", "run", "start", "--", "--hostname", "0.0.0.0", "--port", "3000"]
