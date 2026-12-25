param(
    [Parameter(Mandatory)][string]$PlayerDir,
    [Parameter(Mandatory)][string]$OutputDir
)

$ErrorActionPreference = 'Stop'
$source = (Resolve-Path -LiteralPath $PlayerDir).Path
$destination = [IO.Path]::GetFullPath($OutputDir)
if ($destination -eq $source -or $destination.StartsWith($source + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'The archive output must be outside of the built Player directory.'
}
$profile = Get-Content -LiteralPath (Join-Path $PSScriptRoot '../src/arkrogue/release/profile.json') -Raw | ConvertFrom-Json
$receiptName = 'arkrogue-unity-build.json'
$receipt = Get-Content -LiteralPath (Join-Path $source $receiptName) -Raw | ConvertFrom-Json
if ($receipt.schema -ne 'arkrogue-unity-build-v1' -or $receipt.version -ne $profile.unity_version) {
    throw 'The output must come from the matching ArkRogue Unity template.'
}
foreach ($name in 'ArkRogueUnityRuntime.exe', 'GameAssembly.dll', 'ArkRogueUnityRuntime_Data/globalgamemanagers', 'ArkRogueUnityRuntime_Data/level0') {
    if (-not (Test-Path -LiteralPath (Join-Path $source $name) -PathType Leaf)) { throw "Missing built Player file: $name" }
}
foreach ($row in $profile.unity_runtime_archive.files.PSObject.Properties) {
    if ((Get-FileHash -LiteralPath (Join-Path $source $row.Name) -Algorithm SHA256).Hash -ne $row.Value) {
        throw "Unity component SHA-256 mismatch: $($row.Name)"
    }
}
$null = New-Item -Path $destination -ItemType Directory -Force
$name = "arkrogue-unity-runtime-$($profile.unity_version)-windows-x86_64.zip"
$archive = Join-Path $destination $name
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$actual = @(Get-ChildItem -LiteralPath $source -File -Recurse | Where-Object { $_.Name -ne $receiptName })
if ($actual.Count -ne $receipt.files.Count) { throw 'The Built Player file set changed after the build.' }
$staged = $archive + '.' + [guid]::NewGuid() + '.installing'
if (Test-Path -LiteralPath $archive) { throw "An archive already exists: $archive" }
try {
    $zip = [IO.Compression.ZipFile]::Open($staged, [IO.Compression.ZipArchiveMode]::Create)
    try {
        $seen = @{}
        foreach ($row in $receipt.files) {
            if ($row.path -match '(^|/)[^/]*(_BackUpThisFolder_ButDontShipItWithYourGame|_BurstDebugInformation_DoNotShip)(/|$)' -or
                $row.path -like '*.pdb') {
                throw "Forbidden debug or backup file in Built Player: $($row.path)"
            }
            $file = (Resolve-Path -LiteralPath (Join-Path $source $row.path)).Path
            if (-not $file.StartsWith($source + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase) -or $seen.ContainsKey($file) -or
                (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $row.sha256) {
                throw "Unexpected Built Player file: $($row.path)"
            }
            $seen[$file] = $true
            $nameInArchive = $file.Substring($source.Length + 1).Replace('\', '/')
            $null = [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $file, $nameInArchive, [IO.Compression.CompressionLevel]::Optimal)
        }
    } finally { $zip.Dispose() }
    Move-Item -LiteralPath $staged -Destination $archive
} finally {
    if (Test-Path -LiteralPath $staged) { Remove-Item -LiteralPath $staged }
}
$digest = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
"$digest  $name" | Set-Content -LiteralPath ($archive + '.sha256') -Encoding Ascii
Write-Output $archive
