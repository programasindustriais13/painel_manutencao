$ErrorActionPreference = 'Stop'
$ProjectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
Set-Location -LiteralPath $ProjectRoot
$LogDirectory = Join-Path $ProjectRoot 'logs'
New-Item -ItemType Directory -Path $LogDirectory -Force | Out-Null
$TaskLog = Join-Path $LogDirectory ('whatsapp_producao_turno_' + (Get-Date -Format 'yyyy-MM-dd') + '.log')
try {
    $PythonExec = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
    $Output = & $PythonExec manage.py enviar_relatorio_producao_turno 2>&1
    $ResultCode = $LASTEXITCODE
    $TextOutput = $Output -join [Environment]::NewLine
    if ($TextOutput -notmatch '^(fora_do_horario|desabilitado|ja_processado):') {
        Add-Content -LiteralPath $TaskLog -Encoding UTF8 -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ' + $TextOutput)
    }
    exit $ResultCode
} catch {
    Add-Content -LiteralPath $TaskLog -Encoding UTF8 -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ERRO: ' + $_.Exception.Message)
    exit 1
}
