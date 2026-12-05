#!/usr/bin/env python3
"""
只为当前机型构建 DTB / DTBO。

背景：
  OpenWrt 的 include/image.mk 里 Device/Build/dtb 与 Device/Build/dtbo 会为
  TARGET_DEVICES 里**每一个**机型注册 $(KDIR)/image-<name>.dtb|.dtbo，而
  compile-dtb 又依赖全部这些目标。因此 `make target/linux/install` 会把
  mediatek/filogic 全部 200 多个机型的 DTB/DTBO 都编一遍。

  在 6.12 下这没问题（OpenWrt 自带的 DTS 就是照 6.12 dtsi 写的）。换成 7.3 后，
  上游改了 dtsi 的 label/节点、也删了部分 dtso，非本机型的 DTS 纷纷报错，例如：
      Error: mt7988a-smartrg-mt-stuart.dtsi:797.1-9 Label or path serial1 not found
      FATAL ERROR: Syntax error parsing input tree
      cc1: fatal error: .../mt7986a-bananapi-bpi-r3-respeaker-2mics.dtso: No such file
  而它们跟我们编的固件毫无关系。

做法：
  在 include/image.mk 的两个 Build 定义里加一个可选开关 DTS_ONLY：
  只要它非空，就只为列表里的名字注册 DTB/DTBO 目标；为空则维持原有行为。
  再在 target/linux/mediatek/image/Makefile 里把 DTS_ONLY 设成本机型的 DTS 名。

幂等：分别按块检测，已打过补丁的块原样跳过。
"""

import os
import sys

IMAGE_MK = "include/image.mk"
MEDIATEK_IMG_MK = "target/linux/mediatek/image/Makefile"

TARGET_DTS = "mt7981b-cudy-tr3000-256mb-v1"

DTB_MARK = "# DTS_ONLY[dtb]: 只为列表里的名字构建"
DTBO_MARK = "# DTS_ONLY[dtbo]: 只为列表里的名字构建"

GUARD = ("  ifneq ($(if $(strip $(DTS_ONLY)),"
         "$(filter $(1),$(strip $(DTS_ONLY))),$(1)),)")

DTB_OLD = """define Device/Build/dtb
  ifndef BUILD_DTS_$(1)
  BUILD_DTS_$(1) := 1
  $(KDIR)/image-$(1).dtb: FORCE
\t$(call Image/BuildDTB,$(strip $(2))/$(strip $(3)).dts,$$@)

  compile-dtb: $(KDIR)/image-$(1).dtb
  endif

endef"""

DTBO_OLD = """define Device/Build/dtbo
  ifndef BUILD_DTSO_$(1)
  BUILD_DTSO_$(1) := 1
  $(KDIR)/image-$(1).dtbo: FORCE
\t$(call Image/BuildDTBO,$(strip $(2))/$(strip $(3)).dtso,$$@)

  compile-dtb: $(KDIR)/image-$(1).dtbo
  endif

endef"""


def make_new(mark, kind, mkvar, out_ext, src_ext, call):
    """生成带守卫的定义块。源扩展名与产物扩展名分开传，别混。"""
    return (
        "define Device/Build/{kind}\n"
        "  ifndef {v}_$(1)\n"
        "  {v}_$(1) := 1\n"
        "  {mark}\n"
        "{guard}\n"
        "  $(KDIR)/image-$(1).{out}: FORCE\n"
        "\t$(call {c},$(strip $(2))/$(strip $(3)).{src},$$@)\n"
        "\n"
        "  compile-dtb: $(KDIR)/image-$(1).{out}\n"
        "  endif\n"
        "  endif\n"
        "\n"
        "endef"
    ).format(kind=kind, v=mkvar, mark=mark, guard=GUARD,
             out=out_ext, src=src_ext, c=call)


def find_block(text, mark, old, new, label):
    """返回 (处理后的 text, 是否成功, 是否新打上补丁)"""
    if mark in text:
        # 已打过：用新生成的内容覆盖（便于修正生成逻辑后重跑）
        # 先定位现有块
        start = text.find("define Device/Build/" + ("dtbo" if "[dtbo]" in mark else "dtb"))
        end = text.find("endef", start)
        if start < 0 or end < 0:
            print("    !! %s: 已存在标记但定位不到块" % label)
            return text, False, False
        end += len("endef")
        cur = text[start:end]
        if cur == new:
            print("    %s: 已就位" % label)
            return text, True, False
        print("    %s: 已修正为正确版本" % label)
        return text[:start] + new + text[end:], True, True
    if old not in text:
        print("    !! %s: 找不到原文，无法打补丁" % label)
        return text, False, False
    print("    %s: 已加入 DTS_ONLY 守卫" % label)
    return text.replace(old, new, 1), True, True


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else "."
    os.chdir(root)

    print("== 限定 DTB/DTBO 构建范围 ==")

    with open(IMAGE_MK, "r", encoding="utf-8") as f:
        text = f.read()

    text, ok1, _ = find_block(
        text, DTB_MARK, DTB_OLD,
        make_new(DTB_MARK, "dtb", "BUILD_DTS", "dtb", "dts", "Image/BuildDTB"),
        "include/image.mk [dtb]")
    text, ok2, _ = find_block(
        text, DTBO_MARK, DTBO_OLD,
        make_new(DTBO_MARK, "dtbo", "BUILD_DTSO", "dtbo", "dtso", "Image/BuildDTBO"),
        "include/image.mk [dtbo]")

    if not (ok1 and ok2):
        return 1

    with open(IMAGE_MK, "w", encoding="utf-8", newline="") as f:
        f.write(text)

    with open(MEDIATEK_IMG_MK, "r", encoding="utf-8") as f:
        med = f.read()

    if "DTS_ONLY :=" in med:
        print("    mediatek/image/Makefile: 已设置 DTS_ONLY")
    else:
        anchor = "$(eval $(call BuildImage))"
        if anchor not in med:
            print("    !! mediatek/image/Makefile 里找不到 BuildImage 调用")
            return 1
        snippet = (
            "# 只构建本机型需要的 DTB/DTBO。7.3 内核下上游改了 dtsi 的 label/节点，\n"
            "# 也删了部分 dtso，OpenWrt 里其它机型的 DTS（照 6.12 写的）会 DT 编译失败，\n"
            "# 而 compile-dtb 默认会为本 subtarget 的全部机型构建 DTB/DTBO。\n"
            "DTS_ONLY := %s\n\n" % TARGET_DTS
        )
        med = med.replace(anchor, snippet + anchor, 1)
        with open(MEDIATEK_IMG_MK, "w", encoding="utf-8", newline="") as f:
            f.write(med)
        print("    mediatek/image/Makefile: DTS_ONLY := %s" % TARGET_DTS)

    # 自检：源扩展名必须是 dts / dtso
    with open(IMAGE_MK, "r", encoding="utf-8") as f:
        t1 = f.read()
    with open(MEDIATEK_IMG_MK, "r", encoding="utf-8") as f:
        t2 = f.read()

    if "$(strip $(3)).dts,$$@)" not in t1:
        print("    !! 自检失败：dtb 源扩展名不是 .dts")
        return 1
    if "$(strip $(3)).dtso,$$@)" not in t1:
        print("    !! 自检失败：dtbo 源扩展名不是 .dtso")
        return 1
    if DTB_MARK not in t1 or DTBO_MARK not in t1:
        print("    !! 自检失败：image.mk 守卫未就位")
        return 1
    if ("DTS_ONLY := %s" % TARGET_DTS) not in t2:
        print("    !! 自检失败：DTS_ONLY 未设置")
        return 1

    print("    OK: 只构建 %s 的 DTB/DTBO" % TARGET_DTS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
