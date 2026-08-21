#!/usr/bin/env bash
# 给 WSL 里的 docker 通上 GPU。
#
# 三次失败换来的两条经验，别再踩：
#
# 1) 不要用 gpg --dearmor。非交互环境下（wsl.exe 直接执行命令，没有 tty）
#    它初始化钥匙环时会挂起，脚本就停在那里，没有任何报错——
#    key 明明下载成功了 3195 字节，下一行就再无输出。
#    现代 apt 支持直接用 ASCII armored 的 .asc，压根不需要转换。
#
# 2) 每步都要打印。前两版把输出丢进 /dev/null 图清爽，
#    结果断在哪都看不出来，白跑两次。
#
# 清华没有这个仓库的镜像（试过 404）；WSL 里访问 nvidia.github.io 实测 200，
# 连不上的是 Windows 侧的 Git Bash，不是 WSL。

KEYDIR=/etc/apt/keyrings
KEY=$KEYDIR/nvidia-container-toolkit.asc
LIST=/etc/apt/sources.list.d/nvidia-container-toolkit.list
BASE=https://nvidia.github.io/libnvidia-container/stable/deb

step() { echo; echo "== $* =="; }

step "1/7 宿主侧 GPU"
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>&1 | head -1

step "2/7 依赖"
command -v curl >/dev/null 2>&1 || {
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq curl ca-certificates
}
echo "curl: $(command -v curl || echo 缺)"

step "3/7 取 key（ASCII 格式，不转换）"
mkdir -p "$KEYDIR"
curl -sSL --max-time 90 https://nvidia.github.io/libnvidia-container/gpgkey -o "$KEY"
echo "退出码=$?  大小=$(stat -c %s "$KEY" 2>/dev/null || echo 0)"
head -1 "$KEY" 2>/dev/null
[ -s "$KEY" ] || { echo "key 没拿到，停"; exit 1; }
chmod 644 "$KEY"

step "4/7 确认仓库路径存在"
for arch in amd64 '$(ARCH)'; do
  code=$(curl -sIL --max-time 30 -o /dev/null -w "%{http_code}" "$BASE/amd64/Packages" 2>/dev/null)
  echo "  $BASE/amd64/Packages -> $code"
  break
done

step "5/7 写源并安装"
echo "deb [signed-by=$KEY] $BASE/amd64 /" > "$LIST"
cat "$LIST"
apt-get update 2>&1 | grep -iE "nvidia|error|W:|E:" | head -5
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq nvidia-container-toolkit 2>&1 | tail -3
if ! command -v nvidia-ctk >/dev/null 2>&1; then
  echo "装失败。apt 最后的说法："
  apt-get install -y nvidia-container-toolkit 2>&1 | tail -6
  exit 1
fi
echo "已装: $(nvidia-ctk --version 2>&1 | head -1)"

step "6/7 配置 docker 运行时并重启"
nvidia-ctk runtime configure --runtime=docker 2>&1 | tail -2
pkill dockerd 2>/dev/null
sleep 3
nohup dockerd >/var/log/dockerd.log 2>&1 &
for i in $(seq 1 45); do docker info >/dev/null 2>&1 && break; sleep 1; done
docker info >/dev/null 2>&1 || { echo "dockerd 没起来"; tail -8 /var/log/dockerd.log; exit 1; }
echo "可用运行时: $(docker info --format '{{range $k,$v := .Runtimes}}{{$k}} {{end}}')"

step "7/7 实测容器能否看见显卡"
docker run --rm --gpus all --entrypoint nvidia-smi plc-dish:latest \
  --query-gpu=name,memory.total --format=csv,noheader 2>&1 | head -3
