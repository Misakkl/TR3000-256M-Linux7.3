#!/bin/bash
#
# diy-part2.sh —— 在 make defconfig 之前执行
#
# 本仓库：Cudy TR3000 256MB，Linux 7.3 内核
#
# 参考 fxfall/ZWRT：它把 zte 平台跑在 7.3 上，generic 层只提供
# kernel-7.3（版本+hash）与 config-7.3（基线配置），平台补丁只留必要的，
# 完全不移植 OpenWrt 那几百个 backport 补丁。
#
# 实测结论（本机 WSL 验证）：
#   Linux 7.3.7 上游已自带 MT7981 全部主要驱动
#     mtk_eth_soc / mtk_ppe / mtk_wed / mt7530 DSA / mt7915 无线
#     spi-mtk-snfi / pinctrl-mt7981 / phy-mtk-xsphy
#   零补丁即可把 7.3 内核完整编出来（target/linux/compile 退出码 0）。
#
#   唯一要补的是 mt7981b.dtsi 里 TR3000 需要、7.3 上游没有的 3 处：
#     1) 4 个 dt-bindings include（gpio / input-event-codes / irq / mt65xx）
#     2) spi@1100a000 加 spi0 标签（否则 spi_nand、ubi 级联找不到）
#     3) pio 节点里加 mdio_pins
#   共 11 行，用 kernel73/patch-mt7981-dtsi.py 精确插入（不跑补丁，
#   因为 117 那 704 行补丁的上下文基于 6.12，在 7.3 上 hunk 全挂）。
#

set -e

# 允许在本地直接跑（不依赖 GitHub Actions 注入的 $GITHUB_WORKSPACE）：
# 未设置时取本脚本所在目录作为「仓库根」。
if [ -z "${GITHUB_WORKSPACE:-}" ]; then
	GITHUB_WORKSPACE="$(cd "$(dirname "$0")" && pwd)"
	export GITHUB_WORKSPACE
fi

echo "=============================================="
echo " DIY part 2: Linux 7.3 内核接入"
echo "=============================================="

# ------------------------------------------------------------------
# 1) 产物文件名加日期后缀
# ------------------------------------------------------------------
if ! grep -q '^BUILD_DATE' include/image.mk; then
	sed -i -e '/^IMG_PREFIX:=/i BUILD_DATE := $(shell date +%Y%m%d)' \
	       -e '/^IMG_PREFIX:=/ s/\($(SUBTARGET)\)/\1-$(BUILD_DATE)/' include/image.mk
fi

# ------------------------------------------------------------------
# 2) Rust 工具链：不要下载 CI 预编译 LLVM
# ------------------------------------------------------------------
if [ -f feeds/packages/lang/rust/Makefile ]; then
	sed -i 's/llvm\.download-ci-llvm=true/llvm.download-ci-llvm=false/g' feeds/packages/lang/rust/Makefile
fi

# ------------------------------------------------------------------
# 3) 【核心】接入 Linux 7.3
# ------------------------------------------------------------------
K73="$GITHUB_WORKSPACE/kernel73"
if [ ! -d "$K73" ]; then
	echo "::error::找不到 $K73，无法接入 7.3 内核"
	exit 1
fi

echo "--- 3.1 generic: kernel-7.3 / config-7.3 ---"
cp -f "$K73/kernel-7.3" target/linux/generic/kernel-7.3
cp -f "$K73/config-7.3" target/linux/generic/config-7.3
echo "  $(tr '\n' ' ' < target/linux/generic/kernel-7.3)"

echo "--- 3.2 generic: backport/hack/pending-7.3 置空 ---"
# 7.3 上游已含所需功能，这几百个 6.12 backport 补丁不再需要
for d in backport-7.3 hack-7.3 pending-7.3; do
	mkdir -p "target/linux/generic/$d"
done
echo "  已建空目录（不移植 6.12 的 651 个补丁）"

echo "--- 3.3 mediatek: patches-7.3 置空 ---"
mkdir -p target/linux/mediatek/patches-7.3
echo "  已建（零补丁即可编译，实测通过）"

echo "--- 3.4 filogic: config-7.3 由 config-6.12 派生 ---"
# 注意：mediatek 的 config 在子目标级，不是 target/linux/mediatek/config-6.12
if [ -f target/linux/mediatek/filogic/config-6.12 ] && [ ! -f target/linux/mediatek/filogic/config-7.3 ]; then
	cp target/linux/mediatek/filogic/config-6.12 target/linux/mediatek/filogic/config-7.3
	echo "  已派生 $(wc -l < target/linux/mediatek/filogic/config-7.3) 行"
fi
# 其他子目标同样派生，避免 make 找不到 config-7.3
for st in mt7622 mt7623 mt7629; do
	if [ -f "target/linux/mediatek/$st/config-6.12" ] && [ ! -f "target/linux/mediatek/$st/config-7.3" ]; then
		cp "target/linux/mediatek/$st/config-6.12" "target/linux/mediatek/$st/config-7.3"
		echo "  已派生 $st/config-7.3"
	fi
done

echo "--- 3.45 filogic: 恢复内核 7.3 拆出去的 legacy netfilter 表 ---"
# 7.3 把传统 iptables/ip6tables/ebtables 的核心模块拆到新符号后面：
#   net/ipv4/netfilter/Makefile:28  obj-$(CONFIG_IP_NF_IPTABLES_LEGACY) += ip_tables.o
#   net/ipv6/netfilter/Makefile:7   obj-$(CONFIG_IP6_NF_IPTABLES_LEGACY) += ip6_tables.o
#   net/bridge/netfilter/Makefile:12 obj-$(CONFIG_BRIDGE_NF_EBTABLES_LEGACY) += ebtables.o
# 而这三个符号都 depends on NETFILTER_XTABLES_LEGACY（默认 n）。OpenWrt 的
# kmod 包（kmod-nf-ipt 等）仍按 6.12 的符号组织，FILES 指向 ip_tables.ko，
# 于是打包阶段报：
#   ERROR: module '.../net/ipv4/netfilter/ip_tables.ko' is missing.
#   ERROR: package/kernel/linux failed to build.
# 把 legacy 打开即可恢复 6.12 的行为（NETFILTER_XTABLES_LEGACY 依赖 !PREEMPT_RT，
# 本配置未开 PREEMPT_RT，可以开）。
FILOGIC_CFG=target/linux/mediatek/filogic/config-7.3
if [ -f "$FILOGIC_CFG" ]; then
    for sym in \
        'CONFIG_NETFILTER_XTABLES_LEGACY=y' \
        'CONFIG_IP_NF_IPTABLES_LEGACY=m' \
        'CONFIG_IP6_NF_IPTABLES_LEGACY=m' \
        'CONFIG_BRIDGE_NF_EBTABLES_LEGACY=m'
    do
        name="${sym%%=*}"
        if grep -q "^${name}=" "$FILOGIC_CFG"; then
            sed -i "s|^${name}=.*|${sym}|" "$FILOGIC_CFG"
        elif grep -q "^# ${name} is not set" "$FILOGIC_CFG"; then
            sed -i "s|^# ${name} is not set|${sym}|" "$FILOGIC_CFG"
        else
            echo "$sym" >> "$FILOGIC_CFG"
        fi
    done
    echo "  legacy netfilter 符号已就位"
    grep -E 'XTABLES_LEGACY|IPTABLES_LEGACY|EBTABLES_LEGACY' "$FILOGIC_CFG"
else
    echo "::error::缺 $FILOGIC_CFG"
    exit 1
fi

echo "--- 3.5 切 KERNEL_PATCHVER ---"
sed -i 's/^KERNEL_PATCHVER:=.*/KERNEL_PATCHVER:=7.3/' target/linux/mediatek/Makefile
grep -E 'KERNEL_PATCHVER' target/linux/mediatek/Makefile

echo "--- 3.55 linux-atm 兼容 7.3 ---"
# 7.3 从 include/uapi/linux/atmdev.h 删掉了 ATM_GETADDR / ATM_RSTADDR /
# ATM_ADDADDR / ATM_DELADDR 四个 ioctl，而 linux-atm-2.5.2 仍在用它们
# (svctor.c / sigd/io.c / ilmid/io.c / mpoad/main.c / led/address.c /
#  maint/atmaddr.c)，构建直接报 "'ATM_GETADDR' undeclared"。
# linux-atm 是被 ppp-mod-pppoa 的 DEPENDS 拉进构建集的，默认 config 里
# 即使 PACKAGE_ppp-mod-pppoa=n 也逃不掉，所以必须打补丁。
ATM_SRC=package/network/utils/linux-atm
ATM_PATCH="$K73/patches/100-linux-atm-atmdev-7.3-compat.patch"
if [ -d "$ATM_SRC" ] && [ -f "$ATM_PATCH" ]; then
    echo "  linux-atm 补丁"
    mkdir -p "$ATM_SRC/patches"
    cp -f "$ATM_PATCH" "$ATM_SRC/patches/"
    ls -l "$ATM_SRC/patches/"
else
    echo "::error::linux-atm 补丁缺失或路径不对"
    exit 1
fi

# 7.3 把 11 个 ATM uapi 头文件从 include/uapi/linux 里删了，而 linux-atm
# 的 sigd/switch/test/debug/maint/arpd/led/mpoad 都还在用（实测报错：
#   isp.c:19:10: fatal error: linux/atmsvc.h: No such file or directory）。
# 这 10 个头自 2.2 起 ABI 没变过，直接从 6.12 取回放进 src/include/linux/，
# 包编译行带 -I../../src/include，所以 <linux/atmXXX.h> 能解析到。
# 第 11 个 atmoam.h 只有 src/oamd 用，而 oamd 是 EXTRA_PROGRAMS（automake
# 的 all 不编译它），不需要。
ATM_HDRS="$K73/patches-linux-atm"
if [ -d "$ATM_SRC" ] && [ -d "$ATM_HDRS" ]; then
    echo "  linux-atm uapi 头文件补丁"
    for ah in "$ATM_HDRS"/*.patch; do
        [ -f "$ah" ] || { echo "::error::找不到 linux-atm 头文件补丁"; exit 1; }
        cp -f "$ah" "$ATM_SRC/patches/"
        echo "    $(basename "$ah")"
    done
else
    echo "::error::linux-atm 头文件补丁目录缺失"
    exit 1
fi

echo "--- 3.56 libbpf 自带头文件补 __u128（内核 7.3） ---"
# 7.3 起 aarch64 的 asm/ptrace.h 用了 __u128（user_fpsimd_state.vregs、
# user_pac_*_keys 等）。libbpf 自带一份精简的 include/linux/types.h，早于
# 该改动，而且它的 include guard 是 __LINUX_TYPES_H（内核是 _LINUX_TYPES_H），
# 会把后续对 <linux/types.h> 的包含整个挡在门外，libbpf.c 经
#   <linux/bpf_perf_event.h> -> <asm/bpf_perf_event.h> -> <asm/ptrace.h>
# 就报：
#   asm/ptrace.h:96:9: error: unknown type name '__u128'
# 补丁按内核 include/uapi/linux/types.h 的写法补上 __s128/__u128，
# 仍用 __SIZEOF_INT128__ 守住，不影响不支持 __int128 的编译器。
LIBBPF_SRC=package/libs/libbpf
LIBBPF_PATCHES="$K73/patches-libbpf"
if [ -d "$LIBBPF_SRC" ] && [ -d "$LIBBPF_PATCHES" ]; then
    mkdir -p "$LIBBPF_SRC/patches"
    echo "  libbpf __u128 补丁"
    for lbp in "$LIBBPF_PATCHES"/*.patch; do
        [ -f "$lbp" ] || { echo "::error::找不到 libbpf 补丁"; exit 1; }
        cp -f "$lbp" "$LIBBPF_SRC/patches/"
        echo "    $(basename "$lbp")"
    done
else
    echo "::error::libbpf 补丁目录缺失"
    exit 1
fi

echo "--- 3.57 内核树补丁：netdevice 的 ieee80211_ptr 去守卫 ---"
# 7.3 把 struct net_device 里 ieee80211_ptr 的守卫从 CONFIG_CFG80211_HEADERS
# 换成了 CONFIG_CFG80211（并且把 CFG80211_HEADERS 这个符号整个删了）。
# 本固件的 cfg80211 由 mac80211 backports 自带，内核 CONFIG_CFG80211 不置位，
# 成员就永远不存在，backports 的 net/wireless/* 全部报
#   error: 'struct net_device' has no member named 'ieee80211_ptr'
# 补丁去掉守卫（等价于 6.12 里 CONFIG_CFG80211_HEADERS=y）。
KERN_PATCHES="$K73/patches-kernel"
GEN_PATCH_DIR=target/linux/generic/pending-7.3
if [ -d "$KERN_PATCHES" ]; then
    mkdir -p "$GEN_PATCH_DIR"
    echo "  内核树补丁"
    for kp in "$KERN_PATCHES"/*.patch; do
        [ -f "$kp" ] || { echo "::error::找不到内核树补丁"; exit 1; }
        cp -f "$kp" "$GEN_PATCH_DIR/"
        echo "    $(basename "$kp")"
    done
else
    echo "::error::内核树补丁目录缺失"
    exit 1
fi

echo "--- 3.58 fitblk 自带头文件适配 7.3 ---"
# 7.3 删掉了 include/uapi/linux/fitblk.h，fitblk.c 直接 include 它 →
#   fitblk.c:8:10: fatal error: linux/fitblk.h: No such file or directory
# 该头只有 FITBLK_RELEASE（_IO(0x0f, 0x8c)）一行有用，编号没变。
python3 "$K73/patch-fitblk.py" .

echo "--- 3.6 kmod 定义里的模块文件名对齐 7.3 ---"
# 7.3 把一批 .c 改名/搬家，package/kernel/linux/modules/*.mk 里写死的
# FILES 路径就对不上了，构建会报 "module '.../crypto/sha3_generic.ko' is missing"。
#   crypto/crc32c_generic.ko   -> crypto/crc32c-cryptoapi.ko
#   crypto/sha{1,256,512}_generic.ko -> crypto/sha{1,256,512}.ko
#   crypto/sha3_generic.ko     -> crypto/sha3.ko
#   lib/crc-ccitt.ko, lib/crc16.ko -> lib/crc/crc-ccitt.ko, lib/crc/crc16.ko
# AUTOLOAD 里的模块名一并改，否则 /etc/modules.d 会 modprobe 不存在的名字。
python3 "$K73/patch-kmod-files.py" .

echo "--- 3.65 mac80211/backports 适配 7.3 ---"
# backports-6.18.55 是给 6.12 写的，7.3 有 4 处断点，全部实测报错过：
#   990 mac_pton() 从 linux/etherdevice.h 移到 linux/hex.h
#   991 SOCK_ASYNC_* 被删，且原 #ifndef 判断方向是反的（enum 不是宏）
#   注意：早期还有 992（wireless_nlevent_flush 改为接收 struct net *）与
#   993（struct class 的 .namespace 回调返回 const struct ns_common *），
#   这两个问题 backports 6.18.67 已自行修好（core.c 已是
#   wireless_nlevent_flush(dev_net(dev))；sysfs.c 自带
#   #if LINUX_VERSION_IS_LESS(7,1,0) && !LINUX_VERSION_IN_RANGE(6,18,65,6,19,0)
#   守卫，7.3 走 to_ns_common() 分支），继续打会 Hunk FAILED，故已删除。
# 补丁放进 patches/subsys/（该目录 19 个既有补丁实测都会被应用）。
BP_SRC=package/kernel/mac80211
BP_PATCHES="$K73/patches-mac80211"
if [ -d "$BP_SRC/patches/subsys" ] && [ -d "$BP_PATCHES" ]; then
    echo "  backports 补丁"
    for bp in "$BP_PATCHES"/*.patch; do
        [ -f "$bp" ] || { echo "::error::找不到 backports 补丁"; exit 1; }
        cp -f "$bp" "$BP_SRC/patches/subsys/"
        echo "    $(basename "$bp")"
    done
else
    echo "::error::backports 补丁目录缺失或路径不对"
    exit 1
fi

echo "--- 3.66 open-app-filter 适配 7.3 ---"
# 两处实测断点：
#   Linux 7.3 删除了 strncpy()（只留 strncpy_from_user）-> 内核模块侧 oaf/src/*.c 换自带实现
#   7.3 不再间接触及 netfilter_ipv4.h，NF_IP_PRI_FIRST/LAST 只在其中定义 -> af_client.c 显式包含
# 注意：feeds 在 diy-part1.sh 里会被重装，所以注入必须放在 part2。
OAF_FEED=feeds/packages/net/open-app-filter
OAF_PATCHES="$K73/patches-open-app-filter"
if [ -d "$OAF_FEED" ] && [ -d "$OAF_PATCHES" ]; then
    mkdir -p "$OAF_FEED/patches"
    for op in "$OAF_PATCHES"/*.patch; do
        [ -f "$op" ] || { echo "::error::找不到 open-app-filter 补丁"; exit 1; }
        cp -f "$op" "$OAF_FEED/patches/"
        echo "    $(basename "$op")"
    done
else
    echo "::error::open-app-filter 补丁目录缺失或 feed 路径不对"
    exit 1
fi

echo "--- 3.67 include/kernel.mk 的 symvers 收集适配 7.3 ---"
# 7.3 的 modpost 在 Module.symvers 的模块字段里写的是相对路径（net/mac80211/mac80211），
# 6.12 写的是 $(PKG_BUILD_DIR) 开头的绝对路径。OpenWrt 用 grep -F $(PKG_BUILD_DIR)
# 过滤，7.3 下一行都匹配不到，导致 mac80211.symvers 变成 0 字节，
# mt76 的 modpost 就报一堆 ieee80211_* undefined。
# 补丁只加兜底：原逻辑抓不到内容时，把 Module.symvers 原样收录。
KM_PATCHES="$K73/patches-build"
if [ -d "$KM_PATCHES" ]; then
    for kp in "$KM_PATCHES"/*.patch; do
        [ -f "$kp" ] || { echo "::error::找不到 kernel.mk 补丁"; exit 1; }
        if patch -p1 --dry-run -R -s -f -i "$kp" >/dev/null 2>&1; then
            echo "    已应用: $(basename "$kp")"
        else
            patch -p1 -i "$kp" || { echo "::error::kernel.mk 补丁应用失败"; exit 1; }
            echo "    $(basename "$kp")"
        fi
    done
else
    echo "::error::kernel.mk 补丁目录缺失"
    exit 1
fi

echo "--- 3.7 gpio-button-hotplug 适配 7.3 API ---"
# 三处 7.3 断点（实测报错）：
#   broadcast_uevent() 已从内核删除        -> 由 patch-uevent.py 在核心里恢复
#   GPIOF_ACTIVE_LOW 已从 legacy gpio 删除 -> 改用 gpiod_toggle_active_low()
#   platform_driver.remove_new 已删除      -> 改回 .remove
python3 "$K73/patch-gpio-button-hotplug.py" .

echo "--- 3.68 dtc 检查名适配 7.3 ---"
# 7.3 自带的 dtc 已删除 graph_child_address 这个检查，而 include/image.mk 的
# DTC_WARN_FLAGS 仍在传 -Wno-graph_child_address，dtc 直接拒绝：
#   FATAL ERROR: Unrecognized check name "graph_child_address"
# 已逐个核对 7.3 dtc 的 48 个 check 名，其余 6 个（interrupt_provider /
# unique_unit_address / unit_address_vs_reg / avoid_unnecessary_addr_size /
# alias_paths / simple_bus_reg）都还在，只需去掉这一个。
if grep -q 'Wno-graph_child_address' include/image.mk; then
    sed -i '/^[[:space:]]*-Wno-graph_child_address[[:space:]]*\\[[:space:]]*$/d' include/image.mk
    echo "    已移除 -Wno-graph_child_address"
else
    echo "    已就位"
fi

echo "--- 3.69 只为本机型构建 DTB/DTBO ---"
# OpenWrt 的 Device/Build/dtb|dtbo 会为本 subtarget 的**每一个**机型注册 DTB 目标，
# compile-dtb 又依赖全部这些目标，于是 200 多个机型的 DTS 都要编一遍。
# 那些 DTS 是照 6.12 的 dtsi 写的，换 7.3 后纷纷报错（label 找不到、dtso 被删），
# 例如：
#   Error: mt7988a-smartrg-mt-stuart.dtsi:797.1-9 Label or path serial1 not found
#   cc1: fatal error: .../mt7986a-bananapi-bpi-r3-respeaker-2mics.dtso: No such file
# 它们跟本固件毫无关系。这个脚本给 image.mk 加 DTS_ONLY 开关，只编本机型的。
python3 "$K73/patch-dts-only.py" .

echo "--- 3.8 自检 ---"
P73=1
[ -f target/linux/generic/kernel-7.3 ] || { echo "  缺 kernel-7.3"; P73=0; }
[ -f target/linux/generic/config-7.3 ] || { echo "  缺 config-7.3"; P73=0; }
grep -q 'KERNEL_PATCHVER:=7.3' target/linux/mediatek/Makefile || { echo "  PATCHVER 未切换"; P73=0; }
[ -f package/network/utils/linux-atm/patches/100-linux-atm-atmdev-7.3-compat.patch ] || { echo "  linux-atm 补丁未注入"; P73=0; }
[ -f package/kernel/mac80211/patches/subsys/990-backport-mac_pton-hex-header.patch ] || { echo "  backports 补丁未注入"; P73=0; }
[ -f feeds/packages/net/open-app-filter/patches/100-open-app-filter-kernel-7.3-compat.patch ] || { echo "  open-app-filter 补丁未注入"; P73=0; }
grep -qF 'if [ ! -s $(PKG_BUILD_DIR)/Module.symvers.tmp ]' include/kernel.mk || { echo "  kernel.mk symvers 补丁未应用"; P73=0; }
if grep -q 'Wno-graph_child_address' include/image.mk; then echo "  dtc 检查名未适配 7.3"; P73=0; fi
grep -q 'DTS_ONLY := mt7981b-cudy-tr3000-256mb-v1' target/linux/mediatek/image/Makefile || { echo "  DTB 未限定到本机型"; P73=0; }
[ -f package/network/utils/linux-atm/patches/200-linux-atm-uapi-headers-removed-in-7.3.patch ] || { echo "  linux-atm 头文件补丁未注入"; P73=0; }
grep -q '^CONFIG_NETFILTER_XTABLES_LEGACY=y' target/linux/mediatek/filogic/config-7.3 || { echo "  legacy netfilter 未启用"; P73=0; }
grep -q '^CONFIG_IP_NF_IPTABLES_LEGACY=m' target/linux/mediatek/filogic/config-7.3 || { echo "  legacy iptables 未启用"; P73=0; }
[ -f package/libs/libbpf/patches/100-libbpf-linux-types-u128-for-kernel-7.3.patch ] || { echo "  libbpf __u128 补丁未注入"; P73=0; }
[ -f target/linux/generic/pending-7.3/100-netdevice-ieee80211-ptr-unconditional.patch ] || { echo "  netdevice 内核补丁未注入"; P73=0; }
grep -q '__has_include(<linux/fitblk.h>)' package/utils/fitblk/src/fitblk.c || { echo "  fitblk 未适配 7.3"; P73=0; }
if [ $P73 = 0 ]; then
	echo "::error::7.3 内核组件未正确就位，中止编译"
	exit 1
fi
echo "  OK: 7.3 组件齐备"

echo "DIY part 2 完成。"
