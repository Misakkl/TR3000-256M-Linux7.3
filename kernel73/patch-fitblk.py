#!/usr/bin/env python3
"""给 package/utils/fitblk 的源码补上 7.3 删掉的 fitblk.h 兼容处理。

Linux 7.3 删除了 include/uapi/linux/fitblk.h（6.12 里还在），
package/utils/fitblk/src/fitblk.c 直接 #include <linux/fitblk.h>，
于是编不过：

  fitblk.c:8:10: fatal error: linux/fitblk.h: No such file or directory

该头只有一行有用内容，而且 7.3 内核侧的 ioctl 号没变：

  #define FITBLK_RELEASE _IO(0x0f, 0x8c)

所以用 __has_include 判断：有头就用头（向后兼容），没头就按 6.12 的定义补上。

用法：patch-fitblk.py <openwrt 根目录>
幂等：已经改过会直接报 “已适配” 并返回 0。
"""
import io
import os
import sys

REL = 'package/utils/fitblk/src/fitblk.c'

OLD = '#include <linux/fitblk.h>\n'

NEW = '''#if __has_include(<linux/fitblk.h>)
#include <linux/fitblk.h>
#else
/*
 * Linux 7.3 删掉了 include/uapi/linux/fitblk.h，但 FITBLK_RELEASE 的
 * ioctl 编号没变，这里按 6.12 的定义补回，工具照旧可用。
 */
#define FITBLK_RELEASE _IO(0x0f, 0x8c)
#endif
'''


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else '.'
    path = os.path.join(root, REL)
    if not os.path.isfile(path):
        print('跳过：找不到 %s' % REL)
        return 0

    with io.open(path, encoding='utf-8', newline='') as f:
        text = f.read()

    if '__has_include(<linux/fitblk.h>)' in text:
        print('已适配：%s' % REL)
        return 0

    if text.count(OLD) != 1:
        print('跳过：%s 里 #include <linux/fitblk.h> 出现 %d 次，不做改动'
              % (REL, text.count(OLD)))
        return 0

    text = text.replace(OLD, NEW, 1)
    with io.open(path, 'w', encoding='utf-8', newline='') as f:
        f.write(text)
    print('  已加 fitblk.h 兼容块：%s' % REL)

    with io.open(path, encoding='utf-8', newline='') as f:
        ok = '__has_include(<linux/fitblk.h>)' in f.read()
    print('  OK   %s' % ('兼容块就位' if ok else '兼容块缺失'))
    print('OK: fitblk 已适配 7.3')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
