# OpenClash 断网问题排查与修复

> 记录一次真实故障的完整排查过程。症状是「一启用 OpenClash 就全网断掉」，
> 根因并不在 OpenClash 本身，而在它的**默认 DNS 填充逻辑**。
> 修复后配置持久有效，更新订阅不会失效。

---

## 一、症状

在 TR3000（ImmortalWrt 25.12）上启用 OpenClash 后：

- 所有设备立刻断网，连百度都打不开
- LuCI 页面仍在，SSH 仍可登录（说明系统没崩）
- 关闭 OpenClash 后网络立刻恢复
- 关闭前 `/tmp/openclash.log` 里刷屏如下：

```
level=warning msg="[TCP] dial PROXY (match Match/) 10.10.14.222:49209 --> h.trace.qq.com:443
error: piancang2.misakka.de5.net:443 connect error: dns resolve failed:
all DNS requests failed, first error: requesting https://dns.google:443/dns-query:
context deadline exceeded"
```

关键信息：**`dns resolve failed`**，且失败的请求指向 **`https://dns.google/dns-query`**。

---

## 二、环境

| 项目 | 值 |
| --- | --- |
| 设备 | Cudy TR3000 256MB v1（MT7981B） |
| 系统 | ImmortalWrt 25.12-SNAPSHOT `r38373-7e9c221aed` |
| 内核 | 6.12.118 |
| OpenClash | 0.48.002，核心 Mihomo Meta |
| DNS 模式 | `fake-ip` |
| 订阅 | 只有 `proxies` / `proxy-groups` / `rules`，**无 DNS 段** |

---

## 三、根因

### 3.1 OpenClash 的默认 DNS 填充

当订阅配置里**没有 `dns:` 段**时，OpenClash 会调用
`/usr/share/openclash/yml_change.sh` 自动补全（约 892-895 行）：

```ruby
if Value.dig('dns', 'nameserver').to_a.empty?
   Value['dns']['nameserver'] = ['114.114.114.114', '119.29.29.29', '8.8.8.8', '1.1.1.1']
   Value['dns']['fallback'] ||= ['https://dns.cloudflare.com/dns-query',
                                 'https://dns.google/dns-query']
end
```

问题出在 `fallback` 这两个值：**它们都是 DoH（DNS over HTTPS）**，
即通过 443 端口用 HTTPS 查 DNS。在国内，这两个域名被封锁。

### 3.2 为什么 fallback 挂了会导致全断

`fake-ip` 模式下，Clash 的工作流程是：

1. 客户端请求某个域名
2. Clash 返回一个假 IP（`198.18.0.x`）
3. 客户端连这个假 IP，Clash 截获
4. **Clash 需要解析出真实 IP 才能连上游**
5. 解析走 `nameserver`（国内域名）/ `fallback`（需要代理的域名）

第 4 步中，只要域名被判定需要走 fallback，而 fallback 全超时，
这条连接就彻底失败。由于代理规则是 `MATCH,PROXY`（全部走代理），
**等于所有流量都要经过 fallback → 全部失败 → 全网断掉**。

### 3.3 一个容易搞错的点

排查时我曾误判「`8.8.8.8` 被墙」。**实测并非如此**：

| 类型 | 测试 | 结果 |
| --- | --- | --- |
| UDP 53 → `8.8.8.8` | `nslookup www.google.com 8.8.8.8` | ✅ 可用 |
| UDP 53 → `1.1.1.1` | 同上 | ✅ 可用 |
| UDP 53 → `9.9.9.9` | 同上 | ✅ 可用 |
| DoH → `https://dns.google/dns-query` | HTTPS 请求 | ❌ 超时 |
| DoH → `https://dns.cloudflare.com/dns-query` | HTTPS 请求 | ❌ 超时 |

**结论：被封锁的是 DoH（HTTPS 形式的 DNS），不是 DNS 本身。**
把 fallback 换成普通的 UDP DNS 就能解决。

---

## 四、排查方法

### 4.1 先确认该怪谁

```sh
# 系统 DNS 能不能解析节点域名？
nslookup piancang2.misakka.de5.net      # 能 → 说明不是系统 DNS 问题

# dns.google 通不通？
curl -s -m 5 -o /dev/null -w '%{http_code}\n' https://dns.google
# 000 = 不通（被墙）
```

### 4.2 看核心日志，不要靠猜

```sh
tail -50 /tmp/openclash.log
# 找 "dns resolve failed" 和它后面的 URL
```

### 4.3 离线验证配置（不影响网络）

这是最重要的技巧——**不要为了调试反复启停服务**，直接让核心空跑：

```sh
CORE=/etc/openclash/core/clash_meta

# 只校验语法和配置合法性，不监听端口
SAFE_PATHS=/usr/share/openclash:/etc/ssl \
    $CORE -t -d /etc/openclash -f /etc/openclash/misakka.yaml
```

> ⚠️ **`SAFE_PATHS` 必须带上**。
> 新版 Mihomo 有路径白名单，配置里的 `external-ui: /usr/share/openclash/ui`
> 不在白名单就会报错。OpenClash 的 init 脚本里第 863 行是设了的：
> `procd_set_param env SAFE_PATHS=/usr/share/openclash:/etc/ssl`
> 手动测试时漏掉它会得到一个假报错。

### 4.4 用独立端口做端到端测试

想验证「真的能连上」又不打断现有网络，用别的端口起一个实例：

```sh
CFG=/tmp/test.yaml
# 复制有效配置，替换成独立端口
sed -e 's/^port: 7890/port: 17900/' \
    -e 's/^mixed-port: 7893/mixed-port: 17903/' \
    /etc/openclash/misakka.yaml > $CFG

SAFE_PATHS=/usr/share/openclash:/etc/ssl \
    /etc/openclash/core/clash_meta -d /etc/openclash -f $CFG &

curl -x http://127.0.0.1:17900 https://www.gstatic.com/generate_204
# 204 = 通了
```

注意：如果配置里有 `authentication`，curl 要带账号：

```sh
curl -x http://用户名:密码@127.0.0.1:7890 https://www.google.com
```

否则会收到 `407 Proxy Authentication Required`——**这不是故障**，
只是没认证。

---

## 五、修复（方案 A：uci，持久）

### 5.1 为什么不改文件

第一反应是在订阅 yaml 里加 `dns:` 段。**这样能立刻生效，但不持久**：
只要在 LuCI 里点一次「更新订阅」，源文件被覆盖，问题立刻重现。

### 5.2 正确做法：用 OpenClash 的自定义 DNS

原理：`enable_custom_dns=1` 后，`yml_change.sh` 的 `yml_dns_custom()`
会遍历 uci 的 `@dns_servers`，按 `group` 字段生成 DNS 段。
这份配置存在 `/etc/config/openclash`，**不受订阅更新影响**。

### 5.3 执行

```sh
# 1) 打开自定义 DNS
uci set openclash.config.enable_custom_dns='1'

# 2) 关掉 fallback 里被墙的两个 DoH（先确认索引号，见下）
uci set openclash.@dns_servers[24].enabled='0'   # dns.google/dns-query
uci set openclash.@dns_servers[25].enabled='0'   # dns.cloudflare.com/dns-query

# 3) 启用可用的 UDP fallback
uci set openclash.@dns_servers[9].enabled='1'    # 9.9.9.9
uci set openclash.@dns_servers[13].enabled='1'   # 8.8.8.8

# 4) 确保 nameserver 组的国内 DNS 都开着
uci set openclash.@dns_servers[2].enabled='1'    # 114.114.114.114
uci set openclash.@dns_servers[4].enabled='1'    # 119.29.29.29
uci set openclash.@dns_servers[7].enabled='1'    # doh.pub
uci set openclash.@dns_servers[8].enabled='1'    # dns.alidns.com

uci commit openclash
/etc/init.d/openclash restart
```

### 5.4 索引号要先查，不能照抄

`@dns_servers[N]` 的 N 因固件/版本而异。先列出全部再决定：

```sh
i=0
while uci get openclash.@dns_servers[$i] >/dev/null 2>&1; do
    echo "[$i] ip=$(uci get openclash.@dns_servers[$i].ip) \
group=$(uci get openclash.@dns_servers[$i].group) \
enabled=$(uci get openclash.@dns_servers[$i].enabled)"
    i=$((i+1))
done
```

本文档环境下的实际分布：

| 组 | 用途 | 说明 |
| --- | --- | --- |
| `default` | 兜底 | 主要 DNS |
| `nameserver` | 国内域名解析 | 用国内 DNS |
| `fallback` | 需要代理的域名 | **原本全是 DoH，被墙** |

### 5.5 顺带清理源文件

如果之前已经在订阅 yaml 里加过 `dns:` 段，**要删掉**，
否则会和 uci 生成的产生冲突：

```sh
F=/etc/openclash/config/misakka.yaml
cp -f "$F" "$F.bak"
awk '/^dns:/ { skip=1; next } skip { next } { print }' "$F.bak" > "$F"
ruby -ryaml -e 'YAML.load_file(ARGV[0]); puts "YAML OK"' "$F"
```

---

## 六、验证

```sh
# 1) 服务在跑
/etc/init.d/openclash status        # running

# 2) 生成的运行时配置里没有被墙的 DNS
grep -c 'dns.google' /etc/openclash/misakka.yaml   # 应为 0

# 3) 看实际生成的 DNS 段
sed -n '/^dns:/,/^redir-port:/p' /etc/openclash/misakwa.yaml

# 4) 连通性（带认证；无认证则去掉 用户名:密码@）
curl -s -o /dev/null -w '%{http_code}\n' \
    -x http://Clash:密码@127.0.0.1:7890 https://www.gstatic.com/generate_204
# 204 = 正常

# 5) 无解析错误
grep -c 'dns resolve failed' /tmp/openclash.log    # 应为 0
```

修复后应有的 DNS 段：

```yaml
dns:
  enable: true
  enhanced-mode: fake-ip
  fake-ip-range: 198.18.0.1/16
  nameserver:
  - 114.114.114.114
  - 119.29.29.29
  - https://doh.pub/dns-query
  - https://dns.alidns.com/dns-query
  fallback:
  - 9.9.9.9          # UDP，非 DoH
  - 8.8.8.8          # UDP，非 DoH
  default-nameserver:
  - 114.114.114.114
  - 119.29.29.29
  - 223.5.5.5
```

---

## 七、踩过的坑

### 坑 1：改错了文件

`/etc/openclash/misakka.yaml` 是**运行时生成**的，改它没用；
`/etc/openclash/config/misakka.yaml` 才是订阅源文件。
但改源文件又不能持久（见 5.1）。最终解法是改 uci。

### 坑 2：`SAFE_PATHS` 漏设导致的误判

手动 `clash_meta -t` 测试时没设 `SAFE_PATHS`，报：

```
path is not subpath of home directory or SAFE_PATHS: /usr/share/openclash/ui
allowed paths: [/etc/openclash]
```

一度以为是 `external-ui` 的问题。实际上 OpenClash 正常启动时
`SAFE_PATHS=/usr/share/openclash:/etc/ssl` 是设好的，手动测试漏了而已。
**测试环境要和实际运行环境一致**，否则得出的结论是假的。

### 坑 3：`407` 不是故障

配置里有 `authentication: - Clash:xxxxx` 时，
`curl -x http://127.0.0.1:7890` 会返回 `407 Proxy Authentication Required`。
这是正常的，加上用户名密码即可。**别把它当成代理不通**。

### 坑 4：直接跑源文件跑不起来

订阅源文件只有 `proxies` / `proxy-groups` / `rules`，
缺少 `port`、`external-controller`、`mode` 等运行必需字段。
直接拿它跑核心，端口一个都不监听，看起来像「完全不通」。
必须让 OpenClash 走完整流程生成运行时配置。

### 坑 5：DoH 与 UDP 混淆

排查过程中一度认为 `8.8.8.8` 不可用。实际是
**`https://dns.google/dns-query`（DoH）不可用，而 `8.8.8.8:53`（UDP）可用**。
两者是不同的东西，不要混为一谈。

---

## 八、其他环境问题（同一次搭建中遇到）

### WSL2 里编译 OpenWrt 时 `find -execdir` 失败

报错：

```
find: The relative path 'Files' is included in the PATH environment variable,
which is insecure in combination with the -execdir action of find.
```

原因：OpenWrt 的 `include/toplevel.mk:50-52` 会把 PATH 里的空格当分隔符：

```makefile
path:=$(subst :,$(space),$(PATH))
path:=$(filter-out .%,$(path))
path:=$(subst $(space),:,$(path))
```

WSL 注入了 `C:\Program Files (x86)\...` 这类含空格的 Windows 路径，
被拆成 `/mnt/c/Program:Files:(x86)/...`，其中 `Files` 是相对路径，
`find -execdir` 出于安全拒绝执行。而 `rust` 的安装脚本正好用了 `-execdir`。

解决：编译时给一个纯净的 Linux PATH。

```bash
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin"
make -j$(nproc)
```
