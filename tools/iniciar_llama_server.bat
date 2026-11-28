@echo off
setlocal
set "LLAMA_ARG_CTX_SIZE=131072"
set "LLAMA_ARG_N_PARALLEL=1"
set "LLAMA_ARG_PORT=8090"
llama-server.exe %*
exit /b %errorlevel%
