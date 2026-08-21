#!/usr/bin/env bash
# 培养皿容器的启动脚本：桌面 + 推理端一起跑。
#
# 五个进程，缺一不可：
#   Xvfb        虚拟显示（没有它 XFCE 无处可画）
#   xfce4       桌面本体
#   x11vnc      把显示暴露成 VNC
#   websockify  把 VNC 包成 http，浏览器才能直接连
#   runner.py   推理端，轮询 /exchange
#
# runner 放最后且在前台：它挂了容器就该挂，不能让一个只剩桌面的空壳
# 装成还在正常工作的样子。
set -u

export DISPLAY="${DISPLAY:-:1}"
export HOME=/root
# 中文环境：xfce4-session 起来之后才读这些，必须在它之前导出
export LANG="${LANG:-zh_CN.UTF-8}"
export LANGUAGE="${LANGUAGE:-zh_CN:zh}"
export LC_ALL="${LC_ALL:-zh_CN.UTF-8}"

log() { echo "[$(date '+%H:%M:%S')] $*"; }

log "启动虚拟显示 $DISPLAY"
Xvfb "$DISPLAY" -screen 0 1600x900x24 -ac +extension GLX +render -noreset \
  >/var/log/xvfb.log 2>&1 &

# 判据用 X 的 socket 文件，不用 xdpyinfo——
# 镜像里没装 x11-utils，用它检测会把好好的显示误报成起不来
DISP_NUM="${DISPLAY#:}"
for i in $(seq 1 40); do
  [ -e "/tmp/.X11-unix/X${DISP_NUM}" ] && break
  sleep 0.5
done
if [ -e "/tmp/.X11-unix/X${DISP_NUM}" ]; then
  log "虚拟显示就绪"
else
  log "虚拟显示起不来，看 /var/log/xvfb.log"
  tail -20 /var/log/xvfb.log
fi

log "启动 XFCE（中文）"
mkdir -p /root/Desktop /root/.config/xfce4/xfconf/xfce-perchannel-xml

# 桌面上的对话入口。模型本身是个后台进程、没有界面，
# 不给个入口的话你在桌面里根本摸不到它。
cat > /root/Desktop/和模型对话.desktop <<'DESK'
[Desktop Entry]
Version=1.0
Type=Application
Name=和模型对话
Comment=直接跟培养皿里的模型说话，走同一个实例
Exec=xfce4-terminal --title="培养皿对话" --geometry=100x30 -e "python /app/chat.py"
Icon=utilities-terminal
Terminal=false
DESK
chmod +x /root/Desktop/和模型对话.desktop

# 模型权重区：能看见它到底加载的是哪个文件
ln -sfn /models /root/Desktop/模型区 2>/dev/null || true

# 桌面外观：不要默认的空壳感，图标和字体都调到能直接用
cat > /root/.config/xfce4/xfconf/xfce-perchannel-xml/xfce4-desktop.xml <<'XML'
<?xml version="1.0" encoding="UTF-8"?>
<channel name="xfce4-desktop" version="1.0">
  <property name="desktop-icons" type="empty">
    <property name="style" type="int" value="2"/>
    <property name="icon-size" type="uint" value="48"/>
    <property name="file-icons" type="empty">
      <property name="show-filesystem" type="bool" value="false"/>
      <property name="show-removable" type="bool" value="false"/>
      <property name="show-trash" type="bool" value="false"/>
    </property>
  </property>
  <property name="backdrop" type="empty">
    <property name="screen0" type="empty">
      <property name="monitorscreen" type="empty">
        <property name="workspace0" type="empty">
          <property name="color-style" type="int" value="0"/>
          <property name="rgba1" type="array">
            <value type="double" value="0.09"/>
            <value type="double" value="0.12"/>
            <value type="double" value="0.16"/>
            <value type="double" value="1.0"/>
          </property>
          <property name="image-style" type="int" value="0"/>
        </property>
      </property>
    </property>
  </property>
</channel>
XML
# 桌面上放一个指向语料区的入口，进去就能看到投喂的博图文件
ln -sfn /corpus /root/Desktop/语料区 2>/dev/null || true
ln -sfn /exchange /root/Desktop/交换区 2>/dev/null || true
# 自己持有 dbus 会话，再让 xfce4-session 和 fcitx5 都从这里继承。
#
# 不要用 `dbus-launch --exit-with-session xfce4-session`：那样 dbus 地址只存在于
# 包装进程里，脚本本身拿不到。想事后从 /proc/<pid>/environ 反查也不可靠——
# pgrep -f xfce4-session 会先匹配到 dbus-launch 这个包装进程，读到的不是
# 真正 session 的地址。结果就是输入法和终端各在一个 dbus 上，
# XIM 通道能打出字，但全局热键永远抓不到（2026-08-19 折腾了三轮）。
eval "$(dbus-launch --sh-syntax)"
export DBUS_SESSION_BUS_ADDRESS DBUS_SESSION_BUS_PID
log "dbus 会话: ${DBUS_SESSION_BUS_ADDRESS:0:40}"

xfce4-session >/var/log/xfce.log 2>&1 &

log "启动中文输入法"
# 默认就用拼音，省得每次进去手动切
mkdir -p /root/.config/fcitx5
cat > /root/.config/fcitx5/profile <<'INI'
[Groups/0]
Name=Default
Default Layout=us
DefaultIM=pinyin

[Groups/0/Items/0]
Name=keyboard-us
Layout=

[Groups/0/Items/1]
Name=pinyin
Layout=

[GroupOrder]
0=Default
INI
# 热键配置。只写 profile（选哪个输入法）是不够的——
# 切换快捷键在 config 里，不写这个文件 Ctrl+空格 根本没被绑上
cat > /root/.config/fcitx5/config <<'INI'
[Hotkey]
EnumerateWithTriggerKeys=True
EnumerateForwardKeys=
EnumerateBackwardKeys=
EnumerateSkipFirst=False

[Hotkey/TriggerKeys]
0=Control+space
1=Zenkaku_Hankaku

[Hotkey/AltTriggerKeys]
0=Shift_L

[Behavior]
ActiveByDefault=False
ShareInputState=All
PreeditEnabledByDefault=True
INI

export GTK_IM_MODULE=fcitx QT_IM_MODULE=fcitx XMODIFIERS=@im=fcitx
# 必须跟 xfce4-session 共用同一个 dbus 会话。
# 之前 fcitx5 是在 dbus-launch 之前单独起的，它的 DBUS_SESSION_BUS_ADDRESS 是空的，
# 而终端在 dbus-hRAW7B9N1E 上——两边各说各话，
# 结果是 XIM 通道能打出字，但全局热键（Ctrl+空格）永远抓不到（2026-08-19 实测）
# fcitx5 直接继承本脚本的 dbus 会话，跟桌面用的是同一个
fcitx5 -d --disable=wayland >/var/log/fcitx5.log 2>&1 &
sleep 2

log "启动 x11vnc"
x11vnc -display "$DISPLAY" -forever -shared -nopw -rfbport 5900 -quiet \
  >/var/log/x11vnc.log 2>&1 &

log "启动 noVNC (6080)"
websockify --web=/usr/share/novnc 6080 localhost:5900 \
  >/var/log/novnc.log 2>&1 &

sleep 2
log "桌面就绪：容器内 6080 端口，只能从内部网段访问"

log "启动推理端"
exec python /app/runner.py
