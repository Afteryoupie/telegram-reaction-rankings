' Windows 無黑窗背景啟動器（不顯示主控台視窗）
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
projectDir = fso.GetParentFolderName(scriptDir)
pythonw = projectDir & "\.venv\Scripts\pythonw.exe"
botScript = projectDir & "\telegram_bot.py"

If Not fso.FileExists(pythonw) Then
    pythonw = "pythonw.exe"
End If

cmd = Chr(34) & pythonw & Chr(34) & " " & Chr(34) & botScript & Chr(34) & " --data-dir " & Chr(34) & projectDir & Chr(34)
shell.CurrentDirectory = projectDir
shell.Run cmd, 0, False
