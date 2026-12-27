// The settings window (docs/DESIGN.md): started by the broker with the path of engine.json.
// The work is Python's (Service.cs); this lays it out.
using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using Microsoft.UI.Xaml;
using Microsoft.Windows.AppLifecycle;

namespace Yuragi.Settings;

public partial class App : Application
{
    public static MainWindow Main { get; private set; } = null!;

    public App() => InitializeComponent();

    protected override async void OnLaunched(LaunchActivatedEventArgs args)
    {
        var command = Environment.GetCommandLineArgs();
        if (command is [_, "--register", _])
        {
            OpenRegister(command[^1]);
            return;
        }
        // One window: a second start brings the first one's window to the front and ends.
        var first = AppInstance.FindOrRegisterForKey("yuragi-settings");
        if (!first.IsCurrent)
        {
            if (command is [_, "--words", _])
                await first.RedirectActivationToAsync(AppInstance.GetCurrent().GetActivatedEventArgs());
            var window = Process.GetProcessById((int)first.ProcessId).MainWindowHandle;
            if (IsIconic(window)) ShowWindow(window, 9);  // SW_RESTORE
            SetForegroundWindow(window);
            Exit();
            return;
        }
        Main = new MainWindow(new Service(command[^1]));
        // Only a word registration request redirects its activation to the existing window.
        first.Activated += (_, _) => Main.DispatcherQueue.TryEnqueue(Main.ShowWords);
        Main.Activate();
    }

    private void OpenRegister(string engineJson)
    {
        // One registration window: a second start brings the first one to the front and ends.
        var first = AppInstance.FindOrRegisterForKey("yuragi-word-register");
        if (!first.IsCurrent)
        {
            var window = Process.GetProcessById((int)first.ProcessId).MainWindowHandle;
            if (IsIconic(window)) ShowWindow(window, 9);  // SW_RESTORE
            SetForegroundWindow(window);
            Exit();
            return;
        }
        var (word, reading) = ReadRegistration();
        new RegisterWindow(new Service(engineJson), word, reading).Activate();
    }

    // The broker writes the word and reading to the window's standard input, not to its arguments.
    private static (string Word, string Reading) ReadRegistration()
    {
        using var reader = new StreamReader(Console.OpenStandardInput(), Encoding.UTF8);
        if (reader.ReadLine() is not string line) return ("", "");
        using var data = JsonDocument.Parse(line);
        var root = data.RootElement;
        return (root.TryGetProperty("word", out var word) ? word.GetString() ?? "" : "",
                root.TryGetProperty("reading", out var reading) ? reading.GetString() ?? "" : "");
    }

    [DllImport("user32.dll")] private static extern bool IsIconic(IntPtr window);
    [DllImport("user32.dll")] private static extern bool ShowWindow(IntPtr window, int command);
    [DllImport("user32.dll")] private static extern bool SetForegroundWindow(IntPtr window);
}
