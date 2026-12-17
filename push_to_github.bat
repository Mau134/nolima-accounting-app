@echo off
setlocal
REM ==========================================================================
REM  Save your code changes to the private GitHub repository.
REM  (Customer updates are still published with release_update.bat.)
REM ==========================================================================
cd /d "%~dp0"
where git >nul 2>nul || (echo Git is not installed. Install it from https://git-scm.com/download/win & pause & exit /b 1)
if not exist .git (echo Run connect_github.bat first. & pause & exit /b 1)

git add -A
git diff --cached --quiet && (echo Nothing new to save. Getting the latest from GitHub... & git pull --ff-only & pause & exit /b 0)
echo Changes to save:
git status --short
echo.
set MSG=
set /p MSG=Describe what you changed (e.g. Fix VAT on receipts): 
if "%MSG%"=="" set MSG=Update
git commit -q -m "%MSG%" || (pause & exit /b 1)
git pull -q --rebase origin main || (echo. & echo GitHub has changes that clash with yours. Nothing was lost - ask for help before continuing. & pause & exit /b 1)
git push -q origin main || (echo. & echo Push failed. Check you are online and signed in to GitHub. & pause & exit /b 1)
echo.
echo  SAVED TO GITHUB.
pause
