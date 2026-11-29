using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace Yuragi.Settings;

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

    private async void OnRemove(object sender, RoutedEventArgs e)
    {
        Confirm.Hide();
        if (List.SelectedItem is Word word)
        {
            await App.Main.Do("remove_word", ("reading", word.Reading), ("surface", word.Surface));
        }
    }
}
