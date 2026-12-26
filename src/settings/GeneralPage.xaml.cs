using System.Threading.Tasks;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace Yuragi.Settings;

public sealed partial class GeneralPage : UserControl, IPane
{
    public GeneralPage() => InitializeComponent();

    public async Task Load()
    {
        if (await App.Main.Ask<State>("state") is State state)
        {
            List.ItemsSource = state.Settings;
            TimingList.Children.Clear();
            var strong = (Style)Application.Current.Resources["BodyStrongTextBlockStyle"];
            var heading = (Style)Application.Current.Resources["Heading"];
            foreach (var timing in state.Timings)
            {
                var title = new TextBlock { Text = $"{timing.Label}: {timing.Value} ミリ秒", Style = strong };
                var slider = new Slider
                {
                    Maximum = timing.Last, Minimum = timing.First, StepFrequency = 5, Value = timing.Value,
                };
                slider.ValueChanged += async (_, e) =>
                {
                    title.Text = $"{timing.Label}: {(int)e.NewValue} ミリ秒";
                    if (await App.Main.Ask<Outcome>("set_setting", ("name", timing.Name), ("value", (int)e.NewValue)) is Outcome outcome)
                        App.Main.Show(outcome);
                };
                TimingList.Children.Add(new StackPanel
                {
                    Spacing = 4, Margin = new Thickness(0, 0, 0, 24), Children =
                    {
                        title,
                        new TextBlock { Text = timing.Help, TextWrapping = TextWrapping.Wrap, Style = heading },
                        slider,
                    },
                });
            }
        }
    }

    private async void OnChoice(object sender, SelectionChangedEventArgs e)
    {
        var box = (ComboBox)sender;
        // The initial binding has no previous selection. Returning to it later is a real change.
        if (box.Tag is not Setting setting || box.SelectedIndex < 0 || e.RemovedItems.Count == 0) return;
        await App.Main.Do("set_setting", ("name", setting.Name), ("value", box.SelectedIndex));
    }
}
