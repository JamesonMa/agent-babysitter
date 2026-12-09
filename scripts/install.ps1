param(
    [switch]$Claude
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot

$PyCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $PyCmd) { $PyCmd = Get-Command python3 -ErrorAction SilentlyContinue }
$PythonExe = if ($PyCmd) { $PyCmd.Source } else { 'python' }

function Copy-PluginTree([string]$TargetDir) {
    New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null
    $exclude = @('.git', 'state', '__pycache__', 'node_modules')
    Get-ChildItem -LiteralPath $RepoRoot -Force | Where-Object {
        $exclude -notcontains $_.Name
    } | ForEach-Object {
        $dest = Join-Path $TargetDir $_.Name
        if ($_.PSIsContainer) {
            if (Test-Path $dest) { Remove-Item -Recurse -Force $dest }
            Copy-Item -LiteralPath $_.FullName -Destination $dest -Recurse -Force
            Get-ChildItem -LiteralPath $dest -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue |
                Remove-Item -Recurse -Force
        } else {
            Copy-Item -LiteralPath $_.FullName -Destination $dest -Force
        }
    }
}

$GeminiDest = Join-Path $HOME '.gemini\config\plugins\agent-babysitter'
Copy-PluginTree $GeminiDest

$McpPath = Join-Path $GeminiDest 'mcp_config.json'
$ServerScript = Join-Path $GeminiDest 'server\babysitter_mcp.py'
$McpObj = @{
    mcpServers = @{
        'agent-babysitter' = @{
            command = $PythonExe
            args    = @($ServerScript)
            env     = @{
                PYTHONIOENCODING = 'utf-8'
                PYTHONUNBUFFERED = '1'
            }
        }
    }
}
$McpObj | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $McpPath -Encoding UTF8
Write-Host "Installed Antigravity plugin to $GeminiDest"

if ($Claude) {
    $ClaudeDest = Join-Path $HOME '.claude\skills\agent-babysitter'
    Copy-PluginTree $ClaudeDest
    $ClaudeMcpPath = Join-Path $ClaudeDest '.mcp.json'
    $ClaudeObj = @{
        mcpServers = @{
            'agent-babysitter' = @{
                command = $PythonExe
                args    = @('${CLAUDE_PLUGIN_ROOT}/server/babysitter_mcp.py')
                env     = @{
                    PYTHONIOENCODING = 'utf-8'
                    PYTHONUNBUFFERED = '1'
                }
            }
        }
    }
    $ClaudeObj | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $ClaudeMcpPath -Encoding UTF8
    Write-Host "Installed Claude Code plugin to $ClaudeDest"
}
