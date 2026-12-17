@echo off
setlocal
REM ==========================================================================
REM  Connect this folder to the private GitHub repository (run ONCE).
REM  Afterwards use push_to_github.bat to save your changes to GitHub.
REM  Needs Git for Windows: https://git-scm.com/download/win
REM ==========================================================================
cd /d "%~dp0"
set REPO_URL=https://github.com/Mau134/nolima-accounting-app.git
where git >nul 2>nul || (echo Git is not installed. Install it from https://git-scm.com/download/win and run this again. & pause & exit /b 1)
if exist .git (echo This folder is already connected to GitHub. & git status -sb & pause & exit /b 0)

echo Connecting this folder to %REPO_URL% ...
git init -q || (pause & exit /b 1)
git config core.autocrlf false
git remote add origin %REPO_URL%
git fetch origin || (echo Could not reach GitHub. Check you are online and signed in, then run this again. & rmdir /s /q .git & pause & exit /b 1)
git symbolic-ref HEAD refs/heads/main
REM take GitHub's history without touching any file in this folder
git reset -q origin/main
git branch -q --set-upstream-to=origin/main main
git config user.name >nul 2>nul || git config user.name "Maurice"
git config user.email >nul 2>nul || git config user.email "molande.mau@gmail.com"

echo.
echo  CONNECTED. Files that differ from GitHub (none is normal):
git status --short
echo.
echo  From now on, double-click push_to_github.bat to save your changes to GitHub.
pause
