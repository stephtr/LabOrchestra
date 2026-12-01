using Avalonia;
using Avalonia.Controls;
using Avalonia.Input.Platform;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Platform.Storage;
using LabOrchestra.Tray.Core;

namespace LabOrchestra.Tray;

/// <summary>What another computer needs to connect: the address, and the fingerprint to compare when it trusts the certificate. The fingerprint
/// shown here, on the lab computer itself, is what makes trusting the certificate safe.</summary>
public sealed class NetworkWindow : Window
{
	/// <summary>Closed with the wish to change the settings.</summary>
	public bool WantsSettings { get; private set; }

	private readonly TextBlock _message = Ui.Text("", 12, "LoAccent");
	private readonly StackPanel _content = new() { Spacing = 16 };
	private readonly Func<Task<NetworkStatus>> _renew;
	private readonly Func<Task<byte[]>> _certificate;
	private readonly string? _passphrase;

	public NetworkWindow(NetworkStatus? network, Func<Task<NetworkStatus>> renew, Func<Task<byte[]>> certificate, string? passphrase)
	{
		(_renew, _certificate, _passphrase) = (renew, certificate, passphrase);
		Title = "Network Access";
		Width = 600;
		SizeToContent = SizeToContent.Height;
		_message.IsVisible = false;
		Ui.Dress(this, new StackPanel { Margin = new Thickness(24, 12, 24, 20), Spacing = 16, Children = { _content } });
		Fill(network);
	}

	private void Fill(NetworkStatus? network)
	{
		_content.Children.Clear();
		var url = network is { Active: true } ? network.Urls.FirstOrDefault() : null;
		var heading = new StackPanel
		{
			Spacing = 2, VerticalAlignment = VerticalAlignment.Center,
			Children =
			{
				Ui.Text(url is not null ? "Other computers can connect" : network is { Wanted: true } ? "Network access does not work" : network is null ? "The server is not running" : "Only this computer can connect", 18, weight: FontWeight.SemiBold),
				Ui.Text(url is not null ? "Encrypted, with this computer’s own certificate. Each computer trusts it once."
					: network is { Wanted: true } ? "LabOrchestra runs, but for this computer only."
					: network is null ? "Start it to see how other computers reach it." : "Switch network access on in the settings.", 13, "LoMuted"),
			},
		};
		var header = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = 14, Children = { Ui.Logo(44), heading } };
		Grid.SetColumn(heading, 1);
		_content.Children.Add(header);

		var close = Ui.Primary("Close");
		close.IsCancel = true;
		close.IsDefault = true;
		close.Click += (_, _) => Close();
		var settings = Ui.Secondary("Settings…");
		settings.Click += (_, _) => { WantsSettings = true; Close(); };
		var footer = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), Children = { settings, close } };
		Grid.SetColumn(close, 2);

		if (url is not null && network!.Fingerprint is { } fingerprint)
		{
			var until = DateTime.TryParse(network.NotAfter, null, System.Globalization.DateTimeStyles.AdjustToUniversal, out var end) ? end.ToLocalTime().ToString("d MMMM yyyy", System.Globalization.CultureInfo.InvariantCulture) : network.NotAfter;
			var validity = Ui.Text(network.ExpiresSoon ? $"⚠ The certificate runs out on {until}. Renew it, then trust the new one on the other computers." : $"Certificate valid until {until}", 12, network.ExpiresSoon ? "LoWarn" : "LoMuted");
			_content.Children.Add(Ui.Card(
				Row(network.Urls.Length > 1 ? "Addresses" : "Address", Selectable(string.Join('\n', network.Urls)), Copy("Copy", url)),
				Row("Certificate fingerprint (SHA-256)", Selectable(TwoLines(fingerprint)), Copy("Copy", fingerprint)),
				Row("On a computer with Python or uv", Ui.Text("One command trusts this server there, only if the fingerprint matches.", 12, "LoMuted"), Copy("Copy command", $"uvx --from laborchestra laborchestra trust --url {url} --fingerprint {fingerprint}")),
				Row("Browser only", Ui.Text("Bring the certificate file there and add it as trusted. Compare the fingerprint it shows.", 12, "LoMuted"), SaveButton()),
				Row("Signing in", Ui.Text("The dashboard and scripts on other computers ask for the passphrase. It gives full control: share it only with people who may operate the lab.", 12, "LoMuted"), Copy("Copy passphrase", _passphrase))));

			var renew = Ui.Secondary("Renew certificate…");
			var sure = false;
			renew.Click += async (_, _) =>
			{
				if (!sure)
				{
					sure = true;
					renew.Content = "Renew now";
					Say("Every other computer has to trust the new certificate again. Click “Renew now” to go on.", "LoWarn");
					return;
				}
				renew.IsEnabled = false;
				try
				{
					Fill(await _renew());
					Say("✓ Renewed. Trust the new certificate on the other computers.", "LoAccent");
				}
				catch (Exception e) { Say(e.Message, "LoBad"); }
			};
			_content.Children.Add(new StackPanel { Spacing = 6, Children = { validity, renew } });
		}
		else if (network is { Wanted: true }) _content.Children.Add(Ui.Card(Ui.Text(network.Problem ?? "", 13, "LoBad")));
		_content.Children.Add(_message);
		_content.Children.Add(footer);
	}

	private Button SaveButton()
	{
		var button = Ui.Secondary("Save…");
		button.Click += async (_, _) =>
		{
			try
			{
				var content = await _certificate();
				var file = await StorageProvider.SaveFilePickerAsync(new FilePickerSaveOptions { Title = "Save the certificate", SuggestedFileName = "laborchestra.crt" });
				if (file is null) return;
				await using (var stream = await file.OpenWriteAsync()) await stream.WriteAsync(content);
				Say($"✓ Saved {file.Name}", "LoAccent");
			}
			catch (Exception e) { Say(e.Message, "LoBad"); }
		};
		return button;
	}

	private void Say(string text, string color)
	{
		_message.Text = text;
		_message.Paint(TextBlock.ForegroundProperty, color);
		_message.IsVisible = true;
	}

	/// <summary>32 pairs are too long for one line, and people compare them in groups.</summary>
	private static string TwoLines(string fingerprint) => fingerprint.Length == 95 ? $"{fingerprint[..47]}\n{fingerprint[48..]}" : fingerprint;

	private static SelectableTextBlock Selectable(string text) =>
		new SelectableTextBlock { Text = text, FontSize = 12, FontFamily = new FontFamily("Menlo, Consolas, monospace"), TextWrapping = TextWrapping.Wrap }.Paint(TextBlock.ForegroundProperty, "LoMuted");

	private Button Copy(string label, string? text)
	{
		var button = Ui.Secondary(label);
		button.IsEnabled = text is not null;
		button.Click += async (_, _) =>
		{
			if (Clipboard is null || text is null) return;
			await Clipboard.SetTextAsync(text);
			button.Content = "Copied";
		};
		return button;
	}

	private static Control Row(string title, Control body, Button button)
	{
		var text = new StackPanel { Spacing = 3, Children = { Ui.Text(title, 13, weight: FontWeight.SemiBold), body } };
		button.VerticalAlignment = VerticalAlignment.Center;
		var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 12, Children = { text, button } };
		Grid.SetColumn(button, 1);
		return row;
	}
}
