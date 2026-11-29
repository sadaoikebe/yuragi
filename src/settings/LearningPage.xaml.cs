using System.Linq;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace Yuragi.Settings;

public sealed partial class LearningPage : UserControl, IPane
{
    private Learned[] learned = [];

    public LearningPage() => InitializeComponent();

    public async Task Load()
    {
        if (await App.Main.Ask<State>("state") is not State state) return;
        learned = state.Learned;
        Counts.Text = state.Counts;
        if (PosMenu.Items.Count == 0)
        {
            foreach (var pos in state.Pos)
            {
                var item = new MenuFlyoutItem { Text = pos };
                item.Click += OnPromote;
                PosMenu.Items.Add(item);
            }
        }
        OnQuery(this, null);
    }

    private void OnQuery(object sender, TextChangedEventArgs? e)
    {
        var text = Query.Text.Trim();
        List.ItemsSource = learned.Where(pair => pair.Reading.Contains(text) || pair.Surface.Contains(text)).ToList();
    }

    private async void OnForget(object sender, RoutedEventArgs e)
    {
        Confirm.Hide();
        if (List.SelectedItem is Learned pair)
        {
            await App.Main.Do("forget", ("reading", pair.Reading), ("surface", pair.Surface));
        }
    }

    private async void OnPromote(object sender, RoutedEventArgs e)
    {
        if (List.SelectedItem is Learned pair)
        {
            await App.Main.Do("promote", ("reading", pair.Reading), ("surface", pair.Surface),
                              ("pos", ((MenuFlyoutItem)sender).Text));
        }
    }
}
