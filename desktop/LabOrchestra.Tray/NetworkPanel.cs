using Avalonia.Controls;
using Avalonia.Input.Platform;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Platform.Storage;
using LabOrchestra.Tray.Core;

namespace LabOrchestra.Tray;

/// <summary>What the settings need of a running server.</summary>
public sealed record ServerActions(
	Func<Task<NetworkStatus?>> Network,
	Func<Task<NetworkStatus>> Renew,
	Func<Task<byte[]>> Certificate,
	Func<string?> Passphrase,
	/// <summary>Has the running server take over what it can without a restart; answers how the network is afterwards.</summary>
	Func<LauncherConfig, bool, bool, Task<NetworkStatus?>> Apply);

/// <summary>What another computer needs to connect: the address, and the fingerprint to compare when it trusts the certificate. The fingerprint
/// shown here, on the lab computer itself, is what makes trusting the certificate safe. Part of the network settings.</summary>
public sealed class NetworkPanel : StackPanel
{
	private readonly ServerActions _server;
	private readonly TextBlock _message = Ui.Text("", 12, "LoAccent");

	public NetworkPanel(ServerActions server)
	{
		_server = server;
		Spacing = 10;
		_message.IsVisible = false;
	}

	public void Show(NetworkStatus? network)
	{
		Children.Clear();
		_message.IsVisible = false;
		var url = network is { Active: true } ? network.Urls.FirstOrDefault() : null;
		if (url is null || network!.Fingerprint is not { } fingerprint)
		{
			if (network is { Wanted: true }) Children.Add(Ui.Card(Ui.Text($"⚠ It does not work, so only this computer can connect: {network.Problem}", 13, "LoBad")));
			else if (network is null) Children.Add(Ui.Text("The server is not running: how other computers connect is shown when it is.", 12, "LoMuted"));
			return;
		}
		var actions = new WrapPanel { Margin = new(0, 6, 0, 0), ItemSpacing = 8, LineSpacing = 8 };
		actions.Children.Add(Copy("Copy trust command", $"uvx --from laborchestra laborchestra trust --url {url} --fingerprint {fingerprint}"));
		actions.Children.Add(SaveButton());
		actions.Children.Add(Copy("Copy passphrase", _server.Passphrase()));
		Children.Add(Ui.Card(
			Row(network.Urls.Length > 1 ? "Addresses" : "Address", Selectable(string.Join('\n', network.Urls)), Copy("Copy", url)),
			Row("Certificate fingerprint (SHA-256)", Selectable(TwoLines(fingerprint)), Copy("Copy", fingerprint)),
			new StackPanel
			{
				Spacing = 3,
				Children =
				{
					Ui.Text("Once on each other computer", 13, weight: FontWeight.SemiBold),
					Ui.Text("With Python or uv, the trust command does it. For a browser alone, bring the certificate there, add it as trusted and compare the fingerprint. Signing in takes the passphrase: it gives full control of the lab.", 12, "LoMuted"),
					actions,
				},
			}));

		var until = DateTime.TryParse(network.NotAfter, null, System.Globalization.DateTimeStyles.AdjustToUniversal, out var end) ? end.ToLocalTime().ToString("d MMMM yyyy", System.Globalization.CultureInfo.InvariantCulture) : network.NotAfter;
		var validity = Ui.Text(network.ExpiresSoon ? $"⚠ The certificate runs out on {until}. Renew it, then trust the new one on the other computers." : $"Certificate valid until {until}", 12, network.ExpiresSoon ? "LoWarn" : "LoMuted");
		validity.VerticalAlignment = VerticalAlignment.Center;
		var renew = Ui.Secondary("Renew…");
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
				Show(await _server.Renew());
				Say("✓ Renewed. Trust the new certificate on the other computers.", "LoAccent");
			}
			catch (Exception e) { Say(e.Message, "LoBad"); }
		};
		var line = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 8, Children = { validity, renew } };
		Grid.SetColumn(renew, 1);
		Children.Add(line);
		Children.Add(_message);
	}

	private Button SaveButton()
	{
		var button = Ui.Secondary("Save certificate…");
		button.Click += async (_, _) =>
		{
			try
			{
				var content = await _server.Certificate();
				if (TopLevel.GetTopLevel(this) is not { } window) return;
				var file = await window.StorageProvider.SaveFilePickerAsync(new FilePickerSaveOptions { Title = "Save the certificate", SuggestedFileName = "laborchestra.crt" });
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
			if (TopLevel.GetTopLevel(this)?.Clipboard is not { } clipboard || text is null) return;
			await clipboard.SetTextAsync(text);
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
