#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""让 OpenWrt 的 gpio-button-hotplug 驱动适配 Linux 7.3。

三处 API 在 7.3 被移除，驱动编不过（实测报错）：

    gpio-button-hotplug.c:194: error: implicit declaration of function 'broadcast_uevent'
    gpio-button-hotplug.c:518: error: 'GPIOF_ACTIVE_LOW' undeclared
    gpio-button-hotplug.c:684: error: 'struct platform_driver' has no member named 'remove_new'

处理
----
1. broadcast_uevent —— 不在这里改，由 kernel73/patch-uevent.py 在内核侧恢复
   （7.3 里 struct uevent_sock 是 netns 私有的，树外模块无法自行重建）。

2. GPIOF_ACTIVE_LOW —— 7.3 的 include/linux/gpio/legacy.h 只剩 GPIOF_IN 和
   GPIOF_OUT_INIT_*，ACTIVE_LOW 标志已删。改为先 gpio_request_one(GPIOF_IN)
   拿到描述符，再对 active_low 按键调用 gpiod_toggle_active_low()。
   （legacy gpio_request_one 建出的描述符默认高有效，此时 toggle 即设低有效。）

3. .remove_new —— 7.3 已把 .remove_new 收回成 .remove（void 返回），
   gpio_keys_remove() 本身已是 void，直接改名即可。

幂等：每处先判断是否已改。自检：改完不能再出现旧写法。
"""

import os
import re
import sys

OLD_ACTIVE_LOW = (
    "button->gpio, GPIOF_IN | (\n"
    "\t\t\t\t\tbutton->active_low ? GPIOF_ACTIVE_LOW :\n"
    "\t\t\t\t\t0), desc);"
)
NEW_ACTIVE_LOW = "button->gpio, GPIOF_IN, desc);"

OLD_GPIOD = "\t\t\t\tbdata->gpiod = gpio_to_desc(button->gpio);\n"
NEW_GPIOD = (
    "\t\t\t\tbdata->gpiod = gpio_to_desc(button->gpio);\n"
    "\t\t\t\tif (button->active_low && bdata->gpiod)\n"
    "\t\t\t\t\tgpiod_toggle_active_low(bdata->gpiod);\n"
)

OLD_REMOVE = "\t.remove_new = gpio_keys_remove,"
NEW_REMOVE = "\t.remove = gpio_keys_remove,"


def main():
    top = sys.argv[1] if len(sys.argv) > 1 else '.'
    src = os.path.join(top, 'package', 'kernel', 'gpio-button-hotplug',
                       'src', 'gpio-button-hotplug.c')
    if not os.path.isfile(src):
        print('错误: 找不到 %s' % src)
        return 1

    with open(src, 'r', encoding='utf-8') as f:
        text = f.read()
    orig = text

    # ---- 1) GPIOF_ACTIVE_LOW ----
    if 'GPIOF_ACTIVE_LOW' in text:
        if OLD_ACTIVE_LOW not in text:
            print('错误: 找不到预期的 GPIOF_ACTIVE_LOW 代码块，源码可能已变')
            return 1
        text = text.replace(OLD_ACTIVE_LOW, NEW_ACTIVE_LOW, 1)
        print('  已移除 GPIOF_ACTIVE_LOW')
        if OLD_GPIOD not in text:
            print('错误: 找不到 gpio_to_desc 行，无法插入 active_low 处理')
            return 1
        text = text.replace(OLD_GPIOD, NEW_GPIOD, 1)
        print('  已插入 gpiod_toggle_active_low')
    else:
        print('  GPIOF_ACTIVE_LOW 已处理，跳过')

    # ---- 2) .remove_new ----
    n = text.count(OLD_REMOVE)
    if n:
        text = text.replace(OLD_REMOVE, NEW_REMOVE)
        print('  已把 %d 处 .remove_new 改为 .remove' % n)
    else:
        print('  .remove_new 已处理，跳过')

    if text != orig:
        with open(src, 'w', encoding='utf-8') as f:
            f.write(text)

    # ---- 自检 ----
    with open(src, 'r', encoding='utf-8') as f:
        t = f.read()
    bad = []
    if 'GPIOF_ACTIVE_LOW' in t:
        bad.append('仍含 GPIOF_ACTIVE_LOW')
    if '.remove_new' in t:
        bad.append('仍含 .remove_new')
    if 'gpiod_toggle_active_low' not in t:
        bad.append('缺 gpiod_toggle_active_low')
    if bad:
        print('自检失败: ' + '; '.join(bad))
        return 1

    print('OK: gpio-button-hotplug 已适配 7.3')
    return 0


if __name__ == '__main__':
    sys.exit(main())
