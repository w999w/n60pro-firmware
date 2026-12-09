# 磊科 N60 Pro · 定制固件

[![云编译状态](https://github.com/w999w/n60pro-firmware/actions/workflows/build.yml/badge.svg)](https://github.com/w999w/n60pro-firmware/actions/workflows/build.yml)
[![系统版本](https://img.shields.io/badge/ImmortalWrt-25.12.2-1685D1?style=flat-square)](https://github.com/immortalwrt/immortalwrt/tree/v25.12.2)
[![内核版本](https://img.shields.io/badge/Linux-6.12.103-333333?style=flat-square)](https://github.com/immortalwrt/immortalwrt/blob/v25.12.2/target/linux/generic/kernel-6.12)
[![架构](https://img.shields.io/badge/arch-aarch64-6E4C13?style=flat-square)](https://github.com/w999w/n60pro-firmware/wiki/Requirements)

[![下载固件](https://img.shields.io/badge/下载固件-Releases-2ea44f?style=for-the-badge)](https://github.com/w999w/n60pro-firmware/releases/tag/nightly)
[![云编译](https://img.shields.io/badge/云编译-Actions-2088ff?style=for-the-badge)](https://github.com/w999w/n60pro-firmware/actions/workflows/build.yml)
[![使用文档](https://img.shields.io/badge/使用文档-Wiki-8b5cf6?style=for-the-badge)](https://github.com/w999w/n60pro-firmware/wiki)

为 **磊科 N60 Pro 原厂 2GB 内存版**准备的通用固件：保留代理、DNS、外接硬盘、设备与带宽监控，以及兼容的网络加速能力。基于 ImmortalWrt 25.12.2 / Linux 6.12.103，GitHub Actions 每天北京时间 01:00 触发，输入指纹命中时跳过编译。

> 详细文档按专题拆分在 **[Wiki](https://github.com/w999w/n60pro-firmware/wiki)**，本 README 只保留概览与入口。

## 关键信息

| 项 | 值 |
| --- | --- |
| **管理地址** | **https://192.168.6.1** （HTTP 自动跳转；自签证书首次访问需手动信任） |
| 适配机型 | Netcore N60 Pro，2GB RAM ＋ 128MB NAND |
| 平台 / 架构 | MediaTek Filogic / ARM64 |
| 镜像格式 | `sysupgrade.itb`（FIT / UBI） |
| 无线 | 官方 mt76 驱动，2.4G＋5G；SSID、加密与频宽按设备实际配置 |
| 代理 | **OpenClash 0.48.002（内置）＋ 官方 meta 内核（内置）** |
| 控制面板 | **Metacubexd v1.278.1、Zashboard v3.30.0（均内置）** |
| 监控 | Bandix 设备流量 ＋ collectd 系统统计 |
| 外置存储 | fstab 按 UUID 挂载，支持 ext4 / exFAT / VFAT / NTFS3 / Btrfs；不集成 SMB |

## 为什么把组件编进固件

overlay 可写分区只有 **56.7 MiB**，而运行时安装 OpenClash 插件约 20 MiB、更新内核约 13 MiB、下载面板约 5 MiB。三者叠加会写满 overlay，UBIFS 在空间耗尽后写入失败，表现为**重启后配置丢失甚至无法启动**——这是本项目踩过两次的坑。

因此固化策略是：把体积大且版本稳定的四件东西直接编进 squashfs 只读层。

| 组件 | 运行时安装代价 | 编入固件后 |
| --- | --- | --- |
| OpenClash 插件 | 约 20 MiB overlay | 0 |
| Mihomo 内核 | 约 13 MiB overlay | 0 |
| Metacubexd | 约 2.4 MiB overlay | 0 |
| Zashboard | 约 2.8 MiB overlay | 0 |

固件同时把内核从上游 release 的 55 MiB 换成 OpenClash 官方 `core/master/meta` 包（13 MiB），镜像体积随之下降。

**注意**：内置不等于永久免疫。若在运行期再次在线升级插件或内核，仍会触发 copy-up 并重新占用 overlay。要维持“零占用”，只能靠重新刷固件升级。

## 镜像默认与设备现状

| 项目 | 镜像默认 | 说明 |
| --- | --- | --- |
| 系统 / 内核 | **25.12.2 / 6.12.103** | — |
| OpenClash | 0.48.002，**默认关闭** | 不替用户决定是否启用；首次需在 LuCI 手动开启 |
| Mihomo 内核 | 官方 meta 包，`/etc/openclash/core/clash_meta` | 与插件版本配套 |
| 控制面板 | Metacubexd、Zashboard 最新构建 | 覆盖插件自带版本 |
| 监控 / 休眠 | Bandix、collectd、hd-idle 自启 | Bandix 数据优先写外盘 |
| 私人配置 | 不包含订阅、设备命名或 NAS 租约 | 运行时另行配置 |

保留 iStore、Argon、OpenClash、存储驱动、设备与带宽监控。**不集成** AdGuard Home、MosDNS、SMB/ksmbd、Watchcat、远程组网、DDNS、下载器、限速和上网时间控制。

## 外接硬盘与数据目录

OpenClash 核心位于闪存真实目录，规则与 provider 缓存放内存盘；不把整个 OpenClash 目录链接到硬盘。

Bandix 的数据目录优先使用已挂载硬盘（`/mnt/sda1/bandix`），无盘时回退 `/tmp/bandix`。放在 `/tmp` 时历史数据重启即失，这是有意的降级。

## 构建与下载

| 触发方式 | 执行内容 |
| --- | --- |
| **每天 01:00（北京时间）** | 自动运行；成功指纹命中则跳过编译 |
| 向 `main` 推送改动 | 只跑预检与源码下载，**不编译** |
| 手动 `workflow_dispatch` 勾选 `full_build` | 完整编译；输入未变化时可勾 `force_rebuild` 强制重建 |

产物在 Actions 附件中（`n60pro-25.12-2gb-编号`，含 `sysupgrade.itb` 与 `SHA256SUMS`），保留 14 天。

构建指纹覆盖 `source-lock.json`、`feeds-lock.json`、`config/*`、`scripts/*` 与工作流本身，**并额外解析当前 OpenClash 内核版本一并计入**。这样上游内核变更时会自动重新编译，不会再出现“指纹命中但内核已变”的静默偏差。

固件与插件提交记录在 `source-lock.json` 和 `feeds-lock.json`，包选择在 `config/extra.config`。

## 刷入

**25.12 使用官方 FIT/UBI 镜像体系，不能套用旧 237 版 24.10 的 `sysupgrade.bin` 方式。** 刷入前核对现有引导与分区布局。

建议**不勾“保留配置”**：让 rootfs_data 重建，可顺带清除历史上因写入中断残留的坏页；配置通过 U 盘备份恢复。

刷完后：

- LAN 变为 `192.168.6.1`，电脑需重新获取同网段地址
- OpenClash 默认关闭，需在 LuCI 手动开启一次
- 若设备选择覆盖 DFS 的 160MHz 信道，5G 启动可能等待 CAC；具体时长依地区与信道而定

## 文档导航

| 页面 | 内容 |
| --- | --- |
| [需求与范围](https://github.com/w999w/n60pro-firmware/wiki/Requirements) | 目标硬件、功能清单、明确不做的、订阅结构与分流意图 |
| [构建与发布](https://github.com/w999w/n60pro-firmware/wiki/Build-and-Release) | 关键文件、触发规则、指纹跳过、Actions 快照 |
| [刷机与首启](https://github.com/w999w/n60pro-firmware/wiki/Flash-and-First-Boot) | 刷写步骤、首启默认值、验证清单 |
| [OpenClash](https://github.com/w999w/n60pro-firmware/wiki/OpenClash) | 代理组、规则与 DNS、更新机制、优化记录 |
| [网络与无线](https://github.com/w999w/n60pro-firmware/wiki/Network-and-Wireless) | 接口地址、IPv6 relay、无线与 160MHz/DFS |
| [运维手册](https://github.com/w999w/n60pro-firmware/wiki/Operations) | 定时任务、日志归档、备份与回滚点、常用命令 |
| [故障与排查](https://github.com/w999w/n60pro-firmware/wiki/Troubleshooting) | 排障决策树、overlay 写满、构建故障记录 |
| [变更记录](https://github.com/w999w/n60pro-firmware/wiki/Changelog) | 按日期倒序的完整时间线 |

## 边界

公开仓库与 Wiki **不保存**账号密码、订阅地址、控制器密钥、MAC、UUID、私人分流配置或备份。

本项目为个人定制构建工程，**不是 ImmortalWrt 官方发布镜像**。

## 源码

[ImmortalWrt](https://github.com/immortalwrt/immortalwrt/tree/v25.12.2) · [OpenClash](https://github.com/vernesong/OpenClash) · [Metacubexd](https://github.com/MetaCubeX/metacubexd) · [Zashboard](https://github.com/Zephyruso/zashboard) · [Bandix](https://github.com/timsaya/luci-app-bandix) · [Argon](https://github.com/jerrykuku/luci-theme-argon) · [iStore](https://github.com/istoreos/istore)

## 致谢

本项目在 [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) 与 ChatGPT 的协助下完成。

[![](https://img.shields.io/badge/powered_by-dsh-4D6BFE?style=flat-square&logo=deepseek&logoColor=white)](https://github.com/deepseek-ai/deepseek-harness)
[![](https://img.shields.io/badge/assisted_by-ChatGPT-10A37F?style=flat-square&logo=openai&logoColor=white)](https://chatgpt.com)
