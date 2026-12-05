#!/bin/bash
#
# diy-part1.sh —— 在更新 feeds 之前执行
# 参考 P3TERX/Actions-OpenWrt 的约定
#
# 作用：把本仓库需要用到的第三方 LuCI 包放进源码树的 package/ 目录，
#       这样 make defconfig 时才能看到并选中它们。
#

set -e

# 允许在本地直接跑（不依赖 GitHub Actions 注入的 $GITHUB_WORKSPACE）：
# 未设置时取本脚本所在目录作为「仓库根」。
if [ -z "${GITHUB_WORKSPACE:-}" ]; then
	GITHUB_WORKSPACE="$(cd "$(dirname "$0")" && pwd)"
	export GITHUB_WORKSPACE
fi

echo "=============================================="
echo " DIY part 1: 添加第三方主题 / 应用"
echo "=============================================="

# ------------------------------------------------------------------
# 1) LuCI 主题 Vantage（本仓库的默认主题）
#    https://github.com/anothaDev/luci-theme-vantage
#    仓库里同时带主题本体和配套 app / aps / traffic 三个插件
# ------------------------------------------------------------------
if [ ! -d "package/luci-theme-vantage" ]; then
	# 带重试：GitHub 偶尔传输中途 RST（curl 56 / early EOF），
	# 一次失败就让整个 3 小时编译白跑太亏。三次都失败则降级为
	# 「不带主题继续编」并给 warning——主题缺了固件照样能用。
	VANTAGE_OK=0
	for i in 1 2 3; do
		rm -rf /tmp/vantage-src
		if git clone --depth 1 https://github.com/anothaDev/luci-theme-vantage /tmp/vantage-src; then
			VANTAGE_OK=1
			break
		fi
		echo "::warning::Vantage 主题 clone 第 $i 次失败，5 秒后重试"
		sleep 5
	done
	if [ "$VANTAGE_OK" = 1 ]; then
		mkdir -p package
		cp -r /tmp/vantage-src/luci-theme-vantage package/
		cp -r /tmp/vantage-src/luci-app-vantage package/
		# 下面两个是可选附加组件，需要时取消注释
		# cp -r /tmp/vantage-src/luci-app-vantage-aps package/
		cp -r /tmp/vantage-src/luci-app-vantage-traffic package/
		rm -rf /tmp/vantage-src
	else
		echo "::warning::Vantage 主题 clone 三次都失败，跳过该主题继续编译"
	fi
fi

# ------------------------------------------------------------------
# 2) 本仓库自带的本地包（目前为空占位，放自己的 ipk/源码目录用）
# ------------------------------------------------------------------
if [ -d "$GITHUB_WORKSPACE/package/local" ]; then
	mkdir -p package
	cp -r "$GITHUB_WORKSPACE/package/local" package/
fi

# ------------------------------------------------------------------
# 3) 自定义 overlay 文件（TOPDIR/files）
#    构建时 include/image.mk:423 会把 $(TOPDIR)/files 覆盖进 rootfs，
#    但 TOPDIR 是上游源码树，不是本仓库，所以要手动拷过去。
#    目前只有一个文件：etc/uci-defaults/99-set-default-lan-ip
#    —— 把默认 LAN 地址从 192.168.1.1 改成 10.10.14.1
# ------------------------------------------------------------------
if [ -d "$GITHUB_WORKSPACE/files" ]; then
	mkdir -p files
	cp -a "$GITHUB_WORKSPACE/files/." files/

	# 强制转换为 LF：CRLF 的 shell 脚本在 OpenWrt 上会报 not found，
	# 而 boot 时的 uci-defaults 失败是静默的，刷完只会发现地址没变。
	find files -type f -exec sed -i 's/\r$//' {} + 2>/dev/null || true

	# 保证 uci-defaults 脚本可执行（Windows 上 checkout 会丢权限位）
	find files/etc/uci-defaults -type f -exec chmod 0755 {} + 2>/dev/null || true

	echo "已安装自定义文件:"
	find files -type f -exec ls -l {} \;

	# 再校一遍：不能有 CRLF，必须可执行
	if grep -rIl $'\r' files/ >/dev/null 2>&1; then
		echo "ERROR: files/ 仍含 CRLF，停止编译" >&2
		exit 1
	fi
	test -x files/etc/uci-defaults/99-set-default-lan-ip \
		|| { echo "ERROR: 99-set-default-lan-ip 不可执行" >&2; exit 1; }
fi

# ------------------------------------------------------------------
# 4) 其它可选软件源（默认关闭，需要再打开）
# ------------------------------------------------------------------
# sed -i 's/^#\(.*helloworld\)/\1/' feeds.conf.default
# echo 'src-git passwall https://github.com/xiaorouji/openwrt-passwall' >>feeds.conf.default

echo "DIY part 1 完成。"
