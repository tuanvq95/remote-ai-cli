# Builds .venv\Scripts\ai-server-manager.exe, which opens the manager window.
# Docks such as Smooth show the icon of the program, and for pythonw.exe that is
# the Python logo. This program has our icon and runs the Python of .venv inside
# itself. Needs nothing to install: the C# compiler is part of Windows.

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$target = Join-Path $Root ".venv\Scripts\ai-server-manager.exe"
$icon = Join-Path $Root "src\remote_ai_cli\manager.ico"

$source = @'
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;

[assembly: AssemblyTitle("Qu\u1EA3n l\u00FD AI Server")]
[assembly: AssemblyProduct("Qu\u1EA3n l\u00FD AI Server")]

public static class Program
{
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    static extern IntPtr LoadLibraryExW(string path, IntPtr reserved, uint flags);
    [DllImport("kernel32.dll", CharSet = CharSet.Ansi)]
    static extern IntPtr GetProcAddress(IntPtr module, string name);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    delegate int PyMain(int count, IntPtr arguments);

    const uint LOAD_WITH_ALTERED_SEARCH_PATH = 8;

    [STAThread] // the folder dialog needs it
    static int Main()
    {
        string exe = Assembly.GetExecutingAssembly().Location;
        string folder = Path.GetDirectoryName(exe);
        IntPtr main = FindPython(Path.Combine(Path.GetDirectoryName(folder), "pyvenv.cfg"));
        if (main == IntPtr.Zero)
        {
            // The same window, only with the icon of Python.
            var start = new ProcessStartInfo(Path.Combine(folder, "pythonw.exe"), "-m remote_ai_cli.manager_window");
            start.UseShellExecute = false;
            Process.Start(start);
            return 0;
        }
        string[] words = { exe, "-m", "remote_ai_cli.manager_window" };
        IntPtr arguments = Marshal.AllocHGlobal(IntPtr.Size * (words.Length + 1));
        for (int i = 0; i < words.Length; i++)
            Marshal.WriteIntPtr(arguments, i * IntPtr.Size, Marshal.StringToHGlobalUni(words[i]));
        Marshal.WriteIntPtr(arguments, words.Length * IntPtr.Size, IntPtr.Zero);
        var run = (PyMain)Marshal.GetDelegateForFunctionPointer(main, typeof(PyMain));
        return run(words.Length, arguments);
    }

    // Read each time, so a newer Python in the same place keeps working.
    static IntPtr FindPython(string config)
    {
        string home = "", version = "";
        foreach (string line in File.ReadAllLines(config))
        {
            string[] pair = line.Split(new[] { '=' }, 2);
            if (pair.Length < 2) continue;
            if (pair[0].Trim() == "home") home = pair[1].Trim();
            if (pair[0].Trim() == "version") version = pair[1].Trim();
        }
        string[] numbers = version.Split('.');
        if (home == "" || numbers.Length < 2) return IntPtr.Zero;
        string dll = Path.Combine(home, "python" + numbers[0] + numbers[1] + ".dll");
        IntPtr module = LoadLibraryExW(dll, IntPtr.Zero, LOAD_WITH_ALTERED_SEARCH_PATH);
        return module == IntPtr.Zero ? IntPtr.Zero : GetProcAddress(module, "Py_Main");
    }
}
'@

# Without it, message boxes get the look of Windows 95.
$manifest = @'
<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3"><security><requestedPrivileges>
    <requestedExecutionLevel level="asInvoker" uiAccess="false"/>
  </requestedPrivileges></security></trustInfo>
  <compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1"><application>
    <supportedOS Id="{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}"/>
  </application></compatibility>
  <dependency><dependentAssembly>
    <assemblyIdentity type="win32" name="Microsoft.Windows.Common-Controls" version="6.0.0.0"
      processorArchitecture="*" publicKeyToken="6595b64144ccf1df" language="*"/>
  </dependentAssembly></dependency>
</assembly>
'@

$work = Join-Path ([IO.Path]::GetTempPath()) ("rai-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory $work | Out-Null
try {
    $manifestFile = Join-Path $work "app.manifest"
    $built = Join-Path $work "ai-server-manager.exe"
    [IO.File]::WriteAllText($manifestFile, $manifest)
    $options = New-Object CodeDom.Compiler.CompilerParameters
    $options.GenerateExecutable = $true
    $options.OutputAssembly = $built
    $options.CompilerOptions = "/target:winexe /optimize /win32icon:`"$icon`" /win32manifest:`"$manifestFile`""
    [void]$options.ReferencedAssemblies.Add("System.dll")
    Add-Type -TypeDefinition $source -CompilerParameters $options
    # Replaced only once it is complete. Fails while the window is open.
    Copy-Item -LiteralPath $built -Destination $target -Force
} finally {
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
