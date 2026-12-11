using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Templates;
using Avalonia.Data;
using Avalonia.Input;
using Avalonia.Styling;
using System.Collections.ObjectModel;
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

	private static readonly (string Label, TimeSpan? Within)[] Times =
	[
		("Any time", null), ("Last 15 minutes", TimeSpan.FromMinutes(15)), ("Last hour", TimeSpan.FromHours(1)), ("Last 6 hours", TimeSpan.FromHours(6)), ("Last 24 hours", TimeSpan.FromHours(24)),
	];

	private readonly string _logsDir;
	private readonly Func<string> _serverOutput;
	private readonly ComboBox _kind = new() { MinWidth = 170 };
	private readonly ComboBox _level = new() { MinWidth = 190 };
	private readonly ComboBox _time = new() { MinWidth = 150 };
	private readonly TextBox _search = new() { PlaceholderText = "Search", MinWidth = 160 };
	private readonly TextBlock _count = Ui.Text("", 12, "LoMuted");
	private static readonly FontFamily Mono = new("Cascadia Mono, Menlo, Consolas, monospace");
	private readonly ObservableCollection<LogLine> _items = [];
	private readonly ListBox _list = new() { SelectionMode = SelectionMode.Multiple | SelectionMode.Toggle, Background = Brushes.Transparent, Padding = new Thickness(8, 6), BorderThickness = new Thickness(0) };
	private readonly TextBlock _empty = Ui.Text("", 12, "LoMuted");
	private readonly DispatcherTimer _timer = new() { Interval = TimeSpan.FromSeconds(1) };
	private List<LogLine> _all = [];
	private List<LogLine> _shown = [];
	private string _signature = "\0";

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
		foreach (var (label, _) in Times) _time.Items.Add(label);
		_time.SelectedIndex = 0;
		Avalonia.Automation.AutomationProperties.SetName(_time, "Time");
		_time.SelectionChanged += (_, _) => Refresh(follow: true);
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
			copy.Content = await Ui.CopyAsync(Clipboard, CopyText()) ? "Copied" : "Not copied";
			await Task.Delay(1500);
			copy.Content = "Copy";
		};
		var folder = Ui.Secondary("Open Folder");
		folder.Click += (_, _) => Browser.OpenFolder(_logsDir);

		var bar = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,Auto,Auto,*,Auto,Auto,Auto"), ColumnSpacing = 8 };
		void Put(Control control, int column) { Grid.SetColumn(control, column); bar.Children.Add(control); }
		Put(_kind, 0);
		Put(_level, 1);
		Put(_time, 2);
		_search.HorizontalAlignment = HorizontalAlignment.Stretch;
		Put(_search, 3);
		_count.VerticalAlignment = VerticalAlignment.Center;
		_count.Margin = new Thickness(4, 0);
		Put(_count, 4);
		Put(copy, 5);
		Put(folder, 6);

		// only the lines in view are made (a list that lays out thousands of lines at once makes scrolling crawl); a click selects an entry, Ctrl/Cmd+C copies them
		Styles.Add(new Style(x => x.OfType<ListBoxItem>()) { Setters = { new Setter(MinHeightProperty, 0.0), new Setter(PaddingProperty, new Thickness(6, 1)), new Setter(CornerRadiusProperty, new CornerRadius(4)) } });
		_list.ItemsSource = _items;
		_list.ItemsPanel = new FuncTemplate<Panel?>(() => new VirtualizingStackPanel());
		_list.ItemTemplate = new FuncDataTemplate<LogLine>((line, _) => line is null ? new Border() : Entry(line), supportsRecycling: false);
		ScrollViewer.SetHorizontalScrollBarVisibility(_list, Avalonia.Controls.Primitives.ScrollBarVisibility.Auto);
		_list.KeyDown += async (_, e) =>
		{
			var command = e.KeyModifiers.HasFlag(KeyModifiers.Control) || e.KeyModifiers.HasFlag(KeyModifiers.Meta);
			if (command && e.Key == Key.C) { e.Handled = true; await Ui.CopyAsync(Clipboard, CopyText()); }
			else if (command && e.Key == Key.A) { e.Handled = true; _list.SelectAll(); }
		};
		var content = new Grid { Children = { _list, _empty } };
		_empty.Margin = new Thickness(16, 12);
		_empty.VerticalAlignment = VerticalAlignment.Top;
		var body = new Border { CornerRadius = new CornerRadius(10), BorderThickness = new Thickness(1), ClipToBounds = true, Child = content }
			.Paint(Border.BackgroundProperty, "LoCard").Paint(Border.BorderBrushProperty, "LoCardLine");
		body.Classes.Add("lo-card"); // selecting text never moves the window
		var layout = new Grid { RowDefinitions = new RowDefinitions("Auto,*"), RowSpacing = 12, Margin = new Thickness(20, 12, 20, 20), Children = { bar, body } };
		Grid.SetRow(body, 1);
		Ui.Dress(this, layout);
		CanResize = true;

		ActualThemeVariantChanged += (_, _) => Draw(follow: false, rebuild: true);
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
		_shown = LogReader.Filter(_all, Levels[Math.Max(0, _level.SelectedIndex)].Level, _search.Text ?? "", Times[Math.Max(0, _time.SelectedIndex)].Within);
		Draw(follow, rebuild: false);
	}

	private IBrush Brush(string key) => this.TryFindResource(key, ActualThemeVariant, out var found) && found is IBrush brush ? brush : Brushes.Gray;

	/// <summary>One entry: its line in the colour of its level, and under it the further lines (a traceback).</summary>
	private Control Entry(LogLine line)
	{
		var tone = line.Level switch { LogSeverity.Warning => Brush("LoWarn"), LogSeverity.Error or LogSeverity.Critical => Brush("LoBad"), LogSeverity.Debug => Brush("LoMuted"), _ => Brush("LoInk") };
		var panel = new StackPanel
		{
			Children = { new TextBlock { Text = LogReader.Header(line), Foreground = tone, FontFamily = Mono, FontSize = 12, FontWeight = line.Level >= LogSeverity.Error ? FontWeight.SemiBold : FontWeight.Normal } },
		};
		if (line.Detail is { } detail) panel.Children.Add(new TextBlock { Text = detail, Foreground = Brush("LoMuted"), FontFamily = Mono, FontSize = 12 });
		return panel;
	}

	/// <summary>What Copy and Ctrl/Cmd+C take: the selected entries, or all that are shown when none is selected.</summary>
	private string CopyText()
	{
		var chosen = _list.SelectedItems?.OfType<LogLine>().ToList() ?? [];
		if (chosen.Count == 0) chosen = _shown;
		return string.Join("\n", chosen.Select(LogReader.Format));
	}

	/// <summary>Brings the list to what is shown. Lines that came at the end are added (the scroll position stays); anything else is made anew. At the end it stays at the end.</summary>
	private void Draw(bool follow, bool rebuild)
	{
		_count.Text = _shown.Count == _all.Count ? $"{_all.Count} entries" : $"{_shown.Count} of {_all.Count}";
		_empty.Text = _shown.Count > 0 ? "" : _all.Count == 0 ? EmptyText() : "Nothing matches the level and the search.";
		var scroll = _list.Scroll as ScrollViewer;
		var atEnd = follow || scroll is null || scroll.Offset.Y + scroll.Viewport.Height >= scroll.Extent.Height - 6;
		var same = !rebuild && !follow && _items.Count <= _shown.Count && _items.Count > 0 && _items[0] == _shown[0] && _items[^1] == _shown[_items.Count - 1];
		if (same)
		{
			if (_items.Count == _shown.Count) return; // nothing new
			for (var i = _items.Count; i < _shown.Count; i++) _items.Add(_shown[i]);
		}
		else
		{
			var offset = scroll?.Offset ?? default;
			_items.Clear();
			foreach (var line in _shown) _items.Add(line);
			if (!atEnd && scroll is not null) Dispatcher.UIThread.Post(() => scroll.Offset = offset, DispatcherPriority.Background);
		}
		if (atEnd && _items.Count > 0) Dispatcher.UIThread.Post(() => _list.ScrollIntoView(_items.Count - 1), DispatcherPriority.Background);
	}

	private string EmptyText() => Kind switch
	{
		LogKind.Output => "The server has printed nothing since this app started it (it may have been started by something else).",
		LogKind.Server => $"There is no server log yet in {_logsDir}.",
		_ => $"There is nothing in this log yet ({_logsDir}).",
	};

	/// <summary>For the window test: what is shown now, as text.</summary>
	internal string ShownText => string.Join("\n", _shown.Select(LogReader.Format));

	/// <summary>For the window test: whether the list shows its last entry (it follows the log while it does).</summary>
	internal bool IsAtEnd => _list.Scroll is ScrollViewer scroll && scroll.Offset.Y + scroll.Viewport.Height >= scroll.Extent.Height - 6;

	/// <summary>For the window test: scrolls to the top.</summary>
	internal void ScrollToTop() => ((ScrollViewer)_list.Scroll!).Offset = default;

	/// <summary>For the window test: how long it takes to scroll through the list in steps of a page, laid out every time (milliseconds).</summary>
	internal async Task<long> ScrollThroughAsync()
	{
		var scroll = (ScrollViewer)_list.Scroll!;
		var watch = System.Diagnostics.Stopwatch.StartNew();
		for (var y = 0.0; y < scroll.Extent.Height; y += Math.Max(50, scroll.Viewport.Height / 2))
		{
			scroll.Offset = new Vector(0, y);
			await Dispatcher.UIThread.InvokeAsync(() => { }, DispatcherPriority.Render);
		}
		return watch.ElapsedMilliseconds;
	}

	/// <summary>For the window test: changes what the window shows, then says what it shows.</summary>
	internal string Use(LogKind kind, int level, string search, int time = 0)
	{
		_kind.SelectedIndex = (int)kind;
		_level.SelectedIndex = level;
		_time.SelectedIndex = time;
		_search.Text = search;
		_signature = "\0";
		Refresh(follow: true);
		return ShownText;
	}
}
