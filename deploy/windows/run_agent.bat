@echo off
REM One Fox-Forex step on the MT5 demo account. Called every hour by the
REM Windows Task Scheduler (see register_task.ps1). Output -> state\task.log
cd /d "%~dp0\..\.."
if not exist state mkdir state
py -3 -m foxforex.cli --config config\mt5_demo.toml run >> state\task.log 2>&1
