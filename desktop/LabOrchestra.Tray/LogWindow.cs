using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Documents;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;
using LabOrchestra.Tray.Core;

namespace LabOrchestra.Tray;

/// <summary>The logs, where there is no dashboard to read them in: the server's (and its devices'), this app's, the updater's, and what the server program
/// printed since it was started here (what there is when the server does not come up). Level, search, live; the text can be selected and copied.</summary>
public sealed class LogWindow : Window
{
	private static readonly (string Label, LogSeverity Level)[] Levels =
	[
		("Everything", LogSeverity.Debug), ("Information and above", LogSeverity.Info), ("Warnings and errors", LogSeverity.Warning), ("Errors only", LogSeverity.Error),
	];

	private const int MostShown = 1500;

	private readonly string _logsDir;
	private readonly Func<string> _serverOutput;
	private readonly ComboBox _kind = new() { MinWidth = 170 };
	private readonly ComboBox _level = new() { MinWidth = 190 };
	private readonly TextBox _search = new() { PlaceholderText = "Search", MinWidth = 160 };
	private readonly TextBlock _count = Ui.Text("", 12, "LoMuted");
	private readonly SelectableTextBlock _text = new() { FontSize = 12, LineHeight = 17, TextWrapping = TextWrapping.NoWrap, FontFamily = new FontFamily("Cascadia Mono, Menlo, Consolas, monospace") };
	private readonly ScrollViewer _scroll;
	private readonly DispatcherTimer _timer = new() { Interval = TimeSpan.FromSeconds(1) };
	private List<LogLine> _all = [];
	private List<LogLine> _shown = [];
	private string _signature = "\0";
	private string _drawn = "";

	public LogWindow(string logsDir, Func<string> serverOutput, LogKind first = LogKind.Server)
	{
		Title = "Log – LabOrchestra Server";
		Width = 980;
		Height = 620;
		MinWidth = 600;
		MinHeight = 320;
		_logsDir = logsDir;
		_serverOutput = serverOutput;

		foreach (var kind in Enum.GetValues<LogKind>()) _kind.Items.Add(LogReader.Title(kind));
		foreach (var (label, _) in Levels) _level.Items.Add(label);
		_kind.SelectedIndex = (int)first;
		_level.SelectedIndex = 1;
		Avalonia.Automation.AutomationProperties.SetName(_kind, "Log");
		Avalonia.Automation.AutomationProperties.SetName(_level, "Level");
		Avalonia.Automation.AutomationProperties.SetName(_search, "Search");
		_kind.SelectionChanged += (_, _) => { _signature = "\0"; Refresh(follow: true); };
		_level.SelectionChanged += (_, _) => Refresh(follow: true);
		_search.TextChanged += (_, _) => Refresh(follow: true);

		var copy = Ui.Secondary("Copy");
		copy.MinWidth = 70;
		copy.Click += async (_, _) =>
		{
			var shown = string.Join("\n", _shown.Select(LogReader.Format));
			copy.Content = await Ui.CopyAsync(Clipboard, shown) ? "Copied" : "Not copied";
			await Task.Delay(1500);
			copy.Content = "Copy";
		};
		var folder = Ui.Secondary("Open Folder");
		folder.Click += (_, _) => Browser.OpenFolder(_logsDir);

		var bar = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,Auto,*,Auto,Auto,Auto"), ColumnSpacing = 8 };
		void Put(Control control, int column) { Grid.SetColumn(control, column); bar.Children.Add(control); }
		Put(_kind, 0);
		Put(_level, 1);
		_search.HorizontalAlignment = HorizontalAlignment.Stretch;
		Put(_search, 2);
		_count.VerticalAlignment = VerticalAlignment.Center;
		_count.Margin = new Thickness(4, 0);
		Put(_count, 3);
		Put(copy, 4);
		Put(folder, 5);

		_scroll = new ScrollViewer { HorizontalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Auto, Padding = new Thickness(14, 10, 14, 10), Content = _text };
		var body = new Border { CornerRadius = new CornerRadius(10), BorderThickness = new Thickness(1), ClipToBounds = true, Child = _scroll }
			.Paint(Border.BackgroundProperty, "LoCard").Paint(Border.BorderBrushProperty, "LoCardLine");
		body.Classes.Add("lo-card"); // selecting text never moves the window
		var layout = new Grid { RowDefinitions = new RowDefinitions("Auto,*"), RowSpacing = 12, Margin = new Thickness(20, 12, 20, 20), Children = { bar, body } };
		Grid.SetRow(body, 1);
		Ui.Dress(this, layout);
		CanResize = true;

		ActualThemeVariantChanged += (_, _) => Draw(follow: false, force: true);
		Opened += (_, _) => { Refresh(follow: true); _timer.Start(); };
		Closed += (_, _) => _timer.Stop();
		_timer.Tick += (_, _) => Refresh(follow: false);
	}

	private LogKind Kind => (LogKind)Math.Max(0, _kind.SelectedIndex);

	/// <summary>Reads the log again if it has grown, and draws what the level and the search let through. While the view is at its end it stays there.</summary>
	private void Refresh(bool follow)
	{
		var output = _serverOutput();
		var signature = LogReader.Signature(Kind, _logsDir, output);
		if (signature != _signature)
		{
			_signature = signature;
			_all = LogReader.Read(Kind, _logsDir, output);
		}
		_shown = LogReader.Filter(_all, Levels[Math.Max(0, _level.SelectedIndex)].Level, _search.Text ?? "");
		Draw(follow, force: false);
	}

	private IBrush Brush(string key) => this.TryFindResource(key, ActualThemeVariant, out var found) && found is IBrush brush ? brush : Brushes.Gray;

	private void Draw(bool follow, bool force)
	{
		var shown = _shown.Count > MostShown ? _shown.GetRange(_shown.Count - MostShown, MostShown) : _shown;
		var key = shown.Count + ":" + (shown.Count > 0 ? shown[^1].Time.Ticks + shown[^1].Message : "") + ":" + (_all.Count > 0 ? _all[^1].Time.Ticks : 0) + ":" + _kind.SelectedIndex + _level.SelectedIndex + _search.Text;
		_count.Text = _shown.Count == _all.Count ? $"{_all.Count} entries" : $"{_shown.Count} of {_all.Count}";
		if (!force && key == _drawn) return;
		_drawn = key;
		var atEnd = follow || _scroll.Offset.Y + _scroll.Viewport.Height >= _scroll.Extent.Height - 6;
		var inlines = new InlineCollection();
		if (shown.Count == 0) inlines.Add(new Run(_all.Count == 0 ? EmptyText() : "Nothing matches the level and the search.") { Foreground = Brush("LoMuted") });
		var ink = Brush("LoInk");
		var muted = Brush("LoMuted");
		foreach (var line in shown)
		{
			var tone = line.Level switch { LogSeverity.Warning => Brush("LoWarn"), LogSeverity.Error or LogSeverity.Critical => Brush("LoBad"), LogSeverity.Debug => muted, _ => ink };
			if (inlines.Count > 0) inlines.Add(new LineBreak());
			inlines.Add(new Run(LogReader.Header(line)) { Foreground = tone, FontWeight = line.Level >= LogSeverity.Error ? FontWeight.SemiBold : FontWeight.Normal });
			if (line.Detail is { } detail)
			{
				inlines.Add(new LineBreak());
				inlines.Add(new Run(detail) { Foreground = muted });
			}
		}
		_text.Inlines = inlines;
		if (atEnd) Dispatcher.UIThread.Post(() => _scroll.ScrollToEnd(), DispatcherPriority.Background);
	}

	private string EmptyText() => Kind switch
	{
		LogKind.Output => "The server has printed nothing since this app started it (it may have been started by something else).",
		LogKind.Server => $"There is no server log yet in {_logsDir}.",
		_ => $"There is nothing in this log yet ({_logsDir}).",
	};

	/// <summary>For the window test: what is shown now, as text.</summary>
	internal string ShownText => string.Join("\n", _shown.Select(LogReader.Format));

	/// <summary>For the window test: changes what the window shows, then says what it shows.</summary>
	internal string Use(LogKind kind, int level, string search)
	{
		_kind.SelectedIndex = (int)kind;
		_level.SelectedIndex = level;
		_search.Text = search;
		_signature = "\0";
		Refresh(follow: true);
		return ShownText;
	}
}
