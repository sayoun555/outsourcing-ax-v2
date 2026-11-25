#!/bin/sh
# 앱(oax)과 n8n은 127.0.0.1에서만 듣는다(D7 · ADR-079). 컨테이너 사이를 socat이 이어 준다(ADR-093).
# - 웹(`oax web` · `oax serve`): 앞단(edge의 Caddy)이 0.0.0.0:8791로 오면 앱 127.0.0.1:8790으로 잇는다.
# - n8n 웹훅: 앱은 http://127.0.0.1:5688로만 보낸다(ADR-079). n8n은 edge 컨테이너 안에 있으므로
#   N8N_FORWARD_TO(예: edge:5689)가 있으면 127.0.0.1:5688을 그리로 잇는다.
set -e
PORT="${OAX_WEB_PORT:-8790}"
if [ "$1" = "oax" ] && { [ "$2" = "serve" ] || [ "$2" = "web" ]; }; then
  socat TCP-LISTEN:8791,fork,reuseaddr,bind=0.0.0.0 "TCP:127.0.0.1:${PORT}" &
fi
if [ -n "${N8N_FORWARD_TO:-}" ]; then
  socat TCP-LISTEN:5688,fork,reuseaddr,bind=127.0.0.1 "TCP:${N8N_FORWARD_TO}" &
fi
exec "$@"
