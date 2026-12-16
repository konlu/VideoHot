# VideoHot · macOS 适配说明

本说明介绍 macOS 版 VideoHot 的桌面端使用方式、打包方法，以及 **macOS 内置微信视频号连接助手** 与 Windows 原版监听机制的区别。

## 1. 快速使用

1. 双击打开 `VideoHot-v<version>-macos-arm64.dmg`，将 `VideoHot.app` 拖入 `Applications`。
2. 双击启动 `VideoHot.app`（如首次提示「无法验证开发者」或「已损坏」，在终端执行 `xattr -cr /Applications/VideoHot.app` 后再打开）。
3. **窗口生命周期**：点击左上角红叉或 `⌘W` 会隐藏窗口到程序坞（Dock）继续后台运行转写、雷达与视频号助手；点击 Dock 图标可恢复窗口；按 `⌘Q` 完全退出并自动还原系统代理。
4. **连接微信视频号（3 步）**：
   - 进入「连接与设置 → 视频号」；
   - 首次点击「1. 安装并信任根证书」（弹出系统钥匙串 / 触控 ID 授权框）；
   - 点击「2. 启动视频号助手」，在 Mac 版微信中打开（或关闭后重新打开）「视频号」窗口即可自动连接。

## 2. macOS 与 Windows 视频号监听机制的区别

| 维度 | Windows 原版 | macOS 适配版 |
|---|---|---|
| **底层助手** | 内置 `wx_channel.exe`（Go + SunnyNet），通过 Windows 系统代理与 `SunnyRoot.cer` 拦截流量。 | `wx_channel` / SunnyNet 官方未提供 macOS 二进制，本项目在 `webapp/wx_helper_macos.py` 中用纯 Python 内置了兼容 `wx_channel v5.7.9` 协议的本地助手（定向 HTTPS MITM、RFC 6455 分片 WebSocket Hub、前端桥接注入、ISAAC64 视频解密）。 |
| **为什么不能只监听微信单进程** | — | macOS 受 **SIP** 与微信 **Hardened Runtime** 限制，普通应用无法直接劫持单个 `WeChat` 进程 socket（除非使用需 Apple 审批的 `Network Extension`），因此同样基于本地代理 + 根证书信任实现。 |
| **代理接管与防断网** | 随应用启动托管本地代理。 | 仅操作当前活跃网卡并采用**智能自适应模式**：<br>• 未开第三方代理时自动使用 **PAC 定向分流**（`http://127.0.0.1:2025/proxy.pac`），仅拦截 `channels.weixin.qq.com` 与 `res.wx.qq.com`，其余流量直连。<br>• 检测到 Clash / Shadowrocket / V2Ray 等代理时，透明**级联转发原代理**；若原代理关闭则自动回退直连，避免断网。<br>• 停止助手或 `⌘Q` 退出时自动还原原代理设置（同时提供「仅本地监听」高级选项供手动配置 Clash 规则）。 |
| **证书安装** | 首次通过 UAC 管理员弹窗自动安装。 | 通过 `security add-trusted-cert` 调起原生钥匙串 / 触控 ID 信任确认框写入登录钥匙串（非交互环境自动打开终端 `sudo` 兜底）。 |
| **重开助手后重连** | 需在微信中关闭并重开「视频号」窗口触发重新注入。 | 与 Windows 机制一致：无需重启整个微信，只需关闭并重新点开「视频号」子窗口即可。 |

## 3. 从源码打包 macOS 应用

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt -r requirements-desktop.txt
# 可选：指定本地离线语音模型目录
VCA_BUILD_MODELS_DIR=/path/to/asr-models bash packaging/build_macos.sh
```

构建完成后会在 `release/` 生成 `VideoHot-v<version>-macos-<arch>.dmg` 和 `.zip`。
