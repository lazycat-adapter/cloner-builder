FROM node:22-alpine@sha256:b6f26b36c8ff49624cfdac716b8ea1138d606df02586a77d364bb5536a634f85 AS vuetorrent-builder
WORKDIR /src
COPY package.json package-lock.json* ./
RUN if [ -f package-lock.json ]; then npm ci --no-audit --no-fund; else npm install --no-audit --no-fund; fi
COPY . .
RUN npm run build

FROM linuxserver/qbittorrent@sha256:28815c59056685ecaa8a5daa56c632912093f834268f29763bb51c48600167fc
COPY --from=vuetorrent-builder --chmod=555 /src/vuetorrent /vuetorrent
COPY --chmod=755 .cloner-image/10-vuetorrent-init.sh /custom-cont-init.d/10-vuetorrent-init.sh