using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.ApplicationLifetimes;
using Avalonia.Interactivity;
using Avalonia.Media.Imaging;
using Avalonia.Platform;
using Avalonia.Threading;
using LabOrchestra.Tray.Core;
using LabOrchestra.Tray.Core.Updates;

namespace LabOrchestra.Tray;

/// <param name="Report">Started by the updater after it switched to this version: where to say whether the server runs.</param>
public sealed record StartupOptions(string? ConfigFile, string ServerProgram, bool Hidden, string[] Arguments, string? UiCheck = null, string? Report = null);

/// <summary>The tray icon and its menu. All decisions are in <see cref="Supervisor"/> and the other classes of Core; this shows them.</summary>
public sealed class App : Application
{
	public static StartupOptions Startup { get; set; } = null!;

	private IClassicDesktopStyleApplicationLifetime _lifetime = null!;
	private ServerController _server = null!;
	private Supervisor _supervisor = null!;
	private DispatcherTimer? _timer;
	private TrayIcon _icon = null!;
	private Window? _window;
	private bool _quitting;

	private readonly NativeMenuItem _version = new($"LabOrchestra Server {AppVersion.Text}") { IsEnabled = false };
	private readonly NativeMenuItem _state = new("Starting…") { IsEnabled = false };
	private readonly NativeMenuItem _detail = new("") { IsEnabled = false, IsVisible = false };
	private readonly NativeMenuItem _networkWarning = new("") { IsVisible = false };
	private readonly NativeMenuItem _dashboard = new("Open Dashboard");
	private readonly NativeMenuItem _problem = new("Show the Problem…") { IsVisible = false };
	private readonly NativeMenuItem _start = new("Start Server");
	private readonly NativeMenuItem _restart = new("Restart Server");
	private readonly NativeMenuItem _stop = new("Stop Server");
	private readonly NativeMenuItem _update = new("Check for Updates…") { IsVisible = false };
	private UpdateWatcher? _updates; // null in a source checkout: nothing to update
	private Installation? _installation; // null if this copy cannot be updated, then:
	private string? _whyNotInstallable;
	private readonly DateTime _startedAt = DateTime.UtcNow;
	private bool _tidied;
	private readonly NativeMenuItem _autostart = new("Start at Login") { ToggleType = MenuItemToggleType.CheckBox };

	public override void Initialize()
	{
		Name = "LabOrchestra Server";
		Ui.Install(this);
	}

	public override void OnFrameworkInitializationCompleted()
	{
		if (ApplicationLifetime is not IClassicDesktopStyleApplicationLifetime desktop) throw new InvalidOperationException("The tray app needs a desktop session");
		_lifetime = desktop;
		_lifetime.ShutdownMode = ShutdownMode.OnExplicitShutdown; // closing a window never ends the app
		CreateTray();
		// ⌘Q or "Quit" in the Dock (there while a window is open), and a logout or shutdown of the computer, arrive here
		_lifetime.ShutdownRequested += OnShutdownRequested;
		// an exception in a click handler (async void) arrives here: write it down and keep the tray app (and with it the server's supervision) alive
		Dispatcher.UIThread.UnhandledException += (_, e) => { TrayLog.Error("Unhandled exception in the user interface", e.Exception); e.Handled = true; };
		Dispatcher.UIThread.Post(() => _ = Startup.UiCheck is { } folder ? CheckUiAsync(folder) : BeginAsync());
		base.OnFrameworkInitializationCompleted();
	}

	/// <summary>Opens the tray icon and the windows as a user would see them, presses "Start" of the first-run dialog (which writes the settings
	/// file named with --config), saves pictures into <paramref name="folder"/> and ends. For the release test: a trimmed app fails only when it runs.</summary>
	private async Task CheckUiAsync(string folder)
	{
		try
		{
			Directory.CreateDirectory(folder);
			// LABORCHESTRA_UI_THEME=light|dark: the pictures in the other colour scheme (for the documentation's screenshots)
			if (Environment.GetEnvironmentVariable("LABORCHESTRA_UI_THEME") is { } scheme)
				RequestedThemeVariant = scheme == "dark" ? Avalonia.Styling.ThemeVariant.Dark : scheme == "light" ? Avalonia.Styling.ThemeVariant.Light : Avalonia.Styling.ThemeVariant.Default;
			var config = LauncherConfig.Load(Startup.ConfigFile ?? throw new InvalidOperationException("--ui-check needs --config <a file that may be written>"));
			if (config.Exists) throw new InvalidOperationException($"--ui-check writes {config.File}: name a file that does not exist");
			var setup = new SetupWindow(config, MakeAutostart(), firstRun: true);
			setup.NetworkSwitch.IsChecked = true;
			// LABORCHESTRA_UI_EXAMPLE_HOME=/Users/anna: the picture shows folders under this one, not this computer's (then the real ones are put back)
			var real = setup.Folders;
			var realNames = setup.Names;
			var exampleHome = Environment.GetEnvironmentVariable("LABORCHESTRA_UI_EXAMPLE_HOME");
			var exampleHost = Environment.GetEnvironmentVariable("LABORCHESTRA_UI_EXAMPLE_HOST"); // LABORCHESTRA_UI_EXAMPLE_HOST=lab-pc: not this computer's name
			await CheckWindowAsync(setup, Path.Combine(folder, "setup.png"), () =>
			{
				if (exampleHome is not null) setup.Folders = real;
				if (exampleHost is not null) setup.Names = realNames;
				setup.SaveButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
			}, exampleHome is null && exampleHost is null ? null : () =>
			{
				if (exampleHome is not null) setup.Folders = (Path.Combine(exampleHome, "LabOrchestra-Recordings"), Path.Combine(exampleHome, "Documents", "LabOrchestra"));
				if (exampleHost is not null) setup.Names = exampleHost;
				return Task.CompletedTask;
			});
			if (setup.Result is null || !File.Exists(config.File)) throw new InvalidOperationException("The first-run dialog did not save the settings");
			// the settings of a running server, on the network tab, with an example of what other computers need
			var example = new NetworkStatus(true, true, null, ["https://lab-pc:5443"], string.Join(':', Enumerable.Repeat("A1", 32)), "2029-02-28T12:00:00Z", 800, false);
			var actions = new ServerActions(() => Task.FromResult<NetworkStatus?>(example), () => Task.FromResult(example), () => Task.FromResult(Array.Empty<byte>()),
				() => "a-passphrase", (_, _, _) => Task.FromResult<NetworkStatus?>(example));
			var saved = LauncherConfig.Load(config.File);
			if (exampleHost is not null) saved = saved.Save(saved.Workspace, saved.RecordingsDir, true, exampleHost); // the saved names are the example's: the panel shows what is saved
			var settings = new SetupWindow(saved, MakeAutostart(), firstRun: false, actions, example);
			settings.Tabs.SelectedIndex = SetupWindow.NetworkTab;
			await CheckWindowAsync(settings, Path.Combine(folder, "network.png"), settings.Close);
			var install = new InstallAppWindow(null, _ => Task.CompletedTask, "a-passphrase");
			await CheckWindowAsync(install, Path.Combine(folder, "install.png"), install.Close);
			var newer = new UpdateResult(UpdateState.Available, "0.1.0", "0.2.0", "## Cameras\n\n- **GenICam cameras** through the vendor's `.cti`\n- a camera window\n\n## Fixes\n\n- a page left open across a restart", new("https://example.org/LabOrchestra.zip", 1, new string('0', 64)));
			var update = new UpdateWindow(UpdateOffer.Newer(newer, (_, _) => Task.FromResult(new Prepared("update", "0.1.0", "0.2.0", "", new([new("device:pressure", "an example")], []))), _ => Task.FromResult<string?>("A recording is going on."), null), _ => { });
			await CheckWindowAsync(update, Path.Combine(folder, "update.png"), update.Close);
			// the same, clicked through: prepare, the warning of what would stop working, and a refusal at the last step
			var installing = new UpdateWindow(UpdateOffer.Newer(newer, (_, _) => Task.FromResult(new Prepared("update", "0.1.0", "0.2.0", "", new([new("device:pressure", "an example")], []))), _ => Task.FromResult<string?>("A recording is going on."), null), _ => { });
			await CheckWindowAsync(installing, Path.Combine(folder, "install_ready.png"), installing.Close, async () =>
			{
				void Expect(string said, string part) { if (!said.Contains(part, StringComparison.Ordinal)) throw new InvalidOperationException($"The update window does not say '{part}': {said}"); }
				var ready = await installing.PressAsync("Install…");
				Expect(ready, "would stop working with 0.2.0");
				Expect(ready, "device pressure: an example");
				Expect(await installing.PressAsync("Install and restart anyway"), "A recording is going on.");
			});
			await CheckLogWindowAsync(Path.Combine(folder, "log.png"));
			var question = new MessageWindow("Stop while LabOrchestra is busy?", "A recording is going on.", accept: "Stop anyway", cancel: "Keep running");
			await CheckWindowAsync(question, Path.Combine(folder, "question.png"), question.Close);
			Console.WriteLine("ui ok");
			_icon.IsVisible = false;
			_lifetime.Shutdown(0);
		}
		catch (Exception e)
		{
			Console.Error.WriteLine(e);
			_lifetime.Shutdown(1);
		}
	}

	/// <summary>The log window on files made here: both kinds of log, the level, the search, and a line that is not finished yet.</summary>
	private static async Task CheckLogWindowAsync(string picture)
	{
		var logs = Path.Combine(Path.GetTempPath(), "laborchestra-ui-check-logs-" + Environment.ProcessId);
		Directory.CreateDirectory(logs);
		try
		{
			string Entry(int minute, string level, string source, string message, string? traceback = null) =>
				$"{{\"time\":\"2026-12-11T09:{minute:00}:05.250Z\",\"level\":\"{level}\",\"source\":\"{source}\",\"logger\":\"x\",\"message\":\"{System.Text.Json.JsonEncodedText.Encode(message)}\",\"traceback\":{(traceback is null ? "null" : "\"" + System.Text.Json.JsonEncodedText.Encode(traceback) + "\"")}}}";
			File.WriteAllLines(Path.Combine(logs, "2026-12-11.jsonl"),
			[
				Entry(1, "INFO", "server", "Started the server"), Entry(2, "DEBUG", "pressure", "Read both gauges"), Entry(3, "WARNING", "pressure", "The gauge answers slowly"),
				Entry(4, "ERROR", "elliptec", "The bus did not answer", "Traceback (most recent call last):\n  File \"elliptec.py\", line 12, in move\nTimeoutError: no reply"),
				"{\"time\": \"2026-12-11T09:05:0", // a line the server is still writing
			]);
			// older days, the oldest more than three files back: read as long as there are not enough entries yet
			File.WriteAllLines(Path.Combine(logs, "2026-12-01.jsonl"), [Entry(0, "INFO", "server", "From an older day").Replace("2026-12-11", "2026-12-01")]);
			foreach (var day in new[] { "2026-12-08", "2026-12-09", "2026-12-10" }) File.WriteAllText(Path.Combine(logs, day + ".jsonl"), "");
			File.WriteAllLines(Path.Combine(logs, "tray.log"), ["2026-12-11 10:00:00.100 INFO  Tray app started", "2026-12-11 10:00:01.200 ERROR An action of the menu failed: boom", "   at Somewhere()"]);
			var window = new LogWindow(logs, () => "info: Program[0]\n      Starting\nfail: LabOrchestra.Startup[0]\n      The port is in use\nUnhandled exception. System.IO.IOException: x\n   at Foo()");
			void Expect(string said, string part, bool present = true)
			{
				if (said.Contains(part, StringComparison.Ordinal) != present) throw new InvalidOperationException($"The log window {(present ? "does not show" : "shows")} '{part}':\n{said}");
			}
			await CheckWindowAsync(window, picture, window.Close, async () =>
			{
				if (await window.ChoicesCutAsync() is { Count: > 0 } cut) throw new InvalidOperationException($"The log window cuts choices off: {string.Join("; ", cut)}");
				if (LogWindow.TimesTooWide() is { Count: > 0 } tooWide) throw new InvalidOperationException($"The log window cuts times off: {string.Join("; ", tooWide)}");
				var said = window.Use(LogKind.Server, 0, "");
				// no control of the toolbar overlaps another or leaves the window, whatever its width (one row when wide, two when narrow)
				foreach (var width in new[] { 1000.0, 940, 760, 560 })
				{
					window.Width = width;
					await Task.Delay(400);
					if (window.Overlaps() is { Count: > 0 } overlaps) throw new InvalidOperationException($"At {width} px the log window's controls overlap: {string.Join("; ", overlaps)}");
					if (width == 560) SavePicture(window, Path.ChangeExtension(picture, null) + "-narrow.png");
				}
				window.Width = 1000;
				await Task.Delay(300);
				window.Use(LogKind.Server, 1, "nothing like this"); // the longest level choice, in the picture
				await Task.Delay(300);
				SavePicture(window, Path.ChangeExtension(picture, null) + "-empty.png");
				said = window.Use(LogKind.Server, 0, "");
				Expect(said, "The gauge answers slowly");
				Expect(said, "TimeoutError: no reply"); // the traceback goes with its entry
				Expect(window.Use(LogKind.Server, 0, ""), "Read both gauges");
				Expect(window.Use(LogKind.Server, 0, ""), "From an older day");
				var errors = window.Use(LogKind.Server, 2, "");
				Expect(errors, "The bus did not answer");
				Expect(errors, "The gauge answers slowly", present: false);
				Expect(window.Use(LogKind.Server, 0, "gauge"), "Read both gauges");
				Expect(window.Use(LogKind.Server, 0, "no reply"), "The bus did not answer"); // the search looks into the traceback too
				// since the last start: the entry every server start writes first (here between the warning and the error), and the tray app's
				var file = Path.Combine(logs, "2026-12-11.jsonl");
				var before = File.ReadAllText(file);
				File.WriteAllText(file, before.Replace(Entry(4, "ERROR", "elliptec", "The bus did not answer", "Traceback (most recent call last):\n  File \"elliptec.py\", line 12, in move\nTimeoutError: no reply"),
					"{\"time\":\"2026-12-11T09:03:30.000Z\",\"level\":\"INFO\",\"source\":\"server\",\"logger\":\"LabOrchestra.Startup\",\"message\":\"Server started: LabOrchestra 0.1.3, process 7\",\"traceback\":null}\n"
					+ Entry(4, "ERROR", "elliptec", "The bus did not answer", "Traceback (most recent call last):\n  File \"elliptec.py\", line 12, in move\nTimeoutError: no reply")));
				var sinceStart = window.Use(LogKind.Server, 0, "", 1);
				Expect(sinceStart, "The bus did not answer");
				Expect(sinceStart, "Server started");
				Expect(sinceStart, "The gauge answers slowly", present: false);
				File.WriteAllText(file, before);
				Expect(window.Use(LogKind.Server, 0, "", 1), "The gauge answers slowly"); // no start in the log (an older server): everything
				File.AppendAllLines(Path.Combine(logs, "tray.log"), ["2026-12-11 10:00:05.000 INFO  Tray app 0.1.3 started (process 9)", "2026-12-11 10:00:06.000 INFO  After the start"]);
				var traySince = window.Use(LogKind.Tray, 0, "", 1);
				Expect(traySince, "After the start");
				Expect(traySince, "Tray app started", present: false);
				// the time: the entries of this log are from the past, so any window of the last day leaves them out, and the console output has no times
				Expect(window.Use(LogKind.Server, 0, "", 4), "Started the server", present: false);
				File.AppendAllText(Path.Combine(logs, "2026-12-11.jsonl"), $"{{\"time\":\"{DateTime.UtcNow:yyyy-MM-dd'T'HH:mm:ss.fff'Z'}\",\"level\":\"INFO\",\"source\":\"server\",\"logger\":\"x\",\"message\":\"Just now\",\"traceback\":null}}\n");
				var recent = window.Use(LogKind.Server, 0, "", 3);
				Expect(recent, "Just now");
				Expect(recent, "Started the server", present: false);
				Expect(window.Use(LogKind.Output, 0, "", 3), "The port is in use");
				// from now on: nothing of before, then what comes
				Expect(window.Use(LogKind.Server, 0, "", 2), "Just now", present: false);
				await Task.Delay(50);
				File.AppendAllText(Path.Combine(logs, "2026-12-11.jsonl"), $"{{\"time\":\"{DateTime.UtcNow:yyyy-MM-dd'T'HH:mm:ss.fff'Z'}\",\"level\":\"INFO\",\"source\":\"server\",\"logger\":\"x\",\"message\":\"After choosing\",\"traceback\":null}}\n");
				await Task.Delay(1500); // the window reads again every second
				Expect(window.ShownText, "After choosing");
				Expect(window.ShownText, "Just now", present: false);
				Expect(window.Use(LogKind.Tray, 1, ""), "An action of the menu failed: boom");
				Expect(window.Use(LogKind.Tray, 1, ""), "Tray app started", present: false);
				var output = window.Use(LogKind.Output, 1, "");
				Expect(output, "The port is in use");
				Expect(output, "Starting", present: false);
				Expect(output, "Unhandled exception"); // not an entry of the console format: still an error
				// a full log (3000 entries, some with tracebacks) must scroll without a lag: scrolling made the first version crawl
				var small = File.ReadAllLines(Path.Combine(logs, "2026-12-11.jsonl"));
				File.AppendAllLines(Path.Combine(logs, "2026-12-11.jsonl"), Enumerable.Range(0, 2900).Select(i =>
					Entry(10 + i % 40, i % 7 == 0 ? "WARNING" : "INFO", "pressure", $"Reading {i}: both gauges answered within the usual time", i % 50 == 0 ? "Traceback (most recent call last):\n  File \"x.py\", line 1\nError: example" : null)));
				Expect(window.Use(LogKind.Server, 0, ""), "Reading 2899");
				await Task.Delay(300);
				var (took, steps) = await window.ScrollThroughAsync();
				var perStep = (double)took / Math.Max(steps, 1);
				Console.WriteLine($"scrolling through 2900 entries: {took} ms in {steps} steps ({perStep:F1} ms each)");
				// per step, not in all: a step waits for a frame of the screen (about 16 ms on a CI runner, which made 3 s in all at 60 fps)
				if (perStep > 50) throw new InvalidOperationException($"Scrolling through the log took {perStep:F0} ms per step ({took} ms for {steps}): it must not lag");
				// at the end it follows the log (the timer reads every second); scrolled up it stays where it is
				var big = Path.Combine(logs, "2026-12-11.jsonl");
				if (!window.IsAtEnd) throw new InvalidOperationException("The log window is not at its end after it was filled");
				File.AppendAllLines(big, Enumerable.Range(0, 5).Select(i => Entry(50, "ERROR", "pressure", $"Added while watching {i}", "Traceback (most recent call last):\n  File \"x.py\", line 1\nError: example")));
				await Task.Delay(2500);
				Expect(window.ShownText, "Added while watching 4");
				if (!window.IsAtEnd) throw new InvalidOperationException("The log window did not stay at its end when lines were added");
				window.ScrollToTop();
				await Task.Delay(300);
				File.AppendAllLines(big, [Entry(51, "ERROR", "pressure", "Added while scrolled up")]);
				await Task.Delay(2500);
				Expect(window.ShownText, "Added while scrolled up");
				if (window.IsAtEnd) throw new InvalidOperationException("The log window jumped to the end although it was scrolled up");
				// more than the window holds: the footer says it shows the newest, and from when
				if (window.FooterText.Contains("newest only")) throw new InvalidOperationException($"The footer says 'newest only' for a log that fits: {window.FooterText}");
				File.AppendAllLines(big, Enumerable.Range(0, 300).Select(i => Entry(52, "INFO", "pressure", $"More {i}")));
				await Task.Delay(2500);
				if (!window.FooterText.Contains("newest only, back to")) throw new InvalidOperationException($"The footer does not say that older entries are left out: {window.FooterText}");
				// scrolled to the middle of a log that is full: new lines must not move what is on the screen (the oldest ones drop out at the top)
				window.ScrollToMiddle();
				await Task.Delay(500);
				var top = window.FirstVisible();
				for (var round = 0; round < 3; round++)
				{
					File.AppendAllLines(big, Enumerable.Range(0, 20).Select(i => Entry(53, "INFO", "pressure", $"Full {round}.{i}", i % 5 == 0 ? "Traceback (most recent call last):\n  File \"x.py\", line 1\nError: example" : null)));
					await Task.Delay(1800);
				}
				var after = window.FirstVisible();
				if (top.Message == "" || after.Message != top.Message || Math.Abs(after.Above - top.Above) > 2)
					throw new InvalidOperationException($"The log window moved while lines were added and it was scrolled to the middle: '{top.Message}' ({top.Above:F0}) became '{after.Message}' ({after.Above:F0})");
				File.WriteAllLines(Path.Combine(logs, "2026-12-11.jsonl"), small);
				window.Use(LogKind.Server, 0, "");
				await Task.Delay(300);
				if (window.FooterText.Contains("newest only")) throw new InvalidOperationException($"The footer still says 'newest only' after the log shrank: {window.FooterText}");
			});
		}
		finally { try { Directory.Delete(logs, true); } catch (IOException) { } }
	}

	/// <summary>A picture of a window as it is now (twice its size in pixels); its size in points.</summary>
	private static Size SavePicture(Window window, string picture)
	{
		var size = window.ClientSize;
		if (size.Width < 100 || size.Height < 100) throw new InvalidOperationException($"{window.Title} has no size");
		using var bitmap = new RenderTargetBitmap(new PixelSize((int)(size.Width * 2), (int)(size.Height * 2)), new Vector(192, 192));
		bitmap.Render(window);
#pragma warning disable CS0618 // the plain PNG save is all a test picture needs
		bitmap.Save(picture);
#pragma warning restore CS0618
		return size;
	}

	private static async Task CheckWindowAsync(Window window, string picture, Action finish, Func<Task>? use = null)
	{
		var closed = new TaskCompletionSource();
		window.Closed += (_, _) => closed.TrySetResult();
		MacPresence.WindowOpen(true);
		window.Show();
		await Task.Delay(800);
		if (MacPresence.IsNormalApp == false) throw new InvalidOperationException($"{window.Title}: the app did not become a normal one");
		if (use is not null)
		{
			await use();
			await Task.Delay(500); // laid out again
		}
		var size = SavePicture(window, picture);
		Console.WriteLine($"window '{window.Title}' {size.Width:0}x{size.Height:0}, backdrop: {window.ActualTransparencyLevel}");
		finish();
		await closed.Task.WaitAsync(TimeSpan.FromSeconds(10));
		MacPresence.WindowOpen(false);
		if (MacPresence.IsNormalApp == true) throw new InvalidOperationException($"{window.Title}: the app stayed in the Dock after its window");
	}

	/// <summary>The icon of the windows (taskbar): the server app, with its badge.</summary>
	public static WindowIcon ServerIcon() => new(new Bitmap(AssetLoader.Open(new Uri("avares://LabOrchestra/Assets/server-icon-64.png"))));

	/// <summary>The plain logo: the tray icon.</summary>
	public static WindowIcon LogoIcon() => new(new Bitmap(AssetLoader.Open(new Uri("avares://LabOrchestra/Assets/icon-64.png"))));

	private void CreateTray()
	{
		NativeMenuItem Item(string text, Func<Task> action)
		{
			var item = new NativeMenuItem(text);
			item.Click += (_, _) => _ = Guard(action);
			return item;
		}
		_dashboard.Click += (_, _) => _ = Guard(OpenDashboardAsync);
		_problem.Click += (_, _) => _ = Guard(() => ShowAsync(new MessageWindow("LabOrchestra does not run", _supervisor.Current.Error ?? "")));
		_update.Click += (_, _) => _ = Guard(ShowUpdateAsync);
		_networkWarning.Click += (_, _) => _ = Guard(() => ShowSettingsAsync(SetupWindow.NetworkTab));
		_start.Click += (_, _) => _ = Guard(() => _supervisor.StartAsync());
		_restart.Click += (_, _) => _ = Guard(async () => { if (await MayInterruptAsync("Restart")) await _supervisor.RestartAsync(); });
		_stop.Click += (_, _) => _ = Guard(async () => { if (await MayInterruptAsync("Stop")) await _supervisor.StopAsync(); });
		_autostart.Click += (_, _) => _ = Guard(() => { var autostart = MakeAutostart(); autostart.Set(!autostart.IsEnabled); _autostart.IsChecked = autostart.IsEnabled; return Task.CompletedTask; });

		var menu = new NativeMenu();
		foreach (var item in new NativeMenuItemBase[]
		{
			_version, _state, _detail, _networkWarning, new NativeMenuItemSeparator(),
			_dashboard, Item("Install Dashboard as App…", ShowInstallAsync), _problem, new NativeMenuItemSeparator(),
			Item("Open Workspace Folder", () => { Browser.OpenFolder(_supervisor.Current.Status?.Workspace ?? _server.Config.Workspace); return Task.CompletedTask; }),
			Item("Open Recordings Folder", () => { // the server's current folder; the part before the placeholders if that one does not exist yet
				var folder = _supervisor.Current.Status?.RecordingsDir is { } current && Directory.Exists(current) ? current : LabOrchestra.Server.ServerConfigFile.FixedPart(_server.Config.RecordingsDir);
				Browser.OpenFolder(folder); return Task.CompletedTask; }),
			Item("Show Log…", ShowLogAsync),
			Item("Open Log Folder", () => { Browser.OpenFolder(Path.Combine(_server.Config.DataDir, "logs")); return Task.CompletedTask; }),
			new NativeMenuItemSeparator(),
			_start, _restart, _stop, new NativeMenuItemSeparator(),
			Item("Settings…", () => ShowSettingsAsync()), _autostart, _update,
			// opens the form of laborchestra.com in the browser with the version in the message; nothing is sent from here
			Item("Send Feedback…", () => { Browser.Open($"https://laborchestra.com/?topic=feedback&version={Uri.EscapeDataString(AppVersion.Text)}&from={Uri.EscapeDataString("the tray app")}#contact"); return Task.CompletedTask; }),
			new NativeMenuItemSeparator(),
			Item("Quit LabOrchestra Server", QuitAsync),
		}) menu.Items.Add(item);

		_icon = new TrayIcon { Icon = LogoIcon(), ToolTipText = $"LabOrchestra Server {AppVersion.Text}", Menu = menu };
		_icon.Clicked += (_, _) => _ = Guard(OpenDashboardAsync); // Windows: a left click
		TrayIcon.SetIcons(this, [_icon]);
	}

	private async Task Guard(Func<Task> action)
	{
		try { await action(); }
		catch (Exception e)
		{
			TrayLog.Error("An action of the menu failed", e);
			await ShowAsync(new MessageWindow("LabOrchestra", e.Message));
		}
	}

	private Autostart MakeAutostart()
	{
		// at the next login: the same settings and server as now, without opening anything
		var arguments = new List<string> { "--hidden" };
		if (Startup.ConfigFile is not null) arguments.AddRange(["--config", Path.GetFullPath(Startup.ConfigFile)]);
		if (Startup.Arguments.Contains("--server")) arguments.AddRange(["--server", Startup.ServerProgram]);
		return new Autostart(InstallLayout.StartPath(Environment.ProcessPath!), [.. arguments]);
	}

	/// <summary>The first start asks its questions; then the server is started (or taken over) and the dashboard opened.</summary>
	private async Task BeginAsync()
	{
		LauncherConfig config;
		try { config = LauncherConfig.Load(Startup.ConfigFile); }
		catch (InvalidOperationException e)
		{
			if (Startup.Report is { } failed) { HandoverReport.Write(failed, false, 0, e.Message); _lifetime.Shutdown(1); return; }
			await ShowAsync(new MessageWindow("LabOrchestra cannot read its settings", e.Message));
			_lifetime.Shutdown(1);
			return;
		}
		var first = !config.Exists;
		if (first)
		{
			var setup = new SetupWindow(config, MakeAutostart(), firstRun: true, channelHint: InstallHints.Channel(Environment.ProcessPath!));
			await ShowAsync(setup);
			if (setup.Result is null) { _lifetime.Shutdown(); return; } // cancelled: nothing was written, asked again next time
			config = setup.Result;
		}
		Connect(config);
		// before the server is started, and independent of it: an update may be what a server that does not start needs
		StartUpdates(config);
		await _supervisor.StartAsync();
		if (Startup.Report is { } report)
		{
			// the updater waits for this: it puts the version before back if the server does not run
			var running = _supervisor.Current.State == ServerState.Running;
			HandoverReport.Write(report, running, running ? _supervisor.Current.Status!.Pid : 0, running ? null : _supervisor.Current.Error);
			return;
		}
		if (_supervisor.Current.State == ServerState.Running && !Startup.Hidden) await OpenDashboardAsync();
		else if (_supervisor.Current.State == ServerState.Failed) await ShowAsync(new MessageWindow("LabOrchestra did not start", _supervisor.Current.Error ?? ""));
		// just set up for the network: show what the other computers need (or why it does not work); at any start, say that it does not work
		if (_supervisor.Current.Status?.Network is { } network && ((first && network.Wanted) || (network.Wanted && !network.Active))) await ShowSettingsAsync(SetupWindow.NetworkTab);
	}

	/// <summary>(Re)starts the update watcher for the channel the settings name. Nothing if this is no release.</summary>
	private void StartUpdates(LauncherConfig config)
	{
		if (UpdateSource.Create(Startup.ServerProgram, config.UpdateUrl, config.UpdateChannel) is not { } checker) return;
		_updates = new UpdateWatcher(checker);
		_updates.Changed += () => Dispatcher.UIThread.Post(RenderUpdate);
		_update.IsVisible = true;
		(_installation, _whyNotInstallable) = Installation.Detect(Environment.ProcessPath!);
		RenderUpdate();
	}

	private void Connect(LauncherConfig config)
	{
		_timer?.Stop();
		_server?.Dispose();
		_server = new ServerController(config, Startup.ServerProgram);
		_supervisor = new Supervisor(_server);
		_supervisor.Changed += snapshot => Dispatcher.UIThread.Post(() => Render(snapshot));
		_autostart.IsChecked = MakeAutostart().IsEnabled;
		_timer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(2) };
		_timer.Tick += (_, _) => { if (!_quitting) _ = TickAsync(); };
		_timer.Start();
	}

	private async Task TickAsync()
	{
		await _supervisor.TickAsync();
		if (_updates is null) return;
		var server = _server;
		var enabled = server.Config.UpdateCheckEnabled;
		await _updates.TickAsync(enabled);
		if (_supervisor.Current is { State: ServerState.Running, Status: { } status }) await _updates.TellAsync(server, status, enabled);
		TellOutcome();
		Tidy();
	}

	/// <summary>After an update or a way back, whether it worked: said once, by the version that then runs.</summary>
	private void TellOutcome()
	{
		if (_window is not null || UpdateOutcome.Unshown(_server.Config.DataDir, _updates!.Installed.Version) is not { } outcome) return;
		(outcome with { Shown = true }).Write(_server.Config.DataDir);
		_ = Guard(() => ShowAsync(new MessageWindow(outcome.Title, outcome.Text)));
	}

	/// <summary>Removes what an update left in its staging folder, a while after the start (the installer may still be running from there).</summary>
	private void Tidy()
	{
		if (_tidied || _installation is null || _window is not null || DateTime.UtcNow - _startedAt < TimeSpan.FromMinutes(5)) return;
		_tidied = true;
		try { Installation.Remove(_installation.Staging); }
		catch (Exception e) when (e is IOException or UnauthorizedAccessException) { }
	}

	private void RenderUpdate() => _update.Header = _updates?.Available is { } found ? $"⬆ Version {found.Version} Is Available…" : "Check for Updates…";

	/// <summary>The newer version if one is known, else a check now, with its answer.</summary>
	private async Task ShowUpdateAsync()
	{
		if (_updates is null) return;
		var update = _updates.Available ?? await _updates.CheckNowAsync();
		var running = _updates.Installed.Version;
		var installer = _installation is null ? null : new UpdateInstaller(_installation, _updates.Installed, _server.Config);
		if (update.State is UpdateState.Available or UpdateState.Older)
		{
			var possible = installer is not null && update.Package is not null && update.Layout <= InstallLayout.Version;
			var why = _whyNotInstallable ?? "This version cannot be installed over yours.";
			Func<IProgress<string>, CancellationToken, Task<Prepared>>? prepare = possible ? (progress, cancel) => installer!.PrepareUpdateAsync(update, progress, cancel) : null;
			await ShowAsync(new UpdateWindow(update.State == UpdateState.Older
				? UpdateOffer.Older(update, prepare, possible ? SwitchAsync : null, why)
				: UpdateOffer.Newer(update, prepare, possible ? SwitchAsync : null, why), Browser.Open));
			return;
		}
		var (title, text) = update.State == UpdateState.UpToDate ? ("LabOrchestra is up to date", $"{running} is the newest version.") : ("Could not check for updates", update.Problem ?? "");
		// going back is offered here, also without an answer from the update address: it needs nothing from outside
		var earlier = _installation?.Kept(running).FirstOrDefault(v => ReleaseVersion.Compare(v, running) < 0);
		if (earlier is null) { await ShowAsync(new MessageWindow(title, text)); return; }
		var ask = new MessageWindow(title, $"{text}\n\nThe version before, {earlier}, is still on this computer.", accept: $"Go back to {earlier}…", cancel: "Close");
		await ShowAsync(ask);
		if (ask.Accepted) await ShowAsync(new UpdateWindow(UpdateOffer.Back(running, earlier, (progress, cancel) => installer!.PrepareRollbackAsync(earlier, progress, cancel), SwitchAsync), Browser.Open));
	}

	/// <summary>Hands over to the installer and ends this app, leaving the server to the installer. Returns why not, if not now.</summary>
	private async Task<string?> SwitchAsync(Prepared prepared)
	{
		var (_, status) = await _server.ProbeAsync();
		if (status?.Busy is { } busy) return $"{busy} Try again when it has ended.";
		new UpdateInstaller(_installation!, _updates!.Installed, _server.Config).HandOver(prepared, Startup.ConfigFile, headless: false, hidden: true);
		_quitting = true;
		_timer?.Stop();
		_icon.IsVisible = false;
		_lifetime.Shutdown();
		return null;
	}

	private void Render(Snapshot snapshot)
	{
		var status = snapshot.Status;
		_state.Header = snapshot.State switch
		{
			ServerState.Running => status!.Recording is { } name ? $"● Recording “{name}”" : status.RunsActive > 0 ? "Running a procedure" : "Server is running",
			ServerState.Starting => "Starting…",
			ServerState.Failed => "⚠ The server does not run (trying again)",
			_ => "Server is stopped",
		};
		var failing = status?.DevicesFailing ?? [];
		_detail.IsVisible = failing.Length > 0;
		_detail.Header = failing.Length > 0 ? $"⚠ Not working: {string.Join(", ", failing.Take(3))}{(failing.Length > 3 ? $" and {failing.Length - 3} more" : "")}" : "";
		var network = status?.Network?.Warning;
		_networkWarning.IsVisible = network is not null;
		_networkWarning.Header = network is null ? "" : $"⚠ {network}…";
		_icon.ToolTipText = $"LabOrchestra Server {AppVersion.Text}: {_state.Header}";
		var running = snapshot.State == ServerState.Running;
		_dashboard.IsEnabled = running;
		_problem.IsVisible = snapshot.State == ServerState.Failed;
		_start.IsEnabled = snapshot.State is ServerState.Stopped or ServerState.Failed;
		_restart.IsEnabled = running;
		_stop.IsEnabled = snapshot.State is ServerState.Running or ServerState.Failed;
	}

	/// <summary>The installed app of this server's dashboard if there is one, else a browser window. (An installed app shares the sign-in of the
	/// browser it was installed with, from the tab that was signed in there.)</summary>
	private async Task OpenDashboardAsync()
	{
		if (_supervisor?.Current.State != ServerState.Running) return;
		if (InstalledApp.Find(_server.Config.BaseUrl) is { } app) Browser.OpenApp(app, _server.Config.BaseUrl);
		else Browser.Open(await _server.LoginUrlAsync());
	}

	private Task ShowInstallAsync()
	{
		if (_server is null) return Task.CompletedTask;
		return ShowAsync(new InstallAppWindow(InstalledApp.Find(_server.Config.BaseUrl), async browser => Browser.OpenTab(await _server.LoginUrlAsync(), browser), _server.Config.Passphrase));
	}

	/// <summary>Stopping the server interrupts a recording or a procedure: asked first, with what is going on right now.</summary>
	private async Task<bool> MayInterruptAsync(string verb)
	{
		var (_, status) = await _server.ProbeAsync();
		if (status?.Busy is not { } busy) return true;
		var ask = new MessageWindow($"{verb} while LabOrchestra is busy?", $"{busy}\n\n{verb}ping the server ends it. Recordings are closed properly and procedures run their cleanup, but the measurement is interrupted.", accept: $"{verb} anyway", cancel: "Keep running");
		await ShowAsync(ask);
		return ask.Accepted;
	}

	/// <summary>The logs in a window. When the server did not come up, it opens on what the server printed, the one place that has the reason.</summary>
	private Task ShowLogAsync()
	{
		if (_server is null) return Task.CompletedTask;
		var server = _server;
		return ShowAsync(new LogWindow(Path.Combine(server.Config.DataDir, "logs"), () => server.Output, _supervisor.Current.State == ServerState.Failed ? LogKind.Output : LogKind.Server));
	}

	private async Task ShowSettingsAsync(int tab = SetupWindow.GeneralTab)
	{
		if (_server is null) return;
		var server = _server;
		var (probe, status) = await server.ProbeAsync();
		var actions = probe != Probe.Running ? null : new ServerActions(
			async () => (await server.ProbeAsync()).Status?.Network,
			server.RenewCertificateAsync, server.CertificateAsync, () => server.Config.Passphrase,
			async (saved, network, recordings) =>
			{
				server.Config = saved;
				if (recordings) await server.SetRecordingsFolderAsync(saved.RecordingsDir);
				return network ? await server.ReloadNetworkAsync() : null;
			});
		var before = LauncherConfig.Load(Startup.ConfigFile);
		var setup = new SetupWindow(before, MakeAutostart(), firstRun: false, actions, status?.Network);
		setup.Tabs.SelectedIndex = tab;
		await ShowAsync(setup);
		_autostart.IsChecked = MakeAutostart().IsEnabled;
		if (setup.Result is not { } changed) return;
		server.Config = changed;
		if (!changed.UpdateCheckEnabled) _updates?.Forget();
		var channelChanged = changed.UpdateChannel != before.UpdateChannel;
		if (channelChanged && !setup.NeedsRestart)
		{
			StartUpdates(changed);
			// someone who goes from the test versions to stable may be offered an older version: say so now, not only at the next click
			if (changed.UpdateCheckEnabled) await ShowUpdateAsync();
		}
		if (!setup.NeedsRestart) return;
		// another workspace or port: the server reads them at its start
		if (!await MayInterruptAsync("Restart")) { await ShowAsync(new MessageWindow("Settings saved", "The new workspace or port is used after the server is restarted.")); return; }
		var old = _supervisor;
		await old.StopAsync();
		Connect(changed);
		await _supervisor.StartAsync();
		if (setup.NetworkChanged && changed.NetworkEnabled && _supervisor.Current.State == ServerState.Running) await ShowSettingsAsync(SetupWindow.NetworkTab);
	}

	private async Task QuitAsync()
	{
		if (_supervisor is not null && !await MayInterruptAsync("Stop")) return;
		_quitting = true;
		_timer?.Stop();
		if (_supervisor is not null)
		{
			_state.Header = "Stopping…";
			await _supervisor.StopAsync();
		}
		_icon.IsVisible = false;
		_lifetime.Shutdown();
	}

	/// <summary>A quit that does not come from the menu. While a measurement runs it is held and the user is asked, also at a logout. Else the
	/// server is stopped in order right here and the quit goes on, so that a logout is not held up. (Avalonia does not say which it is.)</summary>
	private void OnShutdownRequested(object? sender, ShutdownRequestedEventArgs e)
	{
		TrayLog.Info("Shutdown requested");
		if (_quitting || Startup.UiCheck is not null || _supervisor is null) return;
		if (_supervisor.Current.Status?.Busy is not null)
		{
			e.Cancel = true;
			_ = Guard(QuitAsync);
			return;
		}
		_quitting = true;
		_timer?.Stop();
		var supervisor = _supervisor;
		Task.Run(supervisor.StopAsync).Wait(TimeSpan.FromSeconds(20)); // not on this thread: it waits here
	}

	/// <summary>Shows one window at a time and waits until it is closed.</summary>
	private async Task ShowAsync(Window window)
	{
		if (_window is { } open) { open.Activate(); return; }
		_window = window;
		MacPresence.WindowOpen(true);
		var closed = new TaskCompletionSource();
		window.Icon = ServerIcon();
		window.Closed += (_, _) => closed.TrySetResult();
		window.Show();
		window.Activate();
		try { await closed.Task; }
		finally
		{
			_window = null;
			MacPresence.WindowOpen(false);
		}
	}
}
