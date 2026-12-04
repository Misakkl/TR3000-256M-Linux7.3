#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 OpenWrt 的 kmod 定义里"旧内核路径/模块名"改写成 Linux 7.3 的实际名字。

背景
----
OpenWrt 的 `package/kernel/linux/modules/*.mk` 里，每个 KernelPackage 用
`FILES:=$(LINUX_DIR)/某个路径.ko` 声明打包哪个模块文件。这些路径是跟着
6.xx 内核写的，7.3 里有一部分 .c 被改名/搬家，于是构建时报：

    ERROR: module '.../linux-7.3.7/crypto/sha3_generic.ko' is missing.
    make[2]: *** [modules/crypto.mk:1038: ....apk] Error 1

本脚本只改这些路径名，不碰任何 Kconfig / 依赖关系。

7.3 实际发生的改名（已在 linux-7.3.7 树上逐个核实）
----------------------------------------------------
  crypto/crc32c_generic.ko   -> crypto/crc32c-cryptoapi.ko
  crypto/sha1_generic.ko     -> crypto/sha1.ko
  crypto/sha256_generic.ko   -> crypto/sha256.ko
  crypto/sha512_generic.ko   -> crypto/sha512.ko
  crypto/sha3_generic.ko     -> crypto/sha3.ko
  lib/crc-ccitt.ko           -> lib/crc/crc-ccitt.ko   (整个 lib/crc* 搬进 lib/crc/)
  lib/crc16.ko               -> lib/crc/crc16.ko

AUTOLOAD 里的模块名必须同步改，否则生成的 /etc/modules.d/NN-xxx 会去
modprobe 一个不存在的名字（文件存在性检查能过，但开机加载会失败）。

幂等：每条替换都先检查旧串是否还在；已经是新名字就跳过。
自检：改完重新扫一遍，还有旧串残留就 exit 1。
"""

import os
import sys

# (相对仓库根的 mk 文件, [(旧子串, 新子串, 说明), ...])
PATCHES = [
    ("package/kernel/linux/modules/crypto.mk", [
        # KernelPackage/crypto-crc32c（第 154 行附近）
        ("$(LINUX_DIR)/crypto/crc32c_generic.ko",
         "$(LINUX_DIR)/crypto/crc32c-cryptoapi.ko",
         "crc32c 的 CryptoAPI 实现改名为 crc32c-cryptoapi.c"),
        ("$(call AutoLoad,04,crc32c_generic,1)",
         "$(call AutoLoad,04,crc32c-cryptoapi,1)",
         "同步 crc32c 的 AUTOLOAD 模块名"),

        # KernelPackage/crypto-sha1（第 959 行）——FILES 里写的是 sha1_generic.ko
        ("$(LINUX_DIR)/crypto/sha1_generic.ko",
         "$(LINUX_DIR)/crypto/sha1.ko",
         "sha1_generic.c 与 sha1.c 合并为 crypto/sha1.c"),
        ("$(call AutoLoad,09,sha1_generic)",
         "$(call AutoLoad,09,sha1)",
         "同步 sha1 的 AUTOLOAD 模块名"),

        # KernelPackage/crypto-sha256（第 1041 行）
        ("$(LINUX_DIR)/crypto/sha256_generic.ko",
         "$(LINUX_DIR)/crypto/sha256.ko",
         "sha256_generic.c 与 sha256.c 合并为 crypto/sha256.c"),
        ("$(call AutoLoad,09,sha256_generic)",
         "$(call AutoLoad,09,sha256)",
         "同步 sha256 的 AUTOLOAD 模块名"),

        # KernelPackage/crypto-sha512（第 1101 行）
        ("$(LINUX_DIR)/crypto/sha512_generic.ko",
         "$(LINUX_DIR)/crypto/sha512.ko",
         "sha512_generic.c 与 sha512.c 合并为 crypto/sha512.c"),
        ("$(call AutoLoad,09,sha512_generic)",
         "$(call AutoLoad,09,sha512)",
         "同步 sha512 的 AUTOLOAD 模块名"),

        # KernelPackage/crypto-sha3（第 1029 行）
        ("$(LINUX_DIR)/crypto/sha3_generic.ko",
         "$(LINUX_DIR)/crypto/sha3.ko",
         "sha3_generic.c 与 sha3.c 合并为 crypto/sha3.c"),
        ("$(call AutoLoad,09,sha3_generic)",
         "$(call AutoLoad,09,sha3)",
         "同步 sha3 的 AUTOLOAD 模块名"),
    ]),

    ("package/kernel/linux/modules/lib.mk", [
        # KernelPackage/lib-crc-ccitt（第 10 行）
        ("$(LINUX_DIR)/lib/crc-ccitt.ko",
         "$(LINUX_DIR)/lib/crc/crc-ccitt.ko",
         "lib/crc-ccitt.c 搬到 lib/crc/crc-ccitt.c"),
        # KernelPackage/lib-crc16（第 70 行）
        ("$(LINUX_DIR)/lib/crc16.ko",
         "$(LINUX_DIR)/lib/crc/crc16.ko",
         "lib/crc16.c 搬到 lib/crc/crc16.c"),
    ]),
]


def find_root(start):
    """定位 OpenWrt 源码根（含 package/kernel/linux/modules）。"""
    cur = os.path.abspath(start)
    for _ in range(6):
        if os.path.isdir(os.path.join(cur, "package/kernel/linux/modules")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return None


def main():
    root = find_root(sys.argv[1] if len(sys.argv) > 1 else ".")
    if not root:
        print("错误: 找不到 OpenWrt 源码根（package/kernel/linux/modules 不存在）",
              file=sys.stderr)
        return 1
    print("源码根: %s" % root)

    changes = 0
    for rel_mk, subs in PATCHES:
        path = os.path.join(root, rel_mk)
        if not os.path.isfile(path):
            print("错误: 缺少 %s" % rel_mk, file=sys.stderr)
            return 1

        with open(path, "r", encoding="utf-8") as f:
            text = f.read()

        for old, new, why in subs:
            if old not in text:
                # 要么已经改过，要么上游自己改了；都不算错
                continue
            text = text.replace(old, new)
            changes += 1
            print("  改 %s" % rel_mk)
            print("     %s" % why)
            print("     %s  ->  %s" % (old, new))

        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    if changes == 0:
        print("无需改动（已经是 7.3 的名字）")
    else:
        print("共改写 %d 处" % changes)

    # ---- 自检：旧串不能有任何残留 ----
    leftovers = []
    for rel_mk, subs in PATCHES:
        with open(os.path.join(root, rel_mk), "r", encoding="utf-8") as f:
            text = f.read()
        for old, _new, _why in subs:
            if old in text:
                leftovers.append((rel_mk, old))
    if leftovers:
        print("错误: 自检失败，仍有残留：", file=sys.stderr)
        for rel_mk, old in leftovers:
            print("  %s: %s" % (rel_mk, old), file=sys.stderr)
        return 1

    print("OK: kmod 文件名已对齐 7.3")
    return 0


if __name__ == "__main__":
    sys.exit(main())
