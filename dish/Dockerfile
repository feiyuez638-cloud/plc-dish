# 培养皿镜像，带一个能从浏览器进去的中文 XFCE 桌面。
#
# 网络模型（2026-08-19 实测确认）：
#   容器接 docker 的 --internal 网络 —— 它有 IP、宿主能访问它，
#   但内核层面没有到外网的任何路由。
#   实测：连 223.5.5.5:53 直接 OSError 101 Network is unreachable。
#   这比防火墙 DROP 更硬——DROP 只会超时，unreachable 是压根没路由。
FROM python:3.11-slim

# 走国内源：本机直连 apt/pypi 会断流
RUN sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g; s|security.debian.org|mirrors.tuna.tsinghua.edu.cn|g' \
      /etc/apt/sources.list.d/debian.sources 2>/dev/null || \
    sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g; s|security.debian.org|mirrors.tuna.tsinghua.edu.cn|g' \
      /etc/apt/sources.list
RUN pip config set global.index-url https://pypi.tuna.tsinghua.edu.cn/simple

# 解除 slim 镜像对 locale 文件的排除。
# 官方 slim 镜像在 /etc/dpkg/dpkg.cfg.d/ 里写了 path-exclude=/usr/share/locale/*，
# 不删这条规则的话，后面装的 XFCE 翻译文件根本不会落盘——
# 界面依然是英文，而且查不出原因。必须排在装桌面之前。
RUN sed -i '/path-exclude.*\/usr\/share\/locale/d' /etc/dpkg/dpkg.cfg.d/* 2>/dev/null || true

# 中文 locale：先生成好，装桌面时翻译才有对应目标
RUN apt-get update -qq && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends locales && \
    sed -i 's/^# *\(zh_CN.UTF-8\)/\1/' /etc/locale.gen && \
    locale-gen zh_CN.UTF-8 && \
    update-locale LANG=zh_CN.UTF-8 LANGUAGE=zh_CN:zh LC_ALL=zh_CN.UTF-8

# 桌面这一套（此时装才带中文翻译）：
#   xvfb            虚拟显示，不需要真显卡输出
#   xfce4 + thunar  窗口管理器、面板、文件管理器
#   xfce4-terminal  你要能进去自己敲命令接手
#   mousepad        看 SCL/AWL 导出的文本编辑器
#   x11vnc          把 X 显示暴露成 VNC
#   novnc           浏览器直接进，不用装 VNC 客户端
#   fonts-wqy       博图导出的中文文件名必须能显示
#   xfce4-*-l10n    XFCE 各组件的中文界面
RUN apt-get update -qq && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
      xvfb x11vnc novnc websockify \
      xfce4-session xfwm4 xfce4-panel xfdesktop4 xfce4-terminal thunar mousepad \
      dbus-x11 fonts-wqy-zenhei fonts-wqy-microhei xterm \
      xfce4-settings xfconf \
      fcitx5 fcitx5-chinese-addons fcitx5-frontend-gtk3 fcitx5-frontend-qt5 \
      im-config \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

# C 编译器：bitsandbytes 的 4bit 反量化走 Triton，
# 而 Triton 是在**运行时**把 kernel 编成机器码的，没有 cc 就直接报
# "Failed to find C compiler"。这个报错发生在推理时而不是加载时，
# 模型能加载成功、显存也占上了，一问就炸（2026-08-19 实测）。
RUN apt-get update -qq && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
      gcc g++ build-essential \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

# 推理框架。单独成层，改 runner.py 时不用重下这几个 GB。
#
# torch 从 pypi 清华镜像装（那里的 torch 自带 CUDA 运行时）。
# 不要用 mirrors.tuna.tsinghua.edu.cn/pytorch-wheels/cu124 —— 实测 404，
# 那个路径不存在，写上去会让重建白跑一次。
RUN pip install --no-cache-dir torch
RUN pip install --no-cache-dir transformers accelerate bitsandbytes sentencepiece

# Triton 的编译缓存要有个可写的固定位置，否则每次冷启动都重编 kernel
ENV TRITON_CACHE_DIR=/tmp/triton-cache
RUN mkdir -p /tmp/triton-cache

WORKDIR /app
COPY runner.py /app/runner.py
COPY chat.py /app/chat.py
COPY start.sh /app/start.sh
RUN chmod +x /app/start.sh /app/chat.py

# 整个容器默认中文环境：桌面、终端、文件管理器、Python 输出都跟着走
# 输入法环境变量必须在容器级设好：Thunar 这类 GTK 程序启动时读一次，
# 之后再导出就不认了——桌面能显示中文但打不出中文，就是这个原因
ENV GTK_IM_MODULE=fcitx \
    QT_IM_MODULE=fcitx \
    XMODIFIERS=@im=fcitx \
    LANG=zh_CN.UTF-8 \
    LANGUAGE=zh_CN:zh \
    LC_ALL=zh_CN.UTF-8 \
    DISH_EXCHANGE=/exchange \
    DISH_CORPUS=/corpus \
    DISPLAY=:1 \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8

# 6080 = noVNC 的 http 端口，只能从内部网段访问，出不了外网
EXPOSE 6080

CMD ["/app/start.sh"]
