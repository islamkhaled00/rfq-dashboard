@echo off
cd /d "%~dp0"
echo RFQ Desk prototype - http://127.0.0.1:8788/rfq
echo Synthetic data only. No platform connection or real mail.
python tools\serve-preview.py
pause
