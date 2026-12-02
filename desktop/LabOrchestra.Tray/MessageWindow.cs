using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;

namespace LabOrchestra.Tray;

/// <summary>A message, or a question with two buttons.</summary>
public sealed class MessageWindow : Window
{
	public bool Accepted { get; private set; }

	public MessageWindow(string title, string text, string accept = "OK", string? cancel = null)
	{
		Title = "LabOrchestra Server";
		Width = 500;
		SizeToContent = SizeToContent.Height;

		var buttons = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right, Spacing = 8 };
		var yes = cancel is null ? Ui.Primary(accept) : Ui.Secondary(accept);
		yes.IsDefault = cancel is null;
		yes.Click += (_, _) => { Accepted = true; Close(); };
		if (cancel is not null)
		{
			// the safe choice is the prominent one, and what Return and Escape do
			var no = Ui.Primary(cancel);
			no.IsCancel = true;
			no.IsDefault = true;
			no.Click += (_, _) => Close();
			buttons.Children.Add(yes);
			buttons.Children.Add(no);
		}
		else buttons.Children.Add(yes);

		var message = new StackPanel
		{
			Spacing = 8,
			Children =
			{
				Ui.Text(title, 16, weight: FontWeight.SemiBold),
				new ScrollViewer { MaxHeight = 320, Content = new SelectableTextBlock { Text = text, FontSize = 13, TextWrapping = TextWrapping.Wrap, LineHeight = 19 }.Paint(TextBlock.ForegroundProperty, "LoMuted") },
			},
		};
		var body = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = 16, Children = { Ui.Logo(44), message } };
		Grid.SetColumn(message, 1);
		Ui.Dress(this, new StackPanel { Margin = new Thickness(24, 12, 24, 20), Spacing = 20, Children = { body, buttons } });
	}
}
