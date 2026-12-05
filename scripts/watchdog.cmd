@echo off
setlocal
cd /d C:\devin\kasugai_devin
python -m task_queue watch-loop --interval 60
