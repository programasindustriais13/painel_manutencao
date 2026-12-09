@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\instalar_relatorio_producao_turno.ps1"
set "INSTALL_RESULT=%ERRORLEVEL%"
if not "%INSTALL_RESULT%"=="0" (
    echo Nao foi possivel instalar. Confira a mensagem acima e logs\instalacao_relatorio_producao_turno.log.
) else (
    echo Instalacao concluida. Configure os destinatarios e habilite o relatorio no administrador.
)
pause
exit /b %INSTALL_RESULT%
