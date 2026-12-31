# Build TiaProbe.exe against the installed TIA Portal Openness assemblies.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$portal = if ($env:TIA_PORTAL_ROOT) { $env:TIA_PORTAL_ROOT } else { 'C:\Program Files\Siemens\Automation\Portal V21' }
$api = Join-Path $portal 'PublicAPI\V21\net48'
$csc = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'

if (-not (Test-Path $api)) { throw "Openness PublicAPI not found: $api" }
if (-not (Test-Path $csc)) { throw "csc.exe not found: $csc" }

New-Item -ItemType Directory -Force -Path (Join-Path $root 'bin') | Out-Null
$out = Join-Path $root 'bin\TiaProbe.exe'

& $csc /nologo /target:exe /platform:x64 /out:$out `
    /reference:"$api\Siemens.Engineering.Base.dll" `
    /reference:"$api\Siemens.Engineering.Step7.dll" `
    /reference:"$api\Siemens.Engineering.WinCC.dll" `
    /reference:"$api\Siemens.Engineering.WinCC.Extension.dll" `
    /reference:'System.Web.Extensions.dll' `
    (Get-ChildItem (Join-Path $root 'src') -Filter '*.cs' | ForEach-Object { $_.FullName })

if ($LASTEXITCODE -ne 0) { throw "compile failed ($LASTEXITCODE)" }
"built: $out ($((Get-Item $out).Length) bytes)"
