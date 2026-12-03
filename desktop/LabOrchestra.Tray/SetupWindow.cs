using Avalonia;
using Avalonia.Automation;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Platform.Storage;
using LabOrchestra.Server;
using LabOrchestra.Server.Network;
using LabOrchestra.Tray.Core;

namespace LabOrchestra.Tray;

/// <summary>The questions of the first start (and later "Settings…"), on two tabs: General (where recordings go, which workspace, start at login)
/// and Network (whether other computers may connect, and what they need for it). Everything else has a good default. With a running server,
/// saving applies at once what needs no restart, and the window stays open to show what came of the network settings.</summary>
public sealed class SetupWindow : Window
{
	/// <summary>The saved settings; null if the window was closed without saving.</summary>
	public LauncherConfig? Result { get; private set; }
	/// <summary>The workspace was changed: the server reads it at its start only.</summary>
	public bool NeedsRestart { get; private set; }
	public bool NetworkChanged { get; private set; }
	internal TabControl Tabs { get; } = new();
	internal Button SaveButton { get; private set; } = null!;
	internal ToggleSwitch NetworkSwitch { get; } = new() { OnContent = "", OffContent = "", MinWidth = 0, VerticalAlignment = VerticalAlignment.Center };

	private readonly TextBox _names = new();
	private readonly TextBox _localPort = new() { Width = 90 };
	private readonly TextBox _networkPort = new() { Width = 90 };
	private readonly TextBlock _portNote = Ui.Text("", 12, "LoMuted");
	private readonly TextBlock _namesNote = Ui.Text("", 12, "LoMuted");
	private readonly TextBlock _addressWarning = Ui.Text("⚠ An IP address in this list works only as long as this computer keeps it. If it changes, you add the new one and every other computer has to trust a new certificate. A name is better.", 12, "LoWarn");
	private readonly TextBlock _unsaved = Ui.Text("Save to apply. Devices, recordings and this computer’s dashboard are not interrupted; switching off disconnects other computers.", 12, "LoMuted");
	private readonly NetworkPanel? _panel;
	private LauncherConfig _saved;

	private readonly TextBox _recordings = new();
	private readonly TextBox _workspace = new();
	private readonly TextBlock _recordingsNote = Ui.Text("", 12, "LoMuted");
	private readonly TextBlock _recordingsWarning = Ui.Text("", 12, "LoWarn");
	private readonly TextBlock _workspaceNote = Ui.Text("", 12, "LoMuted");
	private readonly TextBlock _workspaceWarning = Ui.Text("", 12, "LoWarn");
	private readonly TextBlock _error = Ui.Text("", 12, "LoBad");

	public const int GeneralTab = 0, NetworkTab = 1;

	/// <param name="server">The running server, or null (first start, or it is stopped).</param>
	public SetupWindow(LauncherConfig config, Autostart autostart, bool firstRun, ServerActions? server = null, NetworkStatus? network = null, string? channelHint = null)
	{
		_saved = config;
		if (server is not null)
		{
			_panel = new NetworkPanel(server);
			_panel.Show(network);
		}
		Title = firstRun ? "Set up LabOrchestra Server" : "LabOrchestra Server Settings";
		Width = 600;
		SizeToContent = SizeToContent.Height;

		_recordings.Text = config.RecordingsDir;
		_workspace.Text = config.Workspace;
		_recordings.TextChanged += (_, _) => Describe();
		_workspace.TextChanged += (_, _) => Describe();
		_error.IsVisible = false;
		_names.Text = config.NetworkNamesText ?? LauncherConfig.SuggestedNetworkName();
		_names.TextChanged += (_, _) => Describe();
		_localPort.Text = config.LocalPort.ToString();
		_networkPort.Text = config.NetworkPort.ToString();
		_localPort.TextChanged += (_, _) => Describe();
		_networkPort.TextChanged += (_, _) => Describe();
		AutomationProperties.SetName(_localPort, "Port on this computer");
		AutomationProperties.SetName(_networkPort, "Port for other computers");
		NetworkSwitch.IsChecked = config.NetworkEnabled;
		NetworkSwitch.IsCheckedChanged += (_, _) => Describe();
		AutomationProperties.SetName(NetworkSwitch, "Let other computers connect");
		AutomationProperties.SetName(_names, "Names of this computer on the network");

		var atLogin = new ToggleSwitch { IsChecked = autostart.IsEnabled, OnContent = "", OffContent = "", MinWidth = 0, VerticalAlignment = VerticalAlignment.Center };
		AutomationProperties.SetName(atLogin, "Start at login");
		var checkUpdates = new ToggleSwitch { IsChecked = config.UpdateCheckEnabled, OnContent = "", OffContent = "", MinWidth = 0, VerticalAlignment = VerticalAlignment.Center };
		AutomationProperties.SetName(checkUpdates, "Check for updates");
		var testVersions = new ToggleSwitch { IsChecked = (firstRun ? channelHint : null) is { } hint ? hint == "preview" : config.UpdateChannel == "preview", OnContent = "", OffContent = "", MinWidth = 0, VerticalAlignment = VerticalAlignment.Center };
		AutomationProperties.SetName(testVersions, "Also offer test versions");
		var save = Ui.Primary(firstRun ? "Start LabOrchestra" : "Save");
		save.IsDefault = true;
		SaveButton = save;
		var cancel = Ui.Secondary(firstRun ? "Quit" : "Cancel");
		cancel.IsCancel = true;
		cancel.Click += (_, _) => Close();
		save.Click += async (_, _) =>
		{
			save.IsEnabled = false;
			_error.IsVisible = false;
			try
			{
				var recordings = Folder(_recordings, "recordings folder");
				var workspace = Folder(_workspace, "workspace folder");
				var on = NetworkSwitch.IsChecked == true;
				var names = on ? string.Join(", ", NetworkNames.Parse(_names.Text)) : null;
				var networkChanged = on != _saved.NetworkEnabled || (on && names != _saved.NetworkNamesText);
				var recordingsChanged = recordings != Path.GetFullPath(_saved.RecordingsDir);
				var (localPort, networkPort) = Ports();
				var localPortChanged = localPort != _saved.LocalPort;
				networkChanged |= on && networkPort != _saved.NetworkPort;
				NeedsRestart = !firstRun && (workspace != Path.GetFullPath(_saved.Workspace) || localPortChanged);
				var updates = checkUpdates.IsChecked == true;
				var channel = testVersions.IsChecked == true ? "preview" : "stable";
				if (firstRun || networkChanged || localPortChanged || networkPort != _saved.NetworkPort || recordingsChanged || NeedsRestart || updates != _saved.UpdateCheckEnabled || channel != _saved.UpdateChannel) _saved = _saved.Save(workspace, recordings, on, names, updates, channel, localPort, networkPort);
				if (atLogin.IsChecked == true != autostart.IsEnabled) autostart.Set(atLogin.IsChecked == true);
				Result = _saved;
				NetworkChanged = firstRun ? on : networkChanged;
				if (server is not null && !NeedsRestart && (networkChanged || recordingsChanged))
				{
					var after = await server.Apply(_saved, networkChanged, recordingsChanged);
					if (networkChanged)
					{
						// stays open: the address and fingerprint, or why it does not work, are what the user needs now
						if (on) _names.Text = names;
						_panel!.Show(after);
						Tabs.SelectedIndex = NetworkTab;
						cancel.Content = "Close";
						Describe();
						return;
					}
				}
				Close();
			}
			catch (Exception e)
			{
				_error.Text = e.Message;
				_error.IsVisible = true;
			}
			finally { save.IsEnabled = true; }
		};

		var heading = new StackPanel
		{
			Spacing = 2, VerticalAlignment = VerticalAlignment.Center,
			Children =
			{
				Ui.Text(firstRun ? "Welcome to LabOrchestra" : "Settings", 21, weight: FontWeight.SemiBold),
				Ui.Text(firstRun ? "Choose where your data and your lab setup live. You can change this later." : "Changes apply at once. Another workspace or port on this computer restarts the server.", 13, "LoMuted"),
			},
		};
		var header = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = 14, Children = { Ui.Logo(48), heading } };
		Grid.SetColumn(heading, 1);

		var buttons = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right, Spacing = 8, Children = { cancel, save } };
		TabItem Tab(string title, params Control[] rows)
		{
			var stack = new StackPanel { Spacing = 14, Margin = new Thickness(0, 12, 0, 0) };
			stack.Children.AddRange(rows);
			return new TabItem { Header = title, Content = stack, FontSize = 15, Padding = new Thickness(0, 0, 20, 0), MinHeight = 36 };
		}
		var networkRows = new List<Control> { Ui.Card(NetworkRow()) };
		if (_panel is not null) networkRows.Add(_panel);
		Tabs.Padding = default; // the cards line up with the header and the buttons
		Tabs.Items.Add(Tab("General",
			Ui.Card(
				FolderRow("Recordings", "Your measured data. For high data rates, use a large, fast drive.", _recordings, _recordingsNote, _recordingsWarning),
				FolderRow("Workspace", "Devices, dashboards, procedures and widgets. Pick an existing one, such as a git checkout, or a new folder.", _workspace, _workspaceNote, _workspaceWarning)),
			Ui.Card(
				SettingRow("Start at login", "Start LabOrchestra when you sign in to this computer.", atLogin),
				SettingRow("Check for updates", "Once a day, ask laborchestra.com whether there is a new version. Nothing about your lab is sent, and nothing is installed by itself.", checkUpdates),
				SettingRow("Also offer test versions", "Get new versions earlier, with more bugs. Going back to stable later offers an older version if stable has not caught up.", testVersions))));
		Tabs.Items.Add(Tab("Network", [.. networkRows]));

		var content = new StackPanel
		{
			Margin = new Thickness(28, 12, 28, 24),
			Spacing = 16,
			Children = { header, Tabs, _error, buttons },
		};
		Ui.Dress(this, new ScrollViewer { Content = content });
		// on a small screen (1080p at 150 % leaves about 700) the dialog scrolls, so that its buttons can always be reached
		Opened += (_, _) =>
		{
			if (Screens.ScreenFromWindow(this) is { } screen) MaxHeight = screen.WorkingArea.Height / screen.Scaling - 40;
		};
		Describe();
	}

	private Control NetworkRow()
	{
		var row = SettingRow("Let other computers connect", "Open the dashboard and run scripts from other computers on the lab network, encrypted.", NetworkSwitch);
		var details = new StackPanel
		{
			Spacing = 4,
			Children = { Ui.Text("Names or IP addresses under which they reach this computer, separated by commas. The first one is shown to others.", 12, "LoMuted"), _names, _namesNote, _addressWarning },
		};
		details.Bind(IsVisibleProperty, NetworkSwitch.GetObservable(ToggleSwitch.IsCheckedProperty, on => on == true));
		// a quiet text toggle, not an Expander (its black bar and frame were heavier than the setting it hides)
		_localPort.HorizontalAlignment = HorizontalAlignment.Left;
		_networkPort.HorizontalAlignment = HorizontalAlignment.Left;
		var ports = new StackPanel
		{
			Spacing = 4,
			IsVisible = false,
			Children =
			{
				new Grid
				{
					ColumnDefinitions = new ColumnDefinitions("*,*"),
					ColumnSpacing = 16,
					Children =
					{
						new StackPanel { Spacing = 4, Children = { Ui.Text("This computer", 12, "LoMuted"), _localPort } },
						new StackPanel { Spacing = 4, Children = { Ui.Text("Other computers (encrypted)", 12, "LoMuted"), _networkPort } },
					},
				},
				_portNote,
			},
		};
		Grid.SetColumn(((Grid)ports.Children[0]).Children[1], 1);
		var toggle = new Button
		{
			Background = Brushes.Transparent,
			BorderThickness = new Thickness(0),
			Padding = new Thickness(0, 2),
			HorizontalAlignment = HorizontalAlignment.Left,
		};
		void Label() => toggle.Content = Ui.Text(ports.IsVisible ? "Advanced: ports  \u25B4" : "Advanced: ports  \u25BE", 12, "LoMuted");
		Label();
		toggle.Click += (_, _) => { ports.IsVisible = !ports.IsVisible; Label(); };
		AutomationProperties.SetName(toggle, "Advanced: ports");
		var advanced = new StackPanel { Spacing = 6, Children = { toggle, ports } };
		return new StackPanel { Spacing = 10, Children = { row, details, advanced, _unsaved } };
	}

	/// <summary>The two ports as typed; an invalid or equal pair is an error that names the field.</summary>
	private (int Local, int Network) Ports()
	{
		static int Parse(string? text, string what) => int.TryParse(text?.Trim(), out var port) && port is > 0 and < 65536 ? port : throw new InvalidOperationException($"The {what} must be a number from 1 to 65535.");
		var local = Parse(_localPort.Text, "port on this computer");
		var network = Parse(_networkPort.Text, "port for other computers");
		if (local == network) throw new InvalidOperationException("The two ports must be different.");
		return (local, network);
	}

	private static string Folder(TextBox box, string what)
	{
		var text = box.Text?.Trim() ?? "";
		if (text.Length == 0 || !Path.IsPathFullyQualified(text)) throw new InvalidOperationException($"The {what} needs a full path.");
		var folder = Path.GetFullPath(text);
		var start = ServerConfigFile.FixedPart(folder); // a pattern such as .../{date}: only what comes before it is made now
		Directory.CreateDirectory(start); // fails here, with a reason, not later in the server
		var probe = Path.Combine(start, $".laborchestra-{Guid.NewGuid():N}");
		File.WriteAllText(probe, "");
		File.Delete(probe);
		return folder;
	}

	private void Describe()
	{
		static void Warn(TextBlock block, string folder)
		{
			var service = folder.Length > 0 ? FolderAdvice.SyncedBy(folder) : null;
			block.Text = service is null ? "" : $"⚠ {service} seems to synchronize this folder, which can disturb files while they are written.";
			block.IsVisible = service is not null;
		}
		var recordings = _recordings.Text?.Trim() ?? "";
		var workspace = _workspace.Text?.Trim() ?? "";
		_recordingsNote.Text = recordings.Length > 0 && FolderAdvice.FreeSpace(recordings) is { } free ? $"{FolderAdvice.Describe(free)} free on this drive" : "";
		_workspaceNote.Text = workspace.Length == 0 ? "" : File.Exists(Path.Combine(workspace, "devices.json")) ? "✓ An existing workspace" : Directory.Exists(workspace) ? "This folder becomes the workspace" : "A new workspace will be created";
		var chosen = NetworkSwitch.IsChecked == true;
		// what is shown below belongs to the saved settings: it makes way while they are being changed
		var edited = chosen != _saved.NetworkEnabled || (chosen && _names.Text?.Trim() != (_saved.NetworkNamesText ?? ""));
		_unsaved.IsVisible = edited && _panel is not null;
		if (_panel is not null) _panel.IsVisible = !edited;
		_addressWarning.IsVisible = (_names.Text ?? "").Split([',', ';', ' '], StringSplitOptions.RemoveEmptyEntries).Any(n => System.Net.IPAddress.TryParse(n.Trim('[', ']'), out _) && n.Any(c => c is '.' or ':'));
		try
		{
			_namesNote.Text = $"Others will open {NetworkNames.Url(NetworkNames.Parse(_names.Text)[0], Ports().Network)}. If a firewall asks, allow it.";
			_namesNote.Paint(TextBlock.ForegroundProperty, "LoMuted");
		}
		catch (InvalidOperationException e)
		{
			_namesNote.Text = e.Message;
			_namesNote.Paint(TextBlock.ForegroundProperty, "LoWarn");
		}
		try
		{
			_portNote.Text = Ports().Local != _saved.LocalPort ? "A new port on this computer restarts the server (it asks first if a recording is running)." : "";
			_portNote.Paint(TextBlock.ForegroundProperty, "LoWarn");
		}
		catch (InvalidOperationException e)
		{
			_portNote.Text = e.Message;
			_portNote.Paint(TextBlock.ForegroundProperty, "LoWarn");
		}
		Warn(_recordingsWarning, recordings);
		Warn(_workspaceWarning, workspace);
	}

	private Control FolderRow(string title, string help, TextBox box, TextBlock note, TextBlock warning)
	{
		AutomationProperties.SetName(box, $"{title} folder");
		var choose = Ui.Secondary("Choose…");
		choose.Click += async (_, _) =>
		{
			var start = box.Text is { Length: > 0 } text && Directory.Exists(text) ? await StorageProvider.TryGetFolderFromPathAsync(text) : null;
			var picked = await StorageProvider.OpenFolderPickerAsync(new FolderPickerOpenOptions { Title = $"{title} folder", SuggestedStartLocation = start, AllowMultiple = false });
			if (picked.Count > 0 && picked[0].TryGetLocalPath() is { } path) box.Text = path;
		};
		var line = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 8, Margin = new Thickness(0, 6, 0, 0), Children = { box, choose } };
		Grid.SetColumn(choose, 1);
		return new StackPanel
		{
			Spacing = 4,
			Children = { Ui.Text(title, 13, weight: FontWeight.SemiBold), Ui.Text(help, 12, "LoMuted"), line, note, warning },
		};
	}

	private static Control SettingRow(string title, string help, Control control)
	{
		var text = new StackPanel { Spacing = 2, Children = { Ui.Text(title, 13, weight: FontWeight.SemiBold), Ui.Text(help, 12, "LoMuted") } };
		control.VerticalAlignment = VerticalAlignment.Center;
		var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 12, Children = { text, control } };
		Grid.SetColumn(control, 1);
		return row;
	}
}
