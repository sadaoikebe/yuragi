// The key editor: the table of keys by phase, and the selected key's commands.
// The list at the top chooses the keys typing uses, as the first page's row does.
// Every change is written at once by the Python side. A preset is not changed: a row
// changed on one makes a copy of it, the user's own, which can be renamed and deleted.
using System.Collections.Generic;
using System.Linq;
using System.Threading.Tasks;
using Microsoft.UI.Input;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Input;
using Windows.System;
using Windows.UI.Core;

namespace Yuragi.Settings;

public sealed partial class KeysPage : UserControl, IPane
{
    private KeyTable? table;
    private string? selected;  // the key whose row is selected

    public KeysPage() => InitializeComponent();

    public async Task Load()
    {
        table = await App.Main.Ask<KeyTable>("keys");
        if (table is null) return;
        // The handlers are for what the user picks: they are off while the lists are filled.
        Presets.SelectionChanged -= OnPreset;
        Table.SelectionChanged -= OnKey;
        Presets.ItemsSource = table.Presets;
        Presets.SelectedIndex = table.Selected;
        Table.ItemsSource = table.Rows;
        // A key that has left the table (another preset, 元に戻す) is no longer selected.
        var row = table.Rows.FirstOrDefault(each => each.Key == selected);
        selected = row?.Key;
        Table.SelectedItem = row;
        if (row is not null) Table.ScrollIntoView(row);
        Presets.SelectionChanged += OnPreset;
        Table.SelectionChanged += OnKey;
        Rename.Visibility = Delete.Visibility = table.Custom ? Visibility.Visible : Visibility.Collapsed;
        NameBox.Text = table.Name;
        Notes.Visibility = table.Notes.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
        Notes.Content = $"読み込みの記録（{table.Notes.Length}）";
        NotesText.Text = string.Join("\n", table.Notes);
        KeyboardName.Text = table.Keyboard;
        Phases.Content = new KeyRow("", "キー", table.Phases);
        await ShowDetail();
    }

    private async void OnKey(object sender, SelectionChangedEventArgs e)
    {
        selected = (Table.SelectedItem as KeyRow)?.Key;
        await ShowDetail();
    }

    // The lists are made anew each time, with what is picked already set: a list's handler then
    // only ever hears the user.
    private async Task ShowDetail()
    {
        var key = selected;
        var detail = key is null ? null : await App.Main.Ask<KeyDetail>("key_detail", ("key", key));
        Detail.Children.Clear();
        foreach (var (phase, index) in (detail?.Phases ?? []).Select((phase, index) => (phase, index)))
        {
            var box = new ComboBox
            {
                Header = phase.Label, ItemsSource = phase.Choices, SelectedItem = phase.Picked,
                IsEnabled = phase.Choices.Length > 0, PlaceholderText = "割り当てられません",
                HorizontalAlignment = HorizontalAlignment.Stretch,
            };
            box.SelectionChanged += async (_, _) =>
            {
                await App.Main.Do("key_assign", ("key", key!), ("phase", phase.Id), ("choice", (string)box.SelectedItem));
            };
            Grid.SetColumn(box, index % 4);
            Grid.SetRow(box, index / 4);
            Detail.Children.Add(box);
        }
    }

    private async void OnPreset(object sender, SelectionChangedEventArgs e)
    {
        await App.Main.Do("set_setting", ("name", "keys"), ("value", Presets.SelectedIndex));
    }

    private async void OnRename(object sender, RoutedEventArgs e)
    {
        RenameFlyout.Hide();
        await App.Main.Do("key_rename", ("name", NameBox.Text));
    }

    private async void OnDelete(object sender, RoutedEventArgs e)
    {
        DeleteFlyout.Hide();
        await App.Main.Do("key_delete");
    }

    private async void OnPress(object sender, KeyRoutedEventArgs e)
    {
        if (Press.IsChecked != true) return;
        e.Handled = true;
        if (e.Key is VirtualKey.Shift or VirtualKey.Control or VirtualKey.Menu
            or VirtualKey.LeftWindows or VirtualKey.RightWindows) return;  // held with the key that follows
        var mods = new List<string>();
        foreach (var (key, name) in new[] { (VirtualKey.Shift, "shift"), (VirtualKey.Control, "ctrl"), (VirtualKey.Menu, "alt") })
        {
            if (InputKeyboardSource.GetKeyStateForCurrentThread(key).HasFlag(CoreVirtualKeyStates.Down)) mods.Add(name);
        }
        var pressed = await App.Main.Ask<Outcome>("key_press", ("vk", (int)e.Key), ("mods", mods));
        if (pressed is null) return;
        App.Main.Show(pressed);
        if (pressed.Key is not null)
        {
            Press.IsChecked = false;
            selected = pressed.Key;
            await Load();
        }
    }
}
