using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Controls.Primitives;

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

    private void OnSlide(object sender, RangeBaseValueChangedEventArgs e)
    {
        var slider = (Slider)sender;
        if (slider.Tag is Setting setting) slider.Header = setting.Choices[(int)e.NewValue];
    }

    private async void OnSlid(object sender, RoutedEventArgs e)
    {
        var slider = (Slider)sender;
        if (slider.Tag is Setting setting && setting.Choices[(int)slider.Value] is var value && value != setting.Value)
        {
            await App.Main.Do("set_setting", ("name", setting.Name), ("value", value));
        }
    }
}
