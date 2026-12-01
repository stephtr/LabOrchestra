using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using LabOrchestra.Tray.Core.Updates;

namespace LabOrchestra.Tray;

/// <summary>A newer version: what is new, and where to get it.</summary>
public sealed class UpdateWindow : Window
{
	public UpdateWindow(UpdateResult update, Action<string> open)
	{
		Title = "LabOrchestra Update";
		Width = 560;
		SizeToContent = SizeToContent.Height;

		var buttons = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right, Spacing = 8 };
		var close = Ui.Secondary("Close");
		close.IsCancel = true;
		close.Click += (_, _) => Close();
		buttons.Children.Add(close);
		if (update.Download is { } address)
		{
			var download = Ui.Primary("Download…");
			download.Click += (_, _) => open(address);
			buttons.Children.Add(download);
		}

		var heading = new StackPanel
		{
			Spacing = 2, VerticalAlignment = VerticalAlignment.Center,
			Children = { Ui.Text($"LabOrchestra {update.Version} is available", 18, weight: FontWeight.SemiBold), Ui.Text($"You have {update.Installed}.", 13, "LoMuted") },
		};
		var header = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = 14, Children = { Ui.Logo(44), heading } };
		Grid.SetColumn(heading, 1);

		// plain text: whatever the notes contain is shown, never run or loaded
		var notes = new SelectableTextBlock { Text = update.Notes is { Length: > 0 } text ? text : "There are no notes for this version.", FontSize = 13, TextWrapping = TextWrapping.Wrap, LineHeight = 19 };
		var how = update.Download is null
			? "There is no download for this kind of computer."
			: "LabOrchestra cannot install updates by itself yet. To update by hand: download, quit LabOrchestra, unpack the download and start the new one. Your settings, workspace and recordings stay as they are.";
		Ui.Dress(this, new StackPanel
		{
			Margin = new Thickness(24, 12, 24, 20), Spacing = 16,
			Children = { header, Ui.Card(new ScrollViewer { MaxHeight = 260, Content = notes }), Ui.Text(how, 12, "LoMuted"), buttons },
		});
	}
}
