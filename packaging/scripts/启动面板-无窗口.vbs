' 移动云电脑保活面板 - 无窗口后台启动
' 由 启动面板.bat / 开机自启任务 调用；也可直接双击本文件后台启动。
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
exe = dir & "\EcloudPanel.exe"
If Not fso.FileExists(exe) Then
    MsgBox "未找到 EcloudPanel.exe，请把本脚本放在 EcloudPanel.exe 同目录。", 48, "移动云电脑保活面板"
    WScript.Quit 1
End If
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = dir
' 0 = 隐藏窗口；False = 不等待
sh.Run Chr(34) & exe & Chr(34) & " --no-browser --quiet", 0, False
