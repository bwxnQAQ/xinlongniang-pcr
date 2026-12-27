# 设备端触控组件

下列文件原样取自 [MAA 的 resource/minitouch](https://github.com/MaaAssistantArknights/MaaAssistantArknights/tree/98ab62be141ccaf25495f1ad6c50c9056af6542e/resource/minitouch)，保留来源目录结构与文件名。SHA-256 见 [agents.py](../agents.py)。

- `maatouch/minitouch` 是 [MaaTouch](https://github.com/MaaAssistantArknights/MaaTouch)，采用 [Apache License 2.0](LICENSE-MaaTouch.txt)。
- `x86_64`、`x86`、`arm64-v8a`、`armeabi-v7a`、`armeabi` 目录分别存放对应 ABI 的 [MiniTouch](https://github.com/DeviceFarmer/minitouch)，采用 [Apache License 2.0](LICENSE-MiniTouch.txt)，保留 [NOTICE](NOTICE-MiniTouch.txt)。
- MiniTouch 的 [Android 构建](https://github.com/DeviceFarmer/minitouch/blob/master/jni/minitouch/Android.mk) 静态链接 libevdev。附 [libevdev 许可声明](COPYING-libevdev.txt)，对应 MiniTouch 上游子模块版本 d447a75e9e23f2286c44859f07b955981e82d483。

更新组件时同时核对来源、许可证、校验值和握手协议。运行时只读取随包文件，不下载或执行电脑端缓存中的程序。
