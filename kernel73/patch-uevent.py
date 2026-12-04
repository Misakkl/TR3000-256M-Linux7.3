#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在 Linux 7.3 内核树里恢复 broadcast_uevent() 与 uevent_next_seqnum()。

背景
----
Linux 7.3 删掉了两个原本供树外模块使用的 uevent 符号（原在
lib/kobject_uevent.c）：

  * broadcast_uevent()    —— 广播一个已构造好的 uevent skb
  * uevent_next_seqnum()  —— 取下一个 uevent 序号

同时 `struct uevent_sock` 变成 netns 私有，定义在 lib/kobject_uevent.c 内部，
树外模块拿不到 ->sk，所以驱动侧无法自行重建广播。

OpenWrt 的 `gpio-button-hotplug` 依赖这两者把按键事件送到
NETLINK_KOBJECT_UEVENT 的 group 1（/sbin/hotplug、procd 靠这个收按键）。
不恢复则驱动编不过（modpost: symbol 'broadcast_uevent' undefined /
symbol 'uevent_next_seqnum' undefined），物理按键（含复位键）全部失效。

做法
----
* broadcast_uevent：按 7.3 自己的 uevent_net_broadcast_untagged() 写法，
  遍历 uevent_sock_list 找到有监听者的那一份再广播。
* uevent_next_seqnum：7.3 内部改成直接用 `atomic64_inc_return(&uevent_seqnum)`，
  这里照抄一份并导出。`uevent_seqnum` 本身没有 EXPORT_SYMBOL，所以必须在
  核心里包一层，模块才拿得到。

两个都放在 kobject_uevent.c 内部，struct 定义与变量都可见。

幂等：已存在则跳过。自检：插入后必须能 grep 到符号。
"""

import os
import re
import sys

RECV_ANCHOR = "EXPORT_SYMBOL_GPL(add_uevent_var);\n"

# uevent_next_seqnum：7.3 内部就是 atomic64_inc_return(&uevent_seqnum)，
# 这里导出成模块可用的函数。uevent_seqnum 本身没有 EXPORT_SYMBOL。
SEQNUM_FUNC = r'''
/*
 * uevent_next_seqnum - 取下一个 uevent 序号
 *
 * Linux 7.3 移除了原实现。7.3 内部改用
 * atomic64_inc_return(&uevent_seqnum)，这里补一份并导出，
 * 供树外模块（gpio-button-hotplug）填写 SEQNUM= 使用。
 */
u64 uevent_next_seqnum(void)
{
	return (u64)atomic64_inc_return(&uevent_seqnum);
}
EXPORT_SYMBOL_GPL(uevent_next_seqnum);
'''

FUNC = r'''
#if defined(CONFIG_NET)
/*
 * broadcast_uevent - 把一个已构造好的 uevent skb 广播出去
 * @skb:    待广播的 skb；无论成功失败都会在这里被消费掉
 * @pid:    目标端口，0 表示所有
 * @group:  netlink 组号，uevent 用 1
 * @flags:  分配标志
 *
 * Linux 7.3 移除了原实现。这里按同文件 uevent_net_broadcast_untagged() 的
 * 方式重建：uevent socket 已改为每个 netns 一份，需要遍历 uevent_sock_list
 * 找到真正挂了 group 监听者的那一个。
 */
int broadcast_uevent(struct sk_buff *skb, __u32 pid, __u32 group, gfp_t flags)
{
	struct uevent_sock *ue_sk;
	int ret = -ESRCH;

	mutex_lock(&uevent_sock_mutex);
	list_for_each_entry(ue_sk, &uevent_sock_list, list) {
		if (!netlink_has_listeners(ue_sk->sk, group))
			continue;
		ret = netlink_broadcast(ue_sk->sk, skb, pid, group, flags);
		mutex_unlock(&uevent_sock_mutex);
		return ret;
	}
	mutex_unlock(&uevent_sock_mutex);

	/* 没有监听者也要消费掉 skb，保持"广播后调用者不再持有"的语义 */
	kfree_skb(skb);
	return ret;
}
EXPORT_SYMBOL_GPL(broadcast_uevent);
#endif
'''

HDR_ANCHOR_RE = re.compile(
    r"(^int add_uevent_var\(struct kobj_uevent_env \*env, const char \*format, \.\.\.\);\n)",
    re.M)

HDR_ADD = (
    "struct sk_buff;\n"
    "int broadcast_uevent(struct sk_buff *skb, __u32 pid, __u32 group, gfp_t flags);\n"
)


def find_kernel_tree(top):
    """定位解压后的内核树。

    OpenWrt 的布局是 build_dir/target-<arch>/<target>_<subtarget>/linux-<ver>，
    例如 build_dir/target-aarch64_cortex-a53_musl/linux-mediatek_filogic/linux-7.3.7，
    比一层目录更深，所以这里逐层下探，靠内核树独有的 lib/ + include/linux/ 认。
    """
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
            # 本层可能是内核树（linux-7.3.7），也可能是它的父目录
            # （linux-mediatek_filogic，名字同样以 linux- 开头），两种都试。
            cands = [sdir]
            try:
                cands += [os.path.join(sdir, e) for e in sorted(os.listdir(sdir))
                          if e.startswith('linux-') and
                          os.path.isdir(os.path.join(sdir, e))]
            except OSError:
                pass
            for cand in cands:
                # 只认真正的内核树：目录名以 linux- 开头，且含我们要改的文件。
                # （build_dir 里 e2fsprogs 等也有 lib/ 和 include/linux/，会误判）
                if not os.path.basename(cand).startswith('linux-'):
                    continue
                if (os.path.isfile(os.path.join(cand, 'lib', 'kobject_uevent.c')) and
                        os.path.isfile(os.path.join(cand, 'include', 'linux', 'kobject.h'))):
                    return cand
    return None


def main():
    top = sys.argv[1] if len(sys.argv) > 1 else '.'
    kdir = find_kernel_tree(top)
    if not kdir:
        print('错误: 找不到 7.3 内核树，请先执行 make target/linux/prepare')
        return 1

    src = os.path.join(kdir, 'lib', 'kobject_uevent.c')
    hdr = os.path.join(kdir, 'include', 'linux', 'kobject.h')
    for p in (src, hdr):
        if not os.path.isfile(p):
            print('错误: 缺文件 %s' % p)
            return 1

    print('内核树: %s' % kdir)

    # ---- 1) lib/kobject_uevent.c ----
    with open(src, 'r', encoding='utf-8') as f:
        text = f.read()

    # 两个符号分别判断，允许只补其中一个（比如先补了 broadcast 再补 seqnum）
    need_seq = 'u64 uevent_next_seqnum(void)' not in text
    need_bc = 'int broadcast_uevent(struct sk_buff *skb' not in text

    if not need_seq and not need_bc:
        print('  kobject_uevent.c: 两个符号都在，跳过')
    else:
        if text.count(RECV_ANCHOR) != 1:
            print('  kobject_uevent.c: 锚点出现 %d 次（应为 1），中止'
                  % text.count(RECV_ANCHOR))
            return 1
        add = ''
        names = []
        if need_seq:
            add += SEQNUM_FUNC
            names.append('uevent_next_seqnum')
        if need_bc:
            add += FUNC
            names.append('broadcast_uevent')
        text = text.replace(RECV_ANCHOR, RECV_ANCHOR + add, 1)
        with open(src, 'w', encoding='utf-8') as f:
            f.write(text)
        print('  kobject_uevent.c: 已插入 ' + ' + '.join(names))

    # ---- 2) include/linux/kobject.h ----
    with open(hdr, 'r', encoding='utf-8') as f:
        htext = f.read()

    if 'broadcast_uevent(struct sk_buff *skb' in htext:
        print('  kobject.h: 已声明，跳过')
    else:
        if not HDR_ANCHOR_RE.search(htext):
            print('  kobject.h: 找不到 add_uevent_var 声明锚点，中止')
            return 1
        htext = HDR_ANCHOR_RE.sub(
            lambda m: m.group(1) + HDR_ADD, htext, count=1)
        with open(hdr, 'w', encoding='utf-8') as f:
            f.write(htext)
        print('  kobject.h: 已声明 broadcast_uevent')

    # ---- 自检 ----
    ok = True
    with open(src, 'r', encoding='utf-8') as f:
        t = f.read()
    if 'int broadcast_uevent(struct sk_buff *skb' not in t:
        print('  自检失败: 函数未落地'); ok = False
    if 'EXPORT_SYMBOL_GPL(broadcast_uevent);' not in t:
        print('  自检失败: 无 EXPORT_SYMBOL'); ok = False
    if 'u64 uevent_next_seqnum(void)' not in t:
        print('  自检失败: uevent_next_seqnum 未落地'); ok = False
    if 'EXPORT_SYMBOL_GPL(uevent_next_seqnum);' not in t:
        print('  自检失败: uevent_next_seqnum 未导出'); ok = False
    with open(hdr, 'r', encoding='utf-8') as f:
        h = f.read()
    if 'int broadcast_uevent(' not in h:
        print('  自检失败: 头文件无声明'); ok = False

    if not ok:
        return 1
    print('OK: broadcast_uevent + uevent_next_seqnum 已恢复')
    return 0


if __name__ == '__main__':
    sys.exit(main())
