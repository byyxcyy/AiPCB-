# releases/

随仓库一起发布的扩展包。`dist/` 是构建目录（被忽略），这里只放**要给人装的那一个**。

| 文件 | 说明 |
|---|---|
| `trace-panel-<版本>.eext` | EasyEDA Pro 扩展包（导入一次；版本与服务不一致时拒绝开窗） |
| `SHA256SUMS` | 校验和，`cd releases && sha256sum -c SHA256SUMS` |

为什么二进制进仓库：clone 下来就能装，不必先跑构建；代价是每次版本升级要把新包一起提交。
构建是确定性的（固定时间戳/权限/条目顺序），所以同一个 `trace-panel-<版本>.eext`
在任何人机器上重建都应得到同一个 sha256——不一致就说明源码或构建器被改过。

重新生成：

```bash
./tools/make_release.sh     # 构建 → 复制到 releases/ → 重写 SHA256SUMS
```

升级：改 `tracelab.__version__` → 跑上面的脚本 → 提交新包 → 在扩展管理器里重新导入。
扩展 `uuid` 不变，所以是替换同一个菜单项，不会并排出现两个。
