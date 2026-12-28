FROM node:22-alpine3.21 AS build

# Vite bakes environment variables into the JS bundle at BUILD time, not
# runtime, so this must be a build arg rather than a regular ENV var.
# Default matches the standard docker-compose.yml setup (frontend on :3000,
# backend on :8000, same host). Override with:
#   docker build --build-arg VITE_API_URL=http://your-host:8000 .
ARG VITE_API_URL=http://localhost:8000
ENV VITE_API_URL=$VITE_API_URL

WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build

# nginx that runs as a normal user (listens on 8080 inside the container)
FROM nginxinc/nginx-unprivileged:1.27-alpine
COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD wget -q -O- http://localhost:8080/ || exit 1

CMD ["nginx", "-g", "daemon off;"]
