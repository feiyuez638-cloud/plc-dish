#!/usr/bin/env bash
# 在 WSL 发行版里建起培养皿。WSL 就绪后跑这一个脚本即可。
#   wsl -d Ubuntu-24.04 -u root -- bash /mnt/c/Users/Honerable/Workspace/plc-dish/dish/bootstrap.sh
set -euo pipefail

PROJ="${PROJ:-/mnt/c/Users/Honerable/Workspace/plc-dish}"
NAME="${NAME:-dish}"
IMAGE="${IMAGE:-plc-dish:latest}"

echo "== 1/4 检查 docker =="
if ! command -v docker >/dev/null 2>&1; then
  echo "docker 未安装，正在装（走国内源）"
  if command -v apt-get >/dev/null 2>&1; then
    sed -i 's|//archive.ubuntu.com|//mirrors.tuna.tsinghua.edu.cn|g; s|//security.ubuntu.com|//mirrors.tuna.tsinghua.edu.cn|g' \
      /etc/apt/sources.list /etc/apt/sources.list.d/*.sources 2>/dev/null || true
    apt-get update -qq && apt-get install -y -qq docker.io
  elif command -v apk >/dev/null 2>&1; then
    sed -i 's|dl-cdn.alpinelinux.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apk/repositories
    apk add --no-cache docker
  else
    echo "不认识的包管理器，手动装 docker 后重跑" >&2; exit 1
  fi
fi

echo "== 2/4 启动 docker 守护进程 =="
# WSL 里没有 systemd 时直接起 dockerd
if ! docker info >/dev/null 2>&1; then
  (dockerd >/var/log/dockerd.log 2>&1 &) || true
  for i in $(seq 1 30); do
    docker info >/dev/null 2>&1 && break
    sleep 1
  done
fi
docker info >/dev/null 2>&1 || { echo "dockerd 起不来，看 /var/log/dockerd.log" >&2; exit 1; }

echo "== 3/4 构建镜像 =="
docker build -t "$IMAGE" "$PROJ/dish"

echo "== 4/4 起容器（断网 + 挂载交换区与语料）=="
mkdir -p "$PROJ/exchange/inbox" "$PROJ/exchange/outbox" "$PROJ/data/corpus"
docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" \
  --network none \
  -v "$PROJ/exchange:/exchange" \
  -v "$PROJ/data/corpus:/corpus:ro" \
  --restart unless-stopped \
  "$IMAGE"

echo
echo "容器状态：$(docker inspect -f '{{.State.Status}} / 网络={{.HostConfig.NetworkMode}}' "$NAME")"
echo "语料是只读挂载，培养皿改不了投喂进去的东西。"
echo "回到管家侧跑 dish_status 应该能看到 running / isolated=true。"
