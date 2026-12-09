using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;

/// <summary>
/// 콘솔 없는 실행 파일. 프로젝트 폴더의 main_gui.py 를 pythonw.exe 로 띄운 뒤 바로 종료한다.
/// 터미널 창을 열거나 남겨 두지 않는다.
/// </summary>
internal static class Program
{
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int MessageBox(IntPtr hWnd, string text, string caption, uint type);

    private const uint MbIconError = 0x00000010;

    private static int Main()
    {
        string baseDir = AppDomain.CurrentDomain.BaseDirectory;
        if (baseDir.EndsWith("\\") || baseDir.EndsWith("/"))
        {
            baseDir = baseDir.Substring(0, baseDir.Length - 1);
        }

        string script = Path.Combine(baseDir, "main_gui.py");
        if (!File.Exists(script))
        {
            ShowError("main_gui.py \uB97C \uCC3E\uC744 \uC218 \uC5C6\uC2B5\uB2C8\uB2E4.\n\n" + script);
            return 1;
        }

        string pythonw = FindPythonw(baseDir);
        if (string.IsNullOrEmpty(pythonw))
        {
            ShowError(
                "pythonw.exe \uB97C \uCC3E\uC744 \uC218 \uC5C6\uC2B5\uB2C8\uB2E4.\n"
                + "Python 3.11 \uC774\uC0C1\uC744 \uC124\uCE58\uD55C \uB4A4 \uB2E4\uC2DC \uC2E4\uD589\uD558\uC138\uC694."
            );
            return 1;
        }

        try
        {
            var psi = new ProcessStartInfo();
            psi.FileName = pythonw;
            psi.Arguments = "\"" + script.Replace("\"", "\\\"") + "\"";
            psi.WorkingDirectory = baseDir;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            Process.Start(psi);
        }
        catch (Exception ex)
        {
            ShowError("\uC2E4\uD589\uC5D0 \uC2E4\uD328\uD588\uC2B5\uB2C8\uB2E4.\n\n" + ex.Message);
            return 1;
        }

        return 0;
    }

    private static void ShowError(string text)
    {
        MessageBox(IntPtr.Zero, text, "Bitget", MbIconError);
    }

    private static string FindPythonw(string baseDir)
    {
        string[] relative = new string[]
        {
            ".venv\\Scripts\\pythonw.exe",
            "venv\\Scripts\\pythonw.exe"
        };
        for (int i = 0; i < relative.Length; i++)
        {
            string candidate = Path.Combine(baseDir, relative[i]);
            if (IsRealPythonw(candidate))
            {
                return candidate;
            }
        }

        string fromPath = FindOnPath();
        if (!string.IsNullOrEmpty(fromPath))
        {
            return fromPath;
        }

        return QueryPyLauncher();
    }

    private static string FindOnPath()
    {
        string pathEnv = Environment.GetEnvironmentVariable("PATH");
        if (string.IsNullOrEmpty(pathEnv))
        {
            return null;
        }

        string[] dirs = pathEnv.Split(';');
        for (int i = 0; i < dirs.Length; i++)
        {
            string dir = dirs[i].Trim();
            if (dir.Length == 0)
            {
                continue;
            }

            string candidate;
            try
            {
                candidate = Path.Combine(dir, "pythonw.exe");
            }
            catch (ArgumentException)
            {
                continue;
            }

            if (IsRealPythonw(candidate))
            {
                return candidate;
            }
        }

        return null;
    }

    private static string QueryPyLauncher()
    {
        string py = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.Windows),
            "py.exe"
        );
        if (!File.Exists(py))
        {
            return null;
        }

        var psi = new ProcessStartInfo();
        psi.FileName = py;
        psi.Arguments = "-3 -c \"import pathlib,sys; print(pathlib.Path(sys.executable).with_name('pythonw.exe'))\"";
        psi.UseShellExecute = false;
        psi.CreateNoWindow = true;
        psi.RedirectStandardOutput = true;
        psi.RedirectStandardError = true;

        try
        {
            using (Process process = Process.Start(psi))
            {
                string output = process.StandardOutput.ReadToEnd().Trim();
                process.StandardError.ReadToEnd();
                if (!process.WaitForExit(8000))
                {
                    try
                    {
                        process.Kill();
                    }
                    catch (Exception)
                    {
                    }
                    return null;
                }

                if (process.ExitCode == 0 && IsRealPythonw(output))
                {
                    return output;
                }
            }
        }
        catch (Exception)
        {
        }

        return null;
    }

    private static bool IsRealPythonw(string path)
    {
        if (string.IsNullOrEmpty(path) || !File.Exists(path))
        {
            return false;
        }

        return path.IndexOf("\\WindowsApps\\", StringComparison.OrdinalIgnoreCase) < 0;
    }
}
