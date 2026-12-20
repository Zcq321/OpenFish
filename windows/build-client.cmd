@echo off
setlocal
pushd "%~dp0.."
set "fx=%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319"
"%fx%\csc.exe" /nologo /codepage:65001 /target:winexe /platform:x64 /optimize+ /out:OpenFish.exe /r:"%fx%\WPF\WindowsBase.dll" /r:"%fx%\WPF\PresentationCore.dll" /r:"%fx%\WPF\PresentationFramework.dll" /r:System.Xaml.dll /r:System.Net.Http.dll /r:System.Web.Extensions.dll windows\Client.cs windows\Chat.cs windows\Agent.cs
set "result=%ERRORLEVEL%"
popd
exit /b %result%
