#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一次性核对 OpenWrt 所有 kmod 的 FILES 路径在 Linux 7.3 树里是否还对得上。

背景
----
`package/kernel/linux/modules/*.mk` 里每个 kmod 都写死了模块的相对路径，例如

    FILES:=$(LINUX_DIR)/crypto/sha3_generic.ko
    KCONFIG:= CONFIG_CRYPTO_SHA3

OpenWrt 的安装逻辑（include/kernel.mk:245-263）是：

    * 若 KCONFIG 里的符号在内核 .config 中为 y/m，才要求该文件存在；
      否则走"空包"分支，不检查 FILES；
    * 文件存在 -> 装进包；
    * 不存在但 `modules.builtin` 里有同名 .o -> 打印 "NOTICE: built-in" 放行；
    * 都没有 -> ERROR: module ... is missing，构建失败。

Linux 7.3 改了若干文件名（例如 crypto/sha3_generic.c -> crypto/sha3.c），
旧名字既不是 .ko 也不在 modules.builtin 里，于是失败。

本脚本静态解析所有 FILES/KCONFIG 条目，只针对"实际会被检查"的包，
与内核树实际产物逐一比对，一次性列出全部对不上的条目，
避免在 CI 里逐个试错（单次 CI 要 3 小时）。
"""

import os
import re
import sys

MODULES_DIR = 'package/kernel/linux/modules'


def find_kernel_tree(top):
    base = os.path.join(top, 'build_dir')
    if not os.path.isdir(base):
        return None
    for tgt in sorted(os.listdir(base)):
        if not tgt.startswith('target-'):
            continue
        ldir = os.path.join(base, tgt)
        if not os.path.isdir(ldir):
            continue
        for sub in sorted(os.listdir(ldir)):
            sdir = os.path.join(ldir, sub)
            if not os.path.isdir(sdir):
                continue
            cands = [sdir]
            try:
                cands += [os.path.join(sdir, e) for e in sorted(os.listdir(sdir))
                          if e.startswith('linux-') and
                          os.path.isdir(os.path.join(sdir, e))]
            except OSError:
                pass
            for cand in cands:
                if not os.path.basename(cand).startswith('linux-'):
                    continue
                if (os.path.isfile(os.path.join(cand, 'modules.builtin')) and
                        os.path.isfile(os.path.join(cand, '.config'))):
                    return cand
    return None


def load_builtin(kdir):
    """modules.builtin 的条目形如 `kernel/crypto/sha3.ko`。

    注意：OpenWrt 的判定是**子串匹配**
    （include/kernel.mk: `grep -q "$${mod##$(LINUX_DIR)/}" modules.builtin`），
    即拿 kmod 里的相对路径 `crypto/sha3.ko` 去 grep 整行，
    能匹配上 `kernel/crypto/sha3.ko`。这里必须用同样的语义，
    否则会把一大批正常的条目误报成缺失。
    """
    lines = []
    with open(os.path.join(kdir, 'modules.builtin'), 'r',
              encoding='utf-8', errors='replace') as f:
        for line in f:
            line = line.strip()
            if line:
                lines.append(line)
    return lines


def is_builtin(rel, builtin_lines):
    """复刻 OpenWrt 的子串匹配语义。"""
    return any(rel in line for line in builtin_lines)


def load_kconf(kdir):
    """内核 .config -> {CONFIG_X: 'y'|'m'|'n'}"""
    d = {}
    with open(os.path.join(kdir, '.config'), 'r',
              encoding='utf-8', errors='replace') as f:
        for line in f:
            line = line.strip()
            if line.startswith('# CONFIG_') and line.endswith(' is not set'):
                d[line[2:-len(' is not set')].strip()] = 'n'
            elif line.startswith('CONFIG_') and '=' in line:
                k, v = line.split('=', 1)
                d[k] = v
    return d


def load_selected(top):
    """从 .config 取实际选中的 kmod 包名（去掉 kmod- 前缀）。"""
    p = os.path.join(top, '.config')
    sel = set()
    if not os.path.isfile(p):
        return sel
    pat = re.compile(r'^CONFIG_PACKAGE_kmod-([\w\-.]+)=y$')
    with open(p, 'r', encoding='utf-8', errors='replace') as f:
        for line in f:
            m = pat.match(line.strip())
            if m:
                sel.add(m.group(1))
    return sel


def continue_tokens(body, field):
    """取某个字段的取值，处理反斜杠续行。"""
    r = re.search(r'^\s*%s\s*:?=\s*((?:.*\\\n)*.*)$' % field, body, re.M)
    if not r:
        return []
    return r.group(1).replace('\\\n', ' ').split()


# mk 文件里用到的 make 变量（usb.mk 的 FILES 写成 drivers/$(USBNET_DIR)/xxx.ko）
MK_VARS = {
    'USBNET_DIR': 'net/usb',
}


def expand_vars(rel):
    """展开 FILES 里的 $(VAR)，否则会拿字面 '$(USBNET_DIR)' 去比对。"""
    for k, v in MK_VARS.items():
        rel = rel.replace('$(%s)' % k, v)
    return rel


def parse_mk(path):
    """返回 [(pkgname, [rel ko path, ...], [KCONFIG, ...]), ...]。"""
    with open(path, 'r', encoding='utf-8', errors='replace') as f:
        raw = f.read()

    out = []
    for m in re.finditer(r'^define\s+KernelPackage/([\w\-.]+)\s*$(.*?)^endef',
                         raw, re.M | re.S):
        name, body = m.group(1), m.group(2)
        files = []
        for tok in continue_tokens(body, 'FILES'):
            if '$(LINUX_DIR)/' in tok:
                rel = tok.split('$(LINUX_DIR)/', 1)[1].strip('"\'')
                rel = expand_vars(rel)
                if rel.endswith('.ko'):
                    files.append(rel)
        kconfig = [t for t in continue_tokens(body, 'KCONFIG')
                   if t.startswith('CONFIG_')]
        if files:
            out.append((name, files, kconfig))
    return out


def is_active(kconfig, kconf):
    """对齐 include/kernel.mk 的判定：任一无显式取值的符号在 .config 里为 m/y。"""
    bare = [c for c in kconfig if not c.endswith(('=y', '=n', '=m'))]
    if not bare:
        return False
    return any(kconf.get(c) in ('y', 'm') for c in bare)


def main():
    top = sys.argv[1] if len(sys.argv) > 1 else '.'
    kdir = find_kernel_tree(top)
    if not kdir:
        print('错误: 找不到内核树（需先 make target/linux/prepare）')
        return 1

    builtin = load_builtin(kdir)
    kconf = load_kconf(kdir)
    selected = load_selected(top)
    mdir = os.path.join(top, MODULES_DIR)
    if not os.path.isdir(mdir):
        print('错误: 找不到 %s' % mdir)
        return 1

    n_pkg = n_file = n_skip = 0
    bad = []
    for fn in sorted(os.listdir(mdir)):
        if not fn.endswith('.mk'):
            continue
        for pkg, files, kconfig in parse_mk(os.path.join(mdir, fn)):
            if pkg not in selected:
                continue           # 没被选进 .config，不会走到检查
            if not is_active(kconfig, kconf):
                n_skip += 1        # 内核配置项没开，生成空包，不检查 FILES
                continue
            n_pkg += 1
            for rel in files:
                n_file += 1
                if os.path.isfile(os.path.join(kdir, rel)):
                    continue                       # 模块真的编出来了
                if is_builtin(rel, builtin):
                    continue                       # 内建，OpenWrt 会放行
                bad.append((fn, pkg, rel))
    print('内核树: %s' % kdir)
    print('选中 %d 个 kmod；其中 %d 个内核配置未开（跳过）；'
          '实际检查 %d 个包、%d 个 FILES 条目'
          % (len(selected), n_skip, n_pkg, n_file))
    if not bad:
        print('全部对得上。')
        return 0

    print('\n对不上的 %d 条：' % len(bad))
    cur = None
    for fn, pkg, rel in bad:
        if fn != cur:
            print('\n  [%s]' % fn)
            cur = fn
        print('    %-32s %s' % (pkg, rel))
    return 0


if __name__ == '__main__':
    sys.exit(main())
