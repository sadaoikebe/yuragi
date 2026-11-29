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

    // The range comes before the place in it: a place past the range would be cut off.
    private void OnSlider(object sender, RoutedEventArgs e)
    {
        var slider = (Slider)sender;
        if (slider.Tag is Setting setting) (slider.Maximum, slider.Value) = (setting.Last, setting.Step);
    }

    private async void OnSlide(object sender, RangeBaseValueChangedEventArgs e)
    {
        var slider = (Slider)sender;
        if (slider.Tag is not Setting setting) return;
        var value = setting.Choices[(int)e.NewValue];
        slider.Header = value;
        // Only where the knob comes to rest is written, however it was moved. The list is left
        // as it is, so the slider keeps the focus; the tag holds what was written last.
        await Task.Delay(400);
        if (slider.Value != e.NewValue || slider.Tag is not Setting now || now.Value == value) return;
        slider.Tag = now with { Value = value };
        var outcome = await App.Main.Ask<Outcome>("set_setting", ("name", now.Name), ("value", value));
        if (outcome is not null) App.Main.Show(outcome);
        if (outcome?.Ok != true) await Load();  // back to what is in effect
    }
}
