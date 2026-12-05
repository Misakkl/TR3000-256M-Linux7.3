#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 OpenWrt 的 kmod 定义对齐到 Linux 7.3 的实际模块布局。

两类问题
--------
OpenWrt 的 `package/kernel/linux/modules/*.mk` 里，每个 KernelPackage 用
`FILES:=$(LINUX_DIR)/某个路径.ko` 声明打包哪个模块文件。这些路径都是跟着
6.xx 内核写的，7.3 里改了名、搬了家、或者干脆删了，于是构建报：

    ERROR: module '.../linux-7.3.7/crypto/sha3_generic.ko' is missing.
    make[2]: *** [modules/crypto.mk:1038: ....apk] Error 1

A) 改名/搬家（用固定替换表处理）
--------------------------------
  crypto/crc32c_generic.ko    -> crypto/crc32c-cryptoapi.ko
  crypto/sha1_generic.ko      -> crypto/sha1.ko
  crypto/sha256_generic.ko    -> crypto/sha256.ko
  crypto/sha512_generic.ko    -> crypto/sha512.ko
  crypto/sha3_generic.ko      -> crypto/sha3.ko
  lib/crc-ccitt.ko            -> lib/crc/crc-ccitt.ko
  lib/crc16.ko                -> lib/crc/crc16.ko

  AUTOLOAD 里的模块名必须同步改，否则生成的 /etc/modules.d/NN-xxx 会去
  modprobe 一个不存在的名字（文件存在性检查能过，但开机加载会失败）。

B) arch 变体块指向的模块在 7.3 被整组删除（用内核树核对后裁剪）
---------------------------------------------------------------
  例如 crypto.mk 里：

      define KernelPackage/crypto-sha512/aarch64
        FILES+=$(LINUX_DIR)/arch/arm64/crypto/sha512-arm64.ko
        AUTOLOAD+=$(call AutoLoad,09,sha512-arm64)
      endef

  7.3 把 arm64 的 SHA 实现整体搬进了 lib/crypto/arm64/，不再产出
  arch/arm64/crypto/sha512-arm64.ko，也没有 CONFIG_CRYPTO_SHA512_ARM64
  这个符号了。这类变体块只能裁掉，否则必然 "module is missing"。

  判定方式与 OpenWrt 一致（include/kernel.mk）：
  文件不存在 **且** 不在 modules.builtin 里（子串匹配，条目形如
  `kernel/crypto/sha512.ko`）才算缺失。

  基块（名字不带 `/variant`）如果缺文件则**不裁剪**——那是名字改错了，
  必须补进上面的替换表，脚本会报错退出，避免悄悄少装模块。

前置条件
--------
需要内核已解压（`make target/linux/prepare` 之后），否则无法核对。
不带内核树时只做 A 部分改名，跳过 B。

幂等：替换/裁剪前都先判断现状；重复执行无副作用。
"""

import os
import re
import sys

# ----------------------------------------------------------------------
# A) 固定改名表：(mk 文件, [(旧串, 新串, 说明), ...])
# ----------------------------------------------------------------------
RENAMES = [
    ("package/kernel/linux/modules/crypto.mk", [
        ("$(LINUX_DIR)/crypto/crc32c_generic.ko",
         "$(LINUX_DIR)/crypto/crc32c-cryptoapi.ko",
         "crc32c 的 CryptoAPI 实现改名为 crc32c-cryptoapi.c"),
        ("$(call AutoLoad,04,crc32c_generic,1)",
         "$(call AutoLoad,04,crc32c-cryptoapi,1)",
         "同步 crc32c 的 AUTOLOAD 模块名"),

        ("$(LINUX_DIR)/crypto/sha1_generic.ko",
         "$(LINUX_DIR)/crypto/sha1.ko",
         "sha1_generic.c 与 sha1.c 合并为 crypto/sha1.c"),
        ("$(call AutoLoad,09,sha1_generic)",
         "$(call AutoLoad,09,sha1)",
         "同步 sha1 的 AUTOLOAD 模块名"),

        ("$(LINUX_DIR)/crypto/sha256_generic.ko",
         "$(LINUX_DIR)/crypto/sha256.ko",
         "sha256_generic.c 与 sha256.c 合并为 crypto/sha256.c"),
        ("$(call AutoLoad,09,sha256_generic)",
         "$(call AutoLoad,09,sha256)",
         "同步 sha256 的 AUTOLOAD 模块名"),

        ("$(LINUX_DIR)/crypto/sha512_generic.ko",
         "$(LINUX_DIR)/crypto/sha512.ko",
         "sha512_generic.c 与 sha512.c 合并为 crypto/sha512.c"),
        ("$(call AutoLoad,09,sha512_generic)",
         "$(call AutoLoad,09,sha512)",
         "同步 sha512 的 AUTOLOAD 模块名"),

        ("$(LINUX_DIR)/crypto/sha3_generic.ko",
         "$(LINUX_DIR)/crypto/sha3.ko",
         "sha3_generic.c 与 sha3.c 合并为 crypto/sha3.c"),
        ("$(call AutoLoad,09,sha3_generic)",
         "$(call AutoLoad,09,sha3)",
         "同步 sha3 的 AUTOLOAD 模块名"),
    ]),

    ("package/kernel/linux/modules/lib.mk", [
        ("$(LINUX_DIR)/lib/crc-ccitt.ko",
         "$(LINUX_DIR)/lib/crc/crc-ccitt.ko",
         "lib/crc-ccitt.c 搬到 lib/crc/crc-ccitt.c"),
        ("$(LINUX_DIR)/lib/crc16.ko",
         "$(LINUX_DIR)/lib/crc/crc16.ko",
         "lib/crc16.c 搬到 lib/crc/crc16.c"),
    ]),
]

# mk 文件里用到的其它 make 变量（usb.mk 的 FILES 写成 drivers/$(USBNET_DIR)/x.ko）
MK_VARS = {'USBNET_DIR': 'net/usb'}

MODULES_DIR = 'package/kernel/linux/modules'


# ----------------------------------------------------------------------
# 环境探测
# ----------------------------------------------------------------------
def find_root(start):
    """定位 OpenWrt 源码根。"""
    cur = os.path.abspath(start)
    for _ in range(6):
        if os.path.isdir(os.path.join(cur, MODULES_DIR)):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return None


def find_kernel_tree(top):
    """找到已解压的内核树。

    两级判定：
      1. 严格：同时有 modules.builtin 与 .config —— 只有编过内核才会有；
      2. 宽松：有 Makefile + include/linux + arch —— make target/linux/prepare
         刚解压完就是这个状态。

    必须宽松这一级：本脚本在 workflow 里紧跟 make target/linux/prepare 运行，
    那时内核还没编译，严格条件永远不成立，B 段的 arch 变体裁剪就被整段跳过，
    随后 package/kernel/linux 编译会报
      ERROR: module '.../arch/arm64/crypto/sha512-arm64.ko' is missing.
    """
    base = os.path.join(top, 'build_dir')
    if not os.path.isdir(base):
        return None

    strict = None
    loose = None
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
                    if strict is None:
                        strict = cand
                elif (os.path.isfile(os.path.join(cand, 'Makefile')) and
                        os.path.isdir(os.path.join(cand, 'include', 'linux'))):
                    if loose is None:
                        loose = cand
    return strict or loose


def load_builtin(kdir):
    """modules.builtin 的条目（形如 kernel/crypto/sha512.ko）。"""
    lines = []
    with open(os.path.join(kdir, 'modules.builtin'),
              'r', encoding='utf-8', errors='replace') as f:
        for line in f:
            line = line.strip()
            if line:
                lines.append(line)
    return lines


def expand_vars(s):
    for k, v in MK_VARS.items():
        s = s.replace('$(%s)' % k, v)
    return s


def module_exists(rel, kdir, builtin):
    """复刻 OpenWrt 判定：文件在，或内建（子串匹配）。"""
    if os.path.isfile(os.path.join(kdir, rel)):
        return True
    return any(rel in line for line in builtin)


# ----------------------------------------------------------------------
# A) 改名
# ----------------------------------------------------------------------
def apply_renames(root):
    changes = 0
    for rel_mk, subs in RENAMES:
        path = os.path.join(root, rel_mk)
        if not os.path.isfile(path):
            print('错误: 缺少 %s' % rel_mk, file=sys.stderr)
            return -1
        with open(path, 'r', encoding='utf-8') as f:
            text = f.read()
        for old, new, why in subs:
            if old not in text:
                continue
            text = text.replace(old, new)
            changes += 1
            print('  改 %s' % rel_mk)
            print('     %s' % why)
            print('     %s  ->  %s' % (old, new))
        with open(path, 'w', encoding='utf-8', newline='\n') as f:
            f.write(text)
    return changes


# ----------------------------------------------------------------------
# B) 变体裁剪
# ----------------------------------------------------------------------
BLOCK_RE = re.compile(r'^(define\s+KernelPackage/([\w\-.]+(?:/[\w\-.]+)?)\s*$\n'
                      r'(.*?)^endef[^\n]*$)', re.M | re.S)


def field_tokens(body, field):
    """取字段取值，展开反斜杠续行。返回 (原文, [token...])。

    注意必须同时认 `FILES=`、`FILES:=` 和 `FILES+=`：
    变体块正是用 `FILES+=` 追加 arch 模块的，只认前两种会整段漏判。
    """
    m = re.search(r'^([ \t]*%s\s*[+:]?=\s*((?:.*\\\n)*.*))$' % field, body, re.M)
    if not m:
        return None, []
    raw = m.group(1)
    joined = m.group(2).replace('\\\n', ' ')
    return raw, joined.split()


def strip_fields(body, fields):
    """从 define 块正文里删掉指定字段（含反斜杠续行），其余原样保留。"""
    out = []
    skipping = False
    for line in body.split('\n'):
        st = line.strip()
        if skipping:
            skipping = line.rstrip().endswith('\\')
            continue
        if any(re.match(r'^%s\s*[+:]?=' % f, st) for f in fields):
            skipping = line.rstrip().endswith('\\')
            continue
        out.append(line)
    return '\n'.join(out)


# 7.3 把若干算法拆成"crypto 包装层 + lib/crypto 实现层"两层，
# 而 25.12 的 mk 只登记了包装层（例如 md5）。这里按名字自动补上实现层。
# des_generic 是实现层叫 libdes 的唯一例外。
COMPANION_ALIAS = {'des_generic': 'libdes'}


def add_companion_libs(root, kdir, selected, dry):
    """给 FILES 里只写了 crypto/X.ko 的包，补上 lib/crypto/libX.ko。"""
    added = 0
    mdir = os.path.join(root, MODULES_DIR)
    for fn in sorted(os.listdir(mdir)):
        if not fn.endswith('.mk'):
            continue
        path = os.path.join(mdir, fn)
        with open(path, 'r', encoding='utf-8') as f:
            text = f.read()
        new_text = text

        for m in BLOCK_RE.finditer(text):
            whole, name, body = m.group(1), m.group(2), m.group(3)
            if '/' in name:
                continue                      # 只处理基块
            if ('kmod-' + name) not in selected:
                continue

            _raw, toks = field_tokens(body, 'FILES')
            if not toks:
                continue

            have = {t.split('$(LINUX_DIR)/', 1)[-1] for t in toks}
            add = []
            for tok in toks:
                if '$(LINUX_DIR)/crypto/' not in tok:
                    continue
                stem = os.path.basename(tok.strip('"\'\\')).split('.ko')[0]
                libstem = COMPANION_ALIAS.get(stem, 'lib' + stem)
                rel = 'lib/crypto/%s.ko' % libstem
                if rel in have:
                    continue
                if not os.path.isfile(os.path.join(kdir, rel)):
                    continue                  # 没有这个文件（说明已被内置或不存在）
                add.append('$(LINUX_DIR)/' + rel)
                have.add(rel)

            if not add:
                continue

            added += 1
            print('  补实现层 %s  [%s]：%s' % (fn, name, ' '.join(a.split('/')[-1] for a in add)))
            if dry:
                continue

            # 在 FILES 字段末尾追加（保持原有续行风格：续行 + 一行一个）
            raw = _raw
            joined = ' '.join(toks + add)
            if len(joined) > 70:
                indent = '\t'
                newfield = '\n'.join(
                    ['  FILES:= \\'] + ['%s%s%s' % (indent, t, ' \\' if i < len(toks + add) - 1 else '')
                                       for i, t in enumerate(toks + add)])
            else:
                newfield = '  FILES:=%s' % joined
            new_text = new_text.replace(raw, newfield, 1)

        if not dry and new_text != text:
            with open(path, 'w', encoding='utf-8', newline='\n') as f:
                f.write(new_text)

    return added


NF_PREFIX = {
    'P_V4': 'ipv4/netfilter/',
    'P_V6': 'ipv6/netfilter/',
    'P_XT': 'netfilter/',
    'P_EBT': 'bridge/netfilter/',
    'P_NET': 'netfilter/',
}


def load_nf_vars(root):
    """从 include/netfilter.mk 解析 nf_add 注册表：变量名 -> [模块相对路径]。

    很多 kmod 的 FILES 写成 $(foreach mod,$(NFT_CORE-m),...) 这种形式，
    字面上看不到任何 .ko 文件名，只能靠这张表把"变量"还原成模块清单，
    否则 nf_flow_table->nf_tables 这类跨包依赖就补不上。
    """
    path = os.path.join(root, 'include/netfilter.mk')
    out = {}
    if not os.path.isfile(path):
        return out
    with open(path, 'r', encoding='utf-8') as f:
        for line in f:
            if 'nf_add' not in line:
                continue
            m = re.search(r'nf_add\s*,\s*([A-Z0-9_]+)\s*,\s*([^,]+?)\s*,\s*(.*)$', line)
            if not m:
                continue
            var = m.group(1)
            files = m.group(3).strip()
            # 行尾是 `),))` 之类的 make 括号，去掉尾部右括号再切词
            files = re.sub(r'\)[\s,)]*$', '', files).strip()
            files = files.rstrip('),').strip()
            if not files:
                continue
            for tok in files.split():
                pref = ''
                pm = re.match(r'\$\((P_[A-Z0-9_]+)\)(.*)$', tok)
                if pm:
                    pref = NF_PREFIX.get(pm.group(1), '')
                    tok = pm.group(2)
                tok = tok.strip('"\'\\')
                if not tok or '$(' in tok or ')' in tok:
                    continue
                out.setdefault(var, []).append(pref + tok + '.ko')
    return out


def ko_depends(path):
    """读 .ko 里的 depends= 字符串（内核 modinfo），返回模块名列表。"""
    try:
        with open(path, 'rb') as f:
            data = f.read()
    except OSError:
        return []
    m = re.search(rb'depends=([^\x00]*)', data)
    if not m:
        return []
    return [x for x in m.group(1).decode('utf-8', 'replace').split(',') if x]


def fix_kmod_depends(root, kdir, selected, dry):
    """7.3 里部分模块新增了跨包依赖（例如 nf_flow_table 现在 depends nf_tables），
    而 25.12 的 mk 没写进 DEPENDS，导致 "missing dependencies for the following
    libraries"。这里按 .ko 的 depends= 自动补 DEPENDS。"""
    mdir = os.path.join(root, MODULES_DIR)
    nfvars = load_nf_vars(root)

    # 1) 先建"模块相对路径 -> 提供它的 kmod 包"索引
    provider = {}          # rel path -> package name
    blocks = []            # (fn, path, whole, name, body)
    for fn in sorted(os.listdir(mdir)):
        if not fn.endswith('.mk'):
            continue
        path = os.path.join(mdir, fn)
        with open(path, 'r', encoding='utf-8') as f:
            text = f.read()
        for m in BLOCK_RE.finditer(text):
            whole, name, body = m.group(1), m.group(2), m.group(3)
            base = name.split('/', 1)[0]
            blocks.append((fn, path, whole, name, body))
            _raw, toks = field_tokens(body, 'FILES')
            for tok in toks:
                if '$(LINUX_DIR)/' not in tok:
                    continue
                rel = expand_vars(tok.split('$(LINUX_DIR)/', 1)[1].strip('"\'\\'))
                if '$(' in rel:
                    continue
                provider.setdefault(rel, base)
            # $(foreach mod,$(NFT_CORE-m),...) 这类写法，靠 netfilter.mk 的表还原
            for vm in re.finditer(r'\$\(([A-Z0-9_]+)-m\)', ' '.join(toks)):
                for rel in nfvars.get(vm.group(1), []):
                    provider.setdefault(rel, base)

    modpath = {}           # module name -> rel path
    for rel in provider:
        if rel.endswith('.ko'):
            modpath.setdefault(os.path.basename(rel)[:-3], rel)

    added = 0
    per_file = {}
    for fn, path, whole, name, body in blocks:
        if '/' in name:
            continue                       # 变体块不单独挂依赖
        if ('kmod-' + name) not in selected:
            continue

        _raw, toks = field_tokens(body, 'FILES')
        own = set()
        for tok in toks:
            if '$(LINUX_DIR)/' not in tok:
                continue
            rel = expand_vars(tok.split('$(LINUX_DIR)/', 1)[1].strip('"\'\\'))
            own.add(os.path.basename(rel)[:-3])

        need = set()
        for tok in toks:
            if '$(LINUX_DIR)/' not in tok:
                continue
            rel = expand_vars(tok.split('$(LINUX_DIR)/', 1)[1].strip('"\'\\'))
            p = os.path.join(kdir, rel)
            if not os.path.isfile(p):
                continue
            for d in ko_depends(p):
                if d in own or d in need:
                    continue
                if d not in modpath:
                    continue               # 内建或没有对应文件，无需处理
                pkg = provider.get(modpath[d])
                if not pkg or pkg == name:
                    continue
                need.add(d)

        if not need:
            continue

        # 幂等判断必须扫整个块体：field_tokens 只取第一处 DEPENDS，
        # 而本脚本追加的是独立的 `DEPENDS+=` 行，用 tokens 判重会重复追加。
        add = []
        for d in sorted(need):
            cand = '+kmod-' + provider[modpath[d]]
            if re.search(r'(?<![\w-])' + re.escape(cand) + r'(?![\w-])', body):
                continue
            add.append(cand)
        if not add:
            continue

        added += 1
        print('  补依赖 %s  [%s]：%s' % (fn, name, ' '.join(add)))
        if dry:
            continue
        lines = per_file.setdefault(path, [])
        lines.append((whole, body, add))

    if dry:
        return added

    # 2) 落盘：在 DEPENDS 后面追加一行 DEPENDS+=
    for path, items in per_file.items():
        with open(path, 'r', encoding='utf-8') as f:
            text = f.read()
        for whole, body, add in items:
            # whole = "define KernelPackage/x\n" + body + "endef"
            prefix = whole[:len(whole) - len(body) - len('endef')] \
                if whole.endswith('endef') else whole[:len(whole) - len(body)]
            newbody = body
            anchor = re.search(r'^([ \t]*DEPENDS[ \t]*[+:]?=[^\n]*(?:\\\n.*)*)$', body, re.M)
            if anchor:
                newbody = body[:anchor.end()] + '\n  DEPENDS+=' + ' '.join(add) + body[anchor.end():]
            else:
                newbody = body + '  DEPENDS+=' + ' '.join(add) + '\n'
            text = text.replace(whole, prefix + newbody + 'endef', 1)
        with open(path, 'w', encoding='utf-8', newline='\n') as f:
            f.write(text)

    return added


def load_selected_kmods(root):
    """读出本目标真正选中的 kmod 包名（CONFIG_PACKAGE_kmod-X=y）。

    这一步至关重要：内核树里只存在"本配置编译出来的"模块，绝大多数
    kmod 在 aarch64 上根本不编译（例如 drivers/ata/ahci.ko）；如果不按
    选中过滤，会把几百个未选中的包误判成"模块缺失"。
    """
    cfg = os.path.join(root, '.config')
    sel = set()
    if not os.path.isfile(cfg):
        return sel
    with open(cfg, 'r', encoding='utf-8', errors='replace') as f:
        for line in f:
            line = line.strip()
            if not line.startswith('CONFIG_PACKAGE_kmod-'):
                continue
            if not line.endswith('=y'):
                continue
            name = line[len('CONFIG_PACKAGE_'):-2]
            sel.add(name)            # 形如 kmod-crypto-sha512
    return sel


# 本目标的 ARCH 与"会作用到本目标"的变体后缀。
# crypto.mk 里 `ifdef KernelPackage/<pkg>/$(ARCH)` 只有 aarch64 生效；
# aarch64-ce 则通过 KernelPackage/<pkg>/mediatek/filogic 之类的映射生效。
TARGET_ARCH = 'aarch64'
APPLIED_VARIANTS = {'aarch64', 'aarch64-ce'}


def prune_variants(root, kdir, builtin, selected, dry):
    """只裁"作用于本目标且已选中"的变体块里、7.3 已不存在的条目。"""
    pruned = 0
    fatal = []
    stubbed = []

    mdir = os.path.join(root, MODULES_DIR)
    for fn in sorted(os.listdir(mdir)):
        if not fn.endswith('.mk'):
            continue
        path = os.path.join(mdir, fn)
        with open(path, 'r', encoding='utf-8') as f:
            text = f.read()

        new_text = text
        for m in BLOCK_RE.finditer(text):
            whole, name, body = m.group(1), m.group(2), m.group(3)

            pkg = name.split('/', 1)[0]
            if ('kmod-' + pkg) not in selected:
                continue                     # 本目标没选这个 kmod，不用管

            variant = name.split('/', 1)[1] if '/' in name else None
            applies = (variant is None) or (variant in APPLIED_VARIANTS)
            if not applies:
                continue                     # 别的架构的变体，不动

            raw_files, toks = field_tokens(body, 'FILES')
            if not raw_files:
                continue

            missing = []
            for tok in toks:
                if '$(LINUX_DIR)/' not in tok:
                    continue
                rel = expand_vars(tok.split('$(LINUX_DIR)/', 1)[1].strip('"\''))
                if not rel.endswith('.ko'):
                    continue
                if not module_exists(rel, kdir, builtin):
                    missing.append((tok, rel))

            if not missing:
                continue

            if variant is None:
                # 基块缺文件：若全部条目都已不存在，说明上游把该模块整体删除了
                # （例如 7.3 删掉 CONFIG_LIBCRC32C / CONFIG_CRYPTO_GHASH，
                #  功能并入内置的 lib/crc/crc32.o 与 arch/arm64/crypto/ghash-ce.ko）。
                # 此时把包改成空壳：名字保留（依赖照旧满足），不再安装/自动加载任何 .ko。
                if len(missing) == len(toks) and toks:
                    stubbed.append((fn, name, [rel for _t, rel in missing]))
                    # 不能把 define 块整个删空：KernelPackage 宏要求 TITLE 必填，
                    # 空块会报 "is missing the TITLE field"。只去掉 FILES/AUTOLOAD。
                    body2 = strip_fields(body, ('FILES', 'AUTOLOAD'))
                    repl = ('# KernelPackage/%s: 7.3 已删除该模块（功能并入内核内置），\n'
                            '# 保留包名以满足依赖，不再安装/自动加载模块文件。\n'
                            'define KernelPackage/%s\n%s'
                            'endef' % (name, name, body2))
                    if dry:
                        print('  空壳 %s  [%s]：%s 全部不存在于 7.3'
                              % (fn, name, ', '.join(rel for _t, rel in missing)))
                    else:
                        new_text = new_text.replace(whole, repl)
                    continue
                # 只有部分缺失 = 改名表没覆盖到，必须人工处理
                for _tok, rel in missing:
                    fatal.append((fn, name, rel))
                continue

            # ---- 变体块：重建 FILES / AUTOLOAD，去掉缺失项 ----
            drop = {tok for tok, _rel in missing}
            stems = {os.path.basename(rel)[:-3] for _tok, rel in missing}

            keep_files = [t for t in toks if t not in drop]
            _raw_al, al_toks = field_tokens(body, 'AUTOLOAD')
            keep_autoload = []
            for t in al_toks:
                inner = t[t.rfind(',') + 1:].rstrip(')') if ',' in t else ''
                if inner in stems:
                    continue
                keep_autoload.append(t)

            for _tok, rel in missing:
                print('  裁 %s  [%s]：7.3 已无 %s' % (fn, name, rel))

            pruned += 1
            if not keep_files:
                repl = '# KernelPackage/%s: 7.3 已无该 arch 模块，整块移除\n' % name
                if dry:
                    print('     (dry-run) 删除整个 define 块')
                else:
                    new_text = new_text.replace(whole, repl)
                continue

            lines = ['define KernelPackage/%s' % name,
                     '  FILES+=%s' % ' '.join(keep_files)]
            if keep_autoload:
                lines.append('  AUTOLOAD+=%s' % ' '.join(keep_autoload))
            lines.append('endef')
            repl = '\n'.join(lines)
            if dry:
                print('     (dry-run) 重写为:\n%s' % repl)
            else:
                new_text = new_text.replace(whole, repl)

        if not dry and new_text != text:
            with open(path, 'w', encoding='utf-8', newline='\n') as f:
                f.write(new_text)

    return pruned, fatal, stubbed


# ----------------------------------------------------------------------
def main():
    args = [a for a in sys.argv[1:] if not a.startswith('-')]
    dry = '--dry-run' in sys.argv
    root = find_root(args[0] if args else '.')
    if not root:
        print('错误: 找不到 OpenWrt 源码根（%s 不存在）' % MODULES_DIR,
              file=sys.stderr)
        return 1
    print('源码根: %s' % root)

    print('--- A) 模块改名 ---')
    n = apply_renames(root)
    if n < 0:
        return 1
    print('  共改写 %d 处' % n if n else '  无需改动')

    print('--- B) arch 变体裁剪 ---')
    kdir = find_kernel_tree(root)
    if not kdir:
        print('  跳过：找不到已解压的内核树（需先 make target/linux/prepare）')
    elif not os.path.isfile(os.path.join(kdir, 'modules.builtin')):
        # B/C 段靠"模块文件是否真存在"判断 7.3 有没有该模块。内核还没编译时
        # 所有 .ko 都不存在，若照常跑会把整批变体块当成"7.3 已删除"而误裁，
        # 所以必须先跳过，等 make target/linux/compile 之后再跑一次。
        print('  跳过：内核尚未编译（缺 modules.builtin），'
              'B/C 段需在 make target/linux/compile 之后运行')
    else:
        print('  内核树: %s' % kdir)
        selected = load_selected_kmods(root)
        if not selected:
            print('  跳过：读不到 .config 里的 CONFIG_PACKAGE_kmod-*（需先 make defconfig）')
        else:
            print('  本目标选中 %d 个 kmod' % len(selected))
            builtin = load_builtin(kdir)
            pruned, fatal, stubbed = prune_variants(root, kdir, builtin, selected, dry)
            if fatal:
                print('错误: 以下基块（非变体）引用的模块在 7.3 里不存在，'
                      '需要补进改名表：', file=sys.stderr)
                for fn, name, rel in fatal:
                    print('  %s [%s] %s' % (fn, name, rel), file=sys.stderr)
                return 1
            print('  裁剪 %d 个变体块' % pruned if pruned else '  无需裁剪')

            print('--- C) 补 lib/crypto 实现层 ---')
            n = add_companion_libs(root, kdir, selected, dry)
            print('  补充 %d 个包' % n if n else '  无需补充')

            print('--- D) 按 .ko depends 补 DEPENDS ---')
            n = fix_kmod_depends(root, kdir, selected, dry)
            print('  补充 %d 个包' % n if n else '  无需补充')

            print('--- E) backports/mt76 补跨包 DEPENDS ---')
            n = fix_backports_depends(root, kdir, selected, dry)
            print('  补充 %d 个包' % n if n else '  无需补充')

    print('OK: kmod 定义已对齐 7.3')
    return 0


# ---------------------------------------------------------------- E) 段
# kmod-mac80211 / kmod-cfg80211 / kmod-mt76* 不在 package/kernel/linux/modules/
# 下，而在各自的 package 里，且 FILES 用 $(PKG_BUILD_DIR) 而不是 $(LINUX_DIR)。
# D) 段只扫 MODULES_DIR，所以这类包漏判。E) 段按 **模块 basename** 建索引
# （libarc4.ko -> kmod-crypto-arc4），把跨包的缺失依赖补上。
EXTRA_MKFILES = [
    'package/kernel/mac80211/Makefile',
    'package/kernel/mt76/Makefile',
]

# 靠 depends= 反推必须在 .ko 编出来之后才可行，而本脚本在 diy-part2 阶段就要
# 跑（那时 backports/mt76 还没编译，_resolve_ko 一律返回 None），这类包只能
# 用静态表兜住。7.3 把 ARC4 拆成 lib/crypto/libarc4.ko，mac80211.ko 依赖它，
# 打包时会报 "Package kmod-mac80211 is missing dependencies ... libarc4.ko"。
EXTRA_STATIC_DEPENDS = {
    'package/kernel/mac80211/Makefile': {
        'mac80211': ['+kmod-crypto-arc4'],
    },
}


def _glob_backport_dirs(root):
    """找出 build_dir 下已解压的 backports / mt76 源码目录。

    真实层级是 build_dir/<target>/linux-<subtarget>/mac80211-regular/
    backports-6.18.55，所以不能用固定层数拼路径，直接按目录名走。
    """
    out = []
    bd = os.path.join(root, 'build_dir')
    if not os.path.isdir(bd):
        return out
    for dirpath, dirnames, _files in os.walk(bd):
        rel = os.path.relpath(dirpath, bd)
        depth = 0 if rel == '.' else rel.count(os.sep) + 1
        if depth >= 6:
            dirnames[:] = []
            continue
        base = os.path.basename(dirpath)
        if base.startswith('backports-') or re.match(r'^mt76-\d', base):
            out.append(dirpath)
            dirnames[:] = []
    return out


def _resolve_ko(rel, bdirs, kdir):
    """按相对路径在 backports/mt76 目录和内核树里找 .ko。"""
    for d in bdirs:
        p = os.path.join(d, rel)
        if os.path.isfile(p):
            return p
    p = os.path.join(kdir, rel)
    if os.path.isfile(p):
        return p
    return None


def fix_backports_depends(root, kdir, selected, dry):
    """E) 段：给 backports/mt76 这类外部 package 的 kmod 补跨包 DEPENDS。"""
    mdir = os.path.join(root, MODULES_DIR)
    bdirs = _glob_backport_dirs(root)

    # 1) 全量 provider 索引：模块 basename -> kmod 包名（来自 modules/*.mk）
    prov = {}
    if os.path.isdir(mdir):
        for fn in sorted(os.listdir(mdir)):
            if not fn.endswith('.mk'):
                continue
            with open(os.path.join(mdir, fn), 'r', encoding='utf-8') as f:
                text = f.read()
            for m in BLOCK_RE.finditer(text):
                base = m.group(2).split('/', 1)[0]
                _raw, toks = field_tokens(m.group(3), 'FILES')
                for tok in toks:
                    if '.ko' not in tok:
                        continue
                    base_ko = os.path.basename(expand_vars(tok).rstrip('"\''))
                    if base_ko.endswith('.ko'):
                        prov.setdefault(base_ko, base)

    added = 0
    for rel in EXTRA_MKFILES:
        path = os.path.join(root, rel)
        if not os.path.isfile(path):
            continue
        with open(path, 'r', encoding='utf-8') as f:
            text = f.read()
        replace_items = []
        for m in BLOCK_RE.finditer(text):
            whole, name, body = m.group(1), m.group(2), m.group(3)
            if '/' in name:
                continue
            pkg = 'kmod-' + name
            if pkg not in selected:
                continue

            own, kofiles = set(), []
            _raw, toks = field_tokens(body, 'FILES')
            for tok in toks:
                if '.ko' not in tok:
                    continue
                tok = expand_vars(tok).rstrip('"\'\\')
                # 注意：这里必须用独立变量 korel，不能复用外层循环的 rel。
                # rel 是 Makefile 的相对路径，后面 EXTRA_STATIC_DEPENDS.get(rel)
                # 要靠它查表；一旦被模块路径覆盖，静态表就永远查不到，
                # backports 未编译时 E 段会静默打印“无需补充”（曾真实踩坑）。
                if '$(PKG_BUILD_DIR)/' in tok:
                    korel = tok.split('$(PKG_BUILD_DIR)/', 1)[1]
                elif '$(LINUX_DIR)/' in tok:
                    korel = tok.split('$(LINUX_DIR)/', 1)[1]
                else:
                    continue
                base_ko = os.path.basename(korel)
                if not base_ko.endswith('.ko'):
                    continue
                own.add(base_ko[:-3])
                p = _resolve_ko(korel, bdirs, kdir)
                if p:
                    kofiles.append(p)

            need = set()
            for p in kofiles:
                for d in ko_depends(p):
                    if d in own or d in need:
                        continue
                    provider = prov.get(d + '.ko')
                    if not provider or provider == name:
                        continue
                    need.add(provider)

            add = []
            for cand in EXTRA_STATIC_DEPENDS.get(rel, {}).get(name, []):
                if re.search(r'(?<![\w-])' + re.escape(cand) + r'(?![\w-])', body):
                    continue
                if cand not in add:
                    add.append(cand)
            for provider in sorted(need):
                cand = '+kmod-' + provider
                if cand in add:
                    continue
                if re.search(r'(?<![\w-])' + re.escape(cand) + r'(?![\w-])', body):
                    continue
                add.append(cand)
            if not add:
                continue

            added += 1
            print('  补依赖 %s [%s]：%s' % (rel, name, ' '.join(add)))
            if not dry:
                replace_items.append((whole, body, add))

        if dry or not replace_items:
            continue

        newtext = text
        for whole, body, add in replace_items:
            prefix = whole[:len(whole) - len(body) - len('endef')] \
                if whole.endswith('endef') else whole[:len(whole) - len(body)]
            anchor = re.search(r'^([ \t]*DEPENDS[ \t]*[+:]?=[^\n]*(?:\\\n.*)*)$', body, re.M)
            if anchor:
                newbody = body[:anchor.end()] + '\n  DEPENDS+=' + ' '.join(add) + body[anchor.end():]
            else:
                newbody = body + '  DEPENDS+=' + ' '.join(add) + '\n'
            newtext = newtext.replace(whole, prefix + newbody + 'endef', 1)
        with open(path, 'w', encoding='utf-8', newline='\n') as f:
            f.write(newtext)

    return added


if __name__ == '__main__':
    sys.exit(main())
