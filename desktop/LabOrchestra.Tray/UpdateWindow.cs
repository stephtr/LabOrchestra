using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using LabOrchestra.Tray.Core.Updates;

namespace LabOrchestra.Tray;

/// <summary>What the update window offers: a newer version to install, or an earlier one to go back to.</summary>
/// <param name="Prepare">Downloads (for an update) and checks the setup; null if it cannot be done from here.</param>
/// <param name="Switch">Hands over to the installer and ends the app; or says why not now.</param>
/// <param name="Note">What the user should know before starting.</param>
public sealed record UpdateOffer(
	string Heading, string Subtitle, string? Notes, string Start, string Confirm, string Note, string? Download = null,
	Func<IProgress<string>, CancellationToken, Task<Prepared>>? Prepare = null, Func<Prepared, Task<string?>>? Switch = null)
{
	public const string ByHand = "To update by hand: download, quit LabOrchestra, unpack the download and start the new one. Your settings, workspace and recordings stay as they are.";

	public static UpdateOffer Newer(UpdateResult update, Func<IProgress<string>, CancellationToken, Task<Prepared>>? prepare, Func<Prepared, Task<string?>>? change, string? whyByHand) =>
		new($"LabOrchestra {update.Version} is available", $"You have {update.Installed}.", update.Notes is { Length: > 0 } notes ? notes : "There are no notes for this version.",
			"Install…", "Install and restart",
			prepare is not null ? "Nothing is stopped while it is downloaded and checked against your setup. You are asked again before LabOrchestra restarts."
				: update.Download is null ? "There is no download for this kind of computer." : $"{whyByHand} {ByHand}",
			prepare is null ? update.Download : null, prepare, change);

	/// <summary>The newest version of the chosen channel is older than the one installed (stable, for somebody who ran a test version). Only on request.</summary>
	public static UpdateOffer Older(UpdateResult update, Func<IProgress<string>, CancellationToken, Task<Prepared>>? prepare, Func<Prepared, Task<string?>>? change, string? whyByHand) =>
		new($"Switch to LabOrchestra {update.Version}?", $"You have {update.Installed}, a test version. The newest stable version, {update.Version}, is older.",
			update.Notes is { Length: > 0 } notes ? notes : "There are no notes for this version.",
			"Check…", "Switch and restart",
			prepare is not null ? $"You can also stay on {update.Installed} until a newer stable version comes out. Your files stay as they are now; first it is checked whether {update.Version} can use them, and what would stop working is listed. Nothing is stopped while that is checked."
				: update.Download is null ? "There is no download for this kind of computer." : $"{whyByHand} {ByHand}",
			prepare is null ? update.Download : null, prepare, change);

	public static UpdateOffer Back(string from, string to, Func<IProgress<string>, CancellationToken, Task<Prepared>> prepare, Func<Prepared, Task<string?>> change) =>
		new($"Go back to LabOrchestra {to}", $"You have {from}.", null, "Check…", "Go back and restart",
			$"{to} is still on this computer. Your files stay as they are now; first it is checked whether {to} can use them.", null, prepare, change);
}

/// <summary>A newer version (what is new, install it), or going back to an earlier one. Downloading and checking happen while the server runs;
/// before it is restarted the user is asked once more, and told what would stop working.</summary>
public sealed class UpdateWindow : Window
{
	private readonly UpdateOffer _offer;
	private readonly StackPanel _buttons = new() { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right, Spacing = 8 };
	private readonly TextBlock _note = Ui.Text("", 12, "LoMuted");
	private readonly TextBlock _warning = Ui.Text("", 12, "LoWarn");
	private readonly ProgressBar _busy = new() { IsIndeterminate = true, IsVisible = false, Height = 4 };
	private CancellationTokenSource? _work;

	/// <summary>For the window test: presses a button and says what the window then says.</summary>
	internal async Task<string> PressAsync(string button)
	{
		var found = _buttons.Children.OfType<Button>().FirstOrDefault(b => (string?)b.Content == button)
			?? throw new InvalidOperationException($"{Title}: there is no button '{button}' ({string.Join(", ", _buttons.Children.OfType<Button>().Select(b => b.Content))})");
		found.RaiseEvent(new Avalonia.Interactivity.RoutedEventArgs(Avalonia.Controls.Button.ClickEvent));
		await Task.Delay(500);
		return $"{_note.Text}\n{_warning.Text}";
	}

	public UpdateWindow(UpdateOffer offer, Action<string> open)
	{
		_offer = offer;
		Title = "LabOrchestra Server Update";
		Width = 560;
		SizeToContent = SizeToContent.Height;
		Closed += (_, _) => _work?.Cancel();

		var heading = new StackPanel
		{
			Spacing = 2, VerticalAlignment = VerticalAlignment.Center,
			Children = { Ui.Text(offer.Heading, 18, weight: FontWeight.SemiBold), Ui.Text(offer.Subtitle, 13, "LoMuted") },
		};
		var header = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = 14, Children = { Ui.Logo(44), heading } };
		Grid.SetColumn(heading, 1);

		var content = new StackPanel { Margin = new Thickness(24, 12, 24, 20), Spacing = 14, Children = { header } };
		// plain text: whatever the notes contain is shown, never run or loaded
		if (offer.Notes is { } notes) content.Children.Add(Ui.Card(new ScrollViewer { MaxHeight = 220, Content = new SelectableTextBlock { Text = notes, FontSize = 13, TextWrapping = TextWrapping.Wrap, LineHeight = 19 } }));
		content.Children.AddRange([_note, new ScrollViewer { MaxHeight = 200, Content = _warning }, _busy, _buttons]);
		Ui.Dress(this, content);

		var start = offer.Prepare is null ? null : Button(offer.Start, primary: true, PrepareAsync);
		var download = offer.Download is { } address ? Button("Download…", primary: true, () => { open(address); return Task.CompletedTask; }) : null;
		Show(offer.Note, null, new[] { CloseButton("Close", primary: start is null && download is null), start, download });
	}

	private Button Button(string text, bool primary, Func<Task> action)
	{
		var button = primary ? Ui.Primary(text) : Ui.Secondary(text);
		button.Click += async (_, _) => await action();
		return button;
	}

	private Button CloseButton(string text, bool primary)
	{
		var button = Button(text, primary, () => { Close(); return Task.CompletedTask; });
		button.IsCancel = true;
		return button;
	}

	private void Show(string note, string? warning, IEnumerable<Button?> buttons, bool busy = false)
	{
		_note.Text = note;
		_warning.Text = warning ?? "";
		_warning.IsVisible = warning is not null;
		_busy.IsVisible = busy;
		_buttons.Children.Clear();
		_buttons.Children.AddRange(buttons.OfType<Button>());
	}

	private async Task PrepareAsync()
	{
		using var work = _work = new CancellationTokenSource();
		Show("Starting…", null, [CloseButton("Cancel", primary: false)], busy: true);
		var progress = new Progress<string>(text => { if (_work == work && _busy.IsVisible) _note.Text = text; });
		try
		{
			// not on the window's thread: unpacking and checking take a while
			var prepared = await Task.Run(() => _offer.Prepare!(progress, work.Token));
			Ready(prepared);
		}
		catch (OperationCanceledException) { }
		catch (Exception e) { Show(_offer.Note, e.Message, [CloseButton("Close", primary: false), Button("Try again", primary: true, PrepareAsync)]); }
		finally { _work = null; }
	}

	private void Ready(Prepared prepared, string? refused = null)
	{
		static string List(IReadOnlyList<PreflightProblem> problems) => string.Join("\n", problems.Select(p => $"• {p.What.Replace(":", " ")}: {p.Message}"));
		var breaks = prepared.Findings.WouldBreak;
		var already = prepared.Findings.BrokenAlready;
		var parts = new List<string>();
		if (refused is not null) parts.Add($"⚠ {refused}");
		if (breaks.Count > 0) parts.Add($"⚠ These work now and would stop working with {prepared.To}:\n{List(breaks)}");
		if (already.Count > 0) parts.Add($"These do not work now either:\n{List(already)}");
		var note = $"Ready. LabOrchestra restarts, so devices disconnect for a moment. Your settings are backed up first, and if {prepared.To} does not start, {prepared.From} is put back.";
		var go = Button(breaks.Count > 0 ? $"{_offer.Confirm} anyway" : _offer.Confirm, primary: breaks.Count == 0, async () =>
		{
			Show("Handing over to the installer…", null, [], busy: true);
			string? no;
			try { no = await _offer.Switch!(prepared); }
			catch (Exception e) { no = e.Message; }
			if (no is not null) Ready(prepared, no);
		});
		// with something to lose, not going on is what Return does
		Show(note, parts.Count > 0 ? string.Join("\n\n", parts) : null, [CloseButton("Cancel", primary: breaks.Count > 0), go]);
	}
}
