# Static operator console served by nginx, which also reverse-proxies /api and
# /healthz to the controller. No build step: the console is dependency-free
# vanilla JS, so there is no npm supply chain and nothing to compile.
FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY src /usr/share/nginx/html
