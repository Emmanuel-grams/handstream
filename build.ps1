# Builds the installed app, dist\Handstream\Handstream.exe (no Python needed on the target PC), and
# its installer, releases\Handstream-Setup-<version>.exe.
#
# Usage:  powershell -ExecutionPolicy Bypass -File build.ps1            # app and installer
#         powershell -ExecutionPolicy Bypass -File build.ps1 -AppOnly   # only dist\Handstream
#
# Needs: the .venv from setup.cmd, the build tools from requirements-build.lock (hash-checked, as
# below), the UxPlay build under D:\phoneshare-tools for AirPlay mode, and Inno Setup 7 for the
# installer. The version comes from handstream\__init__.py.
#
# The window's typeface, EG Tessel (SIL Open Font License 1.1), comes from the EG font family beside the
# project; -Fonts names another fonts\EG-Tessel folder. Without it the app is built with Segoe UI.
param([switch]$AppOnly, [string]$Fonts = (Join-Path (Split-Path $PSScriptRoot -Parent) "EG font family\fonts\EG-Tessel"))
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$py = "$root\.venv\Scripts\python.exe"
if (-not (Test-Path $py)) { throw "Run setup.cmd first." }
& $py -c "import PyInstaller, pefile" 2>$null
if ($LASTEXITCODE -ne 0) {
    throw "The build tools are missing. Install them with:`n  .venv\Scripts\python.exe -m pip install --no-deps --only-binary :all: --require-hashes -r requirements-build.lock"
}

$version = & $py "$root\tools\make_version_file.py"
$out = "$root\dist\Handstream"
Push-Location $root
$oldPath = $env:Path
try {
    # PyInstaller copies in matching DLLs it finds on PATH, so keep other programs' folders out of it.
    $env:Path = "$env:SystemRoot\System32;$env:SystemRoot"
    # The backends are imported by name (handstream\backends\remote.py), so all of handstream is
    # collected, with its icon and the intro's pictures. pytun_pmd3 is left out: it makes a kernel
    # network adapter with Wintun, whose DLL
    # carries a driver, and Handstream only ever uses pymobiledevice3's userspace tunnel; a small
    # stand-in takes its place (tools\pyinstaller\no_kernel_tunnel.py). pyimg4 looks up its own
    # version when it loads, so its package details come along; without them the phone's code can't
    # start. The self-test below finds any other such gap.
    & $py -m PyInstaller --noconfirm --clean --windowed --name Handstream `
        --icon "$root\handstream\icon.ico" `
        --version-file "$root\build\version_info.txt" `
        --distpath "$root\dist" --workpath "$root\build" --specpath "$root\build" `
        --collect-submodules handstream `
        --collect-data handstream `
        --collect-data pymobiledevice3 `
        --copy-metadata pyimg4 `
        --exclude-module pytun_pmd3 `
        --runtime-hook "$root\tools\pyinstaller\no_kernel_tunnel.py" `
        --exclude-module tkinter `
        "$root\run.pyw"
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

    # EG Tessel next to Handstream.exe, and its licence; its files are not in the repository.
    & $py "$root\tools\bundle_font.py" $Fonts $out
    if ($LASTEXITCODE -ne 0) { throw "bundling EG Tessel failed" }

    # The built app loads every part of itself once, as it will with a phone connected
    # (handstream\selftest.py). It has no console, so it reports into a file.
    $report = "$root\build\self-test.txt"
    $check = Start-Process "$out\Handstream.exe" -ArgumentList "--self-test", "`"$report`"" -Wait -PassThru
    if ($check.ExitCode -ne 0) { throw "The built app is missing something:`n$(Get-Content -Raw $report)" }
    Write-Host (Get-Content $report -TotalCount 1)

    # AirPlay mode: UxPlay and the part of GStreamer it uses, with their licences.
    & $py "$root\tools\bundle_uxplay.py" "$out\uxplay"
    if ($LASTEXITCODE -ne 0) { throw "bundling UxPlay failed" }

    # The licences of everything else that's inside.
    & $py "$root\tools\collect_licences.py" "$out\licenses"
    if ($LASTEXITCODE -ne 0) { throw "collecting the licences failed" }
    Copy-Item "$root\LICENSE" "$out\LICENSE.txt" -Force
    Copy-Item "$root\README.md" "$out" -Force

    $size = (Get-ChildItem -Recurse $out | Measure-Object Length -Sum).Sum / 1MB
    Write-Host ("Built Handstream {0}: {1}\Handstream.exe  ({2:N0} MB folder)" -f $version, $out, $size)
} finally {
    $env:Path = $oldPath
    Pop-Location
    Remove-Item -Recurse -Force "$root\build" -ErrorAction SilentlyContinue
}
if ($AppOnly) { return }

$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 7\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup is not installed, so only dist\Handstream was built." }
& $iscc /Qp "/DAppVersion=$version" "$root\installer\Handstream.iss"
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }
$setup = "$root\releases\Handstream-Setup-$version.exe"
$hash = (Get-FileHash $setup -Algorithm SHA256).Hash.ToLower()
Write-Host ("Installer: {0}  ({1:N0} MB)`nSHA-256:   {2}" -f $setup, ((Get-Item $setup).Length / 1MB), $hash)

# Its signature, which goes on the release beside it: Handstream 0.2.5 and later install an update only
# with one (tools\sign_release.py). The private key is never in the repository.
$key = if ($env:HANDSTREAM_SIGNING_KEY) { $env:HANDSTREAM_SIGNING_KEY } else { Join-Path $env:USERPROFILE "Handstream signing key\handstream-release.key" }
if (Test-Path $key) {
    & $py "$root\tools\sign_release.py" sign $setup --key $key
    if ($LASTEXITCODE -ne 0) { throw "signing the installer failed" }
} else {
    Write-Warning "Not signed: there is no signing key at $key. Installed copies won't take this installer as an update."
}
