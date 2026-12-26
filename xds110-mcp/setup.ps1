param([switch]$DriversOnly,[switch]$SkipDrivers)
$ErrorActionPreference='Stop'
$ProjectRoot=[IO.Path]::GetFullPath($PSScriptRoot)
if($ProjectRoot -match '[^\x00-\x7F]'){throw 'TI native components require an English path, such as C:\work\xds110-mcp. Spaces are supported.'}
$RuntimeRoot=Join-Path $ProjectRoot '.runtime'
function Message([string]$Value){[Console]::Error.WriteLine($Value)}
function FileHash([string]$Path){
    $stream=[IO.File]::OpenRead($Path)
    $hash=[Security.Cryptography.SHA256]::Create()
    try{return [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-','').ToLowerInvariant()}
    finally{$stream.Dispose();$hash.Dispose()}
}
function InstallDrivers {
    $driverDir=Join-Path $RuntimeRoot 'ti\ccs_base\emulation\windows\xds110_drivers'
    $infs=Get-ChildItem -LiteralPath $driverDir -Filter '*.inf' -File
    if(!$infs){throw 'The bundled XDS110 driver files are missing.'}
    foreach($inf in $infs){
        & "$env:SystemRoot\System32\pnputil.exe" /add-driver $inf.FullName /install | Out-Host
        if($LASTEXITCODE -notin @(0,3010,259)){throw "Driver installation failed: $($inf.Name), exit $LASTEXITCODE"}
    }
}
if($DriversOnly){InstallDrivers;exit 0}
if(!$IsWindows -and $PSVersionTable.PSEdition -eq 'Core'){throw 'This runtime package supports Windows x64.'}
if(![Environment]::Is64BitProcess){throw 'Use 64-bit Windows PowerShell.'}
New-Item -ItemType Directory -Force -Path $RuntimeRoot | Out-Null
$lockPath=Join-Path $RuntimeRoot 'setup.lock'
$lock=$null
$deadline=[DateTime]::UtcNow.AddSeconds(120)
while(!$lock){
    try{$lock=[IO.File]::Open($lockPath,[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)}
    catch{if([DateTime]::UtcNow -gt $deadline){throw 'Another setup has not finished.'};Start-Sleep -Milliseconds 300}
}
try{
    $vendor=Join-Path $ProjectRoot 'vendor'
    $manifestPath=Join-Path $vendor 'manifest.json'
    if(!(Test-Path -LiteralPath $manifestPath)){throw 'Incomplete clone: vendor/manifest.json is missing.'}
    $manifest=Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if($manifest.format -ne 2){throw 'This F28035 branch requires its matching vendor manifest.'}
    $stamp=FileHash $manifestPath
    $ready=Join-Path $RuntimeRoot 'ready.txt'
    $python=Join-Path $RuntimeRoot 'python\python.exe'
    $java=Join-Path $RuntimeRoot 'ti\jre\bin\java.exe'
    $saved=if(Test-Path -LiteralPath $ready){Get-Content -LiteralPath $ready -Raw}else{''}
    if($saved.Trim() -ne $stamp -or !(Test-Path -LiteralPath $python) -or !(Test-Path -LiteralPath $java)){
        $prepareClock=[Diagnostics.Stopwatch]::StartNew()
        Message 'Preparing private Python and F28035 DSS from the offline files...'
        $all=@($manifest.parts)+@($manifest.python)
        foreach($entry in $all){
            $file=Join-Path $vendor $entry.path
            if(!(Test-Path -LiteralPath $file)){throw "Incomplete clone: $($entry.path) is missing."}
            if((Get-Item -LiteralPath $file).Length -ne $entry.bytes -or
               (FileHash $file) -ne $entry.sha256){
                throw "Vendor integrity mismatch: $($entry.path). Restore this file from Git."
            }
        }
        $build=Join-Path $RuntimeRoot ('prepare-'+[guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Path $build | Out-Null
        $archive=Join-Path $build 'ti.zip'
        $target=[IO.File]::Create($archive)
        try{
            foreach($part in $manifest.parts){
                $source=[IO.File]::OpenRead((Join-Path $vendor $part.path))
                try{$source.CopyTo($target)}finally{$source.Dispose()}
            }
        }finally{$target.Dispose()}
        if((FileHash $archive) -ne $manifest.archive_sha256){throw 'Joined TI archive hash mismatch.'}
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [IO.Compression.ZipFile]::ExtractToDirectory($archive,(Join-Path $build 'ti'))
        [IO.Compression.ZipFile]::ExtractToDirectory((Join-Path $vendor $manifest.python.path),(Join-Path $build 'python'))
        $pythonBuild=Join-Path $build 'python'
        $pth=Get-ChildItem -LiteralPath $pythonBuild -Filter 'python*._pth' | Select-Object -First 1
        $zip=(Get-ChildItem -LiteralPath $pythonBuild -Filter 'python*.zip' | Select-Object -First 1).Name
        # project root is two levels above the final private Python directory.
        [IO.File]::WriteAllText($pth.FullName,"$zip`n.`nLib/site-packages`n../../`nimport site`n",[Text.Encoding]::ASCII)
        foreach($name in @('ti','python')){
            $destination=Join-Path $RuntimeRoot $name
            if(Test-Path -LiteralPath $destination){
                $resolved=[IO.Path]::GetFullPath($destination)
                if(!$resolved.StartsWith($RuntimeRoot+[IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)){
                    throw 'Runtime cleanup path escaped the project.'
                }
                Remove-Item -LiteralPath $resolved -Recurse -Force
            }
            Move-Item -LiteralPath (Join-Path $build $name) -Destination $destination
        }
        [IO.File]::WriteAllText($ready,$stamp,[Text.Encoding]::ASCII)
        Message ("Private F28035 runtime ready ({0:N1} s). No system Python or CCS installation is required." -f $prepareClock.Elapsed.TotalSeconds)
        # Only the verified preparation directory inside this project's runtime is removed.
        $resolvedBuild=[IO.Path]::GetFullPath($build)
        if($resolvedBuild.StartsWith($RuntimeRoot+[IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)){
            Remove-Item -LiteralPath $resolvedBuild -Recurse -Force
        }
    }
    # Refresh the generated client entry after moving a prepared checkout.
    # Normal stdio startup does not have to run the driver installer.
    $configPath=Join-Path $ProjectRoot 'mcp-config.json'
    $config=@{mcpServers=@{'xds110-mcp'=[ordered]@{command=$python;args=@('-B','-m','xds110_mcp')}}} | ConvertTo-Json -Depth 5
    $previous=if(Test-Path -LiteralPath $configPath){[IO.File]::ReadAllText($configPath)}else{''}
    if(!$previous){
        [IO.File]::WriteAllText($configPath,$config,[Text.UTF8Encoding]::new($false))
    }elseif($previous -ne $config){
        # Preserve user-defined servers/options and avoid overwriting invalid custom JSON.
        try{
            $current=$previous | ConvertFrom-Json
            $entry=$current.mcpServers.'xds110-mcp'
            $legacy=$entry.command -eq 'cmd.exe' -and ($entry.args -join ' ') -like '/d /c *\start.cmd'
            $direct=$entry.command -like '*\.runtime\python\python.exe' -and ($entry.args -join ' ') -eq '-B -m xds110_mcp'
            if($legacy -or ($direct -and $entry.command -ne $python)){
                $entry.command=$python
                $entry.args=@('-B','-m','xds110_mcp')
                [IO.File]::WriteAllText($configPath,($current | ConvertTo-Json -Depth 100),[Text.UTF8Encoding]::new($false))
            }
        }catch{ Message 'Could not update mcp-config.json. Check your custom launcher path.' }
    }
}finally{$lock.Dispose()}
if(!$SkipDrivers){
    & (Join-Path $RuntimeRoot 'python\python.exe') -B -m xds110_mcp.doctor | Out-Null
    $driverCode=$LASTEXITCODE
    if($driverCode -notin @(0,42)){throw 'Could not check Windows USB driver state.'}
    if($driverCode -eq 42){
        Message 'Windows requests installation of the bundled signed XDS110 driver. Accept the UAC prompt.'
        $args=@('-NoProfile','-ExecutionPolicy','Bypass','-File',('"{0}"' -f (Join-Path $ProjectRoot 'setup.ps1')),'-DriversOnly')
        $child=Start-Process powershell.exe -ArgumentList $args -Verb RunAs -WindowStyle Hidden -Wait -PassThru
        if($child.ExitCode){throw 'XDS110 driver installation did not finish successfully.'}
        & (Join-Path $RuntimeRoot 'python\python.exe') -B -m xds110_mcp.doctor | Out-Null
        if($LASTEXITCODE){throw 'Driver installed but the device still reports a problem. Replug XDS110 and run setup again.'}
    }
}
