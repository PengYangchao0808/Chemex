@echo off
rem V0.1.3 A4 launcher wrapper: the benchmark runner calls this file as ``runner.cliPath``.
rem All arguments are forwarded verbatim to the Python launcher, which moves any ``--patch``
rem overlay ahead of ``--profile`` (the only placement the shipped CLI accepts) and keeps the
rem child stdout UTF-8 safe.  See scripts/benchmark/v013-autonomous-dsh-launcher.py.
"E:\Anaconda\python.exe" "E:\Calculations\AI4S_ML_Studys\Phobol\dsh-plugin-chemdata\scripts\benchmark\v013-autonomous-dsh-launcher.py" %*
exit /b %ERRORLEVEL%
