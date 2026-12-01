# 手机摄像头给PC用 — PC 客户端

配合 HarmonyOS 应用《手机摄像头给PC用》使用的 Windows PC 客户端（开源）。

## 功能

- **电脑摄像头共享给手机**：在手机上实时查看电脑摄像头画面
- **手机摄像头给电脑用**：接收手机推流画面，可输出为虚拟摄像头（OBS Virtual Camera），供微信/腾讯会议/浏览器等任意 Windows 应用调用
- **手机麦克风给电脑用**：接收手机麦克风声音，作为 PC 音频设备
- **设备白名单**：新设备首次连接需在 PC 上确认，陌生设备无法接入

## 安装

1. 安装 [Python 3.10+](https://www.python.org/downloads/)（安装时勾选 **Add python.exe to PATH**）
2. 安装依赖：

   ```
   pip install -r requirements.txt
   ```

3. 需要虚拟摄像头功能时，安装 [OBS Studio](https://obsproject.com/)（仅使用其虚拟摄像头驱动，无需使用 OBS 本体）

## 运行

双击 `启动客户端.bat`，或命令行运行：

```
python app.pyw
```

## 与手机配对

1. 手机和电脑连接**同一个 Wi-Fi**（局域网）
2. 启动本客户端，界面会显示电脑的局域网地址（默认端口 **8800**）
3. 在手机 App「设置」中填入电脑地址
4. 打开手机 App 的推流页面，点击开始；首次连接时在 PC 客户端上点「允许」加入白名单

## 隐私

纯局域网点对点传输，画面与声音不经过任何服务器，不收集任何数据。

## 相关链接

- 隐私政策：https://wgq720828.github.io/-pccamera-privacy-/privacy-policy.html
