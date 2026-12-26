# Reuse the pinned Python environment. Install only the matching Player.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$pack = Join-Path $root 'runtime.zip'
$sha = 'd20384e1e206b3659684c518324d6ae0d53ead288c639c03e8b29798e5c6e19f'
$asset = 'https://github.com/xiqwqxi/SimPool/releases/download/v0.1.2/SimPool-win-x64.zip'
$playerAsset = 'https://github.com/xiqwqxi/SimPool/releases/download/v0.1.6/ArkRoguePlayer.exe'
$playerHash = (Get-Content -LiteralPath (Join-Path $PSScriptRoot 'runtime.lock.json') -Raw -Encoding UTF8 |
    ConvertFrom-Json).native.'player/ArkRoguePlayer.exe'
$ark = Join-Path $root 'vendor\arkrogue'
$state = Join-Path $ark '.local'
if (-not [Environment]::Is64BitOperatingSystem) { throw 'Windows x64 required' }
if (Test-Path -LiteralPath $state) {
    throw 'Existing .local directory. Use a new location for a clean installation.'
}
Add-Type -AssemblyName System.IO.Compression.FileSystem
$staging = Join-Path $ark ('.bootstrap-' + [Guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($staging)
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
if (-not (Test-Path -LiteralPath $pack -PathType Leaf)) {
    [Console]::Error.WriteLine("Fetching pinned runtime dependencies from $asset")
    $download = Join-Path $staging 'release.zip'
    Invoke-WebRequest -Uri $asset -UseBasicParsing -OutFile $download
    $zip = [IO.Compression.ZipFile]::OpenRead($download)
    try {
        $entry = $zip.GetEntry('SimPool/runtime.zip')
        if ($null -eq $entry) { throw 'Missing SimPool/runtime.zip in release' }
        $pack = Join-Path $staging 'runtime.zip'
        [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $pack)
    } finally {
        $zip.Dispose()
    }
    Remove-Item -LiteralPath $download
}
function Get-SimPoolSha256([string]$path) {
    $stream = [IO.File]::OpenRead($path)
    $hasher = [Security.Cryptography.SHA256]::Create()
    try {
        return [BitConverter]::ToString($hasher.ComputeHash($stream)).Replace('-', '')
    } finally {
        $stream.Dispose()
        $hasher.Dispose()
    }
}
if ((Get-SimPoolSha256 $pack) -ne $sha) {
    throw 'SimPool runtime.zip SHA256 mismatch. Use the pinned dependency archive.'
}
[Console]::Error.WriteLine('Unpacking the verified SimPool runtime...')
$payload = Join-Path $staging 'payload'
[IO.Compression.ZipFile]::ExtractToDirectory($pack, $payload)
$player = Join-Path $payload 'installation/player/ArkRoguePlayer.exe'
if ((Get-SimPoolSha256 $player) -ne $playerHash) {
    $localPlayer = Join-Path $root 'ArkRoguePlayer.exe'
    if (Test-Path -LiteralPath $localPlayer -PathType Leaf) {
        Copy-Item -LiteralPath $localPlayer -Destination $player -Force
    } else {
        [Console]::Error.WriteLine("Fetching the matching Player from $playerAsset")
        Invoke-WebRequest -Uri $playerAsset -UseBasicParsing -OutFile $player
    }
    if ((Get-SimPoolSha256 $player) -ne $playerHash) {
        throw 'Player SHA256 mismatch. Install the Player for this source revision.'
    }
}
[IO.Directory]::Move($payload, $state)
if ((Split-Path -Parent $pack) -eq $staging) { Remove-Item -LiteralPath $pack }
[IO.Directory]::Delete($staging)
