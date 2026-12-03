@echo off
rem V0.1.4 A4 launcher wrapper: the benchmark runner calls this file as ``runner.cliPath``.
rem All arguments are forwarded verbatim to the Python launcher, which moves any ``--patch``
rem overlay ahead of ``--profile`` (the only placement the shipped CLI accepts), keeps the child
rem stdout UTF-8 safe, and inherits the caller's working directory so per-task workspaces hold.
"E:\Anaconda\python.exe" "E:\Calculations\AI4S_ML_Studys\Phobol\dsh-plugin-chemdata\scripts\benchmark\v014-autonomous-dsh-launcher.py" %*
exit /b %ERRORLEVEL%
