param([switch]$Elevated)
$ErrorActionPreference = 'Stop'
$ProjectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$ExpectedRoot = 'C:\03_PYTHON\11_Painel Manutencao\painel_manutencao'

try {
    if ($ProjectRoot.TrimEnd('\') -ine $ExpectedRoot) {
        throw "Execute este instalador apenas no servidor, na pasta $ExpectedRoot. Nenhuma tarefa foi criada."
    }
    $LogDirectory = Join-Path $ProjectRoot 'logs'
    New-Item -ItemType Directory -Path $LogDirectory -Force | Out-Null
    $InstallLog = Join-Path $LogDirectory 'instalacao_relatorio_producao_turno.log'
    $Identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $Principal = New-Object Security.Principal.WindowsPrincipal($Identity)
    if (-not $Principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        if ($Elevated) { throw 'Execute com uma conta administradora do servidor.' }
        $Child = Start-Process -FilePath 'powershell.exe' -Verb RunAs -WindowStyle Hidden -Wait -PassThru -ArgumentList @(
            '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"' + $PSCommandPath + '"'), '-Elevated'
        )
        if (Test-Path -LiteralPath $InstallLog) { Get-Content -LiteralPath $InstallLog }
        exit $Child.ExitCode
    }

    Start-Transcript -Path $InstallLog -Force | Out-Null
    Set-Location -LiteralPath $ProjectRoot
    $PythonExec = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $PythonExec)) { throw 'Ambiente .venv não encontrado. Execute o deploy primeiro.' }
    if (-not (Test-Path -LiteralPath (Join-Path $ProjectRoot '.env'))) { throw 'Arquivo .env não encontrado.' }
    & $PythonExec manage.py check
    if ($LASTEXITCODE -ne 0) { throw 'Falha na verificação do Django.' }
    & $PythonExec manage.py migrate --check --noinput
    if ($LASTEXITCODE -ne 0) { throw 'Existem migrações pendentes. Execute o deploy primeiro.' }
    & $PythonExec manage.py enviar_relatorio_producao_turno --verificar-instalacao
    if ($LASTEXITCODE -ne 0) { throw 'Confira DEBUG e WHATSAPP_DRY_RUN no .env.' }

    $TaskName = 'Painel Manutencao - WhatsApp Producao Turno'
    $Runner = Join-Path $ProjectRoot 'scripts\executar_relatorio_producao_turno.ps1'
    $Action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -WorkingDirectory $ProjectRoot -Argument (
        '-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + $Runner + '"'
    )
    $Trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 1)
    $TaskPrincipal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    $TaskSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Principal $TaskPrincipal -Settings $TaskSettings -Description 'Verifica a cada minuto os relatórios de produção de fim de turno.' -Force | Out-Null
    Write-Host "Tarefa cadastrada: $TaskName"
    Write-Host 'Habilite e selecione os destinatários no administrador do Django.'
    Stop-Transcript | Out-Null
    exit 0
} catch {
    Write-Host ('ERRO: ' + $_.Exception.Message)
    if ($Elevated) { Stop-Transcript -ErrorAction SilentlyContinue | Out-Null }
    exit 1
}
