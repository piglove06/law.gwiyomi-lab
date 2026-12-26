@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem ------------------------------------------------------------
rem  llm_start.bat - start llama-server (local LLM) if it is not running.
rem  Called by start.bat and by ai_client.restart_local_llm (auto restart).
rem  The only place for LLM settings. History: CHANGELOG.md, notes: CODE_NOTES.md
rem ------------------------------------------------------------
rem  LLM_PROFILE: q36 = Qwen3.6 (fast setting) / q4 = Qwen4 / old = Qwen3.6 with the old llama.cpp (before 2026-12-26)
set "LLM_PROFILE=q36"

rem  --slot-save-path must stay relative: an absolute path with Korean letters stops llama-server from starting.
set "LLAMA_COMMON=--no-mmproj -np 1 -c 32768 -ctk q8_0 -ctv q8_0 -fa on -t 6 --jinja --slot-save-path _cache\slots --port 8080 -fit off -ngl 99"
set "NEW_DIR=C:\llama\qwen4\bin"
set "M36="
rem  Use the already downloaded file (-m): the new build could download the model again with -hf.
for /d %%d in ("%USERPROFILE%\.cache\huggingface\hub\models--unsloth--Qwen3.6-35B-A3B-GGUF\snapshots\*") do if exist "%%d\Qwen3.6-35B-A3B-UD-Q4_K_M.gguf" set "M36=%%d\Qwen3.6-35B-A3B-UD-Q4_K_M.gguf"
set "M4=C:\llama\qwen4\model\Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf"
if not exist "%NEW_DIR%\llama-server.exe" set "LLM_PROFILE=old"
if "%LLM_PROFILE%"=="q36" if not defined M36 set "LLM_PROFILE=old"
if "%LLM_PROFILE%"=="q4" if not exist "%M4%" set "LLM_PROFILE=old"

rem  old: 19 questions, 150 s per question.
set "LLAMA_DIR=C:\llama"
set "LLAMA_MODEL=unsloth/Qwen3.6-35B-A3B-GGUF:Q4_K_M"
set "LLAMA_ARGS=-hf %LLAMA_MODEL% -lm none %LLAMA_COMMON% --cache-ram 2048 -ncmoe 26"
if not "%LLM_PROFILE%"=="old" set "LLAMA_DIR=%NEW_DIR%"

rem  q36: 61-65 s per question. VRAM 10.3 GB, about 4 GB RAM stays free.
rem    -ub 8192: CPU-side experts go to the GPU once per 8192 tokens instead of every 512 (reading 830 -> 3300 tok/s).
rem    --moe-cache-mib: keeps the most used experts in VRAM (writing 57 -> 80 tok/s).
if "%LLM_PROFILE%"=="q36" set "LLAMA_MODEL=Qwen3.6-35B-A3B Q4_K_M"
if "%LLM_PROFILE%"=="q36" set "LLAMA_ARGS=-m %M36% -lm none %LLAMA_COMMON% --cache-ram 0 -ub 8192 -b 8192 -ncmoe 99 --moe-cache-mib 5300"

rem  q4: n-gram table stays on disk (lazy mmap), draft-mtp = writes 2 tokens ahead.
rem    Keep VRAM under 11 GB: with 11.7 GB llama-server stopped with "CUDA error: device not ready".
if "%LLM_PROFILE%"=="q4" set "LLAMA_MODEL=Qwen4-35B-A3B Q4_K_M"
if "%LLM_PROFILE%"=="q4" set "LLAMA_ARGS=-m %M4% --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU --reasoning off %LLAMA_COMMON% --cache-ram 0 -ub 4096 -b 4096 -ncmoe 35 --moe-cache-mib 1800 --moe-cache-cpu-share 0.95 --spec-type draft-mtp --spec-draft-n-max 2"
set "PY=.venv\Scripts\python.exe"
rem  Pinned host RAM for CPU-side experts (~13 GB) fails with "CUDA error: out of memory" on this PC.
set "GGML_CUDA_NO_PINNED=1"

rem  Port 8080 opens only after the model is loaded (~1-3 min), so check the process too.
set "LLM_UP="
netstat -ano | findstr /r /c:":8080 .*LISTENING" >nul && set "LLM_UP=1"
tasklist /FI "IMAGENAME eq llama-server.exe" 2>nul | find /i "llama-server.exe" >nul && set "LLM_UP=1"
if defined LLM_UP (
  echo [LLM] llama-server already running or loading - skip
  exit /b 0
)
if not exist "%LLAMA_DIR%\llama-server.exe" (
  echo [LLM] [ERROR] %LLAMA_DIR%\llama-server.exe not found - AI answers will fail
  exit /b 1
)
echo [LLM] starting llama-server ^(%LLAMA_MODEL%^) ...
rem  llm_loop.bat restarts llama-server if it exits (crash, out of memory).
start "lawfinder-llm" /min cmd /k call llm_loop.bat
exit /b 0
