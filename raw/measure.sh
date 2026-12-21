#!/bin/bash
# t_12d040ee: замеры маршрутов, N=15 холодных + 15 тёплых на маршрут. Только GET /api/health.
W=/home/hermes/.hermes/hermes-agent/.worktrees/t_12d040ee/raw
N=15
FMT='code=%{http_code} dns=%{time_namelookup} tcp=%{time_connect} tls=%{time_appconnect} ttfb=%{time_starttransfer} total=%{time_total}\n'

# usage: route NAME URL [extra curl args...]
route() {
  local name="$1"; local url="$2"; shift 2
  echo "### $name  ($(date +%T))"
  for i in $(seq 1 $N); do
    curl -sS --noproxy '*' -o /dev/null --connect-timeout 10 -w "$FMT" "$@" "$url" 2>&1
  done
  # тёплые: одно соединение, N URL, по -o на каждый
  local args=(); for i in $(seq 1 $N); do args+=(-o /dev/null "$url"); done
  curl -sS --noproxy '*' --connect-timeout 10 -w "$FMT" "$@" "${args[@]}" 2>&1 | tail -$N | sed 's/^/warm /'
  echo
}

route "R1 app :9120 loopback"        http://127.0.0.1:9120/api/health
route "R2 nginx :8080 loopback"      http://127.0.0.1:8080/api/health
route "R3 tailscale serve :8443 direct" https://t480s.tail05edf0.ts.net:8443/api/health
route "R5 funnel :443 via tailnet"   https://t480s.tail05edf0.ts.net/api/health
route "R6 local receiver :443 (--resolve)" https://molodykh.su/api/health --resolve molodykh.su:443:127.0.0.1
route "R7 public molodykh.su (pipe 45.132.179.65)" https://molodykh.su/api/health

echo "### R4 :8443 через HTTPS_PROXY (репродукция входной трассы, default env)  ($(date +%T))"
for i in $(seq 1 $N); do
  curl -sS -o /dev/null --connect-timeout 10 -w "$FMT" https://t480s.tail05edf0.ts.net:8443/api/health 2>&1
done
echo
echo "### нагрузка после замеров"; uptime
