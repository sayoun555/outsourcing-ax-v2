#!/bin/sh
# 앱(oax)과 n8n은 127.0.0.1에서만 듣는다(D7 · ADR-079). 컨테이너 바깥에서 이 PC 브라우저로 열 수 있게
# 0.0.0.0의 다른 포트를 그리로 잇는다. compose.yaml 이 호스트 127.0.0.1 에만 내보낸다.
set -e
PORT="${OAX_WEB_PORT:-8790}"
if [ "$1" = "oax" ] && { [ "$2" = "serve" ] || [ "$2" = "web" ]; }; then
  socat TCP-LISTEN:8791,fork,reuseaddr,bind=0.0.0.0 "TCP:127.0.0.1:${PORT}" &
  socat TCP-LISTEN:5689,fork,reuseaddr,bind=0.0.0.0 "TCP:127.0.0.1:5688" &
fi
exec "$@"
