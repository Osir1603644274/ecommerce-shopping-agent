param(
    [string]$OutDir = [System.IO.Path]::GetTempPath(),
    [string]$JavaHome = $env:JAVA_HOME,
    [string]$Maven = 'mvn'
)
$ErrorActionPreference = 'Stop'
$project = (Resolve-Path "$PSScriptRoot/../..").Path
$root = [System.IO.Path]::GetFullPath($OutDir)
if (($root + '\').StartsWith($project + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
    throw 'Choose an output directory outside the repository.'
}
$run = Join-Path $root ('java-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $run -Force | Out-Null
Copy-Item "$project/backend/pom.xml" $run
Copy-Item "$project/backend/src" $run -Recurse
$package = Join-Path $run 'src/test/java/com/example/locallife/browsercommerce'
Copy-Item "$PSScriptRoot/GuideBoundaryTests.java","$PSScriptRoot/LedgerMatrix.java" $package
$previous = $env:JAVA_HOME
try {
    $env:JAVA_HOME = $JavaHome
    & $Maven -o -s "$project/backend/settings.xml" -f "$run/pom.xml" '-Dtest=TransactionCommandServiceTests,GuideBoundaryTests,AgentTransactionControllerTests,LedgerMatrix' test
    if ($LASTEXITCODE -or !(Test-Path "$run/ledger.json")) { throw 'Offline Maven tests failed or ledger missing.' }
    Write-Output "$run/ledger.json"
} finally {
    $env:JAVA_HOME = $previous
}

