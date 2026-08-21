#!/usr/bin/env bash
# 让 dockerd 随 WSL 自动启动，根治"容器动不动就没了"。
#
# 排查经过（两个原因叠在一起，只修一个没用）：
#
# 1) dockerd 一直是用 nohup 手工拉起的，没有任何东西管着它。
#    一开始以为是 wsl.exe 会话结束把进程组带走了。
#
# 2) 真正的病根在这条报错：
#      invalid userland-proxy-path: userland-proxy is enabled,
#      but userland-proxy-path is not set
#    nvidia-ctk runtime configure 改 daemon.json 之后，dockerd 需要
#    userland-proxy-path。手工启动时 PATH 完整，它能找到 /usr/bin/docker-proxy；
#    而 [boot] command 的执行环境 PATH 极简，一验证配置就失败退出。
#    所以"自动启动"配了也白配——每次都在启动瞬间死掉。
#
# 为什么不用 systemd：这个发行版从 ubuntu-base 导入（28MB 最小根文件系统），
# 不含 systemd，连 systemctl 都没有。写 systemd=true 是空转，试过，
# 重启后 /run/systemd/system 依然不存在。装是能装，但为了拉起一个进程
# 拖进整套 init 系统不划算。
#
# [boot] command 由 WSL 在实例启动时以 root 执行，不依赖 init 系统，
# 且进程属于 WSL 实例而非某次 wsl.exe 调用，不会被会话结束带走。
set -uo pipefail

CONF=/etc/wsl.conf
PROXY=/usr/bin/docker-proxy
FULLPATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

echo "== 1/4 确认 docker-proxy =="
if [ -x "$PROXY" ]; then
  echo "  $PROXY 存在"
else
  FOUND=$(command -v docker-proxy 2>/dev/null || find / -maxdepth 4 -name docker-proxy -type f 2>/dev/null | head -1)
  [ -n "$FOUND" ] && PROXY="$FOUND" && echo "  改用 $PROXY" || echo "  找不到 docker-proxy"
fi

echo
echo "== 2/4 重写 /etc/wsl.conf =="
# 整段重写而不是追加：前几版试过 systemd=true 和不带参数的 dockerd，
# 残留下来会互相打架
cat > "$CONF" <<CONFEOF
[boot]
command = "sh -c 'PATH=$FULLPATH dockerd --userland-proxy-path=$PROXY >>/var/log/dockerd.log 2>&1 &'"

[automount]
enabled = true
options = "metadata"
CONFEOF
sed 's/^/  /' "$CONF"

echo
echo "== 3/4 本次会话先手工拉起（带同样的参数）=="
if docker info >/dev/null 2>&1; then
  echo "  dockerd 已在跑"
else
  PATH=$FULLPATH nohup dockerd --userland-proxy-path="$PROXY" >>/var/log/dockerd.log 2>&1 &
  for i in $(seq 1 45); do
    docker info >/dev/null 2>&1 && break
    sleep 1
  done
  if docker info >/dev/null 2>&1; then
    echo "  已拉起"
  else
    echo "  拉起失败，日志最后几行："
    tail -4 /var/log/dockerd.log
  fi
fi

echo
echo "== 4/4 下一步 =="
echo "  Windows 侧执行 wsl --shutdown，下次启动应当自动起 dockerd"
echo "  容器带 --restart unless-stopped，dockerd 起来后会自己回来"
