FROM node:24-bookworm-slim

ENV NODE_ENV=production
WORKDIR /app

COPY --chown=node:node package.json package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund \
    && npm cache clean --force

COPY --chown=node:node server.js message_retry_store.js sensitive_log_guard.js ./
RUN mkdir -p /var/lib/tapinx-whatsapp/sessions \
    && chown -R node:node /var/lib/tapinx-whatsapp

USER node
EXPOSE 8080

CMD ["node", "server.js"]
