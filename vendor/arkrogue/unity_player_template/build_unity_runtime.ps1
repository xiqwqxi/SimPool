param(
    [Parameter(Mandatory)][string]$UnityEditor,
    [Parameter(Mandatory)][string]$OutputDir
)

$ErrorActionPreference = 'Stop'
$editor = (Resolve-Path -LiteralPath $UnityEditor).Path
$output = [IO.Path]::GetFullPath($OutputDir)
if (Test-Path -LiteralPath $output) { throw "Choose a new build output directory: $output" }
$work = Join-Path ([IO.Path]::GetTempPath()) ('arkrogue-unity-' + [guid]::NewGuid())
$null = New-Item -ItemType Directory -Path $work, $output
$before = $env:ARKROGUE_UNITY_OUTPUT
try {
    foreach ($name in 'Assets', 'Packages', 'ProjectSettings') {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination $work -Recurse
    }
    $env:ARKROGUE_UNITY_OUTPUT = $output
    $log = Join-Path $work 'unity-build.log'
    $arguments = @('-batchmode', '-nographics', '-quit', '-projectPath', ('"' + $work + '"'),
        '-buildTarget', 'Win64', '-executeMethod', 'BuildStandardPlayer.Build', '-logFile', ('"' + $log + '"'))
    $build = Start-Process -FilePath $editor -ArgumentList $arguments -WindowStyle Hidden -Wait -PassThru
    if ($build.ExitCode -ne 0 -or -not (Test-Path -LiteralPath (Join-Path $output 'ArkRogueUnityRuntime.exe'))) {
        if (Test-Path -LiteralPath $log) { Get-Content -LiteralPath $log -Tail 40 }
        throw "Unity build failed (exit $($build.ExitCode))"
    }
    Get-ChildItem -LiteralPath $output -Directory -Recurse | Where-Object {
        $_.Name -like '*_BackUpThisFolder_ButDontShipItWithYourGame' -or
        $_.Name -like '*_BurstDebugInformation_DoNotShip'
    } | Sort-Object { $_.FullName.Length } -Descending | Remove-Item -Recurse -Force
    Get-ChildItem -LiteralPath $output -File -Recurse -Filter '*.pdb' | Remove-Item -Force
    $files = @(Get-ChildItem -LiteralPath $output -File -Recurse | Sort-Object FullName | ForEach-Object {
        [ordered]@{
            path = $_.FullName.Substring($output.TrimEnd('\', '/').Length + 1).Replace('\', '/')
            sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    })
    $receipt = [ordered]@{ schema = 'arkrogue-unity-build-v1'; version = '2021.3.39f1'; files = $files }
    $receipt | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $output 'arkrogue-unity-build.json') -Encoding Ascii
} finally {
    $env:ARKROGUE_UNITY_OUTPUT = $before
    $resolved = (Resolve-Path -LiteralPath $work).Path
    if ($resolved -eq $work) { Remove-Item -LiteralPath $resolved -Recurse -Force }
}
