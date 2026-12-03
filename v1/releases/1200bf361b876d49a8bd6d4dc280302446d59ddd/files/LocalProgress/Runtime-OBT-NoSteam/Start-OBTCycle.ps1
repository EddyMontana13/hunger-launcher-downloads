param([switch]$VerifyOnly,[switch]$DiagnosticReadback,[switch]$Creator)
$ErrorActionPreference='Stop'
Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1') -Force
Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1') -Force
# Resolve paths from this offline copy, so installation works on any drive.
$taskRoot=Split-Path (Split-Path $PSScriptRoot)
$taskExe=Join-Path $taskRoot 'Hunger\Binaries\Win64\Hunger-Win64-Shipping.exe'
$taskPython=Join-Path $PSScriptRoot 'python\python.exe'
$taskCdb=Join-Path $taskRoot 'Tools\Debuggers\x64\cdb.exe'
$taskSave=Join-Path (Split-Path $PSScriptRoot) 'Saves-OBT-NoSteam\profile.json'
$env:HUNGER_CREATOR_MODE=if($Creator){'1'}else{'0'}
if($Creator){$taskSave=Join-Path (Split-Path $PSScriptRoot) 'Saves-Creator\profile.json'}
$taskManifest=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'obt-manifest.json') -Raw | ConvertFrom-Json
if((Get-FileHash -LiteralPath $taskExe -Algorithm SHA256).Hash -ne $taskManifest.gameBuildSha256){throw 'Game build changed. Migration must be reviewed.'}
foreach($taskBinary in @($taskExe,$taskCdb)){
 if((Get-AuthenticodeSignature -LiteralPath $taskBinary).Status -ne 'Valid'){throw 'Executable signature changed.'}
}
foreach($taskFile in $taskManifest.runtimeFiles){
 $taskPath=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot $taskFile.name))
 if(-not $taskPath.StartsWith($PSScriptRoot+'\',[StringComparison]::OrdinalIgnoreCase)){throw 'Runtime manifest path outside its directory.'}
 if((Get-FileHash -LiteralPath $taskPath -Algorithm SHA256).Hash -ne $taskFile.sha256){throw ('Runtime file changed: '+$taskFile.name)}
}
& $taskPython -B (Join-Path $PSScriptRoot 'runtime_dependencies.py')
if($LASTEXITCODE -ne 0){throw 'Offline component dependencies are incomplete. Check for updates before playing.'}
& $taskPython -B (Join-Path $PSScriptRoot 'original_content.py')
if($LASTEXITCODE -ne 0){throw 'Original game content is missing or damaged. Restore the Steam game files and copy them again.'}
$taskPaks=Join-Path $taskRoot 'Hunger\Content\Paks'
foreach($taskFile in $taskManifest.packages){
 if((Get-FileHash -LiteralPath (Join-Path $taskPaks $taskFile.name) -Algorithm SHA256).Hash -ne $taskFile.sha256){throw ('Package changed: '+$taskFile.name)}
}
$taskUnexpected=@(Get-ChildItem -LiteralPath $taskPaks -File -Recurse -Force | Where-Object { $_.DirectoryName -ne $taskPaks -or $_.Name -notin $taskManifest.allowedPackageNames })
if($taskUnexpected.Count){throw 'Unexpected game package. Preserve and inspect before launch.'}
if(-not $VerifyOnly){
 & (Join-Path $taskRoot 'OfflineDiagnostics\game_egress.ps1') -Mode Ensure
 if($LASTEXITCODE -ne 0){throw 'Offline network isolation setup was not completed.'}
}
$taskIsolation=& (Join-Path $taskRoot 'OfflineDiagnostics\game_egress.ps1') -Mode Status | ConvertFrom-Json
if(-not $taskIsolation.Ready){throw 'Existing offline network isolation is not ready. No game was launched.'}
& $taskPython -B (Join-Path $PSScriptRoot 'profile_startup.py') $taskSave
if($LASTEXITCODE -ne 0){throw 'Copied OBT saves did not validate.'}
if($VerifyOnly){Write-Output 'OBT_PREFLIGHT_OK: runtime hashes, current game, packages, copied saves and existing network isolation checked. No game launched.';return}
$taskNickname=& $taskPython -B (Join-Path $PSScriptRoot 'local_nickname.py')
if($LASTEXITCODE -ne 0 -or $taskNickname -notmatch '^[A-Za-z0-9]{1,32}$'){throw 'Enter your in-game name in launcher Settings before playing.'}
$env:HUNGER_OFFLINE_NICKNAME=$taskNickname
if(Get-Process -Name 'Hunger','Hunger-Win64-Shipping','cdb' -ErrorAction SilentlyContinue){throw 'Close the previous game and debugger before starting the OBT cycle.'}
# Steam may remain open; the game uses -nosteam and the Null subsystem.
$taskRun=Join-Path $PSScriptRoot ('runs\'+(Get-Date -Format 'yyyyMMdd-HHmmss'))
[void](New-Item -ItemType Directory -Path $taskRun)
$taskCommands=Join-Path $taskRun 'capture.txt'
& $taskPython -B (Join-Path $PSScriptRoot 'compose_obt.py') --save $taskSave --output $taskCommands
if($LASTEXITCODE -ne 0){throw 'Startup composition failed.'}
$taskPreviousNull=$env:EOS_USE_ANTICHEATCLIENTNULL
$taskPreviousApp=$env:SteamAppId
$taskPreviousGame=$env:SteamGameId
$taskPreviousOverlay=$env:SteamOverlayGameId
try{
 $env:EOS_USE_ANTICHEATCLIENTNULL='1'
 Remove-Item Env:SteamAppId,Env:SteamGameId,Env:SteamOverlayGameId -ErrorAction SilentlyContinue
 $taskDebuggerId=& $taskPython -B (Join-Path $PSScriptRoot 'launch_debugger.py') --cwd (Split-Path $taskExe) -- $taskCdb -G -hd -y $taskRun -cf $taskCommands -logo (Join-Path $taskRun 'cdb.log') $taskExe ('-UserDir='+(Join-Path (Split-Path $PSScriptRoot) 'UEUser-OBT-NoSteam')) ('-ABSLOG='+(Join-Path $taskRun 'Hunger.log')) '-nosteam' '-culture=en' '-language=en' '-ini:Engine:[OnlineSubsystem]:DefaultPlatformService=Null' '-ini:Engine:[OnlineSubsystemSteam]:bEnabled=False'
 if($LASTEXITCODE -ne 0){throw 'Debugger launch failed.'}
 $taskRecord=[ordered]@{started=(Get-Date).ToString('o');debuggerPid=[int]$taskDebuggerId;run=$taskRun;exe=$taskExe;save=$taskSave;status='AwaitingNativeValidation';nativeRuntimeVerified=$false;originalSavesChanged=$false;gameBuildSha256=$taskManifest.gameBuildSha256}
 $taskRecord|ConvertTo-Json -Depth 5|Set-Content -LiteralPath (Join-Path $taskRun 'result.json') -Encoding utf8
 $taskRecord|ConvertTo-Json -Depth 5|Set-Content -LiteralPath (Join-Path $PSScriptRoot 'current-run.json') -Encoding utf8
 $taskWorkerArgs='-B "'+(Join-Path $PSScriptRoot 'profile_worker.py')+'" --debugger '+$taskDebuggerId+' --run "'+$taskRun+'" --save "'+$taskSave+'"'
 if($DiagnosticReadback){$taskWorkerArgs+=' --hold-readback'}
 $taskWorker=Start-Process -FilePath $taskPython -ArgumentList $taskWorkerArgs -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $taskRun 'save-worker.stdout.txt') -RedirectStandardError (Join-Path $taskRun 'save-worker.stderr.txt') -PassThru
 $taskWorker.Id|Set-Content -LiteralPath (Join-Path $taskRun 'save-worker.pid') -Encoding ascii
 $taskGuardArgs='-B "'+(Join-Path $PSScriptRoot 'runtime_guard.py')+'" --run "'+$taskRun+'" --debugger '+$taskDebuggerId+' --worker '+$taskWorker.Id+' --expected-game "'+$taskExe+'" --expected-worker "'+$taskPython+'" --expected-debugger "'+$taskCdb+'"'
 if($DiagnosticReadback){$taskGuardArgs+=' --timeout 900'}
 $taskGuard=Start-Process -FilePath $taskPython -ArgumentList $taskGuardArgs -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $taskRun 'guard.stdout.txt') -RedirectStandardError (Join-Path $taskRun 'guard.stderr.txt') -PassThru
 $taskGuard.Id|Set-Content -LiteralPath (Join-Path $taskRun 'guard.pid') -Encoding ascii
 $taskRecord|ConvertTo-Json
}finally{$env:EOS_USE_ANTICHEATCLIENTNULL=$taskPreviousNull;$env:SteamAppId=$taskPreviousApp;$env:SteamGameId=$taskPreviousGame;$env:SteamOverlayGameId=$taskPreviousOverlay}
