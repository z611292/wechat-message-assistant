# 微信消息助手项目交接

## 当前版本

v17。Windows 桌面工具，支持联系人搜索预览、文字和图片发送、批次异常核实。

## 运行

安装 Python 3.10–3.12，解压或克隆项目后运行 `Start.cmd`。首次运行安装依赖，并在界面校准微信布局。

## 关键文件

- `app.py` 提供界面和校准。
- `wechat_driver.py` 负责窗口保护、识别和发送核验。
- `clipboard_win.py` 负责 Windows 剪贴板操作。
- `batch.py` 和 `review.py` 负责批次与异常核实。
- `EditorProbe.cs` 和 `EditorProbe.exe` 提供只读辅助功能探测。

## 测试和限制

运行 `python -m unittest discover -q` 执行离线测试。v17 通过 64 项离线测试。真实微信发送仍需在获得授权后实测。

发送状态不明时不会自动重发。截图仅存于内存。运行记录、诊断和布局文件保留在本机，默认不提交。
