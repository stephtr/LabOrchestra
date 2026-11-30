using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Platform.Storage;
using LabOrchestra.Tray.Core;

namespace LabOrchestra.Tray;

/// <summary>The questions of the first start (and later "Settings…"): where recordings go, which workspace, and whether to start at login.
/// Everything else has a good default.</summary>
public sealed class SetupWindow : Window
{
	/// <summary>The saved settings; null if the window was closed without saving.</summary>
	public LauncherConfig? Result { get; private set; }
	public bool FoldersChanged { get; private set; }

	private readonly TextBox _recordings = new();
	private readonly TextBox _workspace = new();
	private readonly TextBlock _recordingsNote = Note();
	private readonly TextBlock _workspaceNote = Note();
	private readonly TextBlock _error = new() { Foreground = Brushes.IndianRed, TextWrapping = TextWrapping.Wrap, IsVisible = false };

	private static TextBlock Note() => new() { FontSize = 12, Opacity = 0.75, TextWrapping = TextWrapping.Wrap };

	public SetupWindow(LauncherConfig config, Autostart autostart, bool firstRun)
	{
		Title = firstRun ? "Set up LabOrchestra" : "LabOrchestra Settings";
		Width = 640;
		SizeToContent = SizeToContent.Height;
		CanResize = false;
		WindowStartupLocation = WindowStartupLocation.CenterScreen;

		_recordings.Text = config.RecordingsDir;
		_workspace.Text = config.Workspace;
		_recordings.TextChanged += (_, _) => Describe();
		_workspace.TextChanged += (_, _) => Describe();

		var atLogin = new CheckBox { Content = "Start LabOrchestra when I log in", IsChecked = autostart.IsEnabled };
		var save = new Button { Content = firstRun ? "Start LabOrchestra" : "Save", IsDefault = true, Classes = { "accent" } };
		var cancel = new Button { Content = firstRun ? "Quit" : "Cancel", IsCancel = true };
		cancel.Click += (_, _) => Close();
		save.Click += (_, _) =>
		{
			try
			{
				var recordings = Folder(_recordings, "recordings folder");
				var workspace = Folder(_workspace, "workspace folder");
				FoldersChanged = firstRun || recordings != Path.GetFullPath(config.RecordingsDir) || workspace != Path.GetFullPath(config.Workspace);
				var saved = FoldersChanged ? config.Save(workspace, recordings) : config;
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

		var content = new StackPanel { Margin = new Thickness(24), Spacing = 18 };
		if (firstRun)
			content.Children.Add(new TextBlock { Text = "Two folders to choose, then LabOrchestra starts. Both can be changed later under “Settings…”.", TextWrapping = TextWrapping.Wrap });
		content.Children.Add(FolderRow("Recordings", "Your measured data. For high data rates: a large, fast drive.", _recordings, _recordingsNote));
		content.Children.Add(FolderRow("Workspace", "Your devices, dashboards, procedures and widgets. Choose an existing one (for example a git checkout) or a new folder.", _workspace, _workspaceNote));
		content.Children.Add(atLogin);
		content.Children.Add(new TextBlock { Text = "LabOrchestra is reachable from this computer only.", FontSize = 12, Opacity = 0.75 });
		content.Children.Add(_error);
		content.Children.Add(new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right, Spacing = 8, Children = { cancel, save } });
		Content = content;
		Describe();
	}

	private static string Folder(TextBox box, string what)
	{
		var text = box.Text?.Trim() ?? "";
		if (text.Length == 0 || !Path.IsPathFullyQualified(text)) throw new InvalidOperationException($"The {what} needs a full path.");
		var folder = Path.GetFullPath(text);
		Directory.CreateDirectory(folder); // fails here, with a reason, not later in the server
		var probe = Path.Combine(folder, $".laborchestra-{Guid.NewGuid():N}");
		File.WriteAllText(probe, "");
		File.Delete(probe);
		return folder;
	}

	private void Describe()
	{
		static string Join(params string?[] parts) => string.Join(" ", parts.Where(p => !string.IsNullOrEmpty(p)));
		static string? Synced(string folder) => FolderAdvice.SyncedBy(folder) is { } service ? $"⚠ This folder seems to be synchronized by {service}, which can disturb files while they are written." : null;
		var recordings = _recordings.Text?.Trim() ?? "";
		var workspace = _workspace.Text?.Trim() ?? "";
		_recordingsNote.Text = recordings.Length == 0 ? "" : Join(FolderAdvice.FreeSpace(recordings) is { } free ? $"{FolderAdvice.Describe(free)} free." : null, Synced(recordings));
		var hasDevices = workspace.Length > 0 && File.Exists(Path.Combine(workspace, "devices.json"));
		_workspaceNote.Text = workspace.Length == 0 ? "" : Join(hasDevices ? "An existing workspace (it has a devices.json)." : Directory.Exists(workspace) ? "This folder becomes the workspace." : "A new workspace is created here.", Synced(workspace));
	}

	private Control FolderRow(string title, string help, TextBox box, TextBlock note)
	{
		var choose = new Button { Content = "Choose…", Margin = new Thickness(8, 0, 0, 0) };
		choose.Click += async (_, _) =>
		{
			var start = box.Text is { Length: > 0 } text && Directory.Exists(text) ? await StorageProvider.TryGetFolderFromPathAsync(text) : null;
			var picked = await StorageProvider.OpenFolderPickerAsync(new FolderPickerOpenOptions { Title = $"{title} folder", SuggestedStartLocation = start, AllowMultiple = false });
			if (picked.Count > 0 && picked[0].TryGetLocalPath() is { } path) box.Text = path;
		};
		var line = new DockPanel();
		DockPanel.SetDock(choose, Dock.Right);
		line.Children.Add(choose);
		line.Children.Add(box);
		return new StackPanel
		{
			Spacing = 6,
			Children = { new TextBlock { Text = title, FontWeight = FontWeight.SemiBold }, new TextBlock { Text = help, FontSize = 12, Opacity = 0.75, TextWrapping = TextWrapping.Wrap }, line, note },
		};
	}
}
