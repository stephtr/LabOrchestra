using System.Collections.ObjectModel;
using System.Globalization;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Controls.Templates;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Styling;
using Avalonia.Threading;
using LabOrchestra.Tray.Core;

namespace LabOrchestra.Tray;

/// <summary>The logs, where there is no dashboard to read them in: the server's (and its devices'), this app's, the updater's, and what the server program
/// printed since it was started here (what there is when the server does not come up). Level, time, search, live; entries can be selected and copied.</summary>
public sealed class LogWindow : Window
{
	private static readonly (string Label, LogSeverity Level)[] Levels =
	[
		("All levels", LogSeverity.Debug), ("Info and above", LogSeverity.Info), ("Warnings and errors", LogSeverity.Warning), ("Errors only", LogSeverity.Error),
	];

	private enum From { Any, LastStart, Now, Window }

	/// <summary>The choices of the time list. "Since last start": the start of the program whose log is shown (<see cref="LogReader.LastStart"/>);
	/// "From now on": the moment it was chosen, to watch what one action does.</summary>
	private static readonly (string Label, From From, TimeSpan? Within)[] Times =
	[
		("Any time", From.Any, null), ("Since last start", From.LastStart, null), ("From now on", From.Now, null), ("Last 15 minutes", From.Window, TimeSpan.FromMinutes(15)),
		("Last hour", From.Window, TimeSpan.FromHours(1)), ("Last 6 hours", From.Window, TimeSpan.FromHours(6)), ("Last 24 hours", From.Window, TimeSpan.FromHours(24)),
	];

	private const int DefaultLevel = 1;
	/// <summary>From this width of the content on, the toolbar is one row; below, two (the controls never overlap).</summary>
	private const double OneRowWidth = 900;

	private static readonly FontFamily Mono = new("Cascadia Mono, Menlo, Consolas, monospace");
	private const double TimeFontSize = 12;
	/// <summary>Wide enough for the longest time shown (<c>Dec 31 23:59</c>, an entry of another day) and a gap; checked by the window test.</summary>
	private const double TimeColumn = 108;

	private readonly string _logsDir;
	private readonly Func<string> _serverOutput;
	private readonly ComboBox _kind = new() { Width = 180 };
	private readonly ComboBox _level = new() { Width = 170 };
	private readonly ComboBox _time = new() { Width = 150 };
	private readonly TextBox _search = new() { PlaceholderText = "Search", MinWidth = 140, Classes = { "clearButton" } };
	private readonly Button _copy = Ui.Secondary("Copy");
	private readonly Button _folder = Ui.Secondary("Open Folder");
	private readonly StackPanel _bar = new() { Spacing = 8 };
	private readonly Grid _top = new() { ColumnSpacing = 8 };
	private readonly Grid _filters = new() { ColumnSpacing = 8 };
	private readonly TextBlock _count = Ui.Text("", 12, "LoMuted");
	private readonly Button _latest = Ui.Secondary("Jump to latest");
	private readonly ObservableCollection<LogLine> _items = [];
	private readonly ListBox _list = new() { SelectionMode = SelectionMode.Multiple | SelectionMode.Toggle, Background = Brushes.Transparent, Padding = new Thickness(6, 6, 14, 6), BorderThickness = new Thickness(0) };
	private readonly StackPanel _empty = new() { Spacing = 10, HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center, MaxWidth = 440 };
	private readonly TextBlock _emptyTitle = Ui.Text("", 14, weight: FontWeight.SemiBold);
	private readonly TextBlock _emptyText = Ui.Text("", 12, "LoMuted");
	private readonly Button _clearFilters = Ui.Secondary("Show everything");
	private readonly DispatcherTimer _timer = new() { Interval = TimeSpan.FromSeconds(1) };
	private List<LogLine> _all = [];
	private List<LogLine> _shown = [];
	private string _signature = "\0";
	private bool? _oneRow;
	private DateTime _chosenAt;
	private DateTime? _since;

	public LogWindow(string logsDir, Func<string> serverOutput, LogKind first = LogKind.Server)
	{
		Title = "Log – LabOrchestra Server";
		Width = 1000;
		Height = 640;
		MinWidth = 560;
		MinHeight = 360;
		_logsDir = logsDir;
		_serverOutput = serverOutput;

		foreach (var kind in Enum.GetValues<LogKind>()) _kind.Items.Add(LogReader.Title(kind));
		foreach (var (label, _) in Levels) _level.Items.Add(label);
		foreach (var (label, _, _) in Times) _time.Items.Add(label);
		_kind.SelectedIndex = (int)first;
		_level.SelectedIndex = DefaultLevel;
		_time.SelectedIndex = 0;
		Avalonia.Automation.AutomationProperties.SetName(_kind, "Log");
		Avalonia.Automation.AutomationProperties.SetName(_level, "Level");
		Avalonia.Automation.AutomationProperties.SetName(_time, "Time");
		Avalonia.Automation.AutomationProperties.SetName(_search, "Search");
		_kind.SelectionChanged += (_, _) => { _signature = "\0"; Refresh(follow: true); };
		_level.SelectionChanged += (_, _) => Refresh(follow: true);
		_time.SelectionChanged += (_, _) => { _chosenAt = DateTime.Now; Refresh(follow: true); };
		_search.TextChanged += (_, _) => Refresh(follow: true);
		_search.KeyDown += (_, e) => { if (e.Key == Key.Escape && !string.IsNullOrEmpty(_search.Text)) { _search.Text = ""; e.Handled = true; } };

		_copy.MinWidth = 80;
		ToolTip.SetTip(_copy, "Copies the selected entries, or all that are shown when none is selected (also Ctrl+C / ⌘C)");
		_copy.Click += async (_, _) =>
		{
			_copy.Content = await Ui.CopyAsync(Clipboard, CopyText()) ? "Copied" : "Not copied";
			await Task.Delay(1500);
			_copy.Content = "Copy";
		};
		ToolTip.SetTip(_folder, logsDir);
		_folder.Click += (_, _) => Browser.OpenFolder(_logsDir);
		foreach (var control in new Control[] { _kind, _level, _time, _search, _copy, _folder })
		{
			control.VerticalAlignment = VerticalAlignment.Center;
			control.Height = 32; // one height for the whole toolbar
		}
		foreach (var button in new[] { _copy, _folder }) { button.Padding = new Thickness(14, 0); button.VerticalContentAlignment = VerticalAlignment.Center; }
		_search.HorizontalAlignment = HorizontalAlignment.Stretch;
		_search.VerticalContentAlignment = VerticalAlignment.Center;
		_bar.Children.Add(_top);
		_bar.Children.Add(_filters);

		// only the entries in view are made (a list that lays out thousands of lines at once makes scrolling crawl); a click selects an entry, Ctrl/Cmd+C copies
		Styles.Add(new Style(x => x.OfType<ListBoxItem>())
		{
			Setters = { new Setter(MinHeightProperty, 0.0), new Setter(PaddingProperty, new Thickness(8, 3)), new Setter(CornerRadiusProperty, new CornerRadius(5)), new Setter(HorizontalContentAlignmentProperty, HorizontalAlignment.Stretch) },
		});
		_list.ItemsSource = _items;
		_list.ItemsPanel = new FuncTemplate<Panel?>(() => new VirtualizingStackPanel());
		_list.ItemTemplate = new FuncDataTemplate<LogLine>((line, _) => line is null ? new Border() : Entry(line), supportsRecycling: false);
		ScrollViewer.SetHorizontalScrollBarVisibility(_list, ScrollBarVisibility.Disabled); // messages wrap: nothing to scroll sideways, also in a narrow window
		_list.SelectionChanged += (_, _) => UpdateFooter();

		_clearFilters.Click += (_, _) => { _level.SelectedIndex = 0; _time.SelectedIndex = 0; _search.Text = ""; };
		_empty.Children.Add(_emptyTitle);
		_empty.Children.Add(_emptyText);
		_empty.Children.Add(_clearFilters);
		_emptyTitle.TextAlignment = _emptyText.TextAlignment = TextAlignment.Center;
		_clearFilters.HorizontalAlignment = HorizontalAlignment.Center;
		var body = new Border { CornerRadius = new CornerRadius(10), BorderThickness = new Thickness(1), ClipToBounds = true, Child = new Grid { Children = { _list, _empty } } }
			.Paint(Border.BackgroundProperty, "LoCard").Paint(Border.BorderBrushProperty, "LoCardLine");
		body.Classes.Add("lo-card"); // selecting never moves the window

		_latest.Padding = new Thickness(10, 3);
		_latest.MinWidth = 0;
		_latest.FontSize = 12;
		_latest.IsVisible = false;
		_latest.Click += (_, _) => ScrollToEnd();
		_count.VerticalAlignment = VerticalAlignment.Center;
		var footer = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), MinHeight = 26, Children = { _count, _latest } };
		Grid.SetColumn(_latest, 1);

		var layout = new Grid { RowDefinitions = new RowDefinitions("Auto,*,Auto"), RowSpacing = 10, Margin = new Thickness(20, 12, 20, 14), Children = { _bar, body, footer } };
		Grid.SetRow(body, 1);
		Grid.SetRow(footer, 2);
		layout.SizeChanged += (_, e) => ArrangeBar(e.NewSize.Width);
		Ui.Dress(this, layout);
		CanResize = true;

		KeyDown += (_, e) =>
		{
			var command = e.KeyModifiers.HasFlag(KeyModifiers.Control) || e.KeyModifiers.HasFlag(KeyModifiers.Meta);
			if (command && e.Key == Key.F) { _search.Focus(); _search.SelectAll(); e.Handled = true; }
		};
		_list.KeyDown += async (_, e) =>
		{
			var command = e.KeyModifiers.HasFlag(KeyModifiers.Control) || e.KeyModifiers.HasFlag(KeyModifiers.Meta);
			if (command && e.Key == Key.C) { e.Handled = true; await Ui.CopyAsync(Clipboard, CopyText()); }
			else if (command && e.Key == Key.A) { e.Handled = true; _list.SelectAll(); }
			else if (e.Key == Key.Escape) { _list.SelectedItems?.Clear(); e.Handled = true; }
		};

		ActualThemeVariantChanged += (_, _) => Draw(follow: false, rebuild: true);
		Opened += (_, _) =>
		{
			if (_list.Scroll is ScrollViewer scroll) scroll.ScrollChanged += (_, _) => _latest.IsVisible = _items.Count > 0 && !IsAtEnd;
			Refresh(follow: true);
			_timer.Start();
		};
		Closed += (_, _) => _timer.Stop();
		_timer.Tick += (_, _) => Refresh(follow: false);
	}

	/// <summary>One row when there is room: log, search, level, time, copy, folder. Else two: the log with the buttons at the right, then search, level
	/// and time. Each row is its own grid, so that a button never takes the width of a list below it.</summary>
	private void ArrangeBar(double width)
	{
		var oneRow = width >= OneRowWidth;
		if (_oneRow == oneRow) return;
		_oneRow = oneRow;
		_top.Children.Clear();
		_filters.Children.Clear();
		void Place(Grid grid, Control control, int column) { Grid.SetColumn(control, column); grid.Children.Add(control); }
		if (oneRow)
		{
			_top.ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto,Auto,Auto,Auto");
			Place(_top, _kind, 0); Place(_top, _search, 1); Place(_top, _level, 2); Place(_top, _time, 3); Place(_top, _copy, 4); Place(_top, _folder, 5);
		}
		else
		{
			_top.ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto,Auto");
			Place(_top, _kind, 0); Place(_top, _copy, 2); Place(_top, _folder, 3);
			_filters.ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto");
			Place(_filters, _search, 0); Place(_filters, _level, 1); Place(_filters, _time, 2);
		}
		_filters.IsVisible = !oneRow;
	}

	private LogKind Kind => (LogKind)Math.Max(0, _kind.SelectedIndex);
	private bool Filtered => _level.SelectedIndex > 0 || _time.SelectedIndex > 0 || !string.IsNullOrWhiteSpace(_search.Text);

	/// <summary>Reads the log again if it has grown, and draws what the level, the time and the search let through. While the view is at its end it stays there.</summary>
	private void Refresh(bool follow)
	{
		var output = _serverOutput();
		var signature = LogReader.Signature(Kind, _logsDir, output);
		if (signature != _signature)
		{
			_signature = signature;
			_all = LogReader.Read(Kind, _logsDir, output);
		}
		var time = Times[Math.Max(0, _time.SelectedIndex)];
		_since = time.From switch { From.LastStart => LogReader.LastStart(Kind, _all, _logsDir), From.Now => _chosenAt, _ => null };
		_shown = LogReader.Filter(_all, Levels[Math.Max(0, _level.SelectedIndex)].Level, _search.Text ?? "", time.Within, since: _since);
		Draw(follow, rebuild: false);
	}

	private IBrush Brush(string key) => this.TryFindResource(key, ActualThemeVariant, out var found) && found is IBrush brush ? brush : Brushes.Gray;

	/// <summary>The time of an entry as short as it can be: the time of day for today, with the date before it for other days, nothing when it has none.</summary>
	private static string When(LogLine line) =>
		line.Time == default ? "" : line.Time.ToString(line.Time.Date == DateTime.Today ? "HH:mm:ss" : "MMM d HH:mm", CultureInfo.InvariantCulture);

	/// <summary>One entry in columns: time, level, source, message; a traceback under it, across the last three.</summary>
	private Control Entry(LogLine line)
	{
		var (tone, label) = line.Level switch
		{
			LogSeverity.Debug => ("LoMuted", "Debug"), LogSeverity.Warning => ("LoWarn", "Warning"), LogSeverity.Error => ("LoBad", "Error"),
			LogSeverity.Critical => ("LoBad", "Critical"), _ => ("LoAccent", "Info"),
		};
		var serious = line.Level >= LogSeverity.Error;
		var row = new Grid { ColumnDefinitions = new ColumnDefinitions($"{TimeColumn},62,112,*"), RowDefinitions = new RowDefinitions("Auto,Auto") };
		void Cell(Control cell, int column, int row0 = 0, int span = 1) { Grid.SetColumn(cell, column); Grid.SetRow(cell, row0); Grid.SetColumnSpan(cell, span); row.Children.Add(cell); }
		Cell(new TextBlock { Text = When(line), FontFamily = Mono, FontSize = TimeFontSize, LineHeight = 18, Foreground = Brush("LoMuted") }, 0);
		Cell(new TextBlock { Text = label, FontSize = 11.5, LineHeight = 18, FontWeight = FontWeight.SemiBold, Foreground = Brush(tone) }, 1);
		var source = new TextBlock { Text = line.Source, FontSize = 12, LineHeight = 18, Foreground = Brush("LoMuted"), TextTrimming = TextTrimming.CharacterEllipsis, Margin = new Thickness(0, 0, 10, 0) };
		if (line.Source.Length > 14) ToolTip.SetTip(source, line.Source);
		Cell(source, 2);
		Cell(new TextBlock { Text = line.Message, FontSize = 12.5, LineHeight = 18, TextWrapping = TextWrapping.Wrap, Foreground = Brush(serious ? "LoBad" : line.Level == LogSeverity.Debug ? "LoMuted" : "LoInk"), FontWeight = serious ? FontWeight.Medium : FontWeight.Normal }, 3);
		if (line.Detail is { } detail)
		{
			var lines = new TextBlock { Text = detail, FontFamily = Mono, FontSize = 11.5, LineHeight = 17, TextWrapping = TextWrapping.Wrap, Foreground = Brush("LoMuted") };
			var block = new Border { Child = lines, BorderThickness = new Thickness(2, 0, 0, 0), Padding = new Thickness(10, 2, 0, 2), Margin = new Thickness(0, 4, 0, 2), BorderBrush = Brush(serious ? "LoBad" : "LoCardLine") };
			Cell(block, 1, 1, 3);
		}
		return row;
	}

	/// <summary>What Copy and Ctrl/Cmd+C take: the selected entries, or all that are shown when none is selected.</summary>
	private string CopyText()
	{
		var chosen = _list.SelectedItems?.OfType<LogLine>().ToList() ?? [];
		if (chosen.Count == 0) chosen = _shown;
		return string.Join("\n", chosen.Select(LogReader.Format));
	}

	private void UpdateFooter()
	{
		var selected = _list.SelectedItems?.Count ?? 0;
		var count = _shown.Count == _all.Count ? $"{_all.Count:N0} entries" : $"{_shown.Count:N0} of {_all.Count:N0} entries";
		if (_since is { } since) count += $" since {since.ToString(since.Date == DateTime.Today ? "HH:mm:ss" : "MMM d HH:mm", CultureInfo.InvariantCulture)}";
		_count.Text = selected > 0 ? $"{count} · {selected:N0} selected" : count;
	}

	private void ScrollToEnd()
	{
		if (_items.Count > 0) Dispatcher.UIThread.Post(() => { _list.ScrollIntoView(_items.Count - 1); _latest.IsVisible = false; }, DispatcherPriority.Background);
	}

	/// <summary>Brings the list to what is shown. Lines that came at the end are added (the scroll position stays); anything else is made anew. At the end it stays at the end.</summary>
	private void Draw(bool follow, bool rebuild)
	{
		UpdateFooter();
		var empty = _shown.Count == 0;
		_empty.IsVisible = empty;
		_list.IsVisible = !empty;
		if (empty)
		{
			var filtered = _all.Count > 0;
			_emptyTitle.Text = filtered ? "Nothing matches" : "No entries yet";
			_emptyText.Text = Times[Math.Max(0, _time.SelectedIndex)].From == From.Now && _all.Count > 0
				? "Nothing has been logged since you chose From now on. New entries appear here as they come."
				: filtered ? "No entry fits the level, the time and the search chosen." : EmptyText();
			if (Times[Math.Max(0, _time.SelectedIndex)].From == From.Now) _emptyTitle.Text = "Waiting for new entries";
			_clearFilters.IsVisible = filtered && Filtered;
		}
		var atEnd = follow || IsAtEnd || _list.Scroll is null;
		var same = !rebuild && !follow && _items.Count <= _shown.Count && _items.Count > 0 && _items[0] == _shown[0] && _items[^1] == _shown[_items.Count - 1];
		if (same)
		{
			if (_items.Count == _shown.Count) return; // nothing new
			for (var i = _items.Count; i < _shown.Count; i++) _items.Add(_shown[i]);
		}
		else
		{
			var scroll = _list.Scroll as ScrollViewer;
			var offset = scroll?.Offset ?? default;
			_items.Clear();
			foreach (var line in _shown) _items.Add(line);
			if (!atEnd && scroll is not null) Dispatcher.UIThread.Post(() => scroll.Offset = offset, DispatcherPriority.Background);
		}
		if (atEnd) ScrollToEnd();
		else _latest.IsVisible = _items.Count > 0;
	}

	private string EmptyText() => Kind switch
	{
		LogKind.Output => "The server has printed nothing since this app started it. It may have been started by something else; its own log is under Server and devices.",
		LogKind.Server => $"The server has not written a log yet. It writes one file a day into {_logsDir}.",
		LogKind.Updates => "No update has been installed on this computer yet.",
		_ => $"This app has not written anything yet ({_logsDir}).",
	};

	/// <summary>For the window test: what is shown now, as text.</summary>
	internal string ShownText => string.Join("\n", _shown.Select(LogReader.Format));

	/// <summary>For the window test: whether the list shows its last entry (it follows the log while it does).</summary>
	internal bool IsAtEnd => _list.Scroll is ScrollViewer scroll && scroll.Offset.Y + scroll.Viewport.Height >= scroll.Extent.Height - 6;

	/// <summary>For the window test: scrolls to the top.</summary>
	internal void ScrollToTop() => ((ScrollViewer)_list.Scroll!).Offset = default;

	/// <summary>For the window test: pairs of toolbar controls that overlap, by their accessible names or texts (none, at any width).</summary>
	internal List<string> Overlaps()
	{
		string Name(Control c) => Avalonia.Automation.AutomationProperties.GetName(c) is { Length: > 0 } name ? name : c is ContentControl { Content: string text } ? text : c.GetType().Name;
		var controls = _top.Children.Concat(_filters.Children).Where(c => c.IsVisible).ToList();
		Rect At(Control c) => c.TranslatePoint(default, _bar) is { } p ? new Rect(p, c.Bounds.Size) : c.Bounds;
		var found = new List<string>();
		for (var i = 0; i < controls.Count; i++)
		for (var j = i + 1; j < controls.Count; j++)
			if (At(controls[i]).Deflate(0.5).Intersects(At(controls[j]).Deflate(0.5))) found.Add($"{Name(controls[i])} / {Name(controls[j])}");
		foreach (var c in controls)
			if (At(c).Right > _bar.Bounds.Width + 0.5 || c.Bounds.Width < 40) found.Add($"{Name(c)} does not fit ({c.Bounds.Width:0} px wide, ends at {At(c).Right:0} of {_bar.Bounds.Width:0})");
		return found;
	}

	/// <summary>For the window test: the times that do not fit their column with a gap of 8 px after them (none), measured in the font the window uses.</summary>
	internal static List<string> TimesTooWide()
	{
		var widest = new[] { new DateTime(2026, 12, 31, 23, 59, 59), new DateTime(2026, 5, 28, 22, 48, 58), DateTime.Today.AddHours(23.999) };
		var tooWide = new List<string>();
		foreach (var time in widest)
		{
			var text = When(new LogLine(time, LogSeverity.Info, "", ""));
			var probe = new TextBlock { Text = text, FontFamily = Mono, FontSize = TimeFontSize };
			probe.Measure(Size.Infinity);
			if (probe.DesiredSize.Width + 8 > TimeColumn) tooWide.Add($"'{text}' is {probe.DesiredSize.Width:0.#} px wide, the column {TimeColumn} px");
		}
		return tooWide;
	}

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
		if (_time.SelectedIndex == time) _chosenAt = DateTime.Now; // choosing the same again counts as choosing it now
		_kind.SelectedIndex = (int)kind;
		_level.SelectedIndex = level;
		_time.SelectedIndex = time;
		_search.Text = search;
		_signature = "\0";
		Refresh(follow: true);
		return ShownText;
	}
}
