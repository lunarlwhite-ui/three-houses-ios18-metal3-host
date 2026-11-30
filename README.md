# 《风花雪月》iPadOS 18 公共宿主构建包

在有 Xcode、iPhoneOS SDK、Metal 编译组件、XcodeGen 和 Python 3.12+ 的 Mac 上解压本包，并在解压目录运行：

```sh
python3.12 build_on_mac.py ./public-host
```

脚本从上游取得 kit.json 指定的开源源代码快照，在临时目录应用 Metal 3 补丁、编译并链接。
完成后产生 public-host/DmIOS.app 和 public-host/template.json。传回这两个内容（保留目录结构），在原 Windows 项目的 three-houses-ios18 目录运行：

```powershell
../tools/ipad/S2Arm/Runtime/python/python.exe finish_build.py package public-host ../游戏输入/FireEmblemThreeHouses-1.2.0-shell-unsigned.ipa build/ThreeHouses-mini7-iOS18-unsigned.ipa
```

Mac 端只处理宿主源代码和零占位数据。游戏内容在 Windows 本机合入，之后按正常开发签名流程装机。
可选的 GitHub Actions 工作流仅在人工触发时运行。选择这种方式时，只将本 ZIP 的内容放入已授权的仓库，再触发 Build the iOS 18 Metal 3 host。真机、游戏文件与 Apple 账号均不需要出现在构建仓库。
已有的 romfs.img 留在 Windows，签名安装并确认应用标识后，传到该应用的 Documents/romfs.img。
真机验收包括启动、进入序章战斗、存档与读档，随后按同一存档测试掌机 720p、战斗和修道院的冷机及热机帧率。
