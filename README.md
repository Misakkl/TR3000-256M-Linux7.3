# Cudy TR3000 256MB · ImmortalWrt（Linux 7.3 实验版）

基于 [ImmortalWrt](https://github.com/immortalwrt/immortalwrt) `openwrt-25.12`，
**内核升级到 Linux 7.3.7**，面向 Cudy TR3000 256MB（MT7981B）。

> ⚠️ **实验性质。** Linux 7.3 不在 OpenWrt 官方支持范围内（官方 25.12 用 6.12）。
> 本仓库是把内核换到 7.3 并**实测编出内核**的尝试版，整机镜像与稳定性尚未验证。
> 日常使用请用 [TR3000-256M-V1-ImmortalWrt](https://github.com/Misakkl/TR3000-256M-V1-ImmortalWrt)（6.12）。

## 怎么做到的（参考 fxfall/ZWRT）

[fxfall/ZWRT](https://github.com/fxfall/ZWRT) 把 ZTE ZX279133 跑在 7.3 上，做法很关键：
generic 层只提供 `kernel-7.3`（版本+hash）和 `config-7.3`（基线配置），
**完全不移植 OpenWrt 那几百个 backport 补丁**；平台补丁只留自己真正需要的。

道理：OpenWrt 的 `patches-6.12` 绝大多数是把上游较新内核的功能 backport 回 6.12。
到了 7.3，这些功能已经原生在上游了。

**本机实测（WSL，`make target/linux/compile`）**：Linux 7.3.7 **零补丁**即可完整编出内核：

```
CONFIG_LINUX_7_3=y
内核编译退出码: 0
OBJCOPY arch/arm64/boot/Image
```

7.3 上游已自带 MT7981 的全部主要驱动：

| 组件 | 上游路径 |
| --- | --- |
| 以太网 | `drivers/net/ethernet/mediatek/mtk_eth_soc.c` |
| PPE / WED 硬件加速 | `mtk_ppe` / `mtk_wed` |
| 交换机 DSA | `drivers/net/dsa/mt7530.c`（含 -mdio / -mmio） |
| 无线 | `drivers/net/wireless/mediatek/mt76/mt7915/`（MT7981 用这个） |
| SPI NAND 控制器 | `drivers/spi/spi-mtk-snfi.c` |
| pinctrl | `drivers/pinctrl/mediatek/pinctrl-mt7981.c` |
| 内置千兆 PHY | `drivers/net/phy/mtk-ge.c` / `mtk-ge-soc.c` |
| USB/PCIe PHY | `drivers/phy/mediatek/phy-mtk-xsphy.c` |

> 2.5G 口用的是 **Realtek C45 PHY**（DTS 里 `realtek,aldps-enable`），
> 驱动在上游 `drivers/net/phy/realtek.c` 里本来就有，
> **不需要** mtk-2p5ge.c（那是 MT7988 内置 PHY）也不需要 an8855 补丁（TR3000 不用那个交换机）。

## 一、mt7981b.dtsi 的 3 处（共 11 行）

TR3000 的 DTS 编译时实测报：

```
Lexical error: ... Unexpected 'KEY_RESTART' / 'GPIO_ACTIVE_LOW'
Error: Label or path spi0 not found
Error: Label or path spi_nand not found      (级联自 spi0)
Error: Label or path ubi not found           (级联自 spi_nand)
```

根因只有 3 处，共 11 行：

| # | 修什么 | 为什么 |
| --- | --- | --- |
| 1 | 补 4 个 dt-bindings include | 7.3 的 dtsi 没 include gpio/input-event-codes/irq/mt65xx |
| 2 | `spi@1100a000` 加 `spi0:` 标签 | 节点存在但没标签，导致 spi_nand / ubi 级联找不到 |
| 3 | pio 节点里加 `mdio_pins` | `&eth { pinctrl-0 = <&mdio_pins> }` 引用它 |

由 [`kernel73/patch-mt7981-dtsi.py`](kernel73/patch-mt7981-dtsi.py) 精确插入
（幂等 + 自检）。**不跑 OpenWrt 的 117 补丁**——那 704 行的上下文基于 6.12，
在 7.3 上 hunk 全挂，且其余内容都是给别的板子加节点。

修补后 dtc 编译通过，产出 DTB 13627 字节，只剩 `reg_format` 之类 warning。

## 二、其它 9 类必须补的适配

7.3 相比 6.12 删改了不少东西，光换内核版本号是编不出来的。下面每一条都是
**本地全量编译真实报错**追出来的，已全部固化进脚本：

| # | 症状 | 根因 | 修法 |
| --- | --- | --- | --- |
| 1 | `arch/arm64/crypto/sha512-arm64.ko is missing` | `crypto.mk` 的 `KernelPackage/crypto-sha512/aarch64` 变体仍指向 7.3 已移除的 arch 模块（变体名恰好等于 `$(ARCH)` 所以会生效） | `patch-kmod-files.py` B 段整块裁掉 4 个变体 |
| 2 | `module '.../net/ipv4/netfilter/ip_tables.ko' is missing` | 7.3 把 `ip_tables.o` 改成只由新的 `CONFIG_IP_NF_IPTABLES_LEGACY` 编译 | 在 `config-7.3` 打开 `NETFILTER_XTABLES_LEGACY=y` + 三个 `*_TABLES_LEGACY=m` |
| 3 | `symbol 'ieee80211_txq_schedule_start' undefined`（suppressed 72） | 7.3 modpost 在 `Module.symvers` 写**相对路径**，`kernel.mk` 按绝对路径 grep → 符号表 0 字节 | `patches-build/100-kernel-mk-symvers-relative-path.patch` 加兜底 |
| 4 | `isp.c: fatal error: linux/atmsvc.h` | 7.3 删了 11 个 `uapi/linux/atm*.h` | `patches-linux-atm/200-…patch` 带回 10 个头（`atmoam.h` 用不到，oamd 不参与构建） |
| 5 | `'ATM_GETADDR' undeclared` | 7.3 删了 4 个 ATM 地址 ioctl | `patches/100-linux-atm-atmdev-7.3-compat.patch` |
| 6 | `error: unknown type name '__u128'`（libbpf） | libbpf 自带精简版 `include/linux/types.h`，`-I.` 优先于工具链 | `patches-libbpf/100-…patch` 补两个 typedef |
| 7 | `'struct net_device' has no member named 'ieee80211_ptr'` | 7.3 该成员守卫从 `CFG80211_HEADERS`（已删）改成 `CFG80211`，而本固件 cfg80211 来自 backports | `patches-kernel/100-netdevice-…patch` 去掉守卫 |
| 8 | `strncpy` / `NF_IP_PRI_FIRST` / `broadcast_uevent` / `gpiod_toggle_active_low` 一堆未声明 | 7.3 删/改了这些内核接口 | `patches-open-app-filter/100-…`、`patch-uevent.py`、`patch-gpio-button-hotplug.py` |
| 9 | `linux/fitblk.h: No such file` | 7.3 删了该 uapi 头，但 ioctl 号不变 | `patch-fitblk.py` 用 `__has_include` 兜底 |

另外 **`compile-dtb` 会编本 subtarget 全部 200 多个机型的 DTB**，其中别人的
DTS 在 7.3 下大量报错（`Label or path serial1 not found`、`No such file` 等）。
`patch-dts-only.py` 给 `include/image.mk` 加 `DTS_ONLY` 过滤，只编本合同机型的；
顺带删掉 7.3 dtc 已不存在的 `-Wno-graph_child_address`。

## 关键文件

```
kernel73/kernel-7.3              LINUX_VERSION / hash（7.3.7）
kernel73/config-7.3              generic 基线内核配置（7840 行）
kernel73/patch-mt7981-dtsi.py    mt7981b.dtsi 的 3 处修补
kernel73/patch-uevent.py         恢复 broadcast_uevent / uevent_next_seqnum
kernel73/patch-gpio-button-hotplug.py  适配 7.3 GPIO API
kernel73/patch-fitblk.py         fitblk.h 缺失兜底
kernel73/patch-dts-only.py       只编本机型 DTB
kernel73/patch-kmod-files.py     kmod 改名 / 变体裁剪 / 补依赖
kernel73/patches*/               6 组补丁（linux-atm / libbpf / kernel / mac80211 / open-app-filter / build）
diy-part2.sh                     注入 7.3 组件 + 切 KERNEL_PATCHVER
```

`diy-part2.sh` 流程：

1. 复制 `kernel-7.3` / `config-7.3` 到 `target/linux/generic/`
2. 建**空**的 `backport-7.3` / `hack-7.3` / `pending-7.3`（不移植 651 个补丁）
3. 建**空**的 `mediatek/patches-7.3`（零补丁）
4. `filogic/config-6.12` → `config-7.3`（注意 config 在子目标级）
5. 打开 legacy netfilter 四个符号（上面第 2 条）
6. 注入 6 组补丁 + 跑 4 个 python 修补脚本
7. `KERNEL_PATCHVER := 7.3`
8. 自检，失败即中止

workflow 里的防护（顺序很关键）：

- 用 `CONFIG_LINUX_7_3=y` 校验内核版本
  （注意：这版 OpenWrt **没有** `make kernelversion` 目标，用它会导致构建失败）
- `make target/linux/prepare` 解压内核 → 补 dtsi / uevent
- **`make tools/install` + `make toolchain/install`**：`target/linux/compile`
  不会自己编工具链，跳过这两步会立刻报
  `C compiler 'aarch64-openwrt-linux-musl-gcc' not found`
- **`make target/linux/compile`** 先把内核编出来，再跑 `patch-kmod-files.py`
  （它的 B/C 段靠"`.ko` 是否真存在"判断，内核没编时无法工作）
- 校验 `crypto.mk` 里变体确实被裁剪，才继续全量 `make -j`
- 产物目录自动探测

## 硬件参数

| 项目 | 值 |
| --- | --- |
| SoC | MediaTek MT7981B（2×Cortex-A53 @1.3GHz） |
| 内存 | 512MB |
| 闪存 | 256MB NAND |
| 无线 | MT7976（Wi-Fi 6，2.4G + 5G） |
| 有线 | 1×2.5G + 1×千兆 |

## 默认地址

| 项目 | 值 |
| --- | --- |
| LuCI | **http://10.10.14.1** |
| SSH | `ssh root@10.10.14.1` |
| DHCP 池 | `10.10.14.100` ~ `10.10.14.249` |
| 引导地址 | U-Boot 里是 `192.168.1.1`（bootloader 自带，与固件无关） |

## 刷机

前置：设备上已有一个 OpenWrt/ImmortalWrt 系统（原厂固件没有 ssh/mtd）。

```bash
# 备份 BL2 / FIP
dd if=/dev/mtdblock0 of=/tmp/bak/BL2.bin
dd if=/dev/mtdblock4 of=/tmp/bak/FIP.bin

scp *-squashfs-sysupgrade.bin root@10.10.14.1:/tmp/
ssh root@10.10.14.1
sysupgrade -n /tmp/*-squashfs-sysupgrade.bin
```

或用 U-Boot Web（`192.168.1.1`）上传 sysupgrade 镜像。

> 分区：`BL2@0x0(1M)` `u-boot-env@0x100000(512k)` `Factory@0x180000(2M)`
> `bdinfo@0x380000(256k)` `FIP@0x3c0000(2M)` `ubi@0x5c0000`

## 已验证到什么程度

**本地（WSL，全新 clone 的 `openwrt-25.12` 上从零跑完整套脚本）**：

| 项 | 结果 |
| --- | --- |
| 内核 | `Linux version 7.3.7`，`CONFIG_LINUX_7_3=y` |
| 固件 | `…cudy_tr3000-256mb-v1-squashfs-sysupgrade.bin` 28,324,138 B |
| initramfs | 25,553,944 B |
| 包数 | 349 |
| kmod | `kmod-mac80211 7.3.7.6.18.55-r2`、`kmod-mt76-core 7.3.7.2026.03.19~39c960c3-r3` |
| DTB 分区 | BL2 1M / u-boot-env 512k / Factory 2M / bdinfo 256k / FIP 2M / ubi 230M，与实机逐项一致 |

## 已知风险

- **整机镜像未在真机验证**：能编出、DTB 分区对得上，但还没刷进路由器跑过，
  无线、2.5G 协商、硬件加速都未实测
- `config-7.3` 由 `config-6.12` 派生，7.3 新增/删除的符号被 defconfig 自动修正，
  可能有功能缺失
- 7.3 的 dtc 校验比 6.12 严格，会有 `reg_format` 之类 warning（不影响启动）
- 上游 OpenWrt 一旦正式换内核，本仓库的这些补丁需要重新评估（多数可以删掉）

## 致谢

- [fxfall/ZWRT](https://github.com/fxfall/ZWRT) —— 7.3 接入思路与 `kernel-7.3` / `config-7.3`
- [ImmortalWrt](https://github.com/immortalwrt/immortalwrt) —— 基础源码
- Linux 上游 —— MT7981 驱动早已收编

## License

GPL-2.0
