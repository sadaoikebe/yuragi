using System.Linq;
using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace Yuragi.Settings;

public record StatusRow(string Label, string Value);

public sealed partial class StatusPage : UserControl, IPane
{
    public StatusPage() => InitializeComponent();

    public async Task Load()
    {
        // Shown even when the Python side cannot answer: a bug report wants it most then.
        Version.Text = App.Main.Version;
        if (await App.Main.Ask<Status>("status") is Status status)
        {
            List.ItemsSource = status.Rows.Select(row => new StatusRow(row[0], row[1])).ToList();
        }
    }

    private async void OnRestart(object sender, RoutedEventArgs e) => await App.Main.Do("restart");
}
