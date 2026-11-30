using Avalonia;
using Avalonia.Controls;
using Avalonia.Input.Platform;
using Avalonia.Layout;
using Avalonia.Media;
using LabOrchestra.Tray.Core;

namespace LabOrchestra.Tray;

/// <summary>How to install the dashboard as an app. No browser lets another program do it, so this guides the one click, and opens the dashboard in
/// a normal tab (an app window has no menu for it), signed in.</summary>
public sealed class InstallAppWindow : Window
{
	public InstallAppWindow(string? installed, Func<string?, Task> openTab, string? passphrase)
	{
		Title = "Install the Dashboard as an App";
		Width = 560;
		SizeToContent = SizeToContent.Height;
		var mac = OperatingSystem.IsMacOS();
		var status = Ui.Text(installed is null ? "" : $"✓ Installed: {Path.GetFileNameWithoutExtension(installed)}. “Open Dashboard” uses it.", 12, "LoAccent");
		status.IsVisible = installed is not null;

		Button OpenButton(string text, string? browser)
		{
			var button = Ui.Secondary(text);
			button.Click += async (_, _) =>
			{
				try { await openTab(browser); }
				catch (Exception e) { status.Text = e.Message; status.IsVisible = true; }
			};
			return button;
		}
		var steps = new List<Control>();
		var chromium = Browser.ChromiumName();
		if (chromium is not null)
			steps.Add(Step($"With {chromium}", chromium.Contains("Edge")
				? "Open the dashboard in a tab. Then, in the menu “…”: Apps → Install this site as an app."
				: "Open the dashboard in a tab. Then, in the menu “⋮”: Cast, save and share → Install page as app.", OpenButton($"Open in {(chromium.Contains("Edge") ? "Edge" : "Chrome")}", chromium)));
		if (mac) steps.Add(Step("With Safari", "Open the dashboard in a tab. Then in the menu bar: File → Add to Dock (macOS Sonoma or later). The app may ask you to sign in once: paste the passphrase.", OpenButton("Open in Safari", "Safari")));
		if (chromium is null && !mac) steps.Add(Step("With Edge or Chrome", "Open the dashboard in a tab, then use the browser’s menu to install the site as an app.", OpenButton("Open in browser", null)));

		var copy = Ui.Secondary("Copy passphrase");
		copy.IsEnabled = passphrase is not null;
		copy.Click += async (_, _) =>
		{
			if (Clipboard is null || passphrase is null) return;
			await Clipboard.SetTextAsync(passphrase);
			copy.Content = "Copied";
		};
		var close = Ui.Primary("Close");
		close.IsCancel = true;
		close.IsDefault = true;
		close.Click += (_, _) => Close();
		var footer = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), Children = { copy, close } };
		Grid.SetColumn(close, 2);

		var heading = new StackPanel
		{
			Spacing = 2, VerticalAlignment = VerticalAlignment.Center,
			Children =
			{
				Ui.Text("Give the dashboard its own app", 18, weight: FontWeight.SemiBold),
				Ui.Text("Its own icon in the Dock and in Stage Manager, instead of the browser’s. Once, by a click in the browser.", 13, "LoMuted"),
			},
		};
		var header = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = 14, Children = { Ui.Logo(44), heading } };
		Grid.SetColumn(heading, 1);
		Ui.Dress(this, new StackPanel { Margin = new Thickness(24, 12, 24, 20), Spacing = 16, Children = { header, Ui.Card([.. steps]), status, footer } });
	}

	private static Control Step(string title, string help, Button button)
	{
		var text = new StackPanel { Spacing = 2, Children = { Ui.Text(title, 13, weight: FontWeight.SemiBold), Ui.Text(help, 12, "LoMuted") } };
		button.VerticalAlignment = VerticalAlignment.Center;
		var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 12, Children = { text, button } };
		Grid.SetColumn(button, 1);
		return row;
	}
}
