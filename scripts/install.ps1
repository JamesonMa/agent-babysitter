$ErrorActionPreference = 'Stop'
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path

$PyCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $PyCmd) { $PyCmd = Get-Command python3 -ErrorAction SilentlyContinue }
$PythonExe = if ($PyCmd) { $PyCmd.Source } else { 'python' }

# Accept PowerShell-style switches (-Claude, -All, -Agent, -Doctor, -DryRun)
# and forward them as GNU-style flags to install_agents.py.
$mapped = @()
foreach ($arg in $args) {
    if ($arg -is [string] -and $arg.StartsWith('-') -and -not $arg.StartsWith('--')) {
        $name = $arg.Substring(1)
        switch ($name) {
            'Claude' { $mapped += '--claude' }
            'All' { $mapped += '--all' }
            'Agent' { $mapped += '--agent' }
            'Doctor' { $mapped += '--doctor' }
            'DryRun' { $mapped += '--dry-run' }
            'List' { $mapped += '--list' }
            'Python' { $mapped += '--python' }
            'Home' { $mapped += '--home' }
            default {
                $kebab = ($name -creplace '([a-z0-9])([A-Z])', '$1-$2').ToLower()
                $mapped += ('--' + $kebab)
            }
        }
    } else {
        $mapped += $arg
    }
}

& $PythonExe (Join-Path $scriptDir 'install_agents.py') @mapped
exit $LASTEXITCODE
