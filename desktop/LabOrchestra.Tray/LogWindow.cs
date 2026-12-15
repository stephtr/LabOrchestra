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
using Avalonia.VisualTree;
using LabOrchestra.Tray.Core;

namespace LabOrchestra.Tray;

/// <summary>The logs, where there is no dashboard to read them in: the server's (and its devices'), this app's, the updater's, and what the server program
/// printed since it was started here (what there is when the server does not come up). Level, time, search, live; entries can be selected and copied.</summary>
public sealed class LogWindow : Window
{
	private static readonly (string Label, LogSeverity Level)[] Levels =
	[
		("All levels", LogSeverity.Debug), ("Warnings and errors", LogSeverity.Warning), ("Errors only", LogSeverity.Error),
	];

	private enum From { Any, LastStart, Now, Window }

	/// <summary>The choices of the time list. "Since last start": the start of the program whose log is shown (<see cref="LogReader.LastStart"/>);
	/// "From now on": the moment it was chosen, to watch what one action does.</summary>
	private static readonly (string Label, From From, TimeSpan? Within)[] Times =
	[
		("Any time", From.Any, null), ("Since last start", From.LastStart, null), ("From now on", From.Now, null), ("Last 15 minutes", From.Window, TimeSpan.FromMinutes(15)),
		("Last hour", From.Window, TimeSpan.FromHours(1)), ("Last 6 hours", From.Window, TimeSpan.FromHours(6)), ("Last 24 hours", From.Window, TimeSpan.FromHours(24)),
	];

	private const int DefaultLevel = 0;
	private const double BarSpacing = 8;

	private static readonly FontFamily Mono = new("Cascadia Mono, Menlo, Consolas, monospace");
	private const double TimeFontSize = 12;
	/// <summary>Wide enough for the longest time shown (<c>Dec 31 23:59</c>, an entry of another day) and a gap; checked by the window test.</summary>
	private const double TimeColumn = 108;
	/// <summary>The icon and the name of a level (the longest: Critical).</summary>
	private const double LevelColumn = 82;

	private readonly string _logsDir;
	private readonly Func<string> _serverOutput;
	private readonly ComboBox _kind = new();
	private readonly ComboBox _level = new();
	private readonly ComboBox _time = new();
	private readonly TextBox _search = new() { PlaceholderText = "Search", MinWidth = 140, Classes = { "clearButton" } };
	private readonly TextBlock _copyLabel;
	private readonly Button _copy = IconButton("Copy", CopyIcon);
	private readonly Button _folder = IconButton("Open Folder", FolderIcon);
	private readonly StackPanel _bar = new() { Spacing = 8 };
	private readonly Grid _top = new() { ColumnSpacing = BarSpacing };
	private readonly Grid _filters = new() { ColumnSpacing = BarSpacing };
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
	/// <summary>Whether the files have older entries than the list holds (it holds at most 3000, and what fits in 3 MB).</summary>
	private bool _older;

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
		_level.ItemTemplate = new FuncDataTemplate<string>((label, _) => label is null ? new Border() : LevelChoice(label), supportsRecycling: false);
		_kind.ItemTemplate = new FuncDataTemplate<string>((label, _) => label is null ? new Border() : KindChoice(label), supportsRecycling: false);
		FitLists();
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

		_copyLabel = (TextBlock)((StackPanel)_copy.Content!).Children[1];
		_copy.MinWidth = 96; // "Not copied" does not make it jump
		ToolTip.SetTip(_copy, "Copies the selected entries, or all that are shown when none is selected (also Ctrl+C / ⌘C)");
		_copy.Click += async (_, _) =>
		{
			_copyLabel.Text = await Ui.CopyAsync(Clipboard, CopyText()) ? "Copied" : "Not copied";
			await Task.Delay(1500);
			_copyLabel.Text = "Copy";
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
			// again in the window's own font, which a list has only once it is in the window (measured before, the widest choice came out a little short)
			FitLists();
			_oneRow = null;
			ArrangeBar(_bar.Bounds.Width);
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
		static double Wide(Control c) { if (!double.IsNaN(c.Width)) return c.Width; c.Measure(Size.Infinity); return c.DesiredSize.Width; }
		// one row when everything fits in it at its own width, with the search field at least at its smallest
		var oneRow = width >= Wide(_kind) + _search.MinWidth + Wide(_level) + Wide(_time) + Wide(_copy) + Wide(_folder) + 5 * BarSpacing;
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
			_all = LogReader.Read(Kind, _logsDir, output, out _older);
		}
		var time = Times[Math.Max(0, _time.SelectedIndex)];
		_since = time.From switch { From.LastStart => LogReader.LastStart(Kind, _all, _logsDir), From.Now => _chosenAt, _ => null };
		_shown = LogReader.Filter(_all, Levels[Math.Max(0, _level.SelectedIndex)].Level, _search.Text ?? "", time.Within, since: _since);
		Draw(follow, rebuild: false);
	}

	private IBrush Brush(string key) => this.TryFindResource(key, ActualThemeVariant, out var found) && found is IBrush brush ? brush : Brushes.Gray;

	// outline icons on a 16 x 16 grid, drawn with a round 1.5 stroke (the dashboard's icons are outlines too)
	private const string InfoIcon = "M8,1.75 A6.25,6.25 0 1 1 7.99,1.75 Z M8,7.25 L8,11.25 M8,4.75 L8,4.8";
	private const string WarningIcon = "M8,1.9 L14.4,13.4 L1.6,13.4 Z M8,6.2 L8,9.2 M8,11.2 L8,11.25";
	private const string ErrorIcon = "M8,1.75 A6.25,6.25 0 1 1 7.99,1.75 Z M5.7,5.7 L10.3,10.3 M10.3,5.7 L5.7,10.3";
	private const string CriticalIcon = "M5.4,1.6 L10.6,1.6 L14.4,5.4 L14.4,10.6 L10.6,14.4 L5.4,14.4 L1.6,10.6 L1.6,5.4 Z M8,4.6 L8,8.8 M8,11.1 L8,11.15";
	private const string DebugIcon = "M8,4.75 A3.25,3.25 0 1 1 7.99,4.75 Z";

	private static string KindIcon(LogKind kind) => kind switch
	{
		LogKind.Server => "M2.25,2.5 L13.75,2.5 L13.75,7 L2.25,7 Z M2.25,9 L13.75,9 L13.75,13.5 L2.25,13.5 Z M4.75,4.75 L4.8,4.75 M4.75,11.25 L4.8,11.25", // a rack
		LogKind.Tray => "M2,3 L14,3 L14,13 L2,13 Z M2,6 L14,6", // a window
		LogKind.Updates => "M8,2.5 L8,10 M4.8,7 L8,10.2 L11.2,7 M3,13.5 L13,13.5", // a download
		_ => "M2,3 L14,3 L14,13 L2,13 Z M4.5,6.5 L6.75,8.5 L4.5,10.5 M8.5,10.5 L11.5,10.5", // a terminal
	};

	private const string CopyIcon = "M5.5,5.5 L13.5,5.5 L13.5,13.5 L5.5,13.5 Z M10.5,5.5 L10.5,2.5 L2.5,2.5 L2.5,10.5 L5.5,10.5";
	private const string FolderIcon = "M1.75,3.5 L6.25,3.5 L7.75,5.25 L14.25,5.25 L14.25,12.75 L1.75,12.75 Z";

	/// <summary>An outline icon in a colour of the theme (it follows a switch between light and dark).</summary>
	private static Control Glyph(string data, string tone, double size = 14) => new Viewbox
	{
		Width = size, Height = size, VerticalAlignment = VerticalAlignment.Center,
		Child = new Canvas
		{
			Width = 16, Height = 16,
			Children = { new Avalonia.Controls.Shapes.Path { Data = Geometry.Parse(data), StrokeThickness = 1.5, StrokeLineCap = PenLineCap.Round, StrokeJoin = PenLineJoin.Round }.Paint(Avalonia.Controls.Shapes.Shape.StrokeProperty, tone) },
		},
	};

	/// <summary>A button with an icon before its text (the second child of its content, to change the text: "Copied").</summary>
	private static Button IconButton(string text, string icon)
	{
		var label = new TextBlock { Text = text, VerticalAlignment = VerticalAlignment.Center };
		var button = Ui.Secondary("");
		button.MinWidth = 0;
		button.Content = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 7, Children = { Glyph(icon, "LoInk", 14), label } };
		return button;
	}

	/// <summary>The width a list takes besides its choice: its padding, the arrow and the border.</summary>
	private const double ListChrome = 48;

	private void FitLists()
	{
		FitWidth(_kind, Enum.GetValues<LogKind>().Select(k => KindChoice(LogReader.Title(k))));
		FitWidth(_level, Levels.Select(l => LevelChoice(l.Label)));
		FitWidth(_time, Times.Select(t => (Control)new TextBlock { Text = t.Label }));
	}

	/// <summary>Makes a list as wide as its widest choice, measured in the list's font: none is cut off, and none leaves a gap.</summary>
	private static void FitWidth(ComboBox box, IEnumerable<Control> choices)
	{
		var widest = 0.0;
		foreach (var choice in choices)
		{
			foreach (var text in choice is TextBlock single ? [single] : choice is Panel panel ? panel.Children.OfType<TextBlock>() : [])
			{
				text.FontFamily = box.FontFamily;
				text.FontSize = box.FontSize;
				text.FontWeight = box.FontWeight;
			}
			choice.Measure(Size.Infinity);
			widest = Math.Max(widest, choice.DesiredSize.Width);
		}
		box.Width = Math.Ceiling(widest + ListChrome);
	}

	private static (string Tone, string Label, string Icon) Look(LogSeverity level) => level switch
	{
		LogSeverity.Debug => ("LoMuted", "Debug", DebugIcon), LogSeverity.Warning => ("LoWarn", "Warning", WarningIcon), LogSeverity.Error => ("LoBad", "Error", ErrorIcon),
		LogSeverity.Critical => ("LoBad", "Critical", CriticalIcon), _ => ("LoAccent", "Info", InfoIcon),
	};

	/// <summary>A colour of the theme, faint: the background of a warning or an error.</summary>
	private IBrush Tint(string key, double opacity) => Brush(key) is ISolidColorBrush solid ? new SolidColorBrush(solid.Color, opacity) : Brushes.Transparent;

	/// <summary>A choice of the level list: a stripe per level (info, warning, error), filled for those it shows, then its name.</summary>
	private Control LevelChoice(string label)
	{
		var minimum = Levels.FirstOrDefault(l => l.Label == label).Level;
		var stripes = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 2, VerticalAlignment = VerticalAlignment.Center };
		foreach (var (level, tone) in new[] { (LogSeverity.Info, "LoAccent"), (LogSeverity.Warning, "LoWarn"), (LogSeverity.Error, "LoBad") })
			stripes.Children.Add(new Border { Width = 4, Height = 14, CornerRadius = new CornerRadius(2), Background = level >= minimum ? Brush(tone) : Tint("LoMuted", 0.25) });
		return new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Children = { stripes, new TextBlock { Text = label, VerticalAlignment = VerticalAlignment.Center } } };
	}

	/// <summary>A choice of the log list: its icon and its name.</summary>
	private Control KindChoice(string label)
	{
		var kind = Enum.GetValues<LogKind>().FirstOrDefault(k => LogReader.Title(k) == label);
		return new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Children = { Glyph(KindIcon(kind), "LoMuted"), new TextBlock { Text = label, VerticalAlignment = VerticalAlignment.Center } } };
	}

	/// <summary>The time of an entry as short as it can be: the time of day for today, with the date before it for other days, nothing when it has none.</summary>
	private static string When(LogLine line) =>
		line.Time == default ? "" : line.Time.ToString(line.Time.Date == DateTime.Today ? "HH:mm:ss" : "MMM d HH:mm", CultureInfo.InvariantCulture);

	/// <summary>One entry in columns: time, level, source, message; a traceback under it, across the last three. A warning or an error has a stripe
	/// in its colour along its left edge and a faint background of it, so that it stands out while scrolling.</summary>
	private Control Entry(LogLine line)
	{
		var (tone, label, icon) = Look(line.Level);
		var serious = line.Level >= LogSeverity.Error;
		var marked = line.Level >= LogSeverity.Warning;
		var row = new Grid { ColumnDefinitions = new ColumnDefinitions($"11,{TimeColumn},{LevelColumn},112,*"), RowDefinitions = new RowDefinitions("Auto,Auto") };
		void Cell(Control cell, int column, int row0 = 0, int span = 1) { Grid.SetColumn(cell, column + 1); Grid.SetRow(cell, row0); Grid.SetColumnSpan(cell, span); row.Children.Add(cell); }
		if (marked)
		{
			var stripe = new Border { Width = 3, CornerRadius = new CornerRadius(1.5), Background = Brush(tone), HorizontalAlignment = HorizontalAlignment.Left, Margin = new Thickness(0, 1) };
			Grid.SetRowSpan(stripe, 2);
			row.Children.Add(stripe);
		}
		Cell(new TextBlock { Text = When(line), FontFamily = Mono, FontSize = TimeFontSize, LineHeight = 18, Foreground = Brush("LoMuted") }, 0);
		var level = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 5, VerticalAlignment = VerticalAlignment.Top, Height = 18 };
		level.Children.Add(Glyph(icon, tone, 13));
		level.Children.Add(new TextBlock { Text = label, FontSize = 11.5, LineHeight = 18, FontWeight = FontWeight.SemiBold, Foreground = Brush(tone), VerticalAlignment = VerticalAlignment.Center });
		Cell(level, 1);
		var source = new TextBlock { Text = line.Source, FontSize = 12, LineHeight = 18, Foreground = Brush("LoMuted"), TextTrimming = TextTrimming.CharacterEllipsis, Margin = new Thickness(0, 0, 10, 0) };
		if (line.Source.Length > 14) ToolTip.SetTip(source, line.Source);
		Cell(source, 2);
		Cell(new TextBlock { Text = line.Message, FontSize = 12.5, LineHeight = 18, TextWrapping = TextWrapping.Wrap, Foreground = Brush(serious ? "LoBad" : line.Level == LogSeverity.Debug ? "LoMuted" : "LoInk"), FontWeight = serious ? FontWeight.Medium : FontWeight.Normal }, 3);
		if (line.Detail is { } detail)
		{
			var lines = new TextBlock { Text = detail, FontFamily = Mono, FontSize = 11.5, LineHeight = 17, TextWrapping = TextWrapping.Wrap, Foreground = Brush("LoMuted") };
			var block = new Border { Child = lines, BorderThickness = new Thickness(2, 0, 0, 0), Padding = new Thickness(10, 2, 0, 2), Margin = new Thickness(0, 4, 0, 2), BorderBrush = Brush("LoCardLine") }; // the stripe of the entry says how serious it is
			Cell(block, 1, 1, 3);
		}
		// the tint covers the whole item (its padding too), in the item's own shape
		return marked
			? new Border { Child = row, Background = Tint(tone, serious ? 0.09 : 0.08), CornerRadius = new CornerRadius(5), Margin = new Thickness(-8, -3), Padding = new Thickness(8, 3) }
			: row;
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
		// the list stops somewhere: say so, and from when it goes, or a search that finds nothing looks like "it never happened"
		if (_older)
			count += _all.FirstOrDefault(l => l.Time != default) is { } first
				? $" · newest only, back to {first.Time.ToString(first.Time.Date == DateTime.Today ? "HH:mm:ss" : "MMM d HH:mm", CultureInfo.InvariantCulture)}"
				: " · newest only";
		_count.Text = selected > 0 ? $"{count} · {selected:N0} selected" : count;
		ToolTip.SetTip(_count, _older ? "The window shows the newest 3,000 entries (at most 3 MB of the files); older ones are in the log files (Open Folder)" : null);
	}

	/// <summary>For the window test: the text of the footer.</summary>
	internal string FooterText => _count.Text ?? "";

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
		// scrolled away from the end, in a log that is full (3000 entries, the usual case on a busy day): every new line pushes the oldest out at the top, which
		// would rebuild the list and put the view somewhere else (entries of unequal height: the offset in pixels no longer means the same entry). So the list
		// only gets the new lines at its end and keeps the old head until the view is at the end again or a filter changes.
		if (!rebuild && !follow && !atEnd && Continues() is { } from)
		{
			for (var i = from; i < _shown.Count; i++) _items.Add(_shown[i]);
			_latest.IsVisible = true;
			return;
		}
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

	/// <summary>Where the new lines start in what is shown, when the list shows the same log as before with some lines at its head gone and some at its end
	/// added (null when it is another log: a filter changed, older entries came, the log was emptied).</summary>
	private int? Continues()
	{
		var n = _items.Count;
		if (n == 0 || _shown.Count == 0) return null;
		var last = _shown.LastIndexOf(_items[n - 1]);
		if (last < 0) return null;
		var gone = n - 1 - last; // lines the list still has at its head that are no longer in the log
		if (gone < 0) return null;
		// the part both have must be the same; the ends and the middle are enough to tell another selection from the same one
		foreach (var i in new[] { 0, last / 2 })
			if (_shown[i] != _items[gone + i]) return null;
		return last + 1;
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

	/// <summary>For the window test: scrolls to the middle of the list.</summary>
	internal void ScrollToMiddle() { var scroll = (ScrollViewer)_list.Scroll!; scroll.Offset = new Vector(0, Math.Max(0, (scroll.Extent.Height - scroll.Viewport.Height) / 2)); }

	/// <summary>For the window test: the message of the entry at the top of the view (the first one that shows) and how far its top is above the view's.</summary>
	internal (string Message, double Above) FirstVisible()
	{
		var scroll = (ScrollViewer)_list.Scroll!;
		(string, double)? best = null;
		foreach (var container in _list.GetRealizedContainers())
		{
			if (container.DataContext is not LogLine line || container.TranslatePoint(default, scroll) is not { } at) continue;
			if (at.Y + container.Bounds.Height <= 1) continue; // above the view
			if (best is null || at.Y < best.Value.Item2) best = (line.Message, -at.Y);
		}
		return best ?? ("", 0);
	}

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

	/// <summary>For the window test: the choices of the lists that are cut off when chosen (none). Chooses each in turn and puts the choice back.</summary>
	internal async Task<List<string>> ChoicesCutAsync()
	{
		var cut = new List<string>();
		foreach (var box in new[] { _kind, _level, _time })
		{
			var kept = box.SelectedIndex;
			for (var i = 0; i < box.ItemCount; i++)
			{
				box.SelectedIndex = i;
				await Task.Delay(60);
				foreach (var text in box.GetVisualDescendants().OfType<TextBlock>().Where(t => !string.IsNullOrEmpty(t.Text)))
				{
					var probe = new TextBlock { Text = text.Text, FontFamily = text.FontFamily, FontSize = text.FontSize, FontWeight = text.FontWeight };
					probe.Measure(Size.Infinity);
					// the right end of the whole text, against the room the list gives its choice
					var presenter = text.FindAncestorOfType<Avalonia.Controls.Presenters.ContentPresenter>();
					if (presenter is not null && text.TranslatePoint(new Point(probe.DesiredSize.Width, 0), presenter) is { } end && end.X > presenter.Bounds.Width + 0.5)
						cut.Add($"'{text.Text}' needs {end.X:0.#} px, the list gives {presenter.Bounds.Width:0.#}");
				}
			}
			box.SelectedIndex = kept;
		}
		await Task.Delay(60);
		return cut;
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
	/// <summary>For the window test: scrolls through the whole list, half a window at a time, and waits for each step to be drawn. Says how long
	/// that took and how many steps it was (a step can take no less than a frame of the screen, so the total depends on the number of steps).</summary>
	internal async Task<(long Ms, int Steps)> ScrollThroughAsync()
	{
		var scroll = (ScrollViewer)_list.Scroll!;
		var watch = System.Diagnostics.Stopwatch.StartNew();
		var steps = 0;
		for (var y = 0.0; y < scroll.Extent.Height; y += Math.Max(50, scroll.Viewport.Height / 2))
		{
			scroll.Offset = new Vector(0, y);
			await Dispatcher.UIThread.InvokeAsync(() => { }, DispatcherPriority.Render);
			steps++;
		}
		return (watch.ElapsedMilliseconds, steps);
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
