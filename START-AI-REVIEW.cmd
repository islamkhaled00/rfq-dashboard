@echo off
setlocal
cd /d "%~dp0"
if not defined RFQ_AI_DATA for %%I in ("%~dp0..\rfq-ai-private") do set "RFQ_AI_DATA=%%~fI"
if not defined RFQ_PYTHON if exist "%RFQ_AI_DATA%\python-path.txt" set /p "RFQ_PYTHON="<"%RFQ_AI_DATA%\python-path.txt"
if not defined RFQ_PYTHON set "RFQ_PYTHON=python"
"%RFQ_PYTHON%" -c "import importlib.metadata as m; import starlette, uvicorn; assert m.version('mcp') == '2.3.0'" 2>nul
if errorlevel 1 (
  echo A Python environment with ai_bridge/requirements.txt is required.
  echo Set RFQ_PYTHON to that python.exe. Nothing was installed automatically.
  pause
  exit /b 1
)
echo Local MCP review service only. No external tunnel or platform publishing.
echo Keep START-PREVIEW.cmd running on port 8788.
echo After startup, open your private owner-access.html file from:
echo %RFQ_AI_DATA%
"%RFQ_PYTHON%" -m ai_bridge --port 8791 --data-dir "%RFQ_AI_DATA%" --ui-origin http://127.0.0.1:8788
pause
