# FinSight web image: build the React app, serve it with nginx, proxy /api to the API container.
# Build from the repo root: docker build -f docker/web/Dockerfile -t finsight-web .
FROM node:22-alpine AS build
WORKDIR /web
COPY apps/web/package.json apps/web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY apps/web ./
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.29-alpine
COPY docker/web/nginx.conf /etc/nginx/conf.d/default.conf
COPY docker/web/proxy_headers.inc docker/web/security_headers.inc /etc/nginx/conf.d/
COPY --from=build /web/dist /usr/share/nginx/html
EXPOSE 8080
