#Requires -Version 5.1
$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$InteropDll = Join-Path $Root "Interop.UIAutomationClient.dll"
$CsFile = Join-Path $Root "win_uia_helper.cs"
$OutExe = Join-Path $Root "gemini-uia-helper.exe"
$CscExe = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$UiaCore = Join-Path $env:WINDIR "System32\UIAutomationCore.dll"

if (-not (Test-Path $CscExe)) {
    throw "Missing .NET Framework C# compiler: $CscExe"
}
if (-not (Test-Path $UiaCore)) {
    throw "Missing system UIAutomationCore.dll: $UiaCore"
}

Write-Host "[1/2] Generating Interop.UIAutomationClient.dll from system UIAutomationCore.dll..."
Add-Type -TypeDefinition @"
using System;
using System.IO;
using System.Reflection;
using System.Reflection.Emit;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;

public class GeminiDockTlbGen : ITypeLibImporterNotifySink {
  [DllImport("oleaut32.dll", CharSet = CharSet.Unicode)]
  static extern int LoadTypeLib(string szFile, out ITypeLib pptlib);

  public static void Generate(string tlbPath, string outDll) {
    ITypeLib tlib;
    int hr = LoadTypeLib(tlbPath, out tlib);
    if (hr != 0) throw new COMException("LoadTypeLib failed", hr);
    var conv = new TypeLibConverter();
    var asm = conv.ConvertTypeLibToAssembly(tlib, outDll, TypeLibImporterFlags.None, new GeminiDockTlbGen(), null, null, "UIAutomationClient", null);
    asm.Save(Path.GetFileName(outDll));
  }
  public void ReportEvent(ImporterEventKind eventKind, int eventCode, string eventMsg) {}
  public Assembly ResolveRef(object typeLib) { return null; }
}
"@

Push-Location $Root
try {
    if (Test-Path $InteropDll) { Remove-Item -Force $InteropDll }
    [GeminiDockTlbGen]::Generate($UiaCore, $InteropDll)
} finally {
    Pop-Location
}

Write-Host "[2/2] Compiling native gemini-uia-helper.exe (CUIAutomation8 / AutoSetFocus=0)..."
& $CscExe /nologo /optimize+ /target:exe /out:$OutExe /r:$InteropDll $CsFile
if ($LASTEXITCODE -ne 0) {
    throw "csc.exe compilation failed with exit code $LASTEXITCODE"
}

Write-Host "Build succeeded: $OutExe"
