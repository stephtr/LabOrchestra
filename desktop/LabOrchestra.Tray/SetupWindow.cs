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

/// <summary>The questions of the first start (and later "Settings…"): where recordings go, which workspace, whether other computers may connect,
/// and whether to start at login. Everything else has a good default.</summary>
public sealed class SetupWindow : Window
{
	/// <summary>The saved settings; null if the window was closed without saving.</summary>
	public LauncherConfig? Result { get; private set; }
	/// <summary>Something that the server reads at its start was changed.</summary>
	public bool ServerSettingsChanged { get; private set; }
	public bool NetworkChanged { get; private set; }
	internal Button SaveButton { get; private set; } = null!;
	internal ToggleSwitch NetworkSwitch { get; } = new() { OnContent = "", OffContent = "", MinWidth = 0, VerticalAlignment = VerticalAlignment.Center };

	private readonly TextBox _names = new();
	private readonly TextBlock _namesNote = Ui.Text("", 12, "LoMuted");

	private readonly TextBox _recordings = new();
	private readonly TextBox _workspace = new();
	private readonly TextBlock _recordingsNote = Ui.Text("", 12, "LoMuted");
	private readonly TextBlock _recordingsWarning = Ui.Text("", 12, "LoWarn");
	private readonly TextBlock _workspaceNote = Ui.Text("", 12, "LoMuted");
	private readonly TextBlock _workspaceWarning = Ui.Text("", 12, "LoWarn");
	private readonly TextBlock _error = Ui.Text("", 12, "LoBad");

	public SetupWindow(LauncherConfig config, Autostart autostart, bool firstRun)
	{
		Title = firstRun ? "Set up LabOrchestra" : "LabOrchestra Settings";
		Width = 600;
		SizeToContent = SizeToContent.Height;

		_recordings.Text = config.RecordingsDir;
		_workspace.Text = config.Workspace;
		_recordings.TextChanged += (_, _) => Describe();
		_workspace.TextChanged += (_, _) => Describe();
		_error.IsVisible = false;
		_names.Text = config.NetworkNamesText ?? LauncherConfig.SuggestedNetworkName();
		_names.TextChanged += (_, _) => Describe();
		NetworkSwitch.IsChecked = config.NetworkEnabled;
		NetworkSwitch.IsCheckedChanged += (_, _) => Describe();
		AutomationProperties.SetName(NetworkSwitch, "Let other computers connect");
		AutomationProperties.SetName(_names, "Names of this computer on the network");

		var atLogin = new ToggleSwitch { IsChecked = autostart.IsEnabled, OnContent = "", OffContent = "", MinWidth = 0, VerticalAlignment = VerticalAlignment.Center };
		AutomationProperties.SetName(atLogin, "Start at login");
		var save = Ui.Primary(firstRun ? "Start LabOrchestra" : "Save");
		save.IsDefault = true;
		SaveButton = save;
		var cancel = Ui.Secondary(firstRun ? "Quit" : "Cancel");
		cancel.IsCancel = true;
		cancel.Click += (_, _) => Close();
		save.Click += (_, _) =>
		{
			try
			{
				var recordings = Folder(_recordings, "recordings folder");
				var workspace = Folder(_workspace, "workspace folder");
				var network = NetworkSwitch.IsChecked == true;
				var names = network ? string.Join(", ", NetworkNames.Parse(_names.Text)) : null;
				NetworkChanged = network != config.NetworkEnabled || (network && names != config.NetworkNamesText);
				ServerSettingsChanged = firstRun || NetworkChanged || recordings != Path.GetFullPath(config.RecordingsDir) || workspace != Path.GetFullPath(config.Workspace);
				var saved = ServerSettingsChanged ? config.Save(workspace, recordings, network, names) : config;
				if (atLogin.IsChecked == true != autostart.IsEnabled) autostart.Set(atLogin.IsChecked == true);
				Result = saved;
				Close();
			}
			catch (Exception e)
			{
				_error.Text = e.Message;
				_error.IsVisible = true;
			}
		};

		var heading = new StackPanel
		{
			Spacing = 2, VerticalAlignment = VerticalAlignment.Center,
			Children =
			{
				Ui.Text(firstRun ? "Welcome to LabOrchestra" : "Settings", 21, weight: FontWeight.SemiBold),
				Ui.Text(firstRun ? "Choose where your data and your lab setup live. You can change this later." : "Changing a folder or the network restarts the server.", 13, "LoMuted"),
			},
		};
		var header = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = 14, Children = { Ui.Logo(48), heading } };
		Grid.SetColumn(heading, 1);

		var buttons = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right, Spacing = 8, Children = { cancel, save } };
		var content = new StackPanel
		{
			Margin = new Thickness(28, 12, 28, 24),
			Spacing = 16,
			Children =
			{
				header,
				Ui.Card(
					FolderRow("Recordings", "Your measured data. For high data rates, use a large, fast drive.", _recordings, _recordingsNote, _recordingsWarning),
					FolderRow("Workspace", "Devices, dashboards, procedures and widgets. Pick an existing one, such as a git checkout, or a new folder.", _workspace, _workspaceNote, _workspaceWarning)),
				Ui.Card(
					SettingRow("Start at login", "Start LabOrchestra when you sign in to this computer.", atLogin),
					NetworkRow()),
				_error,
				buttons,
			},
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
			Children = { Ui.Text("Names or IP addresses under which they reach this computer, separated by commas. The first one is shown to others.", 12, "LoMuted"), _names, _namesNote },
		};
		details.Bind(IsVisibleProperty, NetworkSwitch.GetObservable(ToggleSwitch.IsCheckedProperty, on => on == true));
		return new StackPanel { Spacing = 10, Children = { row, details } };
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
		try
		{
			_namesNote.Text = $"Others will open {NetworkNames.Url(NetworkNames.Parse(_names.Text)[0], NetworkNames.DefaultPort)} (the port can be changed in config.json). If a firewall asks, allow it.";
			_namesNote.Paint(TextBlock.ForegroundProperty, "LoMuted");
		}
		catch (InvalidOperationException e)
		{
			_namesNote.Text = e.Message;
			_namesNote.Paint(TextBlock.ForegroundProperty, "LoWarn");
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
