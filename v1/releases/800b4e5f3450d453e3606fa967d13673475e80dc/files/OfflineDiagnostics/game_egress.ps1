#requires -Version 5.1
[CmdletBinding()]
param([ValidateSet('Plan','Status','Ensure','Install','Remove')][string]$Mode='Status')
$ErrorActionPreference='Stop'
$script:HungerEgressFile=$PSCommandPath
$script:HungerEgressGroup='HUNGER game-only external egress v1'

function Get-HungerEgressPlan {
    param([string]$Root=(Split-Path (Split-Path $script:HungerEgressFile)))
    $taskRoot=[IO.Path]::GetFullPath($Root).TrimEnd('\')
    $taskShipping=Join-Path $taskRoot 'Hunger\Binaries\Win64\Hunger-Win64-Shipping.exe'
    if(-not(Test-Path -LiteralPath $taskShipping -PathType Leaf)){throw 'HUNGER executable not found beside the launcher.'}
    $taskTargets=@()
    foreach($taskRelative in @('Hunger\Binaries\Win64\Hunger-Win64-Shipping.exe','Engine\Binaries\Win64\CrashReportClient.exe')){
        $taskPath=Join-Path $taskRoot $taskRelative
        if(-not(Test-Path -LiteralPath $taskPath -PathType Leaf)){continue}
        $taskPath=(Resolve-Path -LiteralPath $taskPath).Path
        if(-not $taskPath.StartsWith($taskRoot+'\',[StringComparison]::OrdinalIgnoreCase)){throw 'Unexpected HUNGER executable location.'}
        $taskHash=[Security.Cryptography.SHA256]::Create()
        try{$taskId=([BitConverter]::ToString($taskHash.ComputeHash([Text.Encoding]::UTF8.GetBytes($taskPath.ToLowerInvariant())))).Replace('-','').Substring(0,16)}finally{$taskHash.Dispose()}
        $taskTargets+=[pscustomobject]@{Name='Hunger-External-Out-'+$taskId;Program=$taskPath}
    }
    [pscustomobject]@{Root=$taskRoot;Targets=$taskTargets;Group=$script:HungerEgressGroup;
        RemoteAddress=@('0.0.0.0-126.255.255.255','128.0.0.0-255.255.255.255','::2-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff')}
}

function Read-HungerEgressRule {
    param($Plan,$Target,[string]$Store='ActiveStore')
    try{$taskRules=@(Get-NetFirewallRule -Name $Target.Name -PolicyStore $Store -ErrorAction Stop)}
    catch{
        if($_.FullyQualifiedErrorId -like 'CmdletizationQuery_NotFound*'){return $null}
        throw
    }
    if($taskRules.Count -eq 0 -or ($taskRules.Count -eq 1 -and $null -eq $taskRules[0])){return $null}
    if($taskRules.Count -ne 1){throw 'Ambiguous HUNGER firewall rule.'}
    $taskRule=$taskRules[0]
    $taskApp=$taskRule|Get-NetFirewallApplicationFilter -ErrorAction Stop
    $taskAddress=$taskRule|Get-NetFirewallAddressFilter -ErrorAction Stop
    $taskPort=$taskRule|Get-NetFirewallPortFilter -ErrorAction Stop
    $taskInterface=$taskRule|Get-NetFirewallInterfaceFilter -ErrorAction Stop
    $taskType=$taskRule|Get-NetFirewallInterfaceTypeFilter -ErrorAction Stop
    $taskService=$taskRule|Get-NetFirewallServiceFilter -ErrorAction Stop
    if($taskRule.Group -ne $Plan.Group -or $taskApp.Program -ine $Target.Program -or
       [string]$taskRule.Direction -ne 'Outbound' -or [string]$taskRule.Action -ne 'Block' -or
       [string]$taskRule.Enabled -ne 'True' -or [string]$taskRule.Profile -ne 'Any' -or
       [string]$taskPort.Protocol -ne 'Any' -or [string]$taskPort.LocalPort -ne 'Any' -or
       [string]$taskPort.RemotePort -ne 'Any' -or [string]$taskAddress.LocalAddress -ne 'Any' -or
       [string]$taskInterface.InterfaceAlias -ne 'Any' -or [string]$taskType.InterfaceType -ne 'Any' -or
       [string]$taskService.Service -ne 'Any' -or
       @(Compare-Object @($taskAddress.RemoteAddress|Sort-Object) @($Plan.RemoteAddress|Sort-Object)).Count -ne 0){
        throw ('HUNGER firewall rule was changed; refusing to overwrite it: '+$Target.Name)
    }
    return $taskRule
}

function Assert-HungerEgressPolicy {
    $taskProfiles=@(Get-NetFirewallProfile -PolicyStore ActiveStore -ErrorAction Stop)
    if($taskProfiles.Count -ne 3 -or @($taskProfiles|Where-Object {
        [string]$_.Enabled -ne 'True' -or [string]$_.AllowLocalFirewallRules -eq 'False'
    }).Count){throw 'Windows Firewall cannot enforce the HUNGER rules. Global firewall settings were not changed.'}
    foreach($taskService in @('BFE','MpsSvc')){
        if((Get-Service -Name $taskService -ErrorAction Stop).Status -ne 'Running'){
            throw 'Windows Firewall service is not running. No service settings were changed.'
        }
    }
}

function Test-HungerEgressReady {
    param($Plan)
    Assert-HungerEgressPolicy
    foreach($taskTarget in $Plan.Targets){
        if($null -eq (Read-HungerEgressRule $Plan $taskTarget)){return $false}
    }
    return $true
}

function Test-HungerEgressAdmin {
    $taskIdentity=[Security.Principal.WindowsIdentity]::GetCurrent()
    try{return ([Security.Principal.WindowsPrincipal]::new($taskIdentity)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)}
    finally{$taskIdentity.Dispose()}
}

function Install-HungerEgress {
    param($Plan)
    if(-not(Test-HungerEgressAdmin)){throw 'Only the firewall installer requires administrator rights.'}
    Assert-HungerEgressPolicy
    # Validate all existing rules before creating any. Never overwrite them.
    $taskMissing=@($Plan.Targets|Where-Object {$null -eq (Read-HungerEgressRule $Plan $_ 'PersistentStore')})
    $taskCreated=@()
    try{
        foreach($taskTarget in $taskMissing){
            $null=New-NetFirewallRule -Name $taskTarget.Name -DisplayName ('HUNGER: block external outbound / '+$taskTarget.Name) `
                -Group $Plan.Group -Description 'Game-only external egress block. Loopback to the Steam helper is preserved.' `
                -PolicyStore PersistentStore -Program $taskTarget.Program -Direction Outbound -Action Block -Enabled True `
                -Profile Any -Protocol Any -LocalAddress Any -RemoteAddress $Plan.RemoteAddress -LocalPort Any -RemotePort Any -ErrorAction Stop
            $taskCreated+=$taskTarget
            if($null -eq (Read-HungerEgressRule $Plan $taskTarget)){throw 'HUNGER firewall rule is absent from effective policy.'}
        }
        if(-not(Test-HungerEgressReady $Plan)){throw 'HUNGER firewall verification failed.'}
    }catch{
        $taskFailure=$_
        # Remove only rules created by this attempt; preserve previous rules.
        foreach($taskTarget in $taskCreated){
            $taskRule=Get-NetFirewallRule -Name $taskTarget.Name -PolicyStore PersistentStore -ErrorAction Stop
            $taskApp=$taskRule|Get-NetFirewallApplicationFilter -ErrorAction Stop
            if($taskRule.Group -ne $Plan.Group -or $taskApp.Program -ine $taskTarget.Program){throw 'Rollback refused a foreign firewall rule.'}
            Remove-NetFirewallRule -Name $taskTarget.Name -PolicyStore PersistentStore -ErrorAction Stop
        }
        throw $taskFailure
    }
}

function Ensure-HungerEgress {
    param($Plan)
    try{if(Test-HungerEgressReady $Plan){return}}catch{
        # A normal user may lack read access. The installer revalidates the
        # complete policy with elevation, never assumes a marker file is proof.
    }
    if(Test-HungerEgressAdmin){Install-HungerEgress $Plan;return}
    $taskShell=Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    try{
        $taskInstaller=Start-Process -FilePath $taskShell -Verb RunAs -WindowStyle Hidden -Wait -PassThru `
            -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-File',('"'+$script:HungerEgressFile+'"'),'-Mode','Install') -ErrorAction Stop
    }catch{throw ('Windows did not approve the HUNGER firewall installation. The game was not started. '+$_.Exception.Message)}
    if($taskInstaller.ExitCode -ne 0){throw 'HUNGER firewall installation failed. The game was not started.'}
    if(-not(Test-HungerEgressReady $Plan)){throw 'HUNGER firewall protection is not active. The game was not started.'}
}

function Remove-HungerEgress {
    param($Plan)
    if(-not(Test-HungerEgressAdmin)){throw 'Run firewall removal as administrator.'}
    $taskOwned=@($Plan.Targets|Where-Object {$null -ne (Read-HungerEgressRule $Plan $_ 'PersistentStore')})
    foreach($taskTarget in $taskOwned){Remove-NetFirewallRule -Name $taskTarget.Name -PolicyStore PersistentStore -ErrorAction Stop}
}

if($MyInvocation.InvocationName -ne '.'){
    try{
        $taskPlan=Get-HungerEgressPlan
        switch($Mode){
            'Plan' {$taskPlan|ConvertTo-Json -Depth 5}
            'Status' {[pscustomobject]@{Ready=(Test-HungerEgressReady $taskPlan);Targets=$taskPlan.Targets}|ConvertTo-Json -Depth 5}
            'Ensure' {Ensure-HungerEgress $taskPlan}
            'Install' {Install-HungerEgress $taskPlan}
            'Remove' {Remove-HungerEgress $taskPlan}
        }
        exit 0
    }catch{Write-Error -Message $_.Exception.Message -ErrorAction Continue;exit 1}
}
