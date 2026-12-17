@echo off
chcp 65001 >nul
echo 注册 Windows 定时任务：CoalByte 每天 09:00 自动做任务 + 续期
schtasks /Create /TN "CoalByteAutoRenew" /TR "\"%~dp0run_local.bat\"" /SC DAILY /ST 09:00 /F
if %ERRORLEVEL%==0 (
  echo.
  echo [OK] 已注册。查看：schtasks /Query /TN "CoalByteAutoRenew" /V /FO LIST
  echo 立即测试：schtasks /Run /TN "CoalByteAutoRenew"
  echo 删除任务：schtasks /Delete /TN "CoalByteAutoRenew" /F
) else (
  echo [FAIL] 注册失败，请用管理员身份运行本文件
)
pause
