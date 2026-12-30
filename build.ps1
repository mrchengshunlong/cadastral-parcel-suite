param([string]$Python = 'C:\Python312\python.exe')
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw "Python 路径不存在：$Python" }
& $Python -c 'import sys; raise SystemExit(0 if sys.version_info[:2] == (3,12) and sys.maxsize > 2**32 else 1)'
if ($LASTEXITCODE -ne 0) { throw '构建需要 Windows 64位 CPython 3.12。' }

& $Python -m unittest discover -s tests
if ($LASTEXITCODE -ne 0) { throw '单元测试失败，未继续打包。' }

& $Python -m PyInstaller --noconfirm --clean --distpath dist --workpath .build-cache '宗地三件套工具.spec'
if ($LASTEXITCODE -ne 0) { throw 'EXE打包失败。' }

Write-Output '完成：dist\宗地三件套工具\宗地三件套工具.exe（请与 _internal 文件夹整体分发）'
