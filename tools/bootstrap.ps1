# Only the pinned runtime is taken from a download. No game files are fetched.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$pack = Join-Path $root 'runtime.zip'
$sha = '8316f4eaf8fa62f326b810f7c91fb42ccfb8a75346ba0ccee62e850a1da413ad'
$asset = 'https://github.com/xiqwqxi/SimPool/releases/download/v0.1.1/SimPool-win-x64.zip'
$ark = Join-Path $root 'vendor\arkrogue'
$state = Join-Path $ark '.local'
if (-not [Environment]::Is64BitOperatingSystem) { throw 'Windows x64 required' }
if (Test-Path -LiteralPath $state) {
    throw 'Existing .local directory. Use a new location for a clean installation.'
}
Add-Type -AssemblyName System.IO.Compression.FileSystem
$staging = Join-Path $ark ('.bootstrap-' + [Guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($staging)
if (-not (Test-Path -LiteralPath $pack -PathType Leaf)) {
    [Console]::Error.WriteLine("Fetching the SimPool runtime from $asset")
    $download = Join-Path $staging 'release.zip'
    $ProgressPreference = 'SilentlyContinue'
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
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
$hasher = [Security.Cryptography.SHA256]::Create()
$stream = [IO.File]::OpenRead($pack)
try {
    $actual = [BitConverter]::ToString($hasher.ComputeHash($stream)).Replace('-', '')
} finally {
    $stream.Dispose()
    $hasher.Dispose()
}
if ($actual -ne $sha) {
    throw 'SimPool runtime.zip SHA256 mismatch. Download a matching clean release.'
}
[Console]::Error.WriteLine('Unpacking the verified SimPool runtime...')
$payload = Join-Path $staging 'payload'
[IO.Compression.ZipFile]::ExtractToDirectory($pack, $payload)
[IO.Directory]::Move($payload, $state)
if ((Split-Path -Parent $pack) -eq $staging) { Remove-Item -LiteralPath $pack }
[IO.Directory]::Delete($staging)
