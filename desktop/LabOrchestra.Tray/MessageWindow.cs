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
		Title = title;
		Width = 520;
		SizeToContent = SizeToContent.Height;
		CanResize = false;
		WindowStartupLocation = WindowStartupLocation.CenterScreen;

		var buttons = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right, Spacing = 8 };
		if (cancel is not null)
		{
			var no = new Button { Content = cancel, IsCancel = true, IsDefault = true }; // Return and Escape keep things as they are
			no.Click += (_, _) => Close();
			buttons.Children.Add(no);
		}
		var yes = new Button { Content = accept, IsDefault = cancel is null };
		yes.Click += (_, _) => { Accepted = true; Close(); };
		buttons.Children.Add(yes);

		Content = new StackPanel
		{
			Margin = new Thickness(20),
			Spacing = 16,
			Children =
			{
				new TextBlock { Text = title, FontSize = 17, FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap },
				new ScrollViewer { MaxHeight = 320, Content = new SelectableTextBlock { Text = text, TextWrapping = TextWrapping.Wrap } },
				buttons,
			},
		};
	}
}
