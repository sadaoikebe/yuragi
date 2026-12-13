using System;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace Yuragi.Settings;

public record ImportPreview(int Count, int Optional, string Summary, string Details, string Token);

public sealed partial class WordsPage : UserControl, IPane
{
    public WordsPage() => InitializeComponent();

    public async Task Load()
    {
        if (await App.Main.Ask<State>("state") is not State state) return;
        List.ItemsSource = state.Words;
        NewCost.PlaceholderText = state.DefaultCost.ToString();
        if (NewPos.ItemsSource is null)
        {
            NewPos.ItemsSource = state.Pos;
            NewPos.SelectedIndex = 0;
        }
    }

    private async void OnAdd(object sender, RoutedEventArgs e)
    {
        if (await App.Main.Do("add_word", ("reading", NewReading.Text), ("surface", NewSurface.Text),
                              ("pos", (string)NewPos.SelectedItem), ("cost", NewCost.Text)))
        {
            NewReading.Text = NewSurface.Text = "";
        }
    }

    private async void OnImport(object sender, RoutedEventArgs e)
    {
        var button = (Button)sender;
        button.IsEnabled = false;
        try
        {
            await ImportWords();
        }
        catch (Exception ex)
        {
            App.Main.Show(new Outcome(false, $"単語の取り込みを完了できませんでした（{ex.Message}）"));
        }
        finally
        {
            button.IsEnabled = true;
        }
    }

    private async Task ImportWords()
    {
        var picker = new Windows.Storage.Pickers.FileOpenPicker();
        WinRT.Interop.InitializeWithWindow.Initialize(picker, WinRT.Interop.WindowNative.GetWindowHandle(App.Main));
        picker.FileTypeFilter.Add("*");
        var file = await picker.PickSingleFileAsync();
        if (file is null) return;
        var preview = await App.Main.Ask<ImportPreview>("preview_import", ("path", file.Path));
        if (preview is null) return;
        var asNouns = new CheckBox
        {
            Content = $"未対応の品詞 {preview.Optional} 件も名詞として登録する",
            Visibility = preview.Optional > 0 ? Visibility.Visible : Visibility.Collapsed
        };
        var content = new StackPanel { Spacing = 8 };
        content.Children.Add(new TextBlock
        {
            Text = preview.Summary, TextWrapping = TextWrapping.Wrap, IsTextSelectionEnabled = true
        });
        if (preview.Details.Length > 0)
            content.Children.Add(new Expander
            {
                Header = "詳細", HorizontalAlignment = HorizontalAlignment.Stretch,
                Content = new TextBlock
                {
                    Text = preview.Details, TextWrapping = TextWrapping.Wrap, IsTextSelectionEnabled = true
                }
            });
        var dialog = new ContentDialog
        {
            XamlRoot = XamlRoot,
            Title = "単語の取り込み",
            Content = new StackPanel
            {
                Children =
                {
                    new ScrollViewer { MaxHeight = 310, Content = content },
                    asNouns
                }
            },
            CloseButtonText = preview.Count + preview.Optional > 0 ? "キャンセル" : "閉じる"
        };
        void UpdateCount()
        {
            int count = preview.Count + (asNouns.IsChecked == true ? preview.Optional : 0);
            dialog.PrimaryButtonText = count > 0 ? $"{count} 件を登録" : "";
            dialog.IsPrimaryButtonEnabled = count > 0;
        }
        UpdateCount();
        asNouns.Click += (_, _) => UpdateCount();
        if (await dialog.ShowAsync() == ContentDialogResult.Primary)
            await App.Main.Do("import_words", ("token", preview.Token), ("as_nouns", asNouns.IsChecked == true));
    }

    private async void OnRemove(object sender, RoutedEventArgs e)
    {
        Confirm.Hide();
        if (List.SelectedItem is Word word)
        {
            await App.Main.Do("remove_word", ("reading", word.Reading), ("surface", word.Surface));
        }
    }
}
