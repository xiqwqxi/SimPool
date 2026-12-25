$ErrorActionPreference = 'Stop'
$project = (Resolve-Path (Join-Path $PSScriptRoot '../../../..')).Path
$localRust = Join-Path $project '.local/installation/rust'
$git = Get-Command git.exe -CommandType Application -TotalCount 1 -ErrorAction SilentlyContinue
if ($git -and (Test-Path -LiteralPath (Join-Path $project '.git')) -and
    -not (Test-Path (Join-Path $localRust 'cargo/bin/rustc.exe'))) {
    # Support git worktree sharing the primary repository's .local toolchain.
    $previousErrorAction = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $gitCommon = & $git.Source -C $project rev-parse --git-common-dir 2>$null
        $gitExit = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousErrorAction
    }
    if ($gitExit -eq 0 -and $gitCommon) {
        $resolvedGit = if ([IO.Path]::IsPathRooted($gitCommon)) { $gitCommon } else { Join-Path $project $gitCommon }
        $commonRoot = Split-Path -Parent (Resolve-Path $resolvedGit).Path
        $candidate = Join-Path $commonRoot '.local/installation/rust'
        if (Test-Path (Join-Path $candidate 'cargo/bin/rustc.exe')) {
            $localRust = $candidate
        }
    }
}
if (Test-Path (Join-Path $localRust 'cargo/bin/rustc.exe')) {
    $env:CARGO_HOME = Join-Path $localRust 'cargo'
    $env:RUSTUP_HOME = Join-Path $localRust 'rustup'
    $env:PATH = (Join-Path $env:CARGO_HOME 'bin') + ';' + $env:PATH
}
$rustc = Get-Command rustc.exe -CommandType Application -TotalCount 1 -ErrorAction SilentlyContinue
if (-not $rustc) {
    throw 'rustc was not found; install the Rust Windows MSVC toolchain or place it under .local/installation/rust'
}
$outputDir = Join-Path $project '.local/installation/lz4ak-native'
New-Item -ItemType Directory -Force -Path $outputDir | Out-Null
$source = Join-Path $PSScriptRoot 'lz4ak_native.rs'
$output = Join-Path $outputDir 'lz4ak_native.dll'
& $rustc.Source --edition=2021 --crate-type cdylib -C panic=unwind -C opt-level=3 -C strip=symbols --remap-path-prefix "$project=/src" -C link-arg=/DEBUG:NONE -C link-arg=/BREPRO -o $output $source
if ($LASTEXITCODE -ne 0) { throw 'lz4ak_native build failed' }
Write-Host "Built $output"
