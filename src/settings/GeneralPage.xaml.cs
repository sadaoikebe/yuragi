using System.Threading.Tasks;
using Microsoft.UI.Xaml.Controls;

namespace Yuragi.Settings;

public sealed partial class GeneralPage : UserControl, IPane
{
    public GeneralPage() => InitializeComponent();

    public async Task Load()
    {
        if (await App.Main.Ask<State>("state") is State state) List.ItemsSource = state.Settings;
    }

    private async void OnChoice(object sender, SelectionChangedEventArgs e)
    {
        var box = (ComboBox)sender;
        if (box.Tag is Setting setting && box.SelectedItem is string value && value != setting.Value)
        {
            await App.Main.Do("set_setting", ("name", setting.Name), ("value", value));
        }
    }
}
