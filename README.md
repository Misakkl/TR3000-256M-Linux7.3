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

## 唯一要补的：mt7981b.dtsi 的 3 处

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

## 关键文件

```
kernel73/kernel-7.3              LINUX_VERSION / hash（7.3.7）
kernel73/config-7.3              generic 基线内核配置（7840 行）
kernel73/patch-mt7981-dtsi.py    mt7981b.dtsi 的 3 处修补
diy-part2.sh                     注入 7.3 组件 + 切 KERNEL_PATCHVER
```

`diy-part2.sh` 流程：

1. 复制 `kernel-7.3` / `config-7.3` 到 `target/linux/generic/`
2. 建**空**的 `backport-7.3` / `hack-7.3` / `pending-7.3`（不移植 651 个补丁）
3. 建**空**的 `mediatek/patches-7.3`（零补丁）
4. `filogic/config-6.12` → `config-7.3`（注意 config 在子目标级）
5. `KERNEL_PATCHVER := 7.3`
6. 自检，失败即中止

workflow 里的防护：

- 用 `CONFIG_LINUX_7_3=y` 校验内核版本
  （注意：这版 OpenWrt **没有** `make kernelversion` 目标，用它会导致构建失败）
- `make target/linux/prepare` 解压内核后调用 dtsi 修补脚本，再校验修补生效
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

## 已知风险

- **整机镜像未验证**：内核编译通过、DTB 编译通过，但完整固件、启动、
  无线/加速功能都还没在真机跑过
- `config-7.3` 由 `config-6.12` 派生，7.3 新增/删除的符号被 defconfig 自动修正，
  可能有 warning 或功能缺失
- 部分 OpenWrt 专有内核补丁（fitblk、nft 优化等）未移植，按编译报错再补
- 7.3 的 dtc 校验比 6.12 严格，会有 `reg_format` 之类 warning（不影响启动）

## 致谢

- [fxfall/ZWRT](https://github.com/fxfall/ZWRT) —— 7.3 接入思路与 `kernel-7.3` / `config-7.3`
- [ImmortalWrt](https://github.com/immortalwrt/immortalwrt) —— 基础源码
- Linux 上游 —— MT7981 驱动早已收编

## License

GPL-2.0
