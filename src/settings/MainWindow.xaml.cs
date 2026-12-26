using System;
using System.Collections.Generic;
using System.IO;
using System.Text.Json;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace Yuragi.Settings;

/// A pane shows what the Python side has now.
public interface IPane
{
    Task Load();
}

public sealed partial class MainWindow : Window
{
    private readonly Service service;
    private readonly Dictionary<string, IPane> panes = new()
    {
        ["words"] = new WordsPage(), ["learning"] = new LearningPage(), ["general"] = new GeneralPage(),
        ["keys"] = new KeysPage(), ["status"] = new StatusPage(),
    };
    private IPane pane;

    public string Version => service.Version;

    public MainWindow(Service service)
    {
        this.service = service;
        InitializeComponent();
        AppWindow.SetIcon(Path.Combine(AppContext.BaseDirectory, "yuragi.ico"));
        pane = panes["words"];
        // The first pane is shown once the window is up: a pane asks through App.Main.
        Nav.Loaded += (_, _) => ShowWords();
    }

    public void ShowWords() => Nav.SelectedItem = WordsItem;

    private void OnSelect(NavigationView sender, NavigationViewSelectionChangedEventArgs e)
    {
        pane = panes[(string)((NavigationViewItem)e.SelectedItem).Tag];
        Nav.Content = pane;
        Notice.IsOpen = false;  // a message belongs to the pane it came from
        _ = pane.Load();
    }

    /// What the Python side has; null (and the reason at the bottom of the window) when it cannot say.
    public async Task<T?> Ask<T>(string op, params (string Name, object Value)[] args) where T : class
    {
        var reply = await service.Call(op, args);
        if (reply is null)
        {
            Show(new Outcome(false, "ゆらぎの設定を読み書きできません"));
            return null;
        }
        // A request that failed answers with why.
        if (typeof(T) != typeof(Outcome) && reply["ok"] is not null)
        {
            Show(reply.Deserialize<Outcome>(Service.Json)!);
            return null;
        }
        return reply.Deserialize<T>(Service.Json);
    }

    /// A change: its result goes to the bottom of the window, and the pane is read again.
    public async Task<bool> Do(string op, params (string Name, object Value)[] args)
    {
        var outcome = await Ask<Outcome>(op, args);
        if (outcome is not null) Show(outcome);
        await pane.Load();
        return outcome?.Ok == true;
    }

    public void Show(Outcome outcome)
    {
        Notice.Severity = outcome.Ok ? InfoBarSeverity.Success : InfoBarSeverity.Error;
        Notice.Message = outcome.Message;
        Notice.IsOpen = outcome.Message != "";
    }
}
