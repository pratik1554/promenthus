# Build the C core (clang + CMake + Ninja) and the TypeScript UI.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

# Make default install locations visible in this session.
$toolDirs = @("C:\Program Files\LLVM\bin", "C:\Program Files\CMake\bin")
$winGetPkgs = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages"
if (Test-Path $winGetPkgs) {
    $toolDirs += Get-ChildItem $winGetPkgs -Filter "Ninja-build.Ninja*" -Directory |
        ForEach-Object { $_.FullName }
}
foreach ($dir in $toolDirs) {
    if ((Test-Path $dir) -and ($env:PATH -notlike "*$dir*")) {
        $env:PATH = "$dir;$env:PATH"
    }
}

Write-Host "[core] Configuring and building promenthus-core.dll ..."
cmake -S $root -B "$root\build" -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_C_COMPILER=clang
if ($LASTEXITCODE -ne 0) { throw "cmake configure failed" }
cmake --build "$root\build"
if ($LASTEXITCODE -ne 0) { throw "cmake build failed" }

Write-Host "[core] Running C tests ..."
ctest --test-dir "$root\build" --output-on-failure
if ($LASTEXITCODE -ne 0) { throw "C tests failed" }

Write-Host "[ui] Installing deps and compiling TypeScript ..."
Push-Location "$root\ui"
try {
    npm.cmd install
    if ($LASTEXITCODE -ne 0) { throw "npm install failed" }
    npm.cmd run build
    if ($LASTEXITCODE -ne 0) { throw "tsc build failed" }
}
finally {
    Pop-Location
}

Write-Host "Build complete: $root\build\promenthus-core.dll, $root\ui\dist\"
