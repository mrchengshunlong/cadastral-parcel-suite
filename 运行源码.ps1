param([string]$Python)
$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
if (-not $Python) {
    $sourceCandidates=@(
        (Join-Path $PSScriptRoot '.venv\Scripts\python.exe'),
        (Join-Path $PSScriptRoot '.build-env\Scripts\python.exe'),
        'C:\Python312\python.exe'
    )
    $Python=$sourceCandidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
}
if (-not $Python -or -not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw '请用 -Python 指定已安装运行依赖的 CPython 3.12 python.exe；或先创建 .venv。'
}
& $Python -c 'import sys; raise SystemExit(0 if sys.version_info[:2] == (3,12) else 1)'
if ($LASTEXITCODE -ne 0) { throw '必须使用 CPython 3.12 环境，未启动。' }
& $Python (Join-Path $PSScriptRoot 'code\parcel_app.py')
exit $LASTEXITCODE
