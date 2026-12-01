# 바탕화면에 "AI API 검증 도구" 바로가기를 만든다.
# 사용법: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\create_shortcut.ps1

$ErrorActionPreference = 'Stop'

$project = Split-Path -Parent $PSScriptRoot
$desktop = [Environment]::GetFolderPath('Desktop')
$linkPath = Join-Path $desktop 'AI API 검증 도구.lnk'
$target = Join-Path $project 'run_app.cmd'
$icon = Join-Path $project 'assets\app.ico'

if (-not (Test-Path $target)) { throw "런처를 찾을 수 없습니다: $target" }
if (-not (Test-Path $icon)) { throw "아이콘을 찾을 수 없습니다: $icon" }

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($linkPath)
$shortcut.TargetPath = $target
$shortcut.WorkingDirectory = $project
$shortcut.IconLocation = "$icon,0"
$shortcut.WindowStyle = 7
$shortcut.Description = 'AI API 키 검증 도구 실행'
$shortcut.Save()

$check = $shell.CreateShortcut($linkPath)
[pscustomobject]@{
    Shortcut         = $linkPath
    Exists           = (Test-Path $linkPath)
    Target           = $check.TargetPath
    WorkingDirectory = $check.WorkingDirectory
    IconLocation     = $check.IconLocation
    WindowStyle      = $check.WindowStyle
} | Format-List
