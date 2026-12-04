# 本地私有软件包目录（可选）

把你自己写的 LuCI 应用 / 内核模块放在这里，`diy-part1.sh` 会自动
`cp -r package/local package/` 到源码树中参与编译。

目录结构示例：

```
package/local/
└── luci-app-example/
    ├── Makefile
    ├── luasrc/
    └── root/
```

如果不需要，可以删掉整个 `package/` 目录，`diy-part1.sh` 会跳过。
