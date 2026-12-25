# 构建 Unity 运行包

使用 Unity 2021.3.39f1、Windows IL2CPP 模块和支持该版本的 Visual C++ 工具链。模板包含构建脚本和一个空场景。

~~~powershell
./unity_player_template/build_unity_runtime.ps1 -UnityEditor "E:/Unity/2021.3.39f1/Editor/Unity.exe" -OutputDir .local/unity-player
./unity_player_template/package_unity_runtime.ps1 -PlayerDir .local/unity-player -OutputDir .local/releases/unity
./arkrogue.cmd setup --unity-runtime .local/unity-player
~~~

发布脚本将整个 Built Player 打包并生成 SHA-256。主程序校验归档摘要以及 `UnityPlayer.dll` 和 `baselib.dll`。登记发布版本时，填写 `src/arkrogue/release/profile.json` 中的固定标签、HTTPS 下载地址与归档摘要。见[第三方声明](../THIRD_PARTY.md)。
