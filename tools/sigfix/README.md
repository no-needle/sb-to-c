# sigfix

调用本机安装的影刀官方运行时，对迁移流程创建的**临时副本**检查或重新生成
`package.sigstore`。它不读取或导出签名密钥，也不会被传入源应用目录。

预编译的 `sigfix.dll` 和 `sigfix.runtimeconfig.json` 由 `sb_migrate/signing.py`
使用。运行时从 ShadowBot 安装目录加载 `ShadowBot.Runtime.dll`，调用其
`PackageHelper.TestPackageSigstore` 和 `PackageHelper.WritePackageSigstore`。

命令行（通常由程序调用）：

```text
dotnet sigfix.dll <ShadowBot 版本目录> check <临时应用根目录>
dotnet sigfix.dll <ShadowBot 版本目录> sign  <临时应用根目录>
```

临时应用根目录需要包含 `xbot_robot/package.json` 和 `xbot_robot/package.sigstore`。
`sign` 成功后输出 `SIGNED`，`check` 有效时输出 `VALID`。程序会从已安装的
`shadowbot-*` 目录和 ShadowBot 自带的 `dotnet.win-x64` 运行时中选择可用的组合。

源码可用 .NET 6 SDK 重建后，将生成的 `sigfix.dll` 与运行配置文件放回本目录。
辅助程序只面向 Windows 上的 ShadowBot 桌面客户端。
