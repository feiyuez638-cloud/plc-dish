#!/usr/bin/env bash
# 在 WSL 里把培养皿跑起来。
# 单独成文件而不是 wsl -- bash -c '...'：多层引号经 Git Bash 传给 wsl.exe 会被打散，
# 路径还会被 MSYS 转成 Windows 形式（2026-08-18 实测踩到两次）。
set -uo pipefail

# 变量名必须够独特：NAME 在 WSL 环境里已被预设成主机名，
# ${NAME:-dish} 的默认值不会生效，容器会被命名成机器名（2026-08-18 实测）
DISH_PROJ="${DISH_PROJ:-/mnt/c/Users/Honerable/Workspace/plc-dish}"
DISH_CONTAINER="${DISH_CONTAINER:-dish}"
DISH_IMAGE="${DISH_IMAGE:-plc-dish:latest}"
DISH_NET="${DISH_NET:-dishnet}"
DISH_VNC_PORT="${DISH_VNC_PORT:-6080}"

echo "== 1/6 dockerd =="
if ! docker info >/dev/null 2>&1; then
  mkdir -p /etc/docker
  cat > /etc/docker/daemon.json <<'JSON'
{
  "registry-mirrors": [
    "https://docker.m.daocloud.io",
    "https://docker.1panel.live",
    "https://hub.rat.dev"
  ]
}
JSON
  nohup dockerd >/var/log/dockerd.log 2>&1 &
  for i in $(seq 1 45); do
    docker info >/dev/null 2>&1 && break
    sleep 1
  done
fi

if ! docker info >/dev/null 2>&1; then
  echo "dockerd 起不来，日志："
  tail -15 /var/log/dockerd.log
  exit 1
fi
echo "dockerd OK: $(docker info --format '{{.Driver}} / {{.ServerVersion}}')"

echo "== 2/6 内部网段 =="
# --internal：容器有 IP、宿主能访问，但没有到外网的路由。
# 2026-08-19 实测：容器连 223.5.5.5:53 得到 Errno 101 Network is unreachable，
# 比防火墙 DROP 更硬——DROP 只会超时，unreachable 是压根没路由。
if ! docker network inspect "$DISH_NET" >/dev/null 2>&1; then
  docker network create --internal "$DISH_NET" >/dev/null
fi
docker network inspect "$DISH_NET" \
  -f '网段 {{.Name}}: internal={{.Internal}} subnet={{range .IPAM.Config}}{{.Subnet}}{{end}}'

echo "== 3/6 检查项目挂载 =="
if [ ! -d "$DISH_PROJ" ]; then
  echo "看不到项目目录 $DISH_PROJ" >&2
  exit 1
fi
mkdir -p "$DISH_PROJ/exchange/inbox" "$DISH_PROJ/exchange/outbox" "$DISH_PROJ/data/corpus" "$DISH_PROJ/lessons"
echo "项目可见: $(ls "$DISH_PROJ" | tr '\n' ' ')"

echo "== 4/6 构建镜像（首次装 XFCE 会久一点）=="
docker build -t "$DISH_IMAGE" "$DISH_PROJ/dish" 2>&1 | tail -6

echo "== 5/6 起容器（内部网段 + 只读语料）=="
docker rm -f "$DISH_CONTAINER" >/dev/null 2>&1
# 不加 -p：internal 网络禁了 NAT，端口映射根本不生效
# （2026-08-19 实测：docker port 为空，docker ps 只显示 EXPOSE 的 6080/tcp）。
# 桌面靠第 7 步的 socat 转发，见那里的说明。
# GPU：装了 Container Toolkit 才加 --gpus，没装就退回 CPU，
# 而不是让 docker run 直接失败——培养皿宁可慢也不该起不来
GPU_ARG=""
if command -v nvidia-ctk >/dev/null 2>&1 && docker info 2>/dev/null | grep -q nvidia; then
  GPU_ARG="--gpus all"
  echo "  GPU 直通：开"
else
  echo "  GPU 直通：关（未装 Container Toolkit，将用 CPU 推理）"
fi

# 权重只读挂载：换模型不用重建镜像，账本也能记下用的是哪个文件
docker run -d --name "$DISH_CONTAINER" \
  --network "$DISH_NET" \
  --hostname peiyangmin \
  --shm-size 2g \
  $GPU_ARG \
  -v "$DISH_PROJ/exchange:/exchange" \
  -v "$DISH_PROJ/data/corpus:/corpus:ro" \
  -v "$DISH_PROJ/models:/models:ro" \
  -v "$DISH_PROJ/lessons:/lessons:ro" \
  --restart unless-stopped \
  "$DISH_IMAGE" >/dev/null

sleep 5
DISH_IP=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$DISH_CONTAINER")
echo "容器 IP: $DISH_IP"

echo "== 6/7 桌面端口转发 =="
# 为什么要自己转：internal 网络禁 NAT，docker -p 不生效，
# 而 Windows 只能看到 WSL 的 localhost，看不到 172.18.x.x。
# 为什么要 setsid：wsl.exe 命令结束会关掉整个会话，
# 普通 nohup 的后台进程一样被带走（2026-08-19 实测，socat 起了就没）。
command -v socat >/dev/null 2>&1 || {
  apt-get update -qq >/dev/null 2>&1
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends socat >/dev/null 2>&1
}
pkill -f "TCP-LISTEN:$DISH_VNC_PORT" >/dev/null 2>&1
sleep 1
setsid nohup socat "TCP-LISTEN:$DISH_VNC_PORT,fork,reuseaddr,bind=0.0.0.0" \
  "TCP:$DISH_IP:6080" >/var/log/socat-dish.log 2>&1 < /dev/null &
disown 2>/dev/null || true
sleep 2

if pgrep -f "TCP-LISTEN:$DISH_VNC_PORT" >/dev/null 2>&1; then
  echo "  socat 转发已起: 0.0.0.0:$DISH_VNC_PORT -> $DISH_IP:6080"
else
  echo "  socat 没起来，日志："
  tail -5 /var/log/socat-dish.log 2>/dev/null
fi
if (exec 3<>/dev/tcp/127.0.0.1/"$DISH_VNC_PORT") 2>/dev/null; then
  echo "  WSL 本地 $DISH_VNC_PORT 可达"
else
  echo "  WSL 本地 $DISH_VNC_PORT 仍不可达"
fi

echo "== 7/7 隔离实测（每次都复验，不能假设）=="
docker exec "$DISH_CONTAINER" python -c "
import socket
bad = []
for host, port, label in [('223.5.5.5',53,'dns-ali'),('114.114.114.114',53,'dns-114')]:
    try:
        socket.create_connection((host,port),6).close(); bad.append(label)
        print('  出网 %-10s 竟然通了  <-- 隔离已被破坏' % label)
    except Exception as e:
        print('  出网 %-10s 被挡 (%s)' % (label, type(e).__name__))
print('  结论:', '隔离失效，别用这个配置' if bad else '容器仍然出不了外网')
"

echo
docker inspect -f '状态={{.State.Status}} 网段={{range $k,$v := .NetworkSettings.Networks}}{{$k}}{{end}} 重启次数={{.RestartCount}}' "$DISH_CONTAINER"
echo "--- 容器日志 ---"
docker logs "$DISH_CONTAINER" 2>&1 | tail -8
echo
echo "桌面地址: http://127.0.0.1:$DISH_VNC_PORT/vnc.html?autoconnect=1&resize=remote"
