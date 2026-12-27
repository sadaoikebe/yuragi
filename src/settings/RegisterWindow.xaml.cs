using System;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Input;

namespace Yuragi.Settings;

/// The small window that open_word_register opens: one word, entered and closed.
public sealed partial class RegisterWindow : Window
{
    private readonly Service service;
    private bool positioned;

    public RegisterWindow(Service service, string word, string reading)
    {
        this.service = service;
        InitializeComponent();
        AppWindow.SetIcon(System.IO.Path.Combine(AppContext.BaseDirectory, "yuragi.ico"));
        var hwnd = WinRT.Interop.WindowNative.GetWindowHandle(this);
        var scale = GetDpiForWindow(hwnd) / 96.0;
        AppWindow.Resize(new Windows.Graphics.SizeInt32((int)(420 * scale), (int)(340 * scale)));
        WordBox.Text = word;
        ReadingBox.Text = reading;
        Activated += OnActivated;
        Root.Loaded += async (_, _) =>
        {
            FocusEmptyField();
            await LoadPositions();
        };
    }

    private void OnActivated(object sender, WindowActivatedEventArgs args)
    {
        if (args.WindowActivationState == WindowActivationState.Deactivated || positioned) return;
        positioned = true;
        var window = WinRT.Interop.WindowNative.GetWindowHandle(this);
        // Always in front; AllowSetForegroundWindow from the broker lets it take the focus.
        SetWindowPos(window, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW);
        SetForegroundWindow(window);
    }

    private void FocusEmptyField()
    {
        if (string.IsNullOrEmpty(WordBox.Text)) WordBox.Focus(FocusState.Programmatic);
        else if (string.IsNullOrEmpty(ReadingBox.Text)) ReadingBox.Focus(FocusState.Programmatic);
        else WordBox.Focus(FocusState.Programmatic);
    }

    private async Task LoadPositions()
    {
        var reply = await service.Call("state");
        if (reply is null)
        {
            Message.Text = "ゆらぎの設定を読み書きできません";
            return;
        }
        var state = reply.Deserialize<State>(Service.Json)!;
        PosBox.ItemsSource = state.Pos;
        PosBox.SelectedIndex = 0;
        RegisterButton.IsEnabled = ContinuousButton.IsEnabled = true;
    }

    private void OnKeyDown(object sender, KeyRoutedEventArgs e)
    {
        if (e.Key != Windows.System.VirtualKey.Escape) return;
        e.Handled = true;
        Close();
    }

    private async void OnRegister(object sender, RoutedEventArgs e) => await Submit(false);
    private async void OnContinuous(object sender, RoutedEventArgs e) => await Submit(true);

    private async Task Submit(bool continuous)
    {
        RegisterButton.IsEnabled = ContinuousButton.IsEnabled = false;
        var reply = await service.Call(
            "add_word", ("reading", ReadingBox.Text), ("surface", WordBox.Text),
            ("pos", PosBox.SelectedItem as string ?? ""), ("cost", ""));
        var outcome = reply?.Deserialize<Outcome>(Service.Json);
        if (outcome is null)
            Message.Text = "ゆらぎの設定を読み書きできません";
        else
            Message.Text = outcome.Message;
        if (outcome?.Ok != true)
        {
            RegisterButton.IsEnabled = ContinuousButton.IsEnabled = true;
            return;
        }
        if (!continuous)
        {
            Close();
            return;
        }
        WordBox.Text = ReadingBox.Text = "";
        PosBox.SelectedIndex = 0;
        RegisterButton.IsEnabled = ContinuousButton.IsEnabled = true;
        WordBox.Focus(FocusState.Programmatic);
    }

    [DllImport("user32.dll")]
    private static extern bool SetWindowPos(IntPtr window, IntPtr insertAfter, int x, int y,
                                            int width, int height, uint flags);
    [DllImport("user32.dll")] private static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll")] private static extern uint GetDpiForWindow(IntPtr window);
    private static readonly IntPtr HWND_TOPMOST = new(-1);
    private const uint SWP_NOSIZE = 0x0001, SWP_NOMOVE = 0x0002, SWP_SHOWWINDOW = 0x0040;
}
