#!/usr/bin/env python3
"""给 Linux 7.3 的 mt7981b.dtsi 做三处外科手术式修补。

TR3000 的 DTS 编译时（dtc）实测报这些错：
    Lexical error: ... Unexpected 'KEY_RESTART' / 'GPIO_ACTIVE_LOW' / 'BTN_0' / 'EV_SW'
    Error: Label or path spi0 not found
    Error: Label or path spi_nand not found      (级联自 spi0)
    Error: Label or path ubi not found           (级联自 spi_nand)

对照 OpenWrt 的 117-complete-mt7981b-dtsi.patch，TR3000 真正需要的只有三处：
  1. 补头文件 include（gpio / input-event-codes / irq / leds / pinctrl）
  2. 给 spi@1100a000 加 spi0 标签
  3. 在 pio 节点里加 mdio_pins 子节点

那 704 行补丁的其余内容都是给别的板子/功能加节点，7.3 上游已有或本机用不到。
不跑补丁的原因：补丁上下文基于 6.12，在 7.3 上 hunk 全挂；逐处精确插入更可靠。
"""
import re
import sys
from pathlib import Path

# 7.3 的 mt7981b.dtsi 需要补的头文件（基于 117 补丁第一段）
INCLUDES = [
    ('<dt-bindings/gpio/gpio.h>', 'dt-bindings/gpio/gpio.h'),
    ('<dt-bindings/input/linux-event-codes.h>', 'dt-bindings/input/linux-event-codes.h'),
    ('<dt-bindings/interrupt-controller/irq.h>', 'dt-bindings/interrupt-controller/irq.h'),
    ('<dt-bindings/leds/common.h>', 'dt-bindings/leds/common.h'),
    ('<dt-bindings/pinctrl/mt65xx.h>', 'dt-bindings/pinctrl/mt65xx.h'),
]


def patch_dtsi(path: Path) -> int:
    if not path.is_file():
        print('  [skip] 找不到 %s' % path)
        return 1

    text = path.read_text(encoding='utf-8')
    changes = 0

    # ---- 手术 1：补 include ----
    missing = [(inc, key) for inc, key in INCLUDES if key not in text]
    if not missing:
        print('  [ok  ] include 已齐')
    else:
        # 锚在第一个 #include 之后
        m = re.search(r'(?m)^#include\s+<[^>]+>\s*$', text)
        if not m:
            print('  [FAIL] 找不到 #include 锚点')
            return 1
        add = ''.join('#include %s\n' % inc for inc, _ in missing)
        text = text[:m.end() + 1] + add + text[m.end() + 1:]
        changes += 1
        print('  [fix ] 补 %d 个 include: %s'
              % (len(missing), ', '.join(k.split('/')[-1] for _, k in missing)))

    # ---- 手术 2：spi@1100a000 加 spi0 标签 ----
    if re.search(r'\bspi0:\s*spi@1100a000', text):
        print('  [ok  ] spi0 标签已存在')
    else:
        new = re.sub(r'(?m)^(\s*)spi@1100a000\s*\{',
                     r'\1spi0: spi@1100a000 {', text, count=1)
        if new == text:
            print('  [FAIL] 没找到 spi@1100a000 节点')
            return 1
        text = new
        changes += 1
        print('  [fix ] spi@1100a000 -> spi0: spi@1100a000')

    # ---- 手术 3：pio 里插 mdio_pins ----
    if 'mdio_pins:' in text:
        print('  [ok  ] mdio_pins 已存在')
    else:
        anchor = re.search(r'(?m)^(\t+)uart0_pins:\s*uart0-pins\s*\{', text)
        if not anchor:
            # 退路：插在 pio 节点开头的第一行
            m2 = re.search(r'(?m)^(\t+)pio:\s*pinctrl@[0-9a-f]+\s*\{\s*$', text)
            if not m2:
                print('  [FAIL] 找不到 uart0_pins / pio 锚点')
                return 1
            ind = m2.group(1) + '\t'
            pos = m2.end() + 1
        else:
            ind = anchor.group(1)
            pos = anchor.start()
        block = (
            f'{ind}mdio_pins: mdc-mdio-pins {{\n'
            f'{ind}\tmux {{\n'
            f'{ind}\t\tfunction = "eth";\n'
            f'{ind}\t\tgroups = "smi_mdc_mdio";\n'
            f'{ind}\t}};\n'
            f'{ind}}};\n\n'
        )
        text = text[:pos] + block + text[pos:]
        changes += 1
        print('  [fix ] 已插入 mdio_pins 节点')

    if changes:
        path.write_text(text, encoding='utf-8')
    return 0


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else '.')
    cands = sorted(root.glob('build_dir/target-*/linux-*/linux-*/'
                              'arch/arm64/boot/dts/mediatek/mt7981b.dtsi'))
    if not cands:
        print('[patch-mt7981-dtsi] 找不到内核树里的 mt7981b.dtsi')
        print('  若内核尚未解压，请先执行 make target/linux/prepare')
        return 1

    print('[patch-mt7981-dtsi] 找到 %d 个候选' % len(cands))
    for c in cands:
        print('  处理 %s' % c)
        if patch_dtsi(c) != 0:
            return 1

    # 自检
    t = cands[0].read_text(encoding='utf-8')
    ok = True
    for name, cond in [
        ('gpio.h include', 'dt-bindings/gpio/gpio.h' in t),
        ('event-codes include', 'linux-event-codes.h' in t),
        ('spi0 标签', 'spi0: spi@1100a000' in t),
        ('mdio_pins 节点', 'mdio_pins:' in t),
    ]:
        print('  %s %s' % ('OK  ' if cond else 'FAIL', name))
        ok = ok and cond
    if not ok:
        return 1
    print('[patch-mt7981-dtsi] 完成')
    return 0


if __name__ == '__main__':
    sys.exit(main())
