Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
pythonw = dir & "\.venv\Scripts\pythonw.exe"
script = dir & "\main.py"
Set shell = CreateObject("WScript.Shell")
shell.CurrentDirectory = dir
shell.Run """" & pythonw & """ """ & script & """", 0, False
